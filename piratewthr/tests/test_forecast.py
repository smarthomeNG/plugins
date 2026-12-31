"""Handling of forecast responses from pirateweather.net."""

import logging
import copy
import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from plugins.piratewthr import PirateWeather


class TestForecast(unittest.TestCase):
    def setUp(self):
        self.plugin = object.__new__(PirateWeather)
        self.plugin.logger = mock.MagicMock()
        self.plugin._key = 'key'
        self.plugin._lat = 52.5
        self.plugin._lon = 13.4
        self.plugin._lang = 'de'
        self.plugin._units = 'ca'
        self.plugin._items = {}
        self.plugin._jsonData = None
        self.session = mock.MagicMock()
        self.session_factory = self.enterContext(mock.patch('plugins.piratewthr.requests.Session'))
        self.session_context = self.session_factory.return_value
        self.session_context.__enter__.return_value = self.session

    def respond(self, json_obj, status_code=200):
        response = SimpleNamespace(status_code=status_code, json=lambda: json_obj)
        self.session.get.return_value = response

    def test_response_without_flags_is_processed(self):
        self.respond({'timezone': 'Europe/Berlin'})

        self.assertEqual(self.plugin.get_forecast(), {'timezone': 'Europe/Berlin'})

    def test_request_has_connect_and_read_timeouts(self):
        self.respond({'timezone': 'Europe/Berlin'})

        self.plugin.get_forecast()

        self.session.get.assert_called_once_with(
            'https://api.pirateweather.net/forecast/key/52.5,13.4?lang=de&units=ca', timeout=(5, 30)
        )

    def test_forecast_uses_and_closes_fresh_sessions(self):
        forecast = {'timezone': 'Europe/Berlin'}
        self.respond(forecast)
        contexts = [mock.MagicMock(), mock.MagicMock()]
        self.session_factory.side_effect = contexts
        for context in contexts:
            context.__enter__.return_value.get.return_value = SimpleNamespace(status_code=200, json=lambda: forecast)

        self.assertEqual(self.plugin.get_forecast(), forecast)
        self.assertEqual(self.plugin.get_forecast(), forecast)

        self.assertEqual(self.session_factory.call_count, 2)
        for context in contexts:
            context.__enter__.assert_called_once_with()
            context.__enter__.return_value.get.assert_called_once_with(
                'https://api.pirateweather.net/forecast/key/52.5,13.4?lang=de&units=ca', timeout=(5, 30)
            )
            context.__exit__.assert_called_once_with(None, None, None)

    def test_timeout_preserves_weather_and_logs_redacted_url(self):
        self.plugin._key = 'test-api-secret'
        self.plugin.logger = logging.getLogger(__name__)
        for error_type in (requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout):
            with self.subTest(error_type=error_type):
                previous_forecast = {'timezone': 'previous'}
                self.plugin._jsonData = previous_forecast
                item = mock.MagicMock()
                self.plugin._items = {'timezone': [item]}
                self.session.get.side_effect = error_type(self.plugin._build_url())
                self.session_context.__exit__.reset_mock()

                with self.assertLogs(self.plugin.logger, level='INFO') as captured:
                    self.plugin._update()

                self.assertIs(self.plugin._jsonData, previous_forecast)
                item.assert_not_called()
                self.session_context.__exit__.assert_called_once_with(error_type, mock.ANY, mock.ANY)
                warnings = [record.getMessage() for record in captured.records if record.levelno == logging.WARNING]
                self.assertEqual(len(warnings), 1)
                self.assertIn('timed out', warnings[0])
                self.assertIn(
                    'https://api.pirateweather.net/forecast/<redacted>/52.5,13.4?lang=de&units=ca', warnings[0]
                )
                self.assertNotIn(self.plugin._key, '\n'.join(captured.output))

                self.session.get.side_effect = None
                self.respond({'timezone': 'Europe/Berlin'})
                self.plugin._update()

                item.assert_called_once_with('Europe/Berlin', 'piratewthr')
                self.assertEqual(self.plugin._jsonData, {'timezone': 'Europe/Berlin'})

    def test_request_error_logs_redacted_url(self):
        self.plugin._key = 'test-api-secret'
        self.plugin.logger = logging.getLogger(__name__)
        self.session.get.side_effect = requests.exceptions.ConnectionError(
            f'Read timed out for {self.plugin._build_url()}'
        )

        with self.assertLogs(self.plugin.logger, level='INFO') as captured:
            self.assertIsNone(self.plugin.get_forecast())

        self.session_context.__exit__.assert_called_once_with(requests.exceptions.ConnectionError, mock.ANY, mock.ANY)
        self.assertIn(
            'https://api.pirateweather.net/forecast/<redacted>/52.5,13.4?lang=de&units=ca', captured.output[-1]
        )
        self.assertIn('Read timed out', captured.output[-1])
        self.assertNotIn(self.plugin._key, '\n'.join(captured.output))

    def test_units_are_not_checked_if_not_configured(self):
        self.plugin._units = None
        self.respond({'flags': {'units': 'si'}})

        self.assertEqual(self.plugin.get_forecast(), {'flags': {'units': 'si'}})

    def test_response_in_other_units_is_ignored(self):
        self.respond({'flags': {'units': 'us'}})

        self.assertIsNone(self.plugin.get_forecast())

    def test_auto_units_accept_resolved_units_and_update_items(self):
        for configured_units in ('auto', 'AUTO'):
            for response_units in ('ca', 'si', 'uk', 'us'):
                with self.subTest(configured_units=configured_units, response_units=response_units):
                    self.plugin._units = configured_units
                    forecast = {'flags': {'units': response_units}, 'timezone': 'Europe/Berlin'}
                    self.respond(forecast)
                    item = mock.MagicMock()
                    self.plugin._items = {'timezone': [item]}
                    self.session.get.reset_mock()

                    self.plugin._update()

                    self.assertEqual(self.plugin._jsonData, forecast)
                    item.assert_called_once_with('Europe/Berlin', 'piratewthr')
                    self.session.get.assert_called_once_with(
                        f'https://api.pirateweather.net/forecast/key/52.5,13.4?lang=de&units={configured_units}',
                        timeout=(5, 30),
                    )

    def test_sources_item_without_flags_is_set_empty(self):
        item = mock.MagicMock()
        self.plugin._items = {'flags/sources': [item]}
        self.respond({'timezone': 'Europe/Berlin'})

        self.plugin._update()

        item.assert_called_once_with('', 'piratewthr')

    def test_sources_item_lists_sources(self):
        item = mock.MagicMock()
        self.plugin._items = {'flags/sources': [item]}
        self.respond({'flags': {'units': 'ca', 'sources': ['ETOPO1', 'gfs']}})

        self.plugin._update()

        item.assert_called_once_with('ETOPO1, gfs', 'piratewthr')

    def test_http_errors_preserve_weather_without_parsing(self):
        for status in (401, 403, 429, 500):
            with self.subTest(status=status):
                previous = {'timezone': 'previous'}
                self.plugin._jsonData = previous
                item = mock.MagicMock()
                self.plugin._items = {'timezone': [item]}
                response = SimpleNamespace(status_code=status, headers={'Retry-After': '60'}, json=mock.Mock())
                self.session.get.return_value = response

                self.plugin._update()

                response.json.assert_not_called()
                item.assert_not_called()
                self.assertIs(self.plugin._jsonData, previous)
                self.plugin.logger.warning.assert_called()

    def test_response_summary_does_not_log_forecast_at_info(self):
        self.respond({'timezone': 'Europe/Berlin'})

        self.plugin.get_forecast()

        self.plugin.logger.info.assert_called_once()
        self.assertIn('HTTP', self.plugin.logger.info.call_args.args[0])
        self.plugin.logger.debug.assert_any_call('get_forecast: json response=%s', {'timezone': 'Europe/Berlin'})

    def test_hourly_without_daily_is_processed(self):
        midday = int(datetime.datetime(2023, 11, 14, 12).timestamp())
        self.respond(
            {
                'daily': None,
                'hourly': {
                    'icon': 'rain',
                    'data': [
                        {
                            'time': midday,
                            'icon': 'rain',
                            'temperature': 10,
                            'precipProbability': 0.2,
                            'precipIntensity': 1,
                        },
                        {
                            'time': midday + 3600,
                            'icon': 'rain',
                            'temperature': None,
                            'precipProbability': 0.6,
                            'precipIntensity': 'invalid',
                        },
                    ],
                },
            }
        )

        forecast = self.plugin.get_forecast()

        self.assertIsNotNone(forecast)
        day = forecast['daily']['day0']
        self.assertEqual(day['temperature_mean'], 10)
        self.assertEqual(day['precipProbability_mean'], 0.4)
        self.assertEqual(day['precipIntensity_mean'], 1)
        self.assertEqual(len(day['hours']), 2)
        self.assertIn('hour1', forecast['hourly'])
        self.plugin.logger.warning.assert_called()

    def test_valid_current_and_daily_forecast_is_preserved(self):
        timestamp = int(datetime.datetime(2023, 11, 14, 12).timestamp())
        self.respond(
            {
                'currently': {'time': timestamp, 'icon': 'rain', 'temperature': 10},
                'daily': {'icon': 'rain', 'data': [{'time': timestamp, 'icon': 'rain', 'temperatureHigh': 15}]},
                'hourly': {
                    'icon': 'rain',
                    'data': [
                        {
                            'time': timestamp,
                            'icon': 'rain',
                            'temperature': 10,
                            'precipProbability': 0.2,
                            'precipIntensity': 1,
                        }
                    ],
                },
            }
        )

        forecast = self.plugin.get_forecast()

        self.assertEqual(forecast['currently']['hour'], 12)
        self.assertEqual(forecast['currently']['temperature'], 10)
        self.assertEqual(forecast['currently']['icon_visu'], 'cloud_8')
        day = forecast['daily']['day0']
        self.assertEqual(day['temperatureHigh'], 15)
        self.assertEqual(day['temperature_mean'], 10)
        self.assertEqual(day['precipProbability_mean'], 0.2)
        self.assertEqual(day['hours'][12], forecast['hourly']['hour0'])
        self.assertNotIn('data', forecast['daily'])
        self.assertNotIn('data', forecast['hourly'])

    def test_null_flags_are_treated_as_missing(self):
        item = mock.MagicMock()
        self.plugin._items = {'flags/sources': [item]}
        self.respond({'flags': None})

        self.plugin._update()

        item.assert_called_once_with('', 'piratewthr')

    def test_invalid_forecasts_preserve_previous_values(self):
        for forecast in (
            [],
            {'flags': []},
            {'flags': {'units': 42}},
            {'daily': {'icon': 'rain', 'data': None}},
            {'hourly': {'icon': 'rain', 'data': [None]}},
            {'currently': {'time': None, 'icon': 'rain'}},
            {'currently': {'time': float('inf'), 'icon': 'rain'}},
            {'currently': {'time': 1700000000}},
        ):
            with self.subTest(forecast=forecast):
                previous = {'timezone': 'previous'}
                self.plugin._jsonData = previous
                item = mock.MagicMock()
                self.plugin._items = {'timezone': [item]}
                self.respond(copy.deepcopy(forecast))

                self.plugin._update()

                self.assertIs(self.plugin._jsonData, previous)
                item.assert_not_called()
                self.plugin.logger.warning.assert_called()

    def test_missing_hourly_measurements_do_not_expose_mean_lists(self):
        for measurements in (
            {},
            {'temperature': float('nan'), 'precipProbability': True, 'precipIntensity': float('inf')},
        ):
            with self.subTest(measurements=measurements):
                hour = {'time': 1700000000, 'icon': 'rain', **measurements}
                self.respond({'hourly': {'icon': 'rain', 'data': [hour]}})

                forecast = self.plugin.get_forecast()

                day = forecast['daily']['day0']
                for field in ('temperature_mean', 'precipProbability_mean', 'precipIntensity_mean'):
                    self.assertNotIn(field, day)
                self.assertIn('hours', day)

    def test_stop_removes_registered_scheduler(self):
        self.plugin.alive = True
        self.plugin._schedulers = ['plugins.piratewthr']
        self.plugin._shortname = 'piratewthr'
        self.plugin._instance_name = ''
        scheduler = mock.MagicMock()
        self.plugin._sh = SimpleNamespace(scheduler=scheduler)

        self.plugin.stop()

        self.assertFalse(self.plugin.alive)
        self.assertEqual(self.plugin._schedulers, [])
        scheduler.remove.assert_called_once_with('plugins.piratewthr.plugins.piratewthr', from_smartplugin=True)


if __name__ == '__main__':
    unittest.main()
