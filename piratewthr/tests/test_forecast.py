"""Handling of forecast responses from pirateweather.net."""

import unittest
from types import SimpleNamespace
from unittest import mock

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
        self.plugin._session = mock.MagicMock()

    def respond(self, json_obj, status_code=200):
        response = SimpleNamespace(status_code=status_code, json=lambda: json_obj)
        self.plugin._session.get.return_value = response

    def test_response_without_flags_is_processed(self):
        self.respond({'timezone': 'Europe/Berlin'})

        self.assertEqual(self.plugin.get_forecast(), {'timezone': 'Europe/Berlin'})

    def test_units_are_not_checked_if_not_configured(self):
        self.plugin._units = None
        self.respond({'flags': {'units': 'si'}})

        self.assertEqual(self.plugin.get_forecast(), {'flags': {'units': 'si'}})

    def test_response_in_other_units_is_ignored(self):
        self.respond({'flags': {'units': 'us'}})

        self.assertIsNone(self.plugin.get_forecast())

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


if __name__ == '__main__':
    unittest.main()
