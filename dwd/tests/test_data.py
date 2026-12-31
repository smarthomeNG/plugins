import io
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

import requests

import lib.config
import lib.shyaml
from plugins.dwd.data import DwdData
from plugins.dwd.tests.test_warnings import alert, archive
from tests.sdp_harness import load_plugin


CATALOG = (
    '#ID;Kennung;Stationsname;Geog_Breite;Geog_Laenge\n1;10381;Berlin;52.46;13.30\n2;10400;Other;48.00;9.00\n'
).encode()
FORECAST_INDEX = b'<a href="10381/">Berlin</a><a href="10400/">Other</a>'
OBSERVATION_INDEX = b'<a href="10381-BEOB.csv">Berlin</a><a href="10400-BEOB.csv">Other</a>'
DEFINITIONS = b'<MetElementDefinition><MetElement><ShortName>TTT</ShortName><UnitOfMeasurement>K</UnitOfMeasurement><Description>Temperature</Description></MetElement></MetElementDefinition>'
OBSERVATIONS = (
    'surface observations;Parameter description;temperature;rain\n'
    '10381;Unit;Grad C;mm\n'
    'Datum;Uhrzeit;Temperatur;Niederschlag\n'
    '31.12.26;10:00;6,7;---\n'
).encode()


def forecast_archive(values='273.15 -'):
    kml = f"""<kml xmlns="http://www.opengis.net/kml/2.2"
      xmlns:dwd="https://opendata.dwd.de/weather/lib/pointforecast_dwd_extension_V1_0.xsd">
      <Document><dwd:IssueTime>2026-12-31T09:00:00Z</dwd:IssueTime>
      <dwd:ForecastTimeSteps><dwd:TimeStep>2026-12-31T10:00:00Z</dwd:TimeStep>
      <dwd:TimeStep>2026-12-31T11:00:00Z</dwd:TimeStep></dwd:ForecastTimeSteps>
      <Placemark><name>10381</name><dwd:Forecast dwd:elementName="TTT"><dwd:value>{values}</dwd:value>
      </dwd:Forecast></Placemark></Document></kml>"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('forecast.kml', kml)
    return buffer.getvalue()


class TestDwdData(unittest.TestCase):
    def setUp(self):
        self.data = DwdData()
        self.get = self.enterContext(mock.patch('plugins.dwd.data.requests.get'))
        self.forecast = forecast_archive()
        self.get.side_effect = self.response

    def response(self, url, timeout):
        response = mock.Mock()
        if url.endswith('stationlist_synoptic_germany.csv'):
            response.content = CATALOG
        elif url.endswith('single_stations/'):
            response.content = FORECAST_INDEX
        elif url.endswith('/poi/'):
            response.content = OBSERVATION_INDEX
        elif url.endswith('MetElementDefinition.xml'):
            response.content = DEFINITIONS
        elif url.endswith('MOSMIX_L_LATEST_10381.kmz'):
            response.content = self.forecast
        elif url.endswith('10381-BEOB.csv'):
            response.content = OBSERVATIONS
        else:
            raise AssertionError(f'Unexpected URL: {url}')
        return response

    def test_forecast_selects_nearest_station_and_keeps_all_steps_and_units(self):
        result = self.data.forecast(52.5, 13.4)
        self.assertEqual(result['station']['id'], '10381')
        self.assertEqual(len(result['times']), 2)
        self.assertEqual(result['elements']['TTT']['unit'], 'K')
        self.assertEqual(result['elements']['TTT']['values'], [273.15, None])
        self.data.forecast(52.5, 13.4)
        self.assertEqual(
            sum(call.args[0].endswith('stationlist_synoptic_germany.csv') for call in self.get.call_args_list), 1
        )

    def test_definitions_decode_utf8_despite_wrong_xml_declaration_and_accept_declared_latin1(self):
        template = (
            '<?xml version="1.0" encoding="ISO-8859-1"?>'
            '<MetElementDefinition><MetElement><ShortName>DD</ShortName>'
            '<UnitOfMeasurement>0°..360°</UnitOfMeasurement>'
            '<Description>Wind direction</Description></MetElement></MetElementDefinition>'
        )
        for encoding in ('utf-8', 'iso-8859-1'):
            with self.subTest(encoding=encoding):

                def response(url, timeout):
                    result = self.response(url, timeout)
                    if url.endswith('MetElementDefinition.xml'):
                        result.content = template.encode(encoding)
                    return result

                self.get.side_effect = response
                self.assertEqual(DwdData()._definitions()['DD']['unit'], '0°..360°')

    def test_forecast_items_use_next_time_and_preserve_missing_or_failed_values(self):
        metadata = lib.shyaml.yaml_load(str(Path(__file__).resolve().parents[1] / 'plugin.yaml'), ordered=True)
        structures = {'dwd.forecast': metadata['item_structs']['forecast']}
        parse = lib.config.parse
        parse_patch = mock.patch.object(
            lib.config,
            'parse',
            side_effect=lambda filename, config=None: parse(filename, config, parseitems=True, struct_dict=structures),
        )
        with zipfile.ZipFile(io.BytesIO(forecast_archive(values='273.15 280'))) as source:
            kml = source.read('forecast.kml').decode()
        names = {
            'PPPP': 'reduced_pressure',
            'E_PPP': 'surface_pressure_absolute_error',
            'QNH': 'sea_level_pressure_icao',
            'TTT': 'temperature_2m',
            'E_TTT': 'temperature_2m_absolute_error',
            'Td': 'dew_point_2m',
            'E_Td': 'dew_point_2m_absolute_error',
            'T5cm': 'temperature_5cm',
            'DD': 'wind_direction',
            'E_DD': 'wind_direction_absolute_error',
            'FF': 'wind_speed',
            'E_FF': 'wind_speed_absolute_error',
            'N': 'cloud_cover',
            'Neff': 'cloud_cover_effective',
            'Nlm': 'cloud_cover_low_mid',
            'Nh': 'cloud_cover_high',
            'Nm': 'cloud_cover_mid',
            'Nl': 'cloud_cover_low',
            'N05': 'cloud_cover_below_500ft',
            'H_BsC': 'convective_cloud_base',
            'VV': 'visibility',
            'VV10': 'visibility_below_1000m_probability',
            'ww': 'significant_weather',
            'SnCv': 'snow_depth',
        }
        other_elements = [code for code in names if code not in ('TTT', 'DD', 'N')]
        expected = {code: index + 1 for index, code in enumerate(other_elements)}
        expected['ww'] = 61
        extra = (
            '<dwd:Forecast dwd:elementName="DD"><dwd:value>0 -</dwd:value></dwd:Forecast>'
            '<dwd:Forecast dwd:elementName="Rd10"><dwd:value>90 80</dwd:value></dwd:Forecast>'
        )
        extra += ''.join(
            f'<dwd:Forecast dwd:elementName="{code}"><dwd:value>{value} '
            f'{"63" if code == "ww" else "-"}</dwd:value></dwd:Forecast>'
            for code, value in expected.items()
        )
        kml = kml.replace('</Placemark>', extra + '</Placemark>')
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as result:
            result.writestr('forecast.kml', kml)
        self.forecast = buffer.getvalue()
        definitions = (
            '<?xml version="1.0" encoding="ISO-8859-1"?>'
            '<MetElementDefinition>'
            '<MetElement><ShortName>TTT</ShortName><UnitOfMeasurement>K</UnitOfMeasurement></MetElement>'
            '<MetElement><ShortName>DD</ShortName><UnitOfMeasurement>0°..360°</UnitOfMeasurement></MetElement>'
            '<MetElement><ShortName>Rd10</ShortName><UnitOfMeasurement>%</UnitOfMeasurement></MetElement>'
            '</MetElementDefinition>'
        ).encode('utf-8')

        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('MetElementDefinition.xml'):
                result.content = definitions
            return result

        self.get.side_effect = response
        with tempfile.TemporaryDirectory() as directory:
            try:
                rig = load_plugin(
                    directory,
                    'plugins.dwd',
                    'DWDWarnings',
                    'weather:\n  forecast:\n    struct: dwd.forecast@uwz\n'
                    '  temperature_unit:\n    type: str\n    dwd_forecast: TTT.unit\n'
                    '  wind_direction_unit:\n    type: str\n    dwd_forecast: DD.unit\n',
                    section='uwz',
                    before_items=lambda plugin: parse_patch.start(),
                )
            finally:
                parse_patch.stop()
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            rig.plugin.run()
            try:
                with mock.patch.object(
                    rig.plugin.shtime, 'now', return_value=datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
                ):
                    rig.job('update_forecast').fire()
                self.assertEqual(rig.item('weather.forecast.current.valid_at')(), '2026-12-31T10:00:00Z')
                self.assertEqual(rig.item('weather.forecast.current.temperature_2m')(), 273.15)
                self.assertTrue(rig.item('weather.forecast.current.temperature_2m.available')())
                self.assertEqual(rig.item('weather.temperature_unit')(), 'K')
                self.assertEqual(rig.item('weather.forecast.current.wind_direction')(), 0)
                self.assertTrue(rig.item('weather.forecast.current.wind_direction.available')())
                self.assertEqual(rig.item('weather.wind_direction_unit')(), '0°..360°')
                self.assertFalse(rig.item('weather.forecast.current.cloud_cover.available')())
                self.assertEqual(
                    rig.item('weather.forecast.current.significant_weather.str')(), 'Leichter Regen, anhaltend'
                )
                for code, value in expected.items():
                    with self.subTest(element=code):
                        self.assertEqual(rig.item(f'weather.forecast.current.{names[code]}')(), value)
                        self.assertTrue(rig.item(f'weather.forecast.current.{names[code]}.available')())
                        self.assertEqual(rig.item('weather.forecast')()['elements'][code]['unit'] or '', '')
                for code, name in names.items():
                    with self.subTest(element=code):
                        self.assertIsNotNone(rig.sh.items.return_item(f'weather.forecast.current.{name}'))
                        self.assertIsNone(rig.sh.items.return_item(f'weather.forecast.current.{name}.unit'))
                        self.assertIsNone(rig.sh.items.return_item(f'weather.forecast.current.{code}'))
                for code in ('Rd10', 'TX', 'SunD', 'Rad1h'):
                    with self.subTest(excluded=code):
                        self.assertIsNone(rig.sh.items.return_item(f'weather.forecast.current.{code}'))
                self.assertEqual(rig.item('weather.forecast')()['elements']['Rd10']['values'], [90, 80])

                with mock.patch.object(
                    rig.plugin.shtime, 'now', return_value=datetime(2026, 12, 31, 10, 0, 1, tzinfo=timezone.utc)
                ):
                    rig.job('update_forecast').fire()
                self.assertEqual(rig.item('weather.forecast.current.valid_at')(), '2026-12-31T11:00:00Z')
                self.assertEqual(rig.item('weather.forecast.current.temperature_2m')(), 280)
                self.assertFalse(rig.item('weather.forecast.current.wind_direction.available')())
                self.assertEqual(rig.item('weather.forecast.current.wind_direction')(), 0)
                self.assertEqual(
                    rig.item('weather.forecast.current.significant_weather.str')(), 'Mäßiger Regen, anhaltend'
                )

                self.get.side_effect = requests.ConnectionError('unavailable')
                with self.assertLogs(rig.plugin.logger.logger, level='ERROR'):
                    rig.job('update_forecast').fire()
                self.assertEqual(rig.item('weather.forecast.current.temperature_2m')(), 280)
                self.assertTrue(rig.item('weather.forecast.current.temperature_2m.available')())
                self.assertEqual(rig.item('weather.forecast.current.valid_at')(), '2026-12-31T11:00:00Z')
                self.assertEqual(
                    rig.item('weather.forecast.current.significant_weather.str')(), 'Mäßiger Regen, anhaltend'
                )

                self.get.side_effect = response
                with mock.patch.object(
                    rig.plugin.shtime, 'now', return_value=datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
                ):
                    rig.job('update_forecast').fire()
                self.assertEqual(rig.item('weather.forecast.current.valid_at')(), '')
                self.assertEqual(rig.item('weather.forecast.current.temperature_2m')(), 0)
                self.assertFalse(rig.item('weather.forecast.current.temperature_2m.available')())
                self.assertEqual(rig.item('weather.temperature_unit')(), 'K')
                self.assertEqual(rig.item('weather.forecast.current.significant_weather.str')(), '')
            finally:
                rig.plugin.stop()

    def test_warning_language_defaults_to_smarthomeng_language_and_keeps_explicit_override(self):
        for default_language, params, expected in (
            ('fr', {}, 'fr'),
            ('es', {}, 'en'),
            ('fr', {'warning_language': 'de'}, 'de'),
        ):
            with self.subTest(default_language=default_language, params=params):
                with tempfile.TemporaryDirectory() as directory:
                    with mock.patch('tests.mock.core.MockSmartHome._default_language', default_language):
                        rig = load_plugin(directory, 'plugins.dwd', 'DWDWarnings', '', params=params, section='uwz')
                self.assertEqual(rig.plugin._warning_language, expected)

    def test_weather_description_uses_warning_language_and_handles_unknown_and_missing_codes(self):
        with zipfile.ZipFile(io.BytesIO(forecast_archive())) as source:
            original = source.read('forecast.kml').decode()

        def set_code(value):
            weather = f'<dwd:Forecast dwd:elementName="ww"><dwd:value>{value} -</dwd:value></dwd:Forecast>'
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w') as archive_file:
                archive_file.writestr('forecast.kml', original.replace('</Placemark>', weather + '</Placemark>'))
            self.forecast = buffer.getvalue()

        with tempfile.TemporaryDirectory() as directory:
            rig = load_plugin(
                directory,
                'plugins.dwd',
                'DWDWarnings',
                'weather:\n  text:\n    type: str\n    dwd_forecast: ww.text\n',
                section='uwz',
            )
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            rig.plugin.run()
            try:
                with mock.patch.object(
                    rig.plugin.shtime, 'now', return_value=datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
                ):
                    for language, code, expected in (
                        ('de', 61, 'Leichter Regen, anhaltend'),
                        ('en', 0, 'Cloud development not observed'),
                        ('en', 95, 'Slight or moderate thunderstorm without hail'),
                        ('fr', 61, 'Pluie faible, continue'),
                        ('fr', 99, 'Fort orage avec grêle'),
                    ):
                        with self.subTest(language=language, code=code):
                            rig.plugin._warning_language = language
                            set_code(code)
                            rig.job('update_forecast').fire()
                            self.assertEqual(rig.item('weather.text')(), expected)

                    for code in ('61.5', '100', '-1'):
                        with self.subTest(unknown=code):
                            set_code(code)
                            with self.assertLogs(rig.plugin.logger.logger, level='WARNING') as logs:
                                rig.job('update_forecast').fire()
                            self.assertIn('Unrecognized DWD weather code:', logs.output[0])
                            self.assertEqual(rig.item('weather.text')(), f'Code météo inconnu: {code}')

                    self.get.side_effect = requests.ConnectionError('unavailable')
                    with self.assertLogs(rig.plugin.logger.logger, level='ERROR'):
                        rig.job('update_forecast').fire()
                    self.assertEqual(rig.item('weather.text')(), 'Code météo inconnu: -1')

                    self.get.side_effect = self.response
                    set_code('-')
                    rig.job('update_forecast').fire()
                    self.assertEqual(rig.item('weather.text')(), '')
            finally:
                rig.plugin.stop()

    def test_individual_forecast_item_triggers_forecast_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            rig = load_plugin(
                directory,
                'plugins.dwd',
                'DWDWarnings',
                'weather:\n  temperature:\n    type: num\n    dwd_forecast: TTT.value\n',
                section='uwz',
            )
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            rig.plugin.run()
            try:
                with mock.patch.object(
                    rig.plugin.shtime, 'now', return_value=datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
                ):
                    rig.job('update_forecast').fire()
                self.assertEqual(rig.item('weather.temperature')(), 273.15)
                self.assertTrue(any('MOSMIX_L_LATEST_10381.kmz' in call.args[0] for call in self.get.call_args_list))
            finally:
                rig.plugin.stop()

    def test_observation_keeps_measurement_units_and_missing_values(self):
        result = self.data.observations(52.5, 13.4)
        self.assertEqual(result['station']['id'], '10381')
        self.assertEqual(result['observed_at'], '2026-12-31T10:00:00+00:00')
        self.assertEqual(result['values']['temperature'], {'unit': 'Grad C', 'value': 6.7})
        self.assertEqual(result['values']['rain'], {'unit': 'mm', 'value': None})
        self.assertIsNone(result['latest_values']['rain']['value'])
        self.assertIsNone(result['latest_values']['rain']['observed_at'])

    def test_observation_uses_latest_available_value_per_field_with_its_own_time(self):
        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('10381-BEOB.csv'):
                result.content = OBSERVATIONS + b'31.12.26;09:00;---;2,1\n31.12.26;11:00;0,0;---\n'
            return result

        self.get.side_effect = response
        result = self.data.observations(52.5, 13.4)
        self.assertEqual(result['observed_at'], '2026-12-31T11:00:00+00:00')
        self.assertIsNone(result['values']['rain']['value'])
        self.assertEqual(
            result['latest_values']['rain'],
            {'unit': 'mm', 'description': 'Niederschlag', 'value': 2.1, 'observed_at': '2026-12-31T09:00:00+00:00'},
        )
        self.assertEqual(result['latest_values']['temperature']['value'], 0.0)
        self.assertEqual(result['latest_values']['temperature']['observed_at'], '2026-12-31T11:00:00+00:00')

    def test_observation_rejects_malformed_older_row(self):
        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('10381-BEOB.csv'):
                result.content = OBSERVATIONS + b'31.12.26;09:00;2,0\n'
            return result

        self.get.side_effect = response
        with self.assertRaises(ValueError):
            self.data.observations(52.5, 13.4)

    def test_rejects_mismatched_forecast_length(self):
        self.forecast = forecast_archive(values='273.15')
        with self.assertRaises(ValueError):
            self.data.forecast(52.5, 13.4)

    def test_forecast_rejects_invalid_or_timezone_naive_timestamps(self):
        with zipfile.ZipFile(io.BytesIO(forecast_archive())) as source:
            original = source.read('forecast.kml')
        for old, new in (
            (b'2026-12-31T09:00:00Z', b'invalid'),
            (b'2026-12-31T09:00:00Z', b'2026-12-31T09:00:00'),
            (b'2026-12-31T10:00:00Z', b'invalid'),
            (b'2026-12-31T10:00:00Z', b'2026-12-31T10:00:00'),
        ):
            with self.subTest(timestamp=new):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, 'w') as archive_file:
                    archive_file.writestr('forecast.kml', original.replace(old, new))
                self.forecast = buffer.getvalue()
                with self.assertRaises(ValueError):
                    self.data.forecast(52.5, 13.4)

    def test_failed_download_is_not_reported_as_empty_data(self):
        self.get.side_effect = requests.ConnectionError('unavailable')
        with self.assertRaises(requests.ConnectionError):
            self.data.forecast(52.5, 13.4)

    def test_invalid_station_coordinates_are_reported(self):
        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('stationlist_synoptic_germany.csv'):
                result.content = CATALOG.replace(b'48.00;9.00', b'invalid;9.00')
            return result

        self.get.side_effect = response
        with self.assertLogs('plugins.dwd.data', level='WARNING') as logs:
            result = self.data.forecast(52.5, 13.4)
        self.assertEqual(result['station']['id'], '10381')
        self.assertIn('invalid coordinates', logs.output[0])

    def test_invalid_observation_value_is_rejected(self):
        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('10381-BEOB.csv'):
                result.content = OBSERVATIONS.replace(b'6,7', b'nan')
            return result

        self.get.side_effect = response
        with self.assertRaises(ValueError):
            self.data.observations(52.5, 13.4)

    def test_observation_items_use_latest_field_values_and_clear_missing_values(self):
        metadata = lib.shyaml.yaml_load(str(Path(__file__).resolve().parents[1] / 'plugin.yaml'), ordered=True)
        structures = {'dwd.observations': metadata['item_structs']['observations']}
        parse = lib.config.parse
        parse_patch = mock.patch.object(
            lib.config,
            'parse',
            side_effect=lambda filename, config=None: parse(filename, config, parseitems=True, struct_dict=structures),
        )
        content = [
            (
                'surface observations;Parameter description;dry_bulb_temperature_at_2_meter_above_ground;'
                'relative_humidity;precipitation_amount_last_hour;total_snow_depth;'
                'mean_wind_speed_during last_10_min_at_10_meters_above_ground;'
                'mean_wind_direction_during_last_10 min_at_10_meters_above_ground;maximum_wind_speed_last_hour;'
                'dew_point_temperature_at_2_meter_above_ground;cloud_cover_total;horizontal_visibility\n'
                '10381;Unit;Grad C;%;mm;cm;km/h;Grad;km/h;Grad C;%;km\n'
                'Datum;Uhrzeit;Temperatur;Feuchte;Niederschlag;Schneehoehe;Wind;Richtung;Boe;Taupunkt;Wolken;Sicht\n'
                '31.12.26;11:00;0,0;---;---;12;15;90;30;-2;80;10\n'
                '31.12.26;10:00;6,7;82;---;10;12;80;25;-1;70;12\n'
            ).encode()
        ]

        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('10381-BEOB.csv'):
                result.content = content[0]
            return result

        self.get.side_effect = response
        with tempfile.TemporaryDirectory() as directory:
            try:
                rig = load_plugin(
                    directory,
                    'plugins.dwd',
                    'DWDWarnings',
                    'weather:\n  observations:\n    struct: dwd.observations@uwz\n'
                    '  temperature_unit:\n    type: str\n    dwd_observation: temperature.unit\n'
                    '  precipitation_unit:\n    type: str\n    dwd_observation: precipitation.unit\n'
                    '  snow_unit:\n    type: str\n    dwd_observation: total_snow_depth.unit\n'
                    '  pressure_unit:\n    type: str\n    dwd_observation: pressure.unit\n'
                    '  humidity_unit:\n    type: str\n    dwd_observation: humidity.unit\n',
                    section='uwz',
                    before_items=lambda plugin: parse_patch.start(),
                )
            finally:
                parse_patch.stop()
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            rig.plugin.run()
            try:
                rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.observations.temperature')(), 0)
                self.assertTrue(rig.item('weather.observations.temperature.available')())
                self.assertEqual(
                    rig.item('weather.observations.temperature.observed_at')(), '2026-12-31T11:00:00+00:00'
                )
                self.assertEqual(rig.item('weather.temperature_unit')(), 'Grad C')
                self.assertEqual(rig.item('weather.observations.humidity')(), 82)
                self.assertEqual(rig.item('weather.observations.humidity.observed_at')(), '2026-12-31T10:00:00+00:00')
                self.assertFalse(rig.item('weather.observations.precipitation.available')())
                self.assertEqual(rig.item('weather.observations.precipitation')(), 0)
                self.assertEqual(rig.item('weather.observations.precipitation.observed_at')(), '')
                self.assertEqual(rig.item('weather.precipitation_unit')(), 'mm')
                self.assertEqual(rig.item('weather.observations.total_snow_depth')(), 12)
                self.assertTrue(rig.item('weather.observations.total_snow_depth.available')())
                self.assertEqual(rig.item('weather.snow_unit')(), 'cm')
                self.assertEqual(rig.item('weather.observations.wind_speed')(), 15)
                self.assertEqual(rig.item('weather.observations.wind_direction')(), 90)
                self.assertEqual(rig.item('weather.observations.wind_gust')(), 30)
                self.assertEqual(rig.item('weather.observations.dew_point')(), -2)
                self.assertEqual(rig.item('weather.observations.cloud_cover')(), 80)
                self.assertEqual(rig.item('weather.observations.visibility')(), 10)
                self.assertFalse(rig.item('weather.observations.pressure.available')())
                self.assertEqual(rig.item('weather.pressure_unit')(), '')
                for name in (
                    'temperature',
                    'dew_point',
                    'humidity',
                    'pressure',
                    'wind_speed',
                    'wind_direction',
                    'wind_gust',
                    'precipitation',
                    'cloud_cover',
                    'visibility',
                    'total_snow_depth',
                ):
                    with self.subTest(observation=name):
                        self.assertIsNone(rig.sh.items.return_item(f'weather.observations.{name}.unit'))

                self.get.side_effect = requests.ConnectionError('unavailable')
                with self.assertLogs(rig.plugin.logger.logger, level='ERROR'):
                    rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.observations.humidity')(), 82)
                self.assertTrue(rig.item('weather.observations.humidity.available')())

                self.get.side_effect = response
                content[0] = content[0].replace(b'0,0;---;---', b'---;---;---').replace(b'6,7;82;---', b'---;---;---')
                rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.observations.humidity')(), 0)
                self.assertFalse(rig.item('weather.observations.humidity.available')())
                self.assertEqual(rig.item('weather.observations.humidity.observed_at')(), '')
                self.assertEqual(rig.item('weather.humidity_unit')(), '%')
                self.assertFalse(rig.item('weather.observations.temperature.available')())
            finally:
                rig.plugin.stop()

    def test_individual_observation_item_triggers_observation_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            rig = load_plugin(
                directory,
                'plugins.dwd',
                'DWDWarnings',
                'weather:\n  humidity:\n    type: num\n    dwd_observation: humidity.value\n',
                section='uwz',
            )
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            self.get.side_effect = self.response
            rig.plugin.run()
            try:
                rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.humidity')(), 0)
                self.assertTrue(any(call.args[0].endswith('10381-BEOB.csv') for call in self.get.call_args_list))
            finally:
                rig.plugin.stop()

    def test_present_weather_struct_and_text_item_use_observation_codes(self):
        metadata = lib.shyaml.yaml_load(str(Path(__file__).resolve().parents[1] / 'plugin.yaml'), ordered=True)
        structures = {'dwd.observations': metadata['item_structs']['observations']}
        parse = lib.config.parse
        parse_patch = mock.patch.object(
            lib.config,
            'parse',
            side_effect=lambda filename, config=None: parse(filename, config, parseitems=True, struct_dict=structures),
        )
        content = [b'']

        def set_code(value):
            content[0] = (
                'surface observations;Parameter description;present_weather\n'
                '10381;Unit;CODE_TABLE\n'
                'Datum;Uhrzeit;Aktuelles Wetter\n'
                f'31.12.26;10:00;{value}\n'
            ).encode()

        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('10381-BEOB.csv'):
                result.content = content[0]
            return result

        self.get.side_effect = response
        with tempfile.TemporaryDirectory() as directory:
            try:
                rig = load_plugin(
                    directory,
                    'plugins.dwd',
                    'DWDWarnings',
                    'weather:\n  observations:\n    struct: dwd.observations@uwz\n'
                    '  text:\n    type: str\n    dwd_observation: present_weather.text\n',
                    section='uwz',
                    before_items=lambda plugin: parse_patch.start(),
                )
            finally:
                parse_patch.stop()
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            rig.plugin.run()
            try:
                rig.plugin._warning_language = 'en'
                for language, code, expected in (
                    ('de', 6, 'Freezing fog'),
                    ('en', 1, 'Clear sky'),
                    ('fr', 31, 'Gusts'),
                    ('es', 6, 'Freezing fog'),
                ):
                    with self.subTest(language=language, code=code):
                        rig.sh._default_language = language
                        set_code(code)
                        rig.job('update_observations').fire()
                        self.assertEqual(rig.item('weather.observations.present_weather')(), code)
                        self.assertIsInstance(rig.item('weather.observations.present_weather')(), int)
                        self.assertEqual(rig.item('weather.observations.present_weather.str')(), expected)
                        self.assertEqual(rig.item('weather.text')(), expected)
                        self.assertTrue(rig.item('weather.observations.present_weather.available')())
                        self.assertEqual(
                            rig.item('weather.observations.present_weather.observed_at')(), '2026-12-31T10:00:00+00:00'
                        )

                rig.sh._default_language = 'fr'
                for code in ('0', '32', '6.5'):
                    with self.subTest(unknown=code):
                        set_code(code)
                        with self.assertLogs(rig.plugin.logger.logger, level='WARNING') as logs:
                            rig.job('update_observations').fire()
                        self.assertIn('Unrecognized DWD weather code', logs.output[0])
                        self.assertEqual(rig.item('weather.text')(), f'Unknown weather code: {code}')

                self.get.side_effect = requests.ConnectionError('unavailable')
                with self.assertLogs(rig.plugin.logger.logger, level='ERROR'):
                    rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.text')(), 'Unknown weather code: 6.5')
                self.get.side_effect = response
                set_code('---')
                rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.text')(), '')
                self.assertEqual(rig.item('weather.observations.present_weather.str')(), '')
                self.assertFalse(rig.item('weather.observations.present_weather.available')())
                self.assertEqual(rig.item('weather.observations.present_weather.observed_at')(), '')
            finally:
                rig.plugin.stop()

    def test_present_weather_text_item_alone_triggers_observation_fetch(self):
        def response(url, timeout):
            result = self.response(url, timeout)
            if url.endswith('10381-BEOB.csv'):
                result.content = (
                    'surface observations;Parameter description;present_weather\n'
                    '10381;Unit;CODE_TABLE\n'
                    'Datum;Uhrzeit;Aktuelles Wetter\n'
                    '31.12.26;10:00;6\n'
                ).encode()
            return result

        self.get.side_effect = response
        with tempfile.TemporaryDirectory() as directory:
            rig = load_plugin(
                directory,
                'plugins.dwd',
                'DWDWarnings',
                'weather:\n  text:\n    type: str\n    dwd_observation: present_weather.text\n',
                section='uwz',
            )
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            rig.plugin.run()
            try:
                rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.text')(), 'Gefrierender Nebel')
            finally:
                rig.plugin.stop()

    def test_scheduled_struct_items_use_real_sources_and_preserve_values_on_failure(self):
        metadata = lib.shyaml.yaml_load(str(Path(__file__).resolve().parents[1] / 'plugin.yaml'), ordered=True)
        structures = {
            f'dwd.{name}': metadata['item_structs'][name] for name in ('warnings', 'forecast', 'observations')
        }
        parse = lib.config.parse
        parse_patch = mock.patch.object(
            lib.config,
            'parse',
            side_effect=lambda filename, config=None: parse(filename, config, parseitems=True, struct_dict=structures),
        )
        with tempfile.TemporaryDirectory() as directory:
            try:
                rig = load_plugin(
                    directory,
                    'plugins.dwd',
                    'DWDWarnings',
                    'weather:\n  warnings:\n    struct: dwd.warnings@uwz\n'
                    '  dwd_forecast:\n    struct: dwd.forecast@uwz\n'
                    '  dwd_observations:\n    struct: dwd.observations@uwz\n',
                    section='uwz',
                    before_items=lambda plugin: parse_patch.start(),
                )
            finally:
                parse_patch.stop()
            rig.sh.lat, rig.sh.lon = 52.0, 13.0

            def response(url, timeout):
                if url.endswith('_DE.zip'):
                    result = mock.Mock()
                    result.content = archive(alert(text='Wind at home'))
                    result.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}
                    return result
                return self.response(url, timeout)

            self.get.side_effect = response
            rig.plugin.run()
            try:
                rig.job('update_warnings').fire()
                rig.job('update_forecast').fire()
                rig.job('update_observations').fire()
                self.assertEqual(rig.item('weather.warnings.sturm')(), 1)
                self.assertEqual(rig.item('weather.warnings.sturm.str')(), 'Wind at home')
                self.assertEqual(rig.item('weather.warnings.details')()[0]['description'], 'Wind at home')
                for category in (
                    'gewitter',
                    'glatteisregen',
                    'regen',
                    'schnee',
                    'sturm',
                    'temperatur',
                    'strassenglaette',
                ):
                    self.assertIsNotNone(rig.item(f'weather.warnings.{category}'))
                    self.assertIsNotNone(rig.item(f'weather.warnings.{category}.str'))
                self.assertEqual(rig.item('weather.dwd_forecast')()['elements']['TTT']['values'], [273.15, None])
                self.assertEqual(rig.item('weather.dwd_observations')()['values']['temperature']['value'], 6.7)
                self.get.side_effect = requests.ConnectionError('unavailable')
                with self.assertLogs(rig.plugin.logger.logger, level='ERROR'):
                    rig.job('update_forecast').fire()
                self.assertEqual(rig.item('weather.dwd_forecast')()['elements']['TTT']['values'], [273.15, None])
                self.assertEqual(rig.item('weather.dwd_observations')()['values']['temperature']['value'], 6.7)
                self.get.reset_mock()
                rig.plugin._coordinates = None
                rig.sh.lat, rig.sh.lon = float('nan'), 13.4
                with self.assertLogs(rig.plugin.logger.logger, level='ERROR'):
                    rig.job('update_observations').fire()
                self.get.assert_not_called()
                self.assertEqual(rig.item('weather.dwd_observations')()['values']['temperature']['value'], 6.7)
            finally:
                rig.plugin.stop()
