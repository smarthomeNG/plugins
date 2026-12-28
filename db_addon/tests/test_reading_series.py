#!/usr/bin/env python3
"""db_addon's consumption values and its consumption and meter reading series, on sqlite, with
``SHNG_TEST_MARIADB_PORT`` set on MariaDB and with ``SHNG_TEST_TIMESCALE_DSN`` set on PostgreSQL.

The value of each period of a series is compared with the query for that period alone.
"""

import datetime
import os
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.database.tests.test_timescale_native_live import TimescaleLiveTestBase
from plugins.db_addon.tests.base import addon_for, mariadb_plugin

DAY_MS = 86_400_000


class ReadingSeriesCases:
    """A meter read at noon, rising by day, with days without reading, a NULL reading and a zero."""

    assertEqual: Callable[..., None]  # of the TestCase each subclass mixes in
    assertIsNone: Callable[..., None]
    subTest: Callable[..., Any]
    create_item: Callable[..., Any]
    sh: Any

    #: days ago -> reading; the first one is 20 days ago
    READINGS = {20: 3, 19: 5, 18: 8, 15: 20, 14: 21, 12: None, 11: 40, 10: 0, 9: 4, 5: 30.257, 4: 31, 1: 50, 0: 52}

    def fill(self, database):
        self.item = self.sh.items.return_item('main.num')
        self.database = database
        self.item_id = self.create_item(database, 'main.num')
        self.noon = database.shtime.now().replace(hour=12, minute=0, second=0, microsecond=0)
        for days_ago, value in self.READINGS.items():
            time = int((self.noon - datetime.timedelta(days=days_ago)).timestamp() * 1000)
            database.insertLog(self.item_id, time=time, duration=DAY_MS, val=value, it='num')
        self.addon = addon_for(self, database)

    def meter(self, *readings):
        """Replace the log of the meter with *readings*, pairs of time and value."""
        self.database.deleteLog(self.item_id)
        for time, value in readings:
            self.database.insertLog(self.item_id, time=int(time.timestamp() * 1000), val=value, it='num')

    def consumption(self, timeframe, start, end):
        params = {'database_item': self.item, 'timeframe': timeframe, 'start': start, 'end': end}
        return self.addon._handle_verbrauch(params)

    def single_verbrauch(self, timeframe, i, ignore):
        params = {'database_item': self.item, 'timeframe': timeframe, 'start': i + 1, 'end': i}
        value = self.addon._handle_verbrauch({**params, 'ignore_value_list': ignore})
        return [self.addon._get_start_end_as_timestamp(timeframe, i + 1, i)[1], value]

    def single_zaehlerstand(self, timeframe, i, ignore):
        params = {'database_item': self.item, 'timeframe': timeframe, 'start': i, 'end': i}
        value = self.addon._handle_zaehlerstand({**params, 'ignore_value_list': ignore})
        return [self.addon._get_start_end_as_timestamp(timeframe, i, i)[0], value]

    def assert_series_match_single_queries(self):
        for timeframe, count in (('day', 25), ('week', 5), ('month', 3)):
            for ignore in (None, ['!= 0']):
                params = {
                    'database_item': self.item,
                    'timeframe': timeframe,
                    'start': count,
                    'ignore_value_list': ignore,
                }
                periods = range(count, 0, -1)
                with self.subTest(series='verbrauch', timeframe=timeframe, ignore=ignore):
                    expected = [self.single_verbrauch(timeframe, i, ignore) for i in periods]
                    self.assertEqual(expected, self.addon._handle_verbrauch_serie(dict(params)))
                with self.subTest(series='zaehlerstand', timeframe=timeframe, ignore=ignore):
                    expected = [self.single_zaehlerstand(timeframe, i, ignore) for i in periods]
                    self.assertEqual(expected, self.addon._handle_zaehlerstand_serie(dict(params)))

    def test_values_are_those_of_the_single_queries(self):
        self.assert_series_match_single_queries()

    def test_values_are_those_of_the_single_queries_with_use_oldest_entry(self):
        self.addon.use_oldest_entry = True
        self.assert_series_match_single_queries()

    def test_series_ends_with_the_last_completed_period(self):
        params = {'database_item': self.item, 'timeframe': 'day', 'start': 5}
        series = self.addon._handle_verbrauch_serie(dict(params))
        midnight = self.addon._get_start_end_as_timestamp('day', 0, 0)[0]
        self.assertEqual(5, len(series))
        self.assertEqual([midnight, 19], series[-1])

    def test_a_series_takes_one_data_query(self):
        for handler in (self.addon._handle_verbrauch_serie, self.addon._handle_zaehlerstand_serie):
            with self.subTest(handler=handler.__name__):
                params = {'database_item': self.item, 'timeframe': 'day', 'start': 30}
                handler(dict(params))  # fills the caches for item id and oldest entry
                with mock.patch.object(self.addon._db, 'fetchall', wraps=self.addon._db.fetchall) as fetchall:
                    handler(dict(params))
                self.assertEqual(1, fetchall.call_count)

    def test_series_is_not_set_on_query_error(self):
        params = {'database_item': self.item, 'timeframe': 'day', 'start': 5}
        self.addon._handle_verbrauch_serie(dict(params))
        with mock.patch.object(self.addon, '_fetchall', return_value=None):
            self.assertIsNone(self.addon._handle_verbrauch_serie(dict(params)))
            self.assertIsNone(self.addon._handle_zaehlerstand_serie(dict(params)))

    def test_item_with_continuous_aggregate_is_queried_period_by_period(self):
        params = {'database_item': self.item, 'timeframe': 'day', 'start': 5}
        expected = self.addon._handle_verbrauch_serie(dict(params))
        with (
            mock.patch.object(self.addon._db_plugin, '_native_cagg_view', return_value='log_cagg'),
            mock.patch.object(self.addon, '_handle_verbrauch', wraps=self.addon._handle_verbrauch) as single,
        ):
            self.assertEqual(expected, self.addon._handle_verbrauch_serie(dict(params)))
        self.assertEqual(5, single.call_count)

    def test_consumption_of_the_last_24_hours(self):
        # no reading in the running hour, and none near the bounds of the window, which move with it
        hour = self.database.shtime.now().replace(minute=0, second=0, microsecond=0)
        self.meter((hour - datetime.timedelta(hours=30), 100), (hour - datetime.timedelta(hours=12), 103))
        self.assertEqual(3, self.consumption('hour', 24, 0))

    def test_the_last_24_hours_reach_into_the_running_hour(self):
        now = self.database.shtime.now()
        self.meter((now - datetime.timedelta(hours=30), 1736), (now, 1737))
        self.assertEqual(1, self.consumption('hour', 24, 0))
        highest = self.addon._query_item(func='max', database_item=self.item, timeframe='hour', start=24, end=0)
        self.assertEqual(1737, highest[0][1])

    def test_consumption_without_a_reading_in_the_last_period(self):
        self.meter((self.noon - datetime.timedelta(days=20), 100), (self.noon - datetime.timedelta(days=5), 200))
        self.assertEqual(100, self.consumption('day', 10, 1))

    def test_no_consumption_without_a_reading_since_the_start(self):
        self.meter((self.noon - datetime.timedelta(days=30), 100))
        self.assertEqual(0, self.consumption('hour', 24, 0))
        self.assertEqual(0, self.consumption('day', 1, 0))

    def test_consumption_since_new_year_includes_january_1st(self):
        year = self.noon.year
        self.meter(
            (self.noon.replace(year=year - 2, month=12, day=30), 95),
            (self.noon.replace(year=year - 2, month=12, day=31), 100),
            (self.noon.replace(year=year - 1, month=1, day=1), 110),
        )
        params = {'database_item': self.item, 'timeframe': 'day', 'timedelta': 1}
        self.assertEqual(10, self.addon._handle_verbrauch(params))

    def test_no_consumption_for_a_log_beginning_in_the_start_period(self):
        # without use_oldest_entry there is no start value here, the reading itself must not count
        self.meter((self.noon - datetime.timedelta(days=1), 100))
        self.assertEqual(0, self.consumption('day', 1, 0))

    def test_consumption_of_a_log_beginning_in_the_start_period(self):
        self.meter((self.noon - datetime.timedelta(days=1), 1000), (self.noon, 1005))
        self.assertEqual(5, self.consumption('day', 1, 0))

    def test_the_reading_before_a_log_begins_is_0(self):
        self.meter((self.noon, 1005))
        params = {'database_item': self.item, 'timeframe': 'day', 'start': 1, 'end': 1}
        self.assertEqual(0, self.addon._handle_zaehlerstand(params))

    def test_the_reading_before_a_data_gap_holds_through_it(self):
        # a gap from two days ago to yesterday, over the two midnights around yesterday's beginning
        days = [self.noon - datetime.timedelta(days=ago) for ago in range(5)]
        self.meter((days[4], 100), (days[3], 104), (days[2], None), (days[1], 110))

        self.assertEqual(4, self.consumption('day', 4, 2))  # up to a period end within the gap
        self.assertEqual(6, self.consumption('day', 2, 1))  # from a period end within the gap
        params = {'database_item': self.item, 'timeframe': 'day', 'start': 2, 'end': 2}
        self.assertEqual(104, self.addon._handle_zaehlerstand(params))
        for serie, expected in (
            (self.addon._handle_verbrauch_serie, [4, 0, 6]),
            (self.addon._handle_zaehlerstand_serie, [104, 104, 110]),
        ):
            result = serie({'database_item': self.item, 'timeframe': 'day', 'start': 3})
            self.assertEqual(expected, [value for _, value in result])

    def test_a_failed_query_gives_no_value(self):
        self.meter((self.noon - datetime.timedelta(days=2), 1000), (self.noon, 1005))
        query = self.addon._query_log_timestamp
        midnight = self.addon._get_start_end_as_timestamp('day', 0, 0)[0]

        def fail_before_today(**params):
            return None if params['ts_end'] <= midnight else query(**params)

        with mock.patch.object(self.addon, '_query_log_timestamp', side_effect=fail_before_today):
            self.assertIsNone(self.consumption('day', 1, 0))
            params = {'database_item': self.item, 'timeframe': 'day', 'start': 1, 'end': 1}
            self.assertIsNone(self.addon._handle_zaehlerstand(params))


class TestReadingSeriesSqlite(ReadingSeriesCases, TestDatabaseBase):
    def setUp(self):
        self.fill(self.plugin())


class TestReadingSeriesPostgres(ReadingSeriesCases, TimescaleLiveTestBase):
    def setUp(self):
        super().setUp()
        self.fill(self.native_plugin())


@unittest.skipUnless(os.environ.get('SHNG_TEST_MARIADB_PORT'), 'SHNG_TEST_MARIADB_PORT not set')
class TestReadingSeriesMariaDB(ReadingSeriesCases, TestDatabaseBase):
    def setUp(self):
        self.fill(mariadb_plugin(self))
