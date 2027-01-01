#!/usr/bin/env python3
#
#########################################################################
#  Copyright 2016 René Frieß                        rene.friess(a)gmail.com
#  Version 1.1.1
#########################################################################
#
#  This file is part of SmartHomeNG.
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

import io
import logging
import math
import zipfile
import csv
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import TypedDict
from xml.etree import ElementTree

import requests

from lib.item.item import Item
from lib.model.smartplugin import SmartPlugin

from .data import DwdData
from .webif import WebInterface
from .weather_codes import PRESENT_WEATHER_CODES, WEATHER_CODES, WEATHER_LANGUAGES


class _Warning(TypedDict):
    level: int
    text: str


_Ring = list[tuple[float, float]]
_WarningCells = dict[str, list[list[_Ring]]]
_CAP = '{urn:oasis:names:tc:emergency:cap:1.2}'
_LEVELS = {'Minor': 1, 'Moderate': 2, 'Severe': 3, 'Extreme': 4}
_BOUNDARY_URL = 'https://maps.dwd.de/geoserver/dwd/wfs'
_BOUNDARY_LAYERS = ('Warngebiete_Binnenseen', 'Warngebiete_Kueste')
_UNREACHABLE = (requests.ConnectionError, requests.Timeout)
_IMAGE_URLS = {
    'image_radar': 'https://www.wettergefahren.de/DWD/wetter/radar/Webradar_Deutschland.jpg',
    'image_radar_legend': 'https://www.wettergefahren.de/stat/wetter/legende_niederschlagsradar.png',
    'image_satellite': 'https://www.wettergefahren.de/DWD/wetter/sat/satbild_hrvir_akt.png',
    'image_satellite_weather': 'https://www.wettergefahren.de/DWD/wetter/sat/satwetter/njob_satrad.png',
    'image_forecast_today': (
        'https://www.wettergefahren.de/DWD/wetter/wv_allg/deutschland/bilder/Deutschland_heute_spaet.jpg'
    ),
    'image_forecast_tomorrow': (
        'https://www.wettergefahren.de/DWD/wetter/wv_allg/deutschland/bilder/Deutschland_morgen_spaet.jpg'
    ),
}
_GROUPS = {
    'THUNDERSTORM': 'gewitter',
    'GLAZE': 'glatteisregen',
    'RAIN': 'regen',
    'SNOWFALL': 'schnee',
    'SNOWDRIFT': 'schnee',
    'WIND': 'sturm',
    'TORNADO': 'sturm',
    'FROST': 'temperatur',
    'HEAT': 'temperatur',
    'THAW': 'temperatur',
    'ICE': 'strassenglaette',
    'BLACK_ICE': 'strassenglaette',
    'SLIPPERINESS': 'strassenglaette',
}
_OBSERVATION_FIELDS = {
    'temperature': 'dry_bulb_temperature_at_2_meter_above_ground',
    'dew_point': 'dew_point_temperature_at_2_meter_above_ground',
    'humidity': 'relative_humidity',
    'pressure': 'pressure_reduced_to_mean_sea_level',
    'wind_speed': 'mean_wind_speed_during last_10_min_at_10_meters_above_ground',
    'wind_direction': 'mean_wind_direction_during_last_10 min_at_10_meters_above_ground',
    'wind_gust': 'maximum_wind_speed_last_hour',
    'precipitation': 'precipitation_amount_last_hour',
    'cloud_cover': 'cloud_cover_total',
    'visibility': 'horizontal_visibility',
    'total_snow_depth': 'total_snow_depth',
    'present_weather': 'present_weather',
}
_INSTANT_FORECASTS = frozenset(
    (
        'PPPP',
        'E_PPP',
        'QNH',
        'TTT',
        'E_TTT',
        'Td',
        'E_Td',
        'T5cm',
        'DD',
        'E_DD',
        'FF',
        'E_FF',
        'N',
        'Neff',
        'Nlm',
        'Nh',
        'Nm',
        'Nl',
        'N05',
        'H_BsC',
        'VV',
        'VV10',
        'ww',
        'SnCv',
    )
)
_UNKNOWN_WEATHER = {'de': 'Unbekannter Wettercode', 'en': 'Unknown weather code', 'fr': 'Code météo inconnu'}


def _contains_point(polygon: str, latitude: float, longitude: float) -> bool:
    points: _Ring = []
    for pair in polygon.split():
        lat, lon = (float(value) for value in pair.split(','))
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError('Invalid DWD polygon coordinate')
        points.append((lat, lon))
    if len(points) < 3:
        raise ValueError('DWD polygon has fewer than three points')
    return _ring_contains(points, latitude, longitude)


def _ring_contains(points: _Ring, latitude: float, longitude: float) -> bool:
    inside = False
    for (lat1, lon1), (lat2, lon2) in zip(points, points[1:] + points[:1]):
        cross = (longitude - lon1) * (lat2 - lat1) - (latitude - lat1) * (lon2 - lon1)
        if (
            abs(cross) < 1e-10
            and min(lat1, lat2) <= latitude <= max(lat1, lat2)
            and min(lon1, lon2) <= longitude <= max(lon1, lon2)
        ):
            return True
        if (lat1 > latitude) != (lat2 > latitude):
            crossing = lon1 + (lon2 - lon1) * (latitude - lat1) / (lat2 - lat1)
            if longitude < crossing:
                inside = not inside
    return inside


def _cell_ids(area: ElementTree.Element) -> list[str]:
    return [
        value
        for geocode in area.findall(f'{_CAP}geocode')
        if geocode.findtext(f'{_CAP}valueName') == 'WARNCELLID'
        if (value := geocode.findtext(f'{_CAP}value'))
    ]


def _area_contains(area: ElementTree.Element, latitude: float, longitude: float, cells: _WarningCells) -> bool:
    polygons = area.findall(f'{_CAP}polygon')
    exclusions = [
        geocode.findtext(f'{_CAP}value')
        for geocode in area.findall(f'{_CAP}geocode')
        if geocode.findtext(f'{_CAP}valueName') == 'EXCLUDE_POLYGON'
    ]
    if any(not polygon.text for polygon in polygons) or any(not polygon for polygon in exclusions):
        raise ValueError('DWD area contains an empty polygon')
    in_area = any(_contains_point(polygon.text, latitude, longitude) for polygon in polygons if polygon.text)
    if not polygons:
        in_area = any(
            _ring_contains(polygon[0], latitude, longitude)
            and not any(_ring_contains(hole, latitude, longitude) for hole in polygon[1:])
            for cell_id in _cell_ids(area)
            for polygon in cells.get(cell_id, [])
        )
    return in_area and not any(_contains_point(polygon, latitude, longitude) for polygon in exclusions if polygon)


def _boundary_coordinate(coordinate: object) -> tuple[float, float]:
    if not isinstance(coordinate, list) or len(coordinate) != 2:
        raise ValueError('Invalid DWD warning boundary coordinate')
    lon, lat = coordinate
    if (
        isinstance(lat, bool)
        or isinstance(lon, bool)
        or not isinstance(lat, (int, float))
        or not isinstance(lon, (int, float))
        or not math.isfinite(lat)
        or not math.isfinite(lon)
        or not -90 <= lat <= 90
        or not -180 <= lon <= 180
    ):
        raise ValueError('Invalid DWD warning boundary coordinate')
    return float(lat), float(lon)


def _boundary_ring(ring: object) -> _Ring:
    if not isinstance(ring, list) or len(ring) < 4:
        raise ValueError('Invalid DWD warning boundary ring')
    points = [_boundary_coordinate(coordinate) for coordinate in ring]
    if points[0] != points[-1]:
        raise ValueError('Unclosed DWD warning boundary ring')
    return points


def _boundary_polygon(polygon: object) -> list[_Ring]:
    if not isinstance(polygon, list) or not polygon:
        raise ValueError('Empty DWD warning boundary polygon')
    return [_boundary_ring(ring) for ring in polygon]


def _add_boundary_feature(feature: object, cells: _WarningCells) -> None:
    if not isinstance(feature, dict):
        raise ValueError('Invalid DWD warning boundary feature')
    properties, geometry = feature.get('properties'), feature.get('geometry')
    if not isinstance(properties, dict) or not isinstance(geometry, dict):
        raise ValueError('Invalid DWD warning boundary properties or geometry')
    cell_id = properties.get('WARNCELLID')
    polygons = geometry.get('coordinates')
    if (
        not isinstance(cell_id, int)
        or isinstance(cell_id, bool)
        or str(cell_id) in cells
        or geometry.get('type') != 'MultiPolygon'
        or not isinstance(polygons, list)
        or not polygons
    ):
        raise ValueError('Invalid DWD warning cell identifier or multipolygon')
    cells[str(cell_id)] = [_boundary_polygon(polygon) for polygon in polygons]


def _add_boundary_collection(collection: object, layer: str, cells: _WarningCells) -> None:
    if not isinstance(collection, dict) or collection.get('type') != 'FeatureCollection':
        raise ValueError(f'Invalid DWD warning boundary collection: {layer}')
    features = collection.get('features')
    if not isinstance(features, list) or not features:
        raise ValueError(f'Empty DWD warning boundary collection: {layer}')
    for feature in features:
        _add_boundary_feature(feature, cells)


def _active_alert_infos(alert: ElementTree.Element) -> list[ElementTree.Element]:
    if alert.tag != f'{_CAP}alert':
        raise ValueError('Unexpected DWD alert document')
    if alert.findtext(f'{_CAP}status') != 'Actual':
        return []
    if alert.findtext(f'{_CAP}msgType') not in ('Alert', 'Update'):
        return []
    infos = alert.findall(f'{_CAP}info')
    if not infos:
        raise ValueError('DWD alert has no info block')
    return infos


def _warning_period(info: ElementTree.Element) -> tuple[datetime, datetime | None]:
    onset = info.findtext(f'{_CAP}onset') or info.findtext(f'{_CAP}effective')
    expires = info.findtext(f'{_CAP}expires')
    if not onset:
        raise ValueError('DWD warning has no start time')
    starts_at = datetime.fromisoformat(onset)
    ends_at = datetime.fromisoformat(expires) if expires else None
    if starts_at.tzinfo is None or (ends_at is not None and ends_at.tzinfo is None):
        raise ValueError('DWD warning time has no timezone')
    return starts_at, ends_at


def _detail_matches_category(detail: dict, category: str) -> bool:
    return any(code['name'] == 'GROUP' and _GROUPS.get(code['value']) == category for code in detail['event_codes'])


class DWD(SmartPlugin):
    """Provide DWD warnings for this instance's configured location."""

    ALLOW_MULTIINSTANCE = True
    PLUGIN_VERSION = '1.2.0'
    _warning_groups = _GROUPS
    _observation_fields = _OBSERVATION_FIELDS
    _url = (
        'https://opendata.dwd.de/weather/alerts/cap/COMMUNEUNION_DWD_STAT/'
        'Z_CAP_C_EDZW_LATEST_PVW_STATUS_PREMIUMDWD_COMMUNEUNION_DE.zip'
    )
    _max_age = timedelta(hours=1)

    def __init__(self, sh, **kwargs):
        super().__init__(**kwargs)
        self._sh = sh
        self._cycle = self.get_parameter_value('cycle')
        self._forecast_cycle = self.get_parameter_value('forecast_cycle')
        self._observation_cycle = self.get_parameter_value('observation_cycle')
        warning_language = self.get_parameter_value('warning_language')
        if not warning_language or warning_language == 'auto':
            warning_language = self._sh.get_defaultlanguage()
        warning_language = warning_language.lower()
        self._warning_language = warning_language if warning_language in WEATHER_LANGUAGES else 'en'
        self._data = DwdData()
        self._latest_forecast = None
        self._latest_observations = None
        self._boundary_lock = threading.Lock()
        self._boundary_cache: tuple[float, _WarningCells] | None = None
        self._unreachable: set[str] = set()
        latitude = self.get_parameter_value('latitude')
        longitude = self.get_parameter_value('longitude')
        latitude_missing = latitude is None or latitude == ''
        longitude_missing = longitude is None or longitude == ''
        self._coordinates = None
        if latitude_missing != longitude_missing:
            self.logger.error('Both latitude and longitude must be specified together')
            self._init_complete = False
            return
        if latitude is not None and latitude != '' and longitude is not None and longitude != '':
            try:
                coordinates = float(latitude), float(longitude)
                if (
                    not all(math.isfinite(value) for value in coordinates)
                    or not -90 <= coordinates[0] <= 90
                    or not -180 <= coordinates[1] <= 180
                ):
                    raise ValueError('Coordinates are out of range')
                self._coordinates = coordinates
            except (TypeError, ValueError) as error:
                self.logger.error('Invalid coordinates: %s', error)
                self._init_complete = False
                return
        self.init_webinterface(WebInterface)

    def run(self):
        """Start periodic warning updates."""
        self.alive = True
        for item in self.get_item_list():
            data = self.get_item_config(item).get('data')
            if data in _IMAGE_URLS:
                item(_IMAGE_URLS[data], self.get_fullname())
        self.scheduler_add('update_warnings', self._update_items, cycle=self._cycle)
        self.scheduler_add('update_forecast', self._update_forecast, cycle=self._forecast_cycle)
        self.scheduler_add('update_observations', self._update_observations, cycle=self._observation_cycle)

    def stop(self):
        """Stop periodic warning updates."""
        self.alive = False
        self.scheduler_remove_all()

    def parse_item(self, item):
        """Register a read-only warning or weather data item.

        :param item: Item with a DWD item attribute.
        :return: None, since the items are read-only.
        """
        if self.has_iattr(item.conf, 'dwd_data'):
            self._parse_data_item(item)
        elif self.has_iattr(item.conf, 'dwd_observation'):
            self._parse_observation_item(item)
        elif self.has_iattr(item.conf, 'dwd_forecast'):
            self._parse_forecast_item(item)
        elif self.has_iattr(item.conf, 'dwd_warning'):
            self._parse_warning_item(item)

    def _parse_data_item(self, item: Item) -> None:
        value = self.get_iattr_value(item.conf, 'dwd_data')
        if not isinstance(value, str) or (
            value not in ('warning_details', 'forecast', 'observations') and value not in _IMAGE_URLS
        ):
            self.logger.warning('Invalid dwd_data attribute on %s: %r', item.property.path, value)
            return
        self.add_item(item, config_data_dict={'data': value})
        if self.alive and value in _IMAGE_URLS:
            item(_IMAGE_URLS[value], self.get_fullname())

    def _parse_observation_item(self, item: Item) -> None:
        value = self.get_iattr_value(item.conf, 'dwd_observation')
        if not isinstance(value, str) or value.count('.') != 1:
            self.logger.warning('Invalid dwd_observation attribute on %s: %r', item.property.path, value)
            return
        observation, field = value.split('.')
        if observation not in _OBSERVATION_FIELDS or (
            field not in ('value', 'available', 'observed_at', 'unit')
            and (observation, field) != ('present_weather', 'text')
        ):
            self.logger.warning('Invalid dwd_observation attribute on %s: %r', item.property.path, value)
            return
        self.add_item(item, config_data_dict={'observation': observation, 'field': field})

    def _parse_forecast_item(self, item: Item) -> None:
        value = self.get_iattr_value(item.conf, 'dwd_forecast')
        if value == 'valid_at':
            self.add_item(item, config_data_dict={'forecast': '', 'field': 'valid_at'})
            return
        if not isinstance(value, str) or value.count('.') != 1:
            self.logger.warning('Invalid dwd_forecast attribute on %s: %r', item.property.path, value)
            return
        element, field = value.split('.')
        if element not in _INSTANT_FORECASTS or (
            field not in ('value', 'available', 'unit') and (element, field) != ('ww', 'text')
        ):
            self.logger.warning('Invalid dwd_forecast attribute on %s: %r', item.property.path, value)
            return
        self.add_item(item, config_data_dict={'forecast': element, 'field': field})

    def _parse_warning_item(self, item: Item) -> None:
        value = self.get_iattr_value(item.conf, 'dwd_warning')
        if not isinstance(value, str) or value.count('.') != 1:
            self.logger.warning('Invalid dwd_warning attribute on %s: %r', item.property.path, value)
            return
        category, field = value.split('.')
        if category not in _GROUPS.values() or field not in (
            'level',
            'text',
            'time_range',
            'details',
            'upcoming_level',
            'upcoming_text',
            'upcoming_time_range',
            'upcoming_details',
        ):
            self.logger.warning('Invalid dwd_warning attribute on %s: %r', item.property.path, value)
            return
        self.add_item(
            item,
            config_data_dict={
                'category': category,
                'field': field.removeprefix('upcoming_'),
                'upcoming': field.startswith('upcoming_'),
            },
        )

    def _update_items(self) -> None:
        items = [
            item
            for item in self.get_item_list()
            if 'category' in self.get_item_config(item) or self.get_item_config(item).get('data') == 'warning_details'
        ]
        if not self.alive or not items:
            return
        try:
            warnings, details, upcoming = self._get_warning_data()
        except _UNREACHABLE as error:
            self._report_unreachable('warnings', error)
            return
        self._report_reachable('warnings')
        if not self.alive:
            return
        for item in items:
            if not self.alive:
                return
            self._write_warning_item(item, warnings, details, upcoming)

    def _write_warning_item(
        self, item: Item, warnings: dict[str, _Warning], details: list[dict], upcoming: dict[str, _Warning]
    ) -> None:
        config = self.get_item_config(item)
        if config.get('data') == 'warning_details':
            item(details, self.get_fullname())
            return
        if config['field'] == 'details':
            status = 'upcoming' if config['upcoming'] else 'active'
            item(
                [
                    detail
                    for detail in details
                    if detail['status'] == status and _detail_matches_category(detail, config['category'])
                ],
                self.get_fullname(),
            )
            return
        warning = (upcoming if config['upcoming'] else warnings).get(config['category'])
        if warning:
            value = (
                self._warning_time_range(config, warning, details)
                if config['field'] == 'time_range'
                else warning[config['field']]
            )
        else:
            value = 0 if config['field'] == 'level' else ''
        item(value, self.get_fullname())

    def _warning_time_range(self, config: dict, warning: _Warning, details: list[dict]) -> str:
        status = 'upcoming' if config['upcoming'] else 'active'
        detail = next(
            (
                detail
                for detail in details
                if detail['status'] == status
                and _LEVELS.get(detail['severity']) == warning['level']
                and detail['description'] == warning['text']
                and _detail_matches_category(detail, config['category'])
            ),
            None,
        )
        if detail is None:
            raise ValueError('Selected DWD warning has no matching details')
        onset = detail['onset'] or detail['effective']
        expires = detail['expires']
        if not onset or not expires:
            return ''
        shtime = self.shtime
        if shtime is None or (local_zone := shtime.tzinfo()) is None:
            raise ValueError('SmartHomeNG timezone is not configured')
        start = datetime.fromisoformat(onset).astimezone(local_zone)
        end = datetime.fromisoformat(expires).astimezone(local_zone)
        if start.date() == end.date() == shtime.now().astimezone(local_zone).date():
            return f'{start:%H:%M} - {end:%H:%M}'
        return f'{start:%d.%m.%Y %H:%M} - {end:%d.%m.%Y %H:%M}'

    def get_warnings(self) -> dict[str, _Warning]:
        """Return active DWD warnings at the configured coordinates.

        Returns:
            Warning categories mapped to their highest level and description.

        Raises:
            ValueError: If the location or the DWD data is invalid or stale.
            requests.RequestException: If the DWD request fails.
        """
        return self._get_warning_data()[0]

    def get_warning_details(self) -> list[dict]:
        """Return all current and upcoming matching warnings with their CAP details."""
        return self._get_warning_data()[1]

    def _location(self) -> tuple[float, float]:
        latitude, longitude = self._coordinates if self._coordinates is not None else (self._sh.lat, self._sh.lon)
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise ValueError('Invalid SmartHomeNG coordinates')
        return latitude, longitude

    def _warning_cells(self) -> _WarningCells:
        with self._boundary_lock:
            if self._boundary_cache and time.monotonic() - self._boundary_cache[0] < 86400:
                return self._boundary_cache[1]
            cells: _WarningCells = {}
            for layer in _BOUNDARY_LAYERS:
                response = requests.get(
                    _BOUNDARY_URL,
                    params={
                        'service': 'WFS',
                        'version': '2.0.0',
                        'request': 'GetFeature',
                        'typeNames': f'dwd:{layer}',
                        'outputFormat': 'application/json',
                        'srsName': 'EPSG:4326',
                    },
                    timeout=(10, 30),
                )
                response.raise_for_status()
                _add_boundary_collection(response.json(), layer, cells)
            self._boundary_cache = (time.monotonic(), cells)
            return cells

    def _get_warning_data(self) -> tuple[dict[str, _Warning], list[dict], dict[str, _Warning]]:
        try:
            latitude, longitude = self._location()
            now = datetime.now(timezone.utc)
            language = getattr(self, '_warning_language', 'de') or 'de'
            response = requests.get(self._url.replace('_DE.zip', f'_{language.upper()}.zip'), timeout=(10, 30))
            response.raise_for_status()
            last_modified = response.headers.get('Last-Modified')
            if not last_modified:
                raise ValueError('DWD response has no Last-Modified header')
            updated = parsedate_to_datetime(last_modified)
            if updated.tzinfo is None or now - updated > self._max_age or updated - now > timedelta(minutes=5):
                raise ValueError('DWD warning archive is stale or has an invalid timestamp')
            return self._parse_warning_archive(response.content, latitude, longitude, now)
        except _UNREACHABLE:
            raise
        except (requests.RequestException, ValueError, TypeError, zipfile.BadZipFile, ElementTree.ParseError):
            self.logger.exception('Could not retrieve DWD warnings; existing item values will not be cleared')
            raise

    def _parse_warning_archive(
        self, content: bytes, latitude: float, longitude: float, now: datetime
    ) -> tuple[dict[str, _Warning], list[dict], dict[str, _Warning]]:
        warnings: dict[str, _Warning] = {}
        upcoming: dict[str, _Warning] = {}
        details = []
        unmatchable = 0
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            files = archive.infolist()
            if not files or any(not entry.filename.endswith('.xml') for entry in files):
                raise ValueError('DWD warning archive has no valid XML files')
            for entry in files:
                alert = ElementTree.fromstring(archive.read(entry))
                for info in _active_alert_infos(alert):
                    _, ends_at = _warning_period(info)
                    if ends_at is not None and ends_at <= now:
                        continue
                    areas = info.findall(f'{_CAP}area')
                    has_polygon = any(area.findall(f'{_CAP}polygon') for area in areas)
                    cells = self._warning_cells() if not has_polygon and any(_cell_ids(area) for area in areas) else {}
                    unmatchable += self._add_warning(info, latitude, longitude, now, warnings, upcoming, cells)
                    detail = self._warning_detail(alert, info, latitude, longitude, now, cells)
                    if detail is not None:
                        details.append(detail)
        if unmatchable:
            self.logger.warning(
                '%d DWD warning(s) have areas without a polygon or a known warning-cell boundary; '
                'they may not be matched to the configured location',
                unmatchable,
            )
        return warnings, details, upcoming

    def _warning_detail(
        self, alert, info, latitude: float, longitude: float, now: datetime, cells: _WarningCells
    ) -> dict | None:
        starts_at, ends_at = _warning_period(info)
        if ends_at is not None and ends_at <= now:
            return None
        areas = info.findall(f'{_CAP}area')
        if not areas:
            raise ValueError('DWD warning has no area')
        if not any(_area_contains(area, latitude, longitude, cells) for area in areas):
            return None
        scalar_fields = (
            'language',
            'category',
            'event',
            'urgency',
            'severity',
            'certainty',
            'effective',
            'onset',
            'expires',
            'senderName',
            'headline',
            'description',
            'instruction',
            'web',
            'contact',
        )
        return {
            'identifier': alert.findtext(f'{_CAP}identifier'),
            'sent': alert.findtext(f'{_CAP}sent'),
            'status': 'upcoming' if starts_at > now else 'active',
            **{name: info.findtext(f'{_CAP}{name}') for name in scalar_fields},
            'event_codes': [
                {'name': element.findtext(f'{_CAP}valueName'), 'value': element.findtext(f'{_CAP}value')}
                for element in info.findall(f'{_CAP}eventCode')
            ],
            'parameters': [
                {'name': element.findtext(f'{_CAP}valueName'), 'value': element.findtext(f'{_CAP}value')}
                for element in info.findall(f'{_CAP}parameter')
            ],
            'areas': [area.findtext(f'{_CAP}areaDesc') for area in areas],
        }

    def _report_unreachable(self, product: str, error: Exception) -> None:
        level = logging.DEBUG if product in self._unreachable else logging.ERROR
        self._unreachable.add(product)
        self.logger.log(level, 'DWD server not reachable, keeping existing %s item values: %s', product, error)

    def _report_reachable(self, product: str) -> None:
        if product in self._unreachable:
            self._unreachable.discard(product)
            self.logger.info('DWD server reachable again, %s retrieved', product)

    def _update_forecast(self) -> None:
        self._update_data('forecast')

    def _update_observations(self) -> None:
        self._update_data('observations')

    def _weather_description(
        self, measurement: float | None, codes: tuple[tuple[str, str, str], ...], first_code: int, language: str
    ) -> str:
        if measurement is None:
            return ''
        code = int(measurement)
        if code == measurement and 0 <= code - first_code < len(codes):
            return codes[code - first_code][WEATHER_LANGUAGES[language]]
        self.logger.warning('Unrecognized DWD weather code: %s', measurement)
        return f'{_UNKNOWN_WEATHER[language]}: {measurement:g}'

    def _update_data(self, product: str) -> None:
        items = self.get_item_list(filter_key='data', filter_value=product)
        if product == 'observations':
            items += [item for item in self.get_item_list() if 'observation' in self.get_item_config(item)]
        elif product == 'forecast':
            items += [item for item in self.get_item_list() if 'forecast' in self.get_item_config(item)]
        if not self.alive or not items:
            return
        try:
            coordinates = self._location()
            data = self._data.forecast(*coordinates) if product == 'forecast' else self._data.observations(*coordinates)
            forecast_index = None
            if product == 'forecast' and any('forecast' in self.get_item_config(item) for item in items):
                forecast_index = self._forecast_index(data)
        except _UNREACHABLE as error:
            self._report_unreachable(product, error)
            return
        except (ValueError, TypeError, KeyError, OSError, zipfile.BadZipFile, ElementTree.ParseError, csv.Error):
            self.logger.exception('Could not retrieve DWD %s; existing item values will not be cleared', product)
            return
        self._report_reachable(product)
        if not self.alive:
            return
        if product == 'forecast':
            self._latest_forecast = data
        else:
            self._latest_observations = data
        self._write_data_items(items, data, forecast_index)

    def _forecast_index(self, data: dict) -> int | None:
        shtime = self.shtime
        if shtime is None:
            raise ValueError('SmartHomeNG time service is not initialized')
        now = shtime.now()
        steps = [datetime.fromisoformat(step) for step in data['times']]
        if now.utcoffset() is None or any(step.utcoffset() is None for step in steps):
            raise ValueError('Forecast time or SmartHomeNG time has no timezone')
        return min((index for index, step in enumerate(steps) if step >= now), key=steps.__getitem__, default=None)

    def _write_data_items(self, items: list[Item], data: dict, forecast_index: int | None) -> None:
        for item in items:
            if not self.alive:
                return
            config = self.get_item_config(item)
            if 'forecast' in config:
                value = self._forecast_item_value(config, data, forecast_index)
            elif 'observation' in config:
                value = self._observation_item_value(config, data)
            else:
                value = data
            item(value, self.get_fullname())

    def _forecast_item_value(self, config: dict, data: dict, forecast_index: int | None) -> str | float | bool:
        field = config['field']
        if field == 'valid_at':
            return data['times'][forecast_index] if forecast_index is not None else ''
        element = data['elements'].get(config['forecast'])
        measurement = element['values'][forecast_index] if element is not None and forecast_index is not None else None
        if field == 'available':
            return measurement is not None
        if field == 'value':
            return measurement if measurement is not None else 0
        if field == 'text':
            return self._weather_description(measurement, WEATHER_CODES, 0, self._warning_language or 'de')
        return (element['unit'] or '') if element is not None else ''

    def _observation_item_value(self, config: dict, data: dict) -> str | float | bool:
        measurement = data['latest_values'].get(_OBSERVATION_FIELDS[config['observation']])
        field = config['field']
        if field == 'available':
            return measurement is not None and measurement['value'] is not None
        if field == 'value':
            value = measurement['value'] if measurement is not None and measurement['value'] is not None else 0
            if config['observation'] == 'present_weather' and value == int(value):
                value = int(value)
            return value
        if field == 'text':
            return self._weather_description(
                measurement['value'] if measurement else None, PRESENT_WEATHER_CODES, 1, self._warning_language
            )
        return (measurement[field] or '') if measurement is not None else ''

    def _add_warning(
        self,
        info: ElementTree.Element,
        latitude: float,
        longitude: float,
        now: datetime,
        warnings: dict[str, _Warning],
        upcoming: dict[str, _Warning],
        cells: _WarningCells,
    ) -> bool:
        starts_at, ends_at = _warning_period(info)
        if ends_at is not None and ends_at <= now:
            return False

        selected = upcoming if starts_at > now else warnings
        areas = info.findall(f'{_CAP}area')
        if not areas:
            raise ValueError('DWD warning has no area')
        unmatchable = not any(area.findall(f'{_CAP}polygon') for area in areas) and any(
            not _cell_ids(area) or any(cell_id not in cells for cell_id in _cell_ids(area)) for area in areas
        )
        if not any(_area_contains(area, latitude, longitude, cells) for area in areas):
            return unmatchable

        self._add_warning_groups(info, selected)
        return unmatchable

    def _add_warning_groups(self, info: ElementTree.Element, selected: dict[str, _Warning]) -> None:
        severity = info.findtext(f'{_CAP}severity')
        if severity not in _LEVELS:
            raise ValueError(f'Unsupported DWD warning severity: {severity}')
        text = info.findtext(f'{_CAP}description')
        if not text:
            raise ValueError('DWD warning has no description')
        groups = []
        for code in info.findall(f'{_CAP}eventCode'):
            if code.findtext(f'{_CAP}valueName') != 'GROUP':
                continue
            group = code.findtext(f'{_CAP}value')
            if group is not None:
                groups.append(group)
        if not groups:
            raise ValueError('DWD warning has no hazard group')
        for group in groups:
            category = _GROUPS.get(group)
            if category is None:
                self.logger.warning('Unsupported DWD warning group: %s', group)
                continue
            level = _LEVELS[severity]
            if category not in selected or level > selected[category]['level']:
                selected[category] = {'level': level, 'text': text}
