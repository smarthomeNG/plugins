#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""db_addon on TimescaleDB native mode after native retention dropped raw data.

Runs against a real TimescaleDB server like the database plugin's live tests (see
``plugins/database/tests/test_timescale_native_live.py`` for the requirements); skipped
otherwise. The database plugin works on a scratch database with native aggregation and
retention, the db_addon instance uses that database plugin.
"""

from plugins.database.tests.test_timescale_native_live import TimescaleLiveTestBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestConsumptionAfterRawDataDropped(TimescaleLiveTestBase):
    DAYS = 61

    def setUp(self):
        super().setUp()
        self.database = self.native_plugin()
        self.log_meter(self.database, 'main.maxage', self.DAYS)
        self.drop_raw(self.database)
        self.addon = addon_for(self, self.database)

    def consumption(self, timeframe, start, end):
        item = self.sh.items.return_item('main.maxage')
        return self.addon._handle_verbrauch({'database_item': item, 'timeframe': timeframe, 'start': start, 'end': end})

    def test_daily_consumption_of_a_dropped_day_comes_from_the_aggregate(self):
        # the meter rises by 2 per day; day 50 ago lies before the raw data left (older than 44 days)
        self.assertEqual(2, self.consumption('day', 51, 50))

    def test_ignore_values_do_not_use_the_aggregate(self):
        item = self.sh.items.return_item('main.maxage')
        result = self.addon._query_item(
            func='last', database_item=item, timeframe='day', start=50, end=50, ignore_value_list=['!= 0']
        )
        self.assertEqual([[None, None]], result)

    def test_filtered_meter_values_of_dropped_periods_are_missing(self):
        params = {'database_item': get_item(self, 'main.maxage'), 'timeframe': 'day', 'ignore_value_list': ['!= 0']}
        self.assertIsNone(self.addon._handle_zaehlerstand({**params, 'start': 50, 'end': 50}))
        self.assertIsNone(self.addon._handle_verbrauch({**params, 'start': 51, 'end': 50}))
        # the start reading of this period is gone, the end reading is not
        self.assertIsNone(self.addon._handle_verbrauch({**params, 'start': 55, 'end': 0}))
        series = self.addon._handle_zaehlerstand_serie({**params, 'start': 55})
        self.assertIsNone(series[0][1])
        self.assertIsNotNone(series[-1][1])

    def test_periods_reaching_into_dropped_data_are_computed_with_a_warning(self):
        item = get_item(self, 'main.maxage')
        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            result = self.addon._query_item(func='min', database_item=item, timeframe='day', start=55, end=0)
        # the meter read about 12 when the period began, the raw data left starts later
        self.assertGreater(result[0][1], 30)
        self.assertIn('main.maxage', logs.output[0])
