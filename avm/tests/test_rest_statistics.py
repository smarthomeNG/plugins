"""Statistics of the Smart Home REST API, which are read per unit."""

import unittest
from unittest import mock

import requests

from plugins.avm import ATTRIBUTES, SMARTHOME_STATS_ATTRIBUTES, FritzHomeRest, subtract_months
from plugins.avm.tests.test_rest_api import SOCKET, THERMOSTAT, Item, RestTestCase, create_response

NOW = 1_700_000_000


def entry(period, interval, values, state='valid'):
    return {'period': period, 'interval': interval, 'values': values, 'statisticsState': state}


STATISTICS = {
    'temperatures': [entry('day', 900, [21.5, 20])],
    'humidities': [entry('day', 900, [47])],
    'voltages': [entry('hour', 10, [228055, 229000])],
    'powers': [entry('hour', 10, [10670, 0])],
    'energies': [
        entry('day', 900, [3, None, 1]),
        entry('week', 21600, [20, 10]),
        entry('month', 86400, [41, 126]),
        entry('twoYears', 2678400, [413, 400]),
    ],
}


class StatisticsTestCase(RestTestCase):
    aha_enabled = False

    def setUp(self):
        super().setUp()
        if not self.aha_enabled:
            self.home = FritzHomeRest(self.home.connector, 0, self.home._plugin_instance, aha_enabled=False)
        self.statistics = {name: list(entries) for name, entries in STATISTICS.items()}
        self.unit_response = None
        clock = mock.patch('plugins.avm.time.time', return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def answer(self, method, url, headers, json, verify, timeout):
        if method == 'GET' and '/units/' in url:
            self.sent.append((method, url, json))
            return self.unit_response or create_response(content={'statistics': self.statistics})
        return super().answer(method, url, headers, json, verify, timeout)

    def update(self, *avm_data_types, ain=SOCKET, seconds=0):
        """Run the cyclic update with new items at the given time and return the values written to them"""
        self.clock.return_value = NOW + seconds
        self.items = [Item(avm_data_type, ain) for avm_data_type in avm_data_types]
        self.home.cyclic_item_update()
        return [item.writes[0] if item.writes else None for item in self.items]

    def get_unit_requests(self):
        return [url for method, url, _ in self.sent if method == 'GET' and '/units/' in url]


class TestRestOnly(StatisticsTestCase):
    def test_series(self):
        expected = {
            'statistics_temp': [[NOW - 900, 20.0], [NOW, 21.5]],
            'statistics_hum': [[NOW, 47.0]],
            'statistics_voltage': [[NOW - 10, 229.0], [NOW, 228.055]],
            'statistics_power': [[NOW - 10, 0.0], [NOW, 10.67]],
            'statistics_energy': [[subtract_months(NOW, 1), 400.0], [NOW, 413.0]],
            'statistics_energy_daily': [[NOW - 86400, 126.0], [NOW, 41.0]],
            # unknown values are left out
            'statistics_energy_24h': [[NOW - 1800, 1.0], [NOW, 3.0]],
            'statistics_energy_week': [[NOW - 21600, 10.0], [NOW, 20.0]],
        }
        self.assertEqual(dict(zip(expected, self.update(*expected))), expected)
        self.assertEqual(
            self.get_unit_requests(), ['https://fritz.box/api/v0/smarthome/overview/units/11630%200015376']
        )
        self.assertEqual(self.home.get_item_source(self.items[0]), 'REST')

    def test_all_statistics_of_the_rest_api_are_known(self):
        rest = {name for name in SMARTHOME_STATS_ATTRIBUTES if 'REST' in ATTRIBUTES[name]['api']}
        self.assertEqual(set(FritzHomeRest.REST_STATISTICS), rest)

    def test_no_request_without_statistics_items(self):
        self.update('power')
        self.assertEqual(self.get_unit_requests(), [])

    def test_requested_again_according_to_the_grid_of_the_used_series(self):
        for seconds, requests_sent in ((0, 1), (899, 1), (900, 2)):
            self.items = [Item('statistics_temp', SOCKET)]
            self.update('statistics_temp', seconds=seconds)
            self.assertEqual(len(self.get_unit_requests()), requests_sent)

    def test_long_term_series_are_requested_at_least_every_hour(self):
        for seconds, requests_sent in ((0, 1), (3599, 1), (3600, 2)):
            self.assertIsNotNone(self.update('statistics_energy', seconds=seconds)[0])
            self.assertEqual(len(self.get_unit_requests()), requests_sent)

    def test_invalid_series_has_no_value(self):
        self.statistics['temperatures'] = [entry('day', 900, [21], 'notConnected')]
        self.assertEqual(self.update('statistics_temp', 'statistics_hum'), [None, [[NOW, 47.0]]])

    def test_refused_request_is_logged_and_repeated_later(self):
        self.unit_response = create_response(400, {'errors': [{'code': 3001}]})
        with self.assertLogs(self.home.logger, 'WARNING') as logs:
            self.assertEqual(self.update('statistics_power'), [None])
        self.assertIn('statistics', logs.output[0])
        self.assertEqual(self.update('statistics_power', seconds=599), [None])
        self.assertEqual(len(self.get_unit_requests()), 1)

        self.unit_response = None
        self.assertIsNotNone(self.update('statistics_power', seconds=600)[0])

    def test_former_values_are_not_repeated_after_error(self):
        self.assertIsNotNone(self.update('statistics_power')[0])
        self.home.connector.session.request.side_effect = requests.exceptions.ConnectionError
        with self.assertLogs(self.home.logger, 'WARNING'):
            self.update('statistics_power', seconds=10)
        self.assertIsNone(self.home._get_item_value(SOCKET, 'statistics_power'))


class TestWithAhaInterface(StatisticsTestCase):
    aha_enabled = True

    def test_statistics_of_aha_are_not_read_by_rest(self):
        self.update('statistics_temp', ain=THERMOSTAT)
        self.assertEqual(self.get_unit_requests(), [])
        self.assertEqual(self.home.get_item_source(self.items[0]), 'AHA')

    def test_statistics_of_rest_api_only(self):
        value = self.update('statistics_energy_week', 'statistics_energy')
        self.assertEqual(value, [[[NOW - 21600, 10.0], [NOW, 20.0]], None])
        self.assertEqual(len(self.get_unit_requests()), 1)


if __name__ == '__main__':
    unittest.main()
