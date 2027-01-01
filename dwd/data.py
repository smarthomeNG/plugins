import csv
import io
import logging
import math
import re
import threading
import time
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import TypedDict
from xml.etree import ElementTree

import requests


_BASE = 'https://opendata.dwd.de/'
_CATALOG = _BASE + 'weather/weather_reports/stationlist_synoptic_germany.csv'
_FORECASTS = _BASE + 'weather/local_forecasts/mos/MOSMIX_L/single_stations/'
_OBSERVATIONS = _BASE + 'weather/weather_reports/poi/'
_OBSERVATION_SUFFIX = '-BEOB.csv'
_DEFINITIONS = _BASE + 'weather/lib/MetElementDefinition.xml'
_KML = '{http://www.opengis.net/kml/2.2}'
_DWD = '{https://opendata.dwd.de/weather/lib/pointforecast_dwd_extension_V1_0.xsd}'
_STATION_ID = re.compile(r'\w{3,8}\Z', re.ASCII)
_LOGGER = logging.getLogger(__name__)


class Station(TypedDict):
    id: str
    name: str
    latitude: float
    longitude: float


class _LatestObservation(TypedDict):
    unit: str
    description: str
    value: float | None
    observed_at: str | None


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.links.extend(value for key, value in attrs if key == 'href' and value)


def _download(url: str) -> bytes:
    response = requests.get(url, timeout=(10, 30))
    response.raise_for_status()
    return response.content


def _number(value: str) -> float | None:
    if value in ('-', '---', ''):
        return None
    number = float(value.replace(',', '.'))
    if not math.isfinite(number):
        raise ValueError('Non-finite DWD value')
    return number


def _distance(latitude: float, longitude: float, station: Station) -> float:
    lat1, lat2 = math.radians(latitude), math.radians(station['latitude'])
    delta_lat = lat2 - lat1
    delta_lon = math.radians(station['longitude'] - longitude)
    return math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2


def _available_station_ids(links: list[str], product: str) -> set[str]:
    suffix = {'forecast': '/', 'observation': _OBSERVATION_SUFFIX}[product]
    station_ids = set()
    for link in links:
        if not link.endswith(suffix):
            continue
        station_id = link.removesuffix(suffix)
        if _STATION_ID.fullmatch(station_id):
            station_ids.add(station_id)
    return station_ids


def _station_from_row(row: dict[str, str]) -> Station | None:
    try:
        latitude, longitude = float(row['Geog_Breite']), float(row['Geog_Laenge'])
    except (TypeError, ValueError):
        return None
    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return None
    return {'id': row['Kennung'], 'name': row['Stationsname'], 'latitude': latitude, 'longitude': longitude}


def _parse_observation_rows(
    rows: list[list[str]], station_id: str
) -> tuple[list[str], list[str], list[str], list[tuple[datetime, list[float | None]]]]:
    if len(rows) < 4 or len(rows[0]) < 3 or len(rows[1]) != len(rows[0]) or len(rows[2]) != len(rows[0]):
        raise ValueError('Invalid DWD observation CSV')
    if rows[1][0] != station_id:
        raise ValueError('DWD observation station does not match the requested station')
    names = rows[0][2:]
    if any(not name for name in names) or len(set(names)) != len(names):
        raise ValueError('Invalid or duplicate DWD observation field')
    measurements = []
    for row in rows[3:]:
        if not row:
            continue
        if len(row) != len(rows[0]):
            raise ValueError('Invalid DWD observation row')
        observed_at = datetime.strptime(f'{row[0]} {row[1]}', '%d.%m.%y %H:%M').replace(tzinfo=timezone.utc)
        measurements.append((observed_at, [_number(value.strip()) for value in row[2:]]))
    if not measurements:
        raise ValueError('DWD observation CSV has no measurements')
    return names, rows[1][2:], rows[2][2:], measurements


def _build_observation_values(
    names: list[str], units: list[str], descriptions: list[str], measurements: list[tuple[datetime, list[float | None]]]
) -> tuple[dict[str, dict[str, str | float | None]], dict[str, _LatestObservation]]:
    values = {name: {'unit': unit, 'value': value} for name, unit, value in zip(names, units, measurements[0][1])}
    latest_values: dict[str, _LatestObservation] = {
        name: {'unit': unit, 'description': description, 'value': None, 'observed_at': None}
        for name, unit, description in zip(names, units, descriptions)
    }
    for timestamp, row_values in measurements:
        for name, value in zip(names, row_values):
            if value is not None and latest_values[name]['observed_at'] is None:
                latest_values[name]['value'] = value
                latest_values[name]['observed_at'] = timestamp.isoformat()
    return values, latest_values


class DwdData:
    """Fetch forecasts and observations from DWD's German station catalogue."""

    def __init__(self):
        self._lock = threading.Lock()
        self._station_cache: dict[str, tuple[float, list[Station]]] = {}
        self._definition_cache: tuple[float, dict[str, dict[str, str]]] | None = None

    def _stations(self, product: str) -> list[Station]:
        with self._lock:
            cached = self._station_cache.get(product)
            if cached and time.monotonic() - cached[0] < 86400:
                return cached[1]
            if product not in ('forecast', 'observation'):
                raise ValueError(f'Unsupported DWD station product: {product}')
            links = _Links()
            links.feed(_download(_FORECASTS if product == 'forecast' else _OBSERVATIONS).decode('utf-8'))
            available = _available_station_ids(links.links, product)
            if not available:
                raise ValueError('DWD station product index contains no stations')
            catalog = _download(_CATALOG).decode('utf-8-sig')
            stations = []
            invalid = 0
            for row in csv.DictReader(io.StringIO(catalog), delimiter=';'):
                if row['Kennung'] not in available:
                    continue
                station = _station_from_row(row)
                if station is None:
                    invalid += 1
                    continue
                stations.append(station)
            if invalid:
                _LOGGER.warning('Skipped %d DWD %s stations with invalid coordinates', invalid, product)
            if not stations:
                raise ValueError('No DWD stations with coordinates support this product')
            self._station_cache[product] = (time.monotonic(), stations)
            return stations

    def _nearest(self, product: str, latitude: float, longitude: float) -> Station:
        return min(self._stations(product), key=lambda station: _distance(latitude, longitude, station))

    def _definitions(self) -> dict[str, dict[str, str]]:
        with self._lock:
            if self._definition_cache and time.monotonic() - self._definition_cache[0] < 86400:
                return self._definition_cache[1]
            content = _download(_DEFINITIONS)
            try:
                # DWD currently declares ISO-8859-1 while supplying UTF-8 bytes.
                xml = content.decode('utf-8-sig')
            except UnicodeDecodeError:
                _LOGGER.debug('Parsing DWD element definitions using their declared XML encoding')
                root = ElementTree.fromstring(content)
            else:
                root = ElementTree.fromstring(xml)
            definitions = {}
            for element in root.findall('MetElement'):
                name = element.findtext('ShortName')
                if name:
                    definitions[name] = {
                        'unit': element.findtext('UnitOfMeasurement') or '',
                        'description': element.findtext('Description') or '',
                    }
            if not definitions:
                raise ValueError('DWD forecast element definitions are empty')
            self._definition_cache = (time.monotonic(), definitions)
            return definitions

    def forecast(self, latitude: float, longitude: float) -> dict:
        """Return all MOSMIX-L forecast values for the nearest German station."""
        station = self._nearest('forecast', latitude, longitude)
        station_id = station['id']
        url = f'{_FORECASTS}{station_id}/kml/MOSMIX_L_LATEST_{station_id}.kmz'
        with zipfile.ZipFile(io.BytesIO(_download(url))) as archive:
            files = [entry for entry in archive.infolist() if entry.filename.lower().endswith('.kml')]
            if len(files) != 1:
                raise ValueError('DWD forecast archive must contain one KML document')
            root = ElementTree.fromstring(archive.read(files[0]))
        steps = [element.text for element in root.findall(f'.//{_DWD}ForecastTimeSteps/{_DWD}TimeStep')]
        issue_time = root.findtext(f'.//{_DWD}IssueTime')
        placemark = root.find(f'.//{_KML}Placemark')
        if not issue_time or not steps or any(not step for step in steps) or placemark is None:
            raise ValueError('DWD forecast is missing its issue time, time steps, or station')
        try:
            timestamps = [datetime.fromisoformat(value) for value in (issue_time, *steps)]
        except ValueError as error:
            raise ValueError('DWD forecast contains an invalid timestamp') from error
        if any(timestamp.utcoffset() is None for timestamp in timestamps):
            raise ValueError('DWD forecast timestamp has no timezone')
        if placemark.findtext(f'{_KML}name') != station_id:
            raise ValueError('DWD forecast station does not match the requested station')
        definitions = self._definitions()
        elements = {}
        for element in placemark.findall(f'.//{_DWD}Forecast'):
            name = element.get(f'{_DWD}elementName')
            value = element.findtext(f'{_DWD}value')
            if not name or value is None or name in elements:
                raise ValueError('Invalid or duplicate DWD forecast element')
            values = [_number(entry) for entry in value.split()]
            if len(values) != len(steps):
                raise ValueError(f'Invalid number of forecast values for {name}')
            definition = definitions.get(name, {})
            elements[name] = {
                'unit': definition.get('unit'),
                'description': definition.get('description'),
                'values': values,
            }
        if not elements:
            raise ValueError('DWD forecast has no elements')
        return {'station': station, 'issued_at': issue_time, 'times': steps, 'elements': elements}

    def observations(self, latitude: float, longitude: float) -> dict:
        """Return the latest row and the most recent available values from the nearest station."""
        station = self._nearest('observation', latitude, longitude)
        content = _download(f'{_OBSERVATIONS}{station["id"]}{_OBSERVATION_SUFFIX}').decode('utf-8-sig')
        rows = list(csv.reader(io.StringIO(content), delimiter=';'))
        names, units, descriptions, measurements = _parse_observation_rows(rows, station['id'])
        measurements.sort(key=lambda measurement: measurement[0], reverse=True)
        values, latest_values = _build_observation_values(names, units, descriptions, measurements)
        return {
            'station': station,
            'observed_at': measurements[0][0].isoformat(),
            'values': values,
            'latest_values': latest_values,
        }
