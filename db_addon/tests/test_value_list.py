#!/usr/bin/env python3
"""db_addon's _prepare_value_list: concentrating the raw log values per hour or day."""

import datetime
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestPrepareValueList(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.item = get_item(self, 'main.num')
        yesterday = self.addon.shtime.now() - datetime.timedelta(days=1)
        self.day = yesterday.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)

    def ts(self, hour=0, minute=0):
        """Timestamp in seconds of *hour*:*minute* on the test day."""
        return self.addon._datetime_to_timestamp(self.day.replace(hour=hour, minute=minute))

    def entry(self, value, minutes, hour=0, minute=0):
        """Log entry of *value*, held for *minutes* from *hour*:*minute* on."""
        return (self.ts(hour, minute) * 1000, minutes * 60_000, value)

    def value_list(self, entries, data_con_func):
        with mock.patch.object(self.addon, '_query_item', return_value=entries):
            return self.addon._prepare_value_list(
                database_item=self.item, timeframe='day', start=1, end=1, data_con_func=data_con_func
            )

    def test_concentration_without_block_works_per_hour(self):
        entries = [self.entry(2, 30), self.entry(7, 30, 0, 30), self.entry(4, 60, 1)]

        self.assertEqual([[self.ts(0), 7], [self.ts(1), 4]], self.value_list(entries, 'max'))

    def test_two_step_concentration_works_on_the_result_of_the_first_step(self):
        entries = [self.entry(0, 30), self.entry(30, 30, 0, 30), self.entry(6, 60, 1)]

        # first value per hour: 0 and 6, their average 3 (not 12, the average of all values)
        self.assertEqual([[self.ts(), 3.0]], self.value_list(entries, 'first_hour_avg_day'))
