#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""db_addon on TimescaleDB native mode after native retention dropped raw data.

Runs against a real TimescaleDB server like the database plugin's live tests (see
``plugins/database/tests/test_timescale_native_live.py`` for the requirements); skipped
otherwise. The database plugin works on a scratch database with native aggregation and
retention, the db_addon instance uses that database plugin.
"""

from plugins.database.tests.test_timescale_native_live import TimescaleLiveTestBase
from plugins.db_addon import DatabaseAddOn

ADDON_DEFAULTS = {
    'database_plugin_config': 'database',
    'startup_run_delay': 60,
    'ignore_0': [],
    'value_filter': {},
    'optimize_value_filter': True,
    'use_oldest_entry': False,
    'lock_db_for_query': False,
    'pause_item': '',
}


class TestConsumptionAfterRawDataDropped(TimescaleLiveTestBase):
    DAYS = 61

    def setUp(self):
        super().setUp()
        self.database = self.native_plugin()
        self.log_meter(self.database, 'main.maxage', self.DAYS)
        self.drop_raw(self.database)
        self.addon = self.addon_for(self.database)

    def addon_for(self, database):
        """db_addon instance on *database*, connected as run() would, without its work loop."""
        DatabaseAddOn._parameters = dict(ADDON_DEFAULTS)
        addon = DatabaseAddOn.__new__(DatabaseAddOn)
        addon._set_sh(self.sh)
        addon.__init__(self.sh)
        addon._db_plugin = database
        self.assertTrue(addon._get_db_parameter())
        self.assertTrue(addon._open_database())
        addon.last_connect_time = (
            0  # run() reaches the first query only after startup_run_delay, past the reconnect limit
        )
        self.addCleanup(addon._db.close)
        return addon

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
        self.assertEqual([[0, 0]], result)
