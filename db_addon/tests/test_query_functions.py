#!/usr/bin/env python3
"""db_addon's aggregating log queries, on sqlite, with ``SHNG_TEST_MARIADB_PORT`` set on MariaDB and with
``SHNG_TEST_TIMESCALE_DSN`` set on PostgreSQL.
"""

import datetime
import os
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.database.tests.test_timescale_native_live import TimescaleLiveTestBase
from plugins.db_addon.tests.base import addon_for, get_item, mariadb_plugin

HOUR_MS = 3_600_000


class QueryFunctionCases:
    """Yesterday: value 2 for 1 h from 10:00, 4 for 3 h, -3 for 2 h, then 0 for 6 h."""

    # of the TestCase each subclass mixes in
    assertEqual: Callable[..., None]
    subTest: Callable[..., Any]

    def fill(self, database):
        self.item = self.sh.items.return_item('main.num')
        self.database = database
        self.item_id = self.create_item(database, 'main.num')
        yesterday = database.shtime.now() - datetime.timedelta(days=1)
        start = int(yesterday.replace(hour=10, minute=0, second=0, microsecond=0).timestamp() * 1000)
        for offset, hours, value in ((0, 1, 2), (1, 3, 4), (4, 2, -3), (6, 6, 0)):
            database.insertLog(
                self.item_id, time=start + offset * HOUR_MS, duration=hours * HOUR_MS, val=value, it='num'
            )
        self.addon = addon_for(self, database)

    def values(self, func, group='', group2=''):
        result = self.addon._query_item(
            func=func,
            database_item=self.item,
            timeframe='day',
            start=1,
            end=1,
            group=group,
            group2=group2,
            use_oldest_entry=True,
        )
        values = [value for _, value in result]
        for value in values:
            self.assertIsInstance(value, (int, float), f'{func}: {result}')
        return values

    def test_last_before_reads_the_latest_value_up_to_the_end_of_the_period(self):
        self.assertEqual([0], self.values('last_before'))

    def test_next_is_an_alias_of_last_before(self):
        self.assertEqual(self.values('last_before'), self.values('next'))

    def test_native_aggregates_are_asked_for_next(self):
        for func in ('last_before', 'next'):
            with self.subTest(func=func):
                with mock.patch.object(self.database, '_native_cagg_single', return_value=(7,)) as cagg:
                    self.addon = addon_for(self, self.database)
                    self.assertEqual([7], self.values(func))
                self.assertEqual('next', cagg.call_args.args[0])

    def test_on_is_the_share_of_time_with_a_value(self):
        self.assertEqual([0.5], self.values('on'))

    # by hour each value counts in every hour it holds in: 2 in one, 4 in three, -3 in two and 0 in six of them

    def test_avg1_averages_the_group_averages(self):
        self.assertEqual([0.67], self.values('avg1', 'hour', 'day'))

    def test_max1_is_the_largest_group_maximum(self):
        self.assertEqual([4], self.values('max1', 'hour', 'day'))

    def test_sum_max_adds_the_group_maxima(self):
        self.assertEqual([8], self.values('sum_max', 'hour', 'day'))

    def test_sum_avg_adds_the_group_averages(self):
        self.assertEqual([8], self.values('sum_avg', 'hour', 'day'))

    def test_sum_min_neg_adds_the_negative_group_minima(self):
        self.assertEqual([-6], self.values('sum_min_neg', 'hour', 'day'))

    def test_diff_max_is_the_change_between_group_maxima(self):
        self.assertEqual([2, -7, 3], self.values('diff_max', 'hour'))

    def midnight(self, days_ago):
        today = self.database.shtime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return int((today - datetime.timedelta(days=days_ago)).timestamp() * 1000)

    def log(self, time, hours, value, **kwargs):
        duration = None if hours is None else hours * HOUR_MS
        self.database.insertLog(self.item_id, time=time, duration=duration, val=value, it='num', **kwargs)

    def test_groups_come_in_order_of_time(self):
        # enough groups that a database which aggregates them by hash mixes them up
        self.database.deleteLog(self.item_id)
        for days_ago in range(1, 13):
            self.log(self.midnight(days_ago) + 12 * HOUR_MS, 1, days_ago)

        for func in ('sum', 'integrate'):
            with self.subTest(func=func):
                result = self.addon._query_item(
                    func=func,
                    database_item=self.item,
                    timeframe='day',
                    start=20,
                    end=0,
                    group='day',
                    use_oldest_entry=True,
                )
                times = [time for time, _ in result]
                self.assertEqual(12, len(times))
                self.assertEqual(sorted(times), times)

    def test_minimum_and_maximum_include_the_value_held_when_the_period_begins(self):
        for func, held in (('max', 9), ('min', -8)):
            with self.subTest(func=func):
                self.database.deleteLog(self.item_id, time=self.midnight(2))
                self.log(self.midnight(2), 34, held)  # until the first value of yesterday at 10:00
                self.assertEqual([held], self.values(func))

    def test_0_is_a_value_like_any_other(self):
        for func, values, expected in (('min', (5, 0, 8), 0), ('max', (-5, 0, -8), 0)):
            with self.subTest(func=func):
                self.database.deleteLog(self.item_id)
                for hour, value in enumerate(values):
                    self.log(self.midnight(1) + hour * HOUR_MS, 1, value)
                self.assertEqual([expected], self.values(func))
                self.assertEqual([expected], self.values(func, 'day'))

    def test_0_held_when_the_period_begins_counts(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(2), 34, 0)
        self.log(self.midnight(1) + 10 * HOUR_MS, 14, 5)
        self.assertEqual([0], self.values('min'))

    def test_a_0_can_be_ignored(self):
        result = self.addon._query_item(
            func='max',
            database_item=self.item,
            timeframe='day',
            start=1,
            end=1,
            ignore_value_list=['!= 0', '< 2'],
            use_oldest_entry=True,
        )

        self.assertEqual([-3], [value for _, value in result])

    def test_sum_of_maxima_counts_a_maximum_of_0(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), 1, -5)
        self.log(self.midnight(1) + HOUR_MS, 1, 0)
        self.assertEqual([0], self.values('sum_max', 'day', 'month'))

    def test_a_value_replaced_as_the_period_begins_is_not_counted(self):
        self.log(self.midnight(2), 24, 9)
        self.log(self.midnight(1), 10, 1)
        self.assertEqual([4], self.values('max'))

    def test_mean_weighs_the_value_held_with_its_time_within_the_period(self):
        self.log(self.midnight(2), 34, 9)
        # 9 for 10 h, 2 for 1 h, 4 for 3 h, -3 for 2 h, 0 for 6 h
        self.assertEqual([4.45], self.values('avg'))

    def test_mean_leaves_a_data_gap_out(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), 6, 10)
        self.log(self.midnight(1) + 6 * HOUR_MS, 16, None, quality=1)
        self.log(self.midnight(1) + 22 * HOUR_MS, 2, 10)
        self.assertEqual([10], self.values('avg'))

    def test_grouped_mean_and_share_of_time_leave_a_data_gap_out(self):
        self.database.deleteLog(self.item_id)
        noon = self.midnight(1) + 12 * HOUR_MS  # around noon, one day in local time and in UTC
        self.log(noon - 2 * HOUR_MS, 1, 10)
        self.log(noon - HOUR_MS, 3, None, quality=1)
        self.log(noon + 2 * HOUR_MS, 1, 10)

        self.assertEqual([10], self.values('avg', 'day'))
        self.assertEqual([1], self.values('on'))

    def means(self, start, end):
        result = self.addon._query_item(
            func='avg', database_item=self.item, timeframe='day', start=start, end=end, group='day'
        )
        return [value for _, value in result]

    def test_grouped_mean_counts_the_value_still_held(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), 2, 10)
        self.log(self.midnight(1) + 2 * HOUR_MS, None, 20)

        self.assertEqual([19.17, 20], self.means(1, 0))

    def test_grouped_mean_weighs_a_value_in_every_period_it_holds_in(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(3), 36, 8)  # until the day before yesterday noon
        self.log(self.midnight(2) + 12 * HOUR_MS, 24, 6)
        self.log(self.midnight(1) + 12 * HOUR_MS, 12, 2)

        self.assertEqual([7, 4], self.means(2, 1))

    def test_grouped_mean_of_more_periods_than_sqlite_joins_in_one_query(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(30), None, 3)

        result = self.addon._query_item(
            func='avg', database_item=self.item, timeframe='day', start=25, end=1, group='hour'
        )

        self.assertEqual({3}, {value for _, value in result})
        self.assertEqual((self.midnight(0) - self.midnight(25)) // HOUR_MS, len(result))

    def grouped(self, func, start, end, group='day'):
        result = self.addon._query_item(
            func=func, database_item=self.item, timeframe='day', start=start, end=end, group=group
        )
        return [value for _, value in result]

    def test_grouped_minimum_and_maximum_count_a_value_in_every_period_it_holds_in(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(3), 60, 8)  # until yesterday noon
        self.log(self.midnight(1) + 12 * HOUR_MS, 12, 2)

        self.assertEqual([8, 8], self.grouped('max', 2, 1))
        self.assertEqual([8, 2], self.grouped('min', 2, 1))

    def test_a_change_as_a_period_begins_belongs_to_that_period(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(2), 24, 1)
        self.log(self.midnight(1), 24, 9)

        self.assertEqual([1, 9], self.grouped('max', 2, 1))

    def test_grouped_maximum_has_no_value_for_periods_which_have_not_begun(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), None, 5)
        hours_begun = (int(self.database.shtime.now().timestamp() * 1000) - self.midnight(0)) // HOUR_MS + 1

        self.assertEqual([5] * hours_begun, self.grouped('max', 0, 0, 'hour'))

    def test_an_unchanged_value_is_minimum_maximum_and_mean(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(3), None, 21)  # no entry within yesterday
        for func in ('min', 'max', 'avg'):
            with self.subTest(func=func):
                self.assertEqual([21], self.values(func))

    def value_list(self, data_con_func, start=1, end=1, **kwargs):
        rows = self.addon._prepare_value_list(
            database_item=self.item, timeframe='day', start=start, end=end, data_con_func=data_con_func, **kwargs
        )
        return rows and [row[1:] for row in rows]

    def test_value_list_has_the_value_held_in_hours_without_a_change(self):
        self.database.deleteLog(self.item_id)
        hours = (self.midnight(0) - self.midnight(1)) // HOUR_MS
        self.log(self.midnight(1), 5, 10)
        self.log(self.midnight(1) + 5 * HOUR_MS, hours - 5, 20)

        self.assertEqual([[10]] * 5 + [[20]] * (hours - 5), self.value_list('avg_hour'))
        [[mean]] = self.value_list('first_hour_avg_day')
        self.assertEqual(round((5 * 10 + (hours - 5) * 20) / hours, 2), mean)

    def test_value_list_has_the_value_held_on_days_without_a_change(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(3), None, 7)  # still held, nothing logged since

        self.assertEqual([[7, 7], [7, 7]], self.value_list('minmax_day', 2, 1))
        self.assertEqual([[7], [7]], self.value_list('first_hour_avg_day', 2, 1))

    def test_value_list_counts_the_value_held_as_an_hour_with_a_change_begins(self):
        self.database.deleteLog(self.item_id)
        half_past = self.midnight(1) + HOUR_MS // 2
        self.log(self.midnight(2), 24.5, 10)
        self.log(half_past, 0.5, 20)

        for data_con_func, hour in (('minmax_hour', [10, 20]), ('first_hour', [10]), ('avg_hour', [15])):
            with self.subTest(data_con_func=data_con_func):
                self.assertEqual([hour], self.value_list(data_con_func))

    def test_value_list_counts_the_value_held_as_a_day_begins(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(2), 30, 5)  # until 6:00 yesterday
        self.log(self.midnight(1) + 6 * HOUR_MS, 1, 20)

        self.assertEqual([[5, 20]], self.value_list('minmax_day'))

    def test_value_list_does_not_count_a_value_replaced_as_the_day_begins(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(2), 24, 5)
        self.log(self.midnight(1), 24, 20)

        self.assertEqual([[20, 20]], self.value_list('minmax_day'))

    def test_value_list_has_the_values_left_by_ignore_values_written_without_a_space(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), 0.5, 0)
        self.log(self.midnight(1) + HOUR_MS // 2, 1.5, 20)

        self.assertEqual([[20], [20]], self.value_list('avg_hour', ignore_value_list=['!=0']))

    def test_value_list_holds_no_value_across_a_data_gap_or_after_its_end(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), 2, 10)
        self.log(self.midnight(1) + 2 * HOUR_MS, 3, None, quality=1)
        self.log(self.midnight(1) + 5 * HOUR_MS, 2, 20)  # nothing from 7:00 on

        self.assertEqual([[10], [10], [20], [20]], self.value_list('avg_hour'))

    def test_value_list_holds_no_ignored_value(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), 2, 10)
        self.log(self.midnight(1) + 2 * HOUR_MS, 2, 0)
        self.log(self.midnight(1) + 4 * HOUR_MS, 1, 20)

        self.assertEqual([[10], [10], [20]], self.value_list('avg_hour', ignore_value_list=['!= 0']))

    def test_value_list_has_no_value_for_hours_which_have_not_begun(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(1), None, 5)
        hours_begun = (int(self.database.shtime.now().timestamp() * 1000) - self.midnight(0)) // HOUR_MS + 1

        self.assertEqual([[5]] * hours_begun, self.value_list('avg_hour', 0, 0))

    def test_sum_series_are_the_monthly_heat_and_cold_sums(self):
        self.database.deleteLog(self.item_id)
        self.log(self.midnight(2), 24, 15)
        self.log(self.midnight(1), 24, -4)
        self.addon.use_oldest_entry = True  # 24 months, of which two days have data
        sums = {}
        for path, fct in (('main.str', 'serie_waermesumme_monat_24m'), ('main.bool', 'serie_kaeltesumme_monat_24m')):
            item = get_item(self, path)
            item.conf.update({'db_addon_fct': fct, 'db_addon_database_item': 'main.num'})
            self.addon.parse_item(item)
            self.addon._update_database_items()  # as run() does
            self.addon.handle_ondemand(item)
            series = self.addon.get_item_config(item)['value']
            for timestamp, _ in series:
                month_start = datetime.datetime.fromtimestamp(timestamp / 1000, self.database.shtime.tzinfo())
                self.assertEqual((1, 0, 0), (month_start.day, month_start.hour, month_start.minute))
            sums[fct.split('_')[1]] = sum(value for _, value in series)

        # days from 10 °C on add up to the heat sum, the frost days to the cold sum
        self.assertEqual({'waermesumme': 15, 'kaeltesumme': -4}, sums)

    def test_sums_of_periods_count_the_value_held_in_periods_without_a_change(self):
        self.database.deleteLog(self.item_id)
        hours = (self.midnight(0) - self.midnight(1)) // HOUR_MS
        self.log(self.midnight(1), 2, 10)
        self.log(self.midnight(1) + 2 * HOUR_MS, hours - 2, 20)
        total = 2 * 10 + (hours - 2) * 20

        for func in ('sum_max', 'sum_avg'):
            with self.subTest(func=func):
                self.assertEqual([total], self.values(func, 'hour'))
                self.assertEqual([total], self.values(func, 'hour', 'day'))
        self.assertEqual([round(total / hours, 2)], self.values('avg1', 'hour', 'day'))

    def test_groups_are_days_of_local_time(self):
        self.database.deleteLog(self.item_id)
        # midnight as the database takes it: in the time zone of the machine
        day = datetime.date.today() - datetime.timedelta(days=3)
        midnight = int(datetime.datetime.combine(day, datetime.time()).timestamp() * 1000)
        self.log(midnight - HOUR_MS // 2, None, 1)
        self.log(midnight + HOUR_MS // 2, None, 2)

        result = self.addon._query_item(
            func='sum', database_item=self.item, timeframe='day', start=5, end=1, group='day', use_oldest_entry=True
        )

        self.assertEqual([1, 2], [value for _, value in result])

    def series_of_today(self, fct):
        """Values handle_ondemand sets for a serie item *fct*, today being 2 for 1 h from 0:00, then 6 for 1 h."""
        midnight = self.database.shtime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        start = int(midnight.timestamp() * 1000)
        for offset, value in ((0, 2), (1, 6)):
            self.database.insertLog(self.item_id, time=start + offset * HOUR_MS, duration=HOUR_MS, val=value, it='num')
        item = self.sh.items.return_item('main.str')
        item.conf.update({'db_addon_fct': fct, 'db_addon_database_item': 'main.num'})
        self.addon.parse_item(item)
        self.addon._update_database_items()  # as run() does

        self.addon.handle_ondemand(item)

        return [value for _, value in self.addon.get_item_config(item)['value']]

    def test_daily_mean_series_item_gets_the_mean_of_today(self):
        self.assertEqual([4], self.series_of_today('serie_tagesmittelwert_0d'))

    def test_hourly_mean_series_item_gets_one_mean_per_hour_of_today(self):
        self.assertEqual([2, 6], self.series_of_today('serie_tagesmittelwert_stunde_0d'))


class TestQueryFunctionsSqlite(QueryFunctionCases, TestDatabaseBase):
    def setUp(self):
        self.fill(self.plugin())


class TestQueryFunctionsPostgres(QueryFunctionCases, TimescaleLiveTestBase):
    def setUp(self):
        super().setUp()
        self.fill(self.native_plugin())


@unittest.skipUnless(os.environ.get('SHNG_TEST_MARIADB_PORT'), 'SHNG_TEST_MARIADB_PORT not set')
class TestQueryFunctionsMariaDB(QueryFunctionCases, TestDatabaseBase):
    def setUp(self):
        self.fill(mariadb_plugin(self))
