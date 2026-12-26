#!/usr/bin/env python3
"""db_addon's public functions for logics, which take the database item by path."""

import datetime
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item

RESULT = [[1_700_000_000_000, 4.5]]


class TestPublicFunctions(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.items = self.sh.items  # the public functions look the item up by path
        self.item = get_item(self, 'main.num')
        self.item(1, 'test')
        self.query = mock.patch.object(self.addon, '_query_item', return_value=RESULT).start()
        self.addCleanup(mock.patch.stopall)

    def test_fetch_log_queries_up_to_today_by_default(self):
        self.assertEqual(RESULT, self.addon.fetch_log('max', 'main.num', 'day', start=3))
        self.assertEqual((3, 0), (self.query.call_args.kwargs['start'], self.query.call_args.kwargs['end']))

    def test_functions_work_on_a_database_item_with_value_0(self):
        self.item(0, 'test')  # an item is falsy with a falsy value

        self.assertEqual(RESULT, self.addon.fetch_log('max', 'main.num', 'day', start=3))
        with mock.patch.object(self.addon, '_handle_temp_sums', return_value=12):
            self.assertEqual(12, self.addon.gruenlandtemperatursumme('main.num'))
            self.assertEqual(12, self.addon.waermesumme('main.num'))
            self.assertEqual(12, self.addon.kaeltesumme('main.num'))
            self.assertEqual(12, self.addon.wachstumsgradtage('main.num'))
            self.assertEqual(12, self.addon.temperaturserie('main.num'))

    def cold_sum_period(self, today, year, month=None):
        """First and last day kaeltesumme() reads if it is called on *today*."""
        with (
            mock.patch.object(self.addon.shtime, 'today', return_value=today),
            mock.patch.object(self.addon, '_prepare_value_list', return_value=[]) as values,
        ):
            self.addon.kaeltesumme('main.num', year=year, month=month)
        start, end = values.call_args.kwargs['start'], values.call_args.kwargs['end']
        return today - datetime.timedelta(days=start), today - datetime.timedelta(days=end)

    def test_cold_sum_of_a_given_year_does_not_depend_on_today(self):
        for today in (datetime.date(2026, 5, 15), datetime.date(2026, 11, 15)):
            with self.subTest(today=today):
                winter = (datetime.date(2023, 9, 21), datetime.date(2024, 3, 22))
                self.assertEqual(winter, self.cold_sum_period(today, 2023))
                january = (datetime.date(2024, 1, 1), datetime.date(2024, 1, 31))
                self.assertEqual(january, self.cold_sum_period(today, '2024', 1))

    def test_cold_sum_of_the_current_winter(self):
        for today, winter in (
            (datetime.date(2026, 5, 15), (datetime.date(2025, 9, 21), datetime.date(2026, 3, 22))),
            (datetime.date(2026, 9, 25), (datetime.date(2026, 9, 21), datetime.date(2026, 9, 25))),
            (datetime.date(2026, 12, 25), (datetime.date(2026, 9, 21), datetime.date(2026, 12, 25))),
        ):
            for year in (None, 'current'):
                with self.subTest(today=today, year=year):
                    self.assertEqual(winter, self.cold_sum_period(today, year))

    def test_cold_sum_of_a_month_is_the_latest_one_of_that_name(self):
        today = datetime.date(2026, 2, 10)
        for month, first, last in (
            (1, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)),
            (12, datetime.date(2025, 12, 1), datetime.date(2025, 12, 31)),
            (2, datetime.date(2026, 2, 1), today),
        ):
            with self.subTest(month=month):
                self.assertEqual((first, last), self.cold_sum_period(today, 'current', month))

    def test_clean_item_cache_works_on_a_database_item_with_value_0(self):
        self.item(0, 'test')
        self.addon.previous_values['day'] = {self.item: 5}
        with mock.patch.object(self.addon, 'get_item_config', return_value={'database_item': self.item}):
            self.assertTrue(self.addon._clean_item_cache(get_item(self, 'main.str')))
        self.assertEqual({self.item: None}, self.addon.previous_values['day'])

    def test_fetch_log_with_count_queries_count_timeframes_back_from_end(self):
        self.assertEqual(RESULT, self.addon.fetch_log('max', 'main.num', 'day', count=5))
        self.assertEqual((5, 0), (self.query.call_args.kwargs['start'], self.query.call_args.kwargs['end']))
