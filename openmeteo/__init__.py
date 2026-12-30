#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-      MIWE77
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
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

import threading
import time
from bisect import bisect_right
from datetime import datetime, timedelta

import requests
import requests.adapters
from typing import Callable, Optional
from urllib3.util import Retry

from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface

# limits of the Open-Meteo forecast API
MAX_FORECAST_DAYS = 16
MAX_PAST_DAYS = 92

# name of the sum of all planes in the matchstrings of the PV forecast
PV_TOTAL = 'total'
# change of the module power per degree above 25 °C, and heating of the modules per W/m² of irradiance
PV_TEMPERATURE_COEFFICIENT = -0.0035
PV_HEATING = 0.03

_PRESSURE_LEVELS = (1000, 975, 950, 925, 900, 850, 800, 700, 600, 500, 400, 300, 250, 200, 150, 100, 70, 50, 30)
_PRESSURE_LEVEL_FIELDS = frozenset(
    f'{variable}_{level}hPa'
    for variable in (
        'temperature',
        'relative_humidity',
        'dew_point',
        'cloud_cover',
        'wind_speed',
        'wind_direction',
        'geopotential_height',
    )
    for level in _PRESSURE_LEVELS
)


# marks a value which is not contained in the API response, as opposed to a null value
_MISSING = object()


class OpenMeteo(SmartPlugin):
    """
    Main class of the Plugin. Fetches weather data from the Open-Meteo API.
    No API key required for non-commercial use.
    """

    PLUGIN_VERSION = '1.1.0'
    ALLOW_MULTIINSTANCE = True

    _base_url = 'https://api.open-meteo.com/v1/forecast'

    _valid_hourly_fields = (
        frozenset(
            {
                'temperature_2m',
                'relative_humidity_2m',
                'dew_point_2m',
                'apparent_temperature',
                'pressure_msl',
                'surface_pressure',
                'cloud_cover',
                'cloud_cover_low',
                'cloud_cover_mid',
                'cloud_cover_high',
                'wind_speed_10m',
                'wind_speed_80m',
                'wind_speed_120m',
                'wind_speed_180m',
                'wind_direction_10m',
                'wind_direction_80m',
                'wind_direction_120m',
                'wind_direction_180m',
                'wind_gusts_10m',
                'shortwave_radiation',
                'direct_radiation',
                'direct_normal_irradiance',
                'diffuse_radiation',
                'global_tilted_irradiance',
                'vapour_pressure_deficit',
                'cape',
                'evapotranspiration',
                'et0_fao_evapotranspiration',
                'precipitation',
                'snowfall',
                'precipitation_probability',
                'rain',
                'showers',
                'weather_code',
                'snow_depth',
                'freezing_level_height',
                'visibility',
                'soil_temperature_0cm',
                'soil_temperature_6cm',
                'soil_temperature_18cm',
                'soil_temperature_54cm',
                'soil_moisture_0_to_1cm',
                'soil_moisture_1_to_3cm',
                'soil_moisture_3_to_9cm',
                'soil_moisture_9_to_27cm',
                'soil_moisture_27_to_81cm',
                'is_day',
                'uv_index',
                'uv_index_clear_sky',
                'wet_bulb_temperature_2m',
                'boundary_layer_height',
                'convective_inhibition',
                'total_column_integrated_water_vapour',
                'diffuse_radiation_instant',
                'direct_normal_irradiance_instant',
                'direct_radiation_instant',
                'global_tilted_irradiance_instant',
                'lifted_index',
                'shortwave_radiation_instant',
                'sunshine_duration',
                'temperature_80m',
                'temperature_120m',
                'temperature_180m',
                'terrestrial_radiation',
                'terrestrial_radiation_instant',
            }
        )
        | _PRESSURE_LEVEL_FIELDS
    )

    # the API accepts every hourly variable as current variable
    _valid_current_fields = _valid_hourly_fields

    _valid_location_fields = frozenset(
        {'latitude', 'longitude', 'elevation', 'timezone', 'timezone_abbreviation', 'utc_offset_seconds'}
    )

    _valid_daily_fields = frozenset(
        {
            'apparent_temperature_max',
            'apparent_temperature_mean',
            'apparent_temperature_min',
            'daylight_duration',
            'et0_fao_evapotranspiration',
            'precipitation_hours',
            'precipitation_probability_max',
            'precipitation_probability_mean',
            'precipitation_probability_min',
            'precipitation_sum',
            'rain_sum',
            'shortwave_radiation_sum',
            'showers_sum',
            'snowfall_sum',
            'sunrise',
            'sunset',
            'sunshine_duration',
            'temperature_2m_max',
            'temperature_2m_mean',
            'temperature_2m_min',
            'uv_index_clear_sky_max',
            'uv_index_max',
            'weather_code',
            'wind_direction_10m_dominant',
            'wind_gusts_10m_max',
            'wind_speed_10m_max',
            'moonrise',
            'moonset',
            'moon_phase',
            'cape_max',
            'cape_mean',
            'cape_min',
            'cloud_cover_max',
            'cloud_cover_mean',
            'cloud_cover_min',
            'dew_point_2m_max',
            'dew_point_2m_mean',
            'dew_point_2m_min',
            'pressure_msl_max',
            'pressure_msl_mean',
            'pressure_msl_min',
            'relative_humidity_2m_max',
            'relative_humidity_2m_mean',
            'relative_humidity_2m_min',
            'snowfall_water_equivalent_sum',
            'surface_pressure_max',
            'surface_pressure_mean',
            'surface_pressure_min',
            'vapour_pressure_deficit_max',
            'wet_bulb_temperature_2m_max',
            'wet_bulb_temperature_2m_mean',
            'wet_bulb_temperature_2m_min',
            'wind_gusts_10m_mean',
            'wind_gusts_10m_min',
            'wind_speed_10m_mean',
            'wind_speed_10m_min',
        }
    )

    _default_current_fields = frozenset(
        {
            'apparent_temperature',
            'relative_humidity_2m',
            'surface_pressure',
            'temperature_2m',
            'weather_code',
            'wind_gusts_10m',
            'wind_speed_10m',
        }
    )

    _default_hourly_fields = frozenset(
        {
            'apparent_temperature',
            'cloud_cover',
            'precipitation',
            'precipitation_probability',
            'relative_humidity_2m',
            'surface_pressure',
            'temperature_2m',
            'weather_code',
            'wind_gusts_10m',
            'wind_speed_10m',
        }
    )

    # the API returns the hourly timestamps only together with a variable
    _hourly_time_field = 'temperature_2m'

    _default_daily_fields = frozenset(
        {
            'apparent_temperature_max',
            'apparent_temperature_min',
            'precipitation_probability_max',
            'precipitation_sum',
            'sunrise',
            'sunset',
            'temperature_2m_max',
            'temperature_2m_min',
            'uv_index_max',
            'weather_code',
            'wind_direction_10m_dominant',
            'wind_gusts_10m_max',
            'wind_speed_10m_max',
        }
    )

    # Open-Meteo uses its own reduced code list, which differs from the full WMO table 4677
    _wmo_de = {
        0: 'Klarer Himmel',
        1: 'Meistens sonnig',
        2: 'Teilweise bewölkt',
        3: 'Bewölkt',
        45: 'Nebel',
        48: 'Reifnebel',
        51: 'Leichter Nieselregen',
        53: 'Mäßiger Nieselregen',
        55: 'Dichter Nieselregen',
        56: 'Unterkühlter leichter Nieselregen',
        57: 'Unterkühlter dichter Nieselregen',
        61: 'Leichter Regen',
        63: 'Mäßiger Regen',
        65: 'Starker Regen',
        66: 'Leichter Eisregen',
        67: 'Starker Eisregen',
        71: 'Leichter Schneefall',
        73: 'Mäßiger Schneefall',
        75: 'Starker Schneefall',
        77: 'Schneegriesel',
        80: 'Leichte Regenschauer',
        81: 'Mäßige Regenschauer',
        82: 'Heftige Regenschauer',
        85: 'Leichte Schneeschauer',
        86: 'Starke Schneeschauer',
        95: 'Gewitter',
        96: 'Gewitter mit leichtem Hagel',
        97: 'Schweres Gewitter',
        99: 'Gewitter mit starkem Hagel',
    }

    _wmo_en = {
        0: 'Clear sky',
        1: 'Mainly clear',
        2: 'Partly cloudy',
        3: 'Overcast',
        45: 'Fog',
        48: 'Depositing rime fog',
        51: 'Slight drizzle',
        53: 'Moderate drizzle',
        55: 'Dense drizzle',
        56: 'Freezing drizzle, slight',
        57: 'Freezing drizzle, dense',
        61: 'Slight rain',
        63: 'Moderate rain',
        65: 'Heavy rain',
        66: 'Freezing rain, slight',
        67: 'Freezing rain, heavy',
        71: 'Slight snow fall',
        73: 'Moderate snow fall',
        75: 'Heavy snow fall',
        77: 'Snow grains',
        80: 'Slight rain showers',
        81: 'Moderate rain showers',
        82: 'Violent rain showers',
        85: 'Slight snow showers',
        86: 'Heavy snow showers',
        95: 'Thunderstorm',
        96: 'Thunderstorm with slight hail',
        97: 'Heavy thunderstorm',
        99: 'Thunderstorm with heavy hail',
    }

    def __init__(self, sh=None, **kwargs):
        """
        Initializes the plugin.

        Plugins have to use the new way of getting parameter values:
        use the SmartPlugin method get_parameter_value(parameter_name).
        """
        super().__init__()

        lat = self.get_parameter_value('latitude')
        lon = self.get_parameter_value('longitude')
        if lat or lon:
            self._lat = lat
            self._lon = lon
        else:
            self.logger.debug('__init__: latitude/longitude not set, using shng system values.')
            self._lat = getattr(self.get_sh(), 'lat')
            self._lon = getattr(self.get_sh(), 'lon')

        self._pause_item_path = self.get_parameter_value('pause_item') or ''
        self._cycle = self.get_parameter_value('cycle')
        self._timezone = self.get_parameter_value('timezone')
        self._temp_unit = self.get_parameter_value('temperature_unit')
        self._wind_unit = self.get_parameter_value('wind_speed_unit')
        self._wmo_default = self.get_parameter_value('lang') or ''

        self._session = requests.Session()
        self._session.headers.update({'User-Agent': 'smarthomeNG-OpenMeteo/1.0'})

        retries = Retry(total=3, backoff_factor=0.5, status_forcelist=[500, 502, 503, 504])
        self._session.mount('https://', requests.adapters.HTTPAdapter(max_retries=retries))

        self._data = {}
        self.last_fetch_ts = None
        self._refresh_lock = threading.Lock()
        self._max_day = 0
        self._max_past_day = 0
        self._need_current_fields = set()
        self._need_hourly_fields = set()
        self._need_hourly_time = False
        self._need_daily_fields = set()
        self._wmo_code_matchstrings = set()

        self._pv_planes = self._read_pv_planes(self.get_parameter_value('pv_planes'))
        self._pv_loss = self.get_parameter_value('pv_loss') or 0
        # start time of the hour -> mean power in W, for each plane and PV_TOTAL
        self._pv_data = {}
        self._pv_now = None
        # today and tomorrow are always requested
        self._pv_max_day = 1
        self._pv_max_past_day = 0

        self.init_webinterface(WebInterface)

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.debug(self.translate("Methode '{method}' aufgerufen", {'method': 'run()'}))

        self.scheduler_add('poll', self._update_loop, prio=5, cycle=self._cycle, offset=2)

        self.alive = True

        if self._pause_item:
            self._pause_item(False, self.get_fullname())

    def stop(self):
        """
        Stop method for the plugin
        """
        self.logger.debug(self.translate("Methode '{method}' aufgerufen", {'method': 'stop()'}))
        self.alive = False

        self.scheduler_remove_all()
        self._session.close()

        if self._pause_item:
            self._pause_item(True, self.get_fullname())

    def parse_item(self, item) -> Optional[Callable]:
        """
        Default plugin parse_item method. Is called when the plugin is initialized.
        Registers items via SmartPlugin.add_item() with matchstring as mapping
        and plugin-specific data in config_data_dict.

        :param item: The item to process.
        """
        path = item.property.path

        # Special handling for pause item
        if path == self._pause_item_path:
            self.logger.debug('pause item %s registered', path)
            self._pause_item = item
            self.add_item(item, updating=True)
            return self.update_item

        # Retrieve matchstring attribute (tries 'om_matchstring', falls back to 'om_matchstring_')
        conf = item.conf
        om_ms = self.get_iattr_value(conf, 'om_matchstring') or self.get_iattr_value(conf, 'om_matchstring_')

        if not om_ms:
            return None

        self.logger.debug('parse item: %s', item.property.path)

        if self._register_field_demand(om_ms):
            self.add_item(item, mapping=om_ms, updating=True)
            self.logger.debug('Register item %s for plugin with mapping %s', path, om_ms)
            return None

        self.logger.warning("om_matchstring '%s' is not valid, item %s will be ignored", om_ms, path)
        return None

    def parse_logic(self, logic):
        """
        Default plugin parse_logic method
        """
        pass

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Item has been updated.

        This method is called, if the value of an item has been updated by SmartHomeNG.
        It should write the changed value out to the device (hardware/interface) that
        is managed by this plugin.

        To prevent a loop, the changed value should only be written to the device, if
        the plugin is running and the value was changed outside of this plugin(-instance).

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """
        if self._handle_pause_item(item, caller):
            return

        if self.alive and caller != self.get_fullname():
            self.logger.info(
                f"update_item: '{item.property.path}' has been changed outside this plugin "
                f"by caller '{caller}', source '{source}'"
            )

    def _update_loop(self):
        """
        Polls the Open-Meteo API and updates all registered items.
        Called by the scheduler which is set within run() method.
        """
        self._refresh()

    def _refresh(self) -> None:
        """
        Fetches new data and updates the items, one refresh at a time.

        A response is discarded if the plugin has been stopped while it was requested.
        """
        with self._refresh_lock:
            if not self.alive:
                return
            data = self._fetch_data()
            if data is None or not self.alive:
                return
            pv_data, pv_now = self._fetch_pv_data()
            if not self.alive:
                return
            self._data = data
            self._pv_data, self._pv_now = pv_data, pv_now
            self.last_fetch_ts = int(time.time())
            self._update_items()

    def _field_target(self, parts: list):
        """
        Find the field a matchstring of the sections current, hourly(_time) or daily(_time) asks for.

        :param parts: parts of the matchstring
        :return: tuple of field, valid fields and set of requested fields, None if the matchstring is invalid
        """
        section = parts[0]
        if section == 'current':
            targets = (self._valid_current_fields, self._need_current_fields)
        elif section in ('hourly', 'hourly_time'):
            targets = (self._valid_hourly_fields, self._need_hourly_fields)
        elif section in ('daily', 'daily_time'):
            targets = (self._valid_daily_fields, self._need_daily_fields)
        else:
            return None

        is_time = section in ('hourly_time', 'daily_time')
        expected_length = 2 if is_time or section == 'current' else 3
        if len(parts) != expected_length:
            return None
        return ('time' if is_time else parts[-1], *targets)

    def _register_field_demand(self, matchstring: str) -> bool:
        """
        Checks a matchstring and registers the fields and days which have to be requested for it.

        :param matchstring: path as described in _get_value()
        :return: True if the matchstring is valid
        """
        parts = matchstring.split('/')
        section = parts[0]

        if section == 'pv':
            return self._register_pv_demand(parts)
        if section == 'location':
            return len(parts) == 2 and parts[1] in self._valid_location_fields
        if len(parts) == 1:
            return section in self._valid_location_fields

        target = self._field_target(parts)
        if target is None:
            return False
        field, valid_fields, needed = target

        # 'time' is part of every response and must not be requested
        if field != 'time' and field not in valid_fields:
            return False

        if section != 'current' and not self._register_day_demand(section, self._safe_int(parts[1])):
            return False

        if field != 'time':
            needed.add(field)
        elif section.startswith('hourly'):
            self._need_hourly_time = True
        if field == 'weather_code':
            self._wmo_code_matchstrings.add(matchstring)
        return True

    def _register_day_demand(self, section: str, idx: Optional[int]) -> bool:
        """
        Extends the requested range of days so that it covers an index.

        :param section: section of the matchstring, hourly* or daily*
        :param idx: offset to the current hour or day
        :return: False if the index is invalid or exceeds the limits of the API
        """
        days = self._days_of_index(section, idx)
        if days is None:
            return False
        self._max_day = max(self._max_day, days[0])
        self._max_past_day = max(self._max_past_day, days[1])
        return True

    @staticmethod
    def _days_of_index(section: str, idx: Optional[int]) -> Optional[tuple]:
        """
        Find the days which have to be requested to cover an index.

        :param section: hourly* for an offset to the current hour, otherwise to the current day
        :param idx: offset to the current hour or day
        :return: tuple of days ahead and days ago, None if the index is invalid or exceeds the limits of the API
        """
        if idx is None:
            return None
        if section.startswith('hourly'):
            # relative to the current hour: assume 23:00 for the future and 00:00 for the past
            day = (23 + idx) // 24 if idx > 0 else 0
            past_day = (-idx + 23) // 24 if idx < 0 else 0
        else:
            day, past_day = max(idx, 0), max(-idx, 0)

        if day >= MAX_FORECAST_DAYS or past_day > MAX_PAST_DAYS:
            return None
        return day, past_day

    def _read_pv_planes(self, entries) -> dict:
        """
        Read the parameter pv_planes. A total without one of the planes would be wrong,
        so a single invalid entry disables the PV forecast.

        :param entries: list of '<name>, <tilt>, <azimuth>, <kwp>'
        :return: dict of name -> (tilt, azimuth, kwp)
        """
        planes = {}
        for entry in entries or []:
            try:
                name, *numbers = (part.strip() for part in str(entry).split(','))
                tilt, azimuth, kwp = (float(number) for number in numbers)
            except ValueError:
                name, tilt, azimuth, kwp = '', 0.0, 0.0, 0.0
            if (
                not name
                or '/' in name
                or name == PV_TOTAL
                or name in planes
                or not (0 <= tilt <= 90 and -180 <= azimuth <= 180 and 0 < kwp < float('inf'))
            ):
                self.logger.error(
                    f"pv_planes: '{entry}' is not a valid and unique '<name>, <tilt>, <azimuth>, <kwp>', "
                    'PV forecast is disabled'
                )
                return {}
            planes[name] = (tilt, azimuth, kwp)
        return planes

    def _register_pv_demand(self, parts: list) -> bool:
        """
        Checks a matchstring of the PV forecast and registers the days which have to be requested for it.

        :param parts: parts of the matchstring
        :return: True if the matchstring is valid
        """
        if len(parts) != 4 or parts[2] not in ('daily', 'hourly', 'hours'):
            return False
        if not self._pv_planes or (parts[1] != PV_TOTAL and parts[1] not in self._pv_planes):
            return False
        days = self._days_of_index(parts[2], self._safe_int(parts[3]))
        if days is None:
            return False
        self._pv_max_day = max(self._pv_max_day, days[0])
        self._pv_max_past_day = max(self._pv_max_past_day, days[1])
        return True

    def _build_params(self) -> dict:
        """
        Builds the Open-Meteo API request parameters dict based on registered item demands.
        """
        forecast_days = max(1, self._max_day + 1)
        past_days = self._max_past_day

        params = {
            'latitude': self._lat,
            'longitude': self._lon,
            'timezone': self._timezone,
            'temperature_unit': self._temp_unit,
            'wind_speed_unit': self._wind_unit,
            'precipitation_unit': 'mm',
            'forecast_days': forecast_days,
        }

        if past_days:
            params['past_days'] = past_days

        current_fields_raw = self._need_current_fields if self._need_current_fields else self._default_current_fields

        current_fields = current_fields_raw & self._valid_current_fields
        dropped_c = current_fields_raw - self._valid_current_fields

        if dropped_c:
            self.logger.warning(f'current: drop invalid fields {sorted(dropped_c)}')
        if current_fields:
            params['current'] = ','.join(sorted(current_fields))

        if self._need_hourly_fields:
            hourly_fields_raw = self._need_hourly_fields
        elif self._need_hourly_time:
            hourly_fields_raw = {self._hourly_time_field}
        elif not self.get_mappings():
            hourly_fields_raw = self._default_hourly_fields
        else:
            hourly_fields_raw = set()

        hourly_fields = hourly_fields_raw & self._valid_hourly_fields
        dropped_h = hourly_fields_raw - self._valid_hourly_fields

        if dropped_h:
            self.logger.warning(f'hourly: drop invalid fields {sorted(dropped_h)}')
        if hourly_fields:
            params['hourly'] = ','.join(sorted(hourly_fields))

        daily_fields_raw = self._need_daily_fields if self._need_daily_fields else self._default_daily_fields

        daily_fields = daily_fields_raw & self._valid_daily_fields
        dropped_d = daily_fields_raw - self._valid_daily_fields

        if dropped_d:
            self.logger.warning(f'daily: drop invalid fields {sorted(dropped_d)}')
        params['daily'] = ','.join(sorted(daily_fields))

        return params

    def _fetch_data(self) -> Optional[dict]:
        """
        Requests the weather information at api.open-meteo.com.

        :return: the API response, or None if the request failed
        """
        return self._request(self._build_params())

    def _request(self, params: dict) -> Optional[dict]:
        """
        Sends one request to the API.

        :param params: parameters of the request
        :return: the API response, or None if the request failed
        """
        self.logger.debug(f'Requesting with params: {params}')

        try:
            response = self._session.get(self._base_url, params=params, timeout=30)
            if not response.ok:
                self.logger.error(f'Open-Meteo API returned status {response.status_code}: {response.text}')
                return None
            data = response.json()
        except Exception as e:
            self.logger.warning(f'Request failed: {e}')
            return None

        if not isinstance(data, dict):
            self.logger.warning('Request failed: unexpected response format')
            return None

        self.logger.debug(f'Received data for {self.get_instance_name()}')
        return data

    def _fetch_pv_data(self) -> tuple:
        """
        Requests the irradiance on each plane and calculates the power of the modules.

        :return: tuple of the power (see self._pv_data) and the current time,
                 ({}, None) if there are no planes or one of the requests failed
        """
        result = {}
        total = {}
        now = None
        for name, (tilt, azimuth, kwp) in self._pv_planes.items():
            params = {
                'latitude': self._lat,
                'longitude': self._lon,
                'timezone': self._timezone,
                'tilt': tilt,
                'azimuth': azimuth,
                'current': 'temperature_2m',
                'hourly': 'global_tilted_irradiance,temperature_2m',
                # the value of the last hour of a day has the timestamp 00:00 of the next day
                'forecast_days': min(self._pv_max_day + 2, MAX_FORECAST_DAYS),
            }
            if self._pv_max_past_day:
                params['past_days'] = self._pv_max_past_day
            data = self._request(params) if self.alive else None
            if data is None:
                return {}, None
            try:
                now = datetime.fromisoformat(data['current']['time'])
                result[name] = self._calculate_pv_power(data['hourly'], kwp)
            except (KeyError, TypeError, ValueError) as e:
                self.logger.warning(f'PV forecast: unexpected response for {name}: {e!r}')
                return {}, None

        if result:
            # an hour without a value for one of the planes has no total
            for hour in set.intersection(*(set(power) for power in result.values())):
                total[hour] = sum(power[hour] for power in result.values())
            result[PV_TOTAL] = total
        return result, now

    def _calculate_pv_power(self, hourly: dict, kwp: float) -> dict:
        """
        Calculates the power of a plane from the irradiance.

        :param hourly: hourly data of the API response
        :param kwp: peak power of the plane in kW
        :return: dict of start time of the hour -> mean power in W
        """
        power = {}
        for timestamp, irradiance, temperature in zip(
            hourly['time'], hourly['global_tilted_irradiance'], hourly['temperature_2m']
        ):
            if irradiance is None or temperature is None:
                continue
            # the irradiance is the mean of the hour before the timestamp
            start = datetime.fromisoformat(timestamp) - timedelta(hours=1)
            module_temperature = temperature + PV_HEATING * irradiance
            efficiency = (1 + PV_TEMPERATURE_COEFFICIENT * (module_temperature - 25)) * (1 - self._pv_loss / 100)
            power[start] = max(0.0, kwp * irradiance * efficiency)
        return power

    def _get_pv_value(self, plane: str, kind: str, offset: Optional[int]):
        """
        Returns a value of the PV forecast relative to the current hour or day.

        :param plane: name of the plane or PV_TOTAL
        :param kind: 'daily' (energy in kWh), 'hourly' (mean power in W) or 'hours' (dict of hour -> mean power in W)
        :param offset: offset to the current hour or day, negative for the past
        :return: value or _MISSING if not available
        """
        power = self._pv_data.get(plane)
        if power is None or self._pv_now is None or offset is None:
            return _MISSING
        if kind == 'hourly':
            hour = self._pv_now.replace(minute=0) + timedelta(hours=offset)
            return round(power[hour]) if hour in power else _MISSING

        day = self._pv_now.replace(hour=0, minute=0) + timedelta(days=offset)
        hours = {h: power[day + timedelta(hours=h)] for h in range(24) if day + timedelta(hours=h) in power}
        # only the last hour may be missing, on the last day the API offers
        if not set(range(23)) <= set(hours):
            return _MISSING
        if kind == 'hours':
            return {hour: round(value) for hour, value in hours.items()}
        return round(sum(hours.values()) / 1000, 2)

    def get_pv_overview(self) -> list:
        """
        Returns the energy of each requested day for the web interface.

        :return: list of tuples of date and dict of plane -> energy in kWh, without days that are not available
        """
        overview = []
        for offset in range(-self._pv_max_past_day, self._pv_max_day + 1):
            energy = {plane: self._get_pv_value(plane, 'daily', offset) for plane in self._pv_data}
            if energy and _MISSING not in energy.values():
                overview.append(((self._pv_now + timedelta(days=offset)).strftime('%Y-%m-%d'), energy))
        return overview

    def _get_by_offset(self, section: str, field: str, offset: Optional[int]):
        """
        Returns a value of the hourly or daily data relative to the current hour or day.

        :param section: 'hourly' or 'daily'
        :param field: name of the field
        :param offset: offset to the current hour or day, negative for the past
        :return: value (None for a null value) or _MISSING if not available
        """
        data = self._data
        values = data.get(section, {}).get(field)
        times = data.get(section, {}).get('time', [])
        now = data.get('current', {}).get('time')
        if values is None or now is None or offset is None:
            return _MISSING
        if section == 'daily':
            now = now[:10]

        # ISO 8601 timestamps in the same timezone sort chronologically
        current_idx = bisect_right(times, now) - 1
        idx = current_idx + offset
        if current_idx < 0 or not 0 <= idx < len(values):
            return _MISSING
        return values[idx]

    def _get_value(self, matchstring):
        """
        Uses string matchstring as a path to navigate to the requested value
        in the fetched API data.

        Supported paths:
            current/<field>
            hourly/<index>/<field>      # 0: current hour, positive: hours ahead, negative: hours ago
            hourly_time/<index>
            daily/<index>/<field>       # 0: today, positive: days ahead, negative: days ago
            daily_time/<index>
            location/<field>            # or just <field>
            pv/<plane>/daily/<index>    # energy of the day in kWh, plane 'total' for the sum
            pv/<plane>/hourly/<index>   # mean power of the hour in W
            pv/<plane>/hours/<index>    # dict of hour -> mean power in W, index as for daily

        :return: value (None for a null value) or _MISSING if not available
        """
        parts = matchstring.split('/')
        section = parts[0]

        if len(parts) == 1:
            return self._data.get(section, _MISSING)
        if section == 'current':
            return self._data.get('current', {}).get(parts[1], _MISSING)
        if section == 'location':
            return self._data.get(parts[1], _MISSING)
        if section == 'pv':
            return self._get_pv_value(parts[1], parts[2], self._safe_int(parts[3]))
        if section in ('hourly', 'daily') and len(parts) == 3:
            return self._get_by_offset(section, parts[2], self._safe_int(parts[1]))
        if section in ('hourly_time', 'daily_time'):
            return self._get_by_offset(section.removesuffix('_time'), 'time', self._safe_int(parts[1]))
        return _MISSING

    def _safe_int(self, val):
        """
        Safely converts a value to int.

        :param val: value to convert
        :return: int or None
        """
        try:
            return int(val)
        except (ValueError, TypeError):
            return None

    def _get_wmo_text(self, code, lang):
        """
        Converts a WMO weather code to a text description.

        :param code: WMO weather code (int)
        :param lang: 'de' or 'en'
        :return: text description
        """
        try:
            code = int(code)
        except (TypeError, ValueError):
            return f'Unknown ({code})'
        table = self._wmo_de if lang == 'de' else self._wmo_en
        return table.get(code, f'Unknown ({code})')

    def _update_items(self):
        """
        Updates all registered items with the data from the last API response.

        Iterates over unique matchstrings (mappings), resolves the value from the
        JSON once per matchstring, and writes it to every item that shares this
        matchstring -- same pattern as the piratewthr plugin.
        """
        for matchstring in self.get_mappings():
            items = self.get_items_for_mapping(matchstring)
            if not items:
                continue

            try:
                value = self._get_value(matchstring)
            except Exception as e:
                self.logger.error(f'error resolving "{matchstring}": {e}')
                continue

            if value is _MISSING:
                self.logger.debug(f'No data for "{matchstring}", skipping item update')
                continue

            self._write_items(matchstring, items, value)

    def _write_items(self, matchstring: str, items: list, value):
        """
        Write the value of a matchstring to its items.

        :param matchstring: matchstring the value belongs to
        :param items: items with this matchstring
        :param value: value from the API response, may be None
        """
        text = value
        if value is None:
            # e.g. no moonset on this day: clear text items, keep the value of other items
            text = ''
        elif self._wmo_default and matchstring in self._wmo_code_matchstrings:
            text = self._get_wmo_text(value, self._wmo_default)

        for item in items:
            item_value = value if item.property.type == 'num' else text
            if item_value is None or (value is None and item.property.type != 'str'):
                continue
            item(item_value, self.get_fullname(), matchstring)
            self.logger.debug(f'{item.property.path} = {item_value} ({matchstring})')

    def force_update(self):
        """
        Can be called from a script to trigger an immediate data refresh.
        """
        self._refresh()
