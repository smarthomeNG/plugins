#!/usr/bin/env python3
"""db_addon's time-weighted queries on PostgreSQL over rows without any duration.

Runs against a real server like the database plugin's live tests (see
``plugins/database/tests/test_timescale_native_live.py``); skipped otherwise.
"""

from plugins.database.tests.test_timescale_native_live import TimescaleLiveTestBase
from plugins.db_addon.tests.base import addon_for


class TestAverageWithoutDuration(TimescaleLiveTestBase):
    """PostgreSQL raises on a division by zero; rows without any duration have no value instead."""

    def setUp(self):
        super().setUp()
        self.database = self.native_plugin()
        self.item = self.sh.items.return_item('main.num')
        now = self.database._timestamp(self.database.shtime.now())
        self.database.insertLog(self.create_item(self.database, 'main.num'), time=now, duration=0, val=1, it='num')
        self.addon = addon_for(self, self.database)

    def test_average_of_rows_without_duration_is_no_data(self):
        result = self.addon._query_item(
            func='avg', database_item=self.item, timeframe='day', start=0, end=0, use_oldest_entry=True
        )
        self.assertEqual([[0, 0]], result)  # a failed query gives [[None, None]]
