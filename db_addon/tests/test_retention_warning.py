#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Warnings when native retention of the database plugin drops raw data db_addon needs."""

import datetime
import unittest
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.retention import DbAddonFunction, native_retention_warning, reads_dropped_raw_data
from plugins.db_addon.tests.base import addon_for, get_item

DAY_MS = 86_400_000


class TestNativeRetentionWarning(unittest.TestCase):
    def test_warns_about_consumption_items_without_aggregate(self):
        functions = [DbAddonFunction('strom.verbrauch_jahr_minus1', 'verbrauch', 'timeframe', False)]
        warning = native_retention_warning(True, functions)
        self.assertIn('strom.verbrauch_jahr_minus1', warning)

    def test_silent_without_native_retention(self):
        functions = [DbAddonFunction('strom.verbrauch_jahr_minus1', 'verbrauch', 'timeframe', False)]
        self.assertIsNone(native_retention_warning(False, functions))

    def test_silent_when_readings_come_from_the_aggregate(self):
        functions = [DbAddonFunction('strom.verbrauch_jahr_minus1', 'verbrauch', 'timeframe', True)]
        self.assertIsNone(native_retention_warning(True, functions))

    def test_only_meter_reading_functions_count(self):
        functions = [
            DbAddonFunction('strom.zaehlerstand_monat_minus1', 'zaehler', 'timeframe', False),
            DbAddonFunction('strom.serie_verbrauch_tag_30d', 'serie', 'verbrauch', False),
            DbAddonFunction('aussen.tagesmitteltemperatur_tag_minus1', 'tagesmittel', 'timeframe', False),
            DbAddonFunction('aussen.serie_minmax_tag_max_30d', 'serie', 'minmax', False),
        ]
        warning = native_retention_warning(True, functions)
        self.assertIn('2 consumption/meter reading item(s)', warning)
        self.assertIn('strom.serie_verbrauch_tag_30d', warning)
        self.assertNotIn('aussen.', warning)

    def test_silent_without_meter_reading_functions(self):
        functions = [DbAddonFunction('aussen.serie_minmax_tag_max_30d', 'serie', 'minmax', False)]
        self.assertIsNone(native_retention_warning(True, functions))


class TestReadsDroppedRawData(unittest.TestCase):
    def reads(self, func, start, end, oldest_raw: int | None = 30, oldest_aggregate: int | None = 10):
        """With days as times; the aggregate has daily buckets."""
        oldest_raw, oldest_aggregate = (None if day is None else day * DAY_MS for day in (oldest_raw, oldest_aggregate))
        return reads_dropped_raw_data(func, start * DAY_MS, end * DAY_MS, oldest_raw, oldest_aggregate, DAY_MS)

    def test_period_beginning_before_the_raw_data(self):
        self.assertTrue(self.reads('max', 20, 40))
        self.assertTrue(self.reads('entries', 20, 25))

    def test_period_within_the_raw_data(self):
        self.assertFalse(self.reads('max', 30, 40))

    def test_latest_reading_needs_the_end_of_the_period_only(self):
        self.assertFalse(self.reads('last_before', 20, 40))
        self.assertTrue(self.reads('last', 20, 25))

    def test_nothing_dropped(self):
        # the first bucket begins before the first entry it holds
        self.assertFalse(self.reads('max', 5, 40, oldest_raw=10))
        self.assertFalse(self.reads('max', 5, 40, oldest_aggregate=None))

    def test_no_raw_data_left(self):
        self.assertTrue(self.reads('max', 20, 40, oldest_raw=None))


class TestDroppedRawData(TestDatabaseBase):
    """A meter whose raw data goes back 3 days only, rising from 100 to 102, read at noon. The older data in the
    aggregate of the database plugin is simulated, there is none on SQLite.
    """

    def setUp(self):
        database = self.plugin()
        self.addon = addon_for(self, database)
        self.item = get_item(self, 'main.num')
        today = datetime.datetime.combine(self.addon.shtime.today(), datetime.time(12))
        noon = self.addon._datetime_to_timestamp(today)
        self.create_log(database, 'main.num', [(noon - age * 86400, None, 103 - age) for age in (3, 2, 1)])
        for target, attribute, value in (
            (database, '_native_cagg_view', 'log_cagg_86400s'),
            (database, '_native_cagg_oldest', (noon - 20 * 86400) * 1000),
            (database._maxage, 'interval_seconds_for', 86400),
        ):
            patcher = mock.patch.object(target, attribute, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def maximum(self, start):
        return self.addon._query_item(func='max', database_item=self.item, timeframe='day', start=start, end=0)

    def test_computes_from_the_raw_data_left_and_warns_once(self):
        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            self.assertEqual(102, self.maximum(10)[0][1])
            self.maximum(10)
        self.assertEqual(1, len(logs.output))
        self.assertIn('item=main.num', logs.output[0])

    def test_silent_for_a_period_within_the_raw_data(self):
        with self.assertNoLogs(self.addon.logger, 'WARNING'):
            self.maximum(2)

    def period(self, start, end):
        return {'database_item': self.item, 'timeframe': 'day', 'start': start, 'end': end}

    def test_no_value_for_a_period_whose_data_is_gone(self):
        self.assertEqual([[None, None]], self.addon._query_item(func='max', **self.period(10, 8)))

    def test_nothing_found_in_data_which_is_still_there_is_no_data(self):
        result = self.addon._query_item(func='max', **self.period(2, 2), ignore_value_list=['< 0'])
        self.assertEqual([[0, 0]], result)

    def test_no_meter_reading_from_data_which_is_gone(self):
        self.assertIsNone(self.addon._handle_zaehlerstand(self.period(10, 10)))
        self.assertEqual(100, self.addon._handle_zaehlerstand(self.period(3, 3)))

    def test_no_consumption_without_the_start_reading(self):
        self.assertIsNone(self.addon._handle_verbrauch(self.period(10, 0)))
        self.assertEqual(2, self.addon._handle_verbrauch(self.period(3, 0)))

    def test_series_have_no_value_for_the_periods_whose_data_is_gone(self):
        for handler, start, expected in (
            (self.addon._handle_zaehlerstand_serie, 5, [None, None, 100, 101, 102]),
            (self.addon._handle_verbrauch_serie, 4, [None, None, 1, 1]),
        ):
            with self.subTest(handler=handler.__name__):
                result = handler({'database_item': self.item, 'timeframe': 'day', 'start': start})
                self.assertEqual(expected, [value for _, value in result])

    def test_a_series_is_not_set_if_a_query_fails(self):
        with mock.patch.object(self.addon, '_query_log_timestamp', return_value=None):
            params = {'database_item': self.item, 'timeframe': 'day', 'start': 2}
            self.assertIsNone(self.addon._handle_zaehlerstand_serie(params))


if __name__ == '__main__':
    unittest.main(verbosity=2)
