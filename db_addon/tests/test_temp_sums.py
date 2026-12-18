#!/usr/bin/env python3
"""db_addon's temperature sums, on daily values as _prepare_value_list provides them."""

import datetime
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestTempSums(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.item = get_item(self, 'main.num')

    def ts(self, year, month, day):
        """Timestamp in seconds of the day, as _prepare_value_list gives it."""
        return self.addon._datetime_to_timestamp(datetime.datetime(year, month, day))

    def temp_sum(self, func, daily_values, **params):
        with mock.patch.object(self.addon, '_prepare_value_list', return_value=daily_values):
            return self.addon._handle_temp_sums(func=func, database_item=self.item, year=2025, params=params)

    def test_gruenlandtempsumme_weights_january_and_february(self):
        daily = [[self.ts(2025, 1, 10), 4], [self.ts(2025, 2, 10), 4], [self.ts(2025, 3, 10), 4]]

        # 4 * 0.5 + 4 * 0.75 + 4
        self.assertEqual(9, self.temp_sum('gruenlandtempsumme', daily))
