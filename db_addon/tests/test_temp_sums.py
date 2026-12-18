#!/usr/bin/env python3
"""db_addon's temperature sums, on daily values as _prepare_value_list provides them."""

import datetime
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestTempSums(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.items = self.sh.items  # the public functions look the item up by path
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

    def test_wachstumsgradtage_variants(self):
        daily = [[self.ts(2025, 5, 1), 5, 25], [self.ts(2025, 5, 2), 8, 40]]

        # variant 0: (min + max capped at 30) / 2 - threshold; variant 1 raises min to the threshold first
        for variant, expected in ((0, [5.0, 9.0]), (1, [7.5, 10.0])):
            with self.subTest(variant=variant):
                series = self.temp_sum('wachstumsgradtage', daily, threshold=10, variant=variant, result='day')
                self.assertEqual(expected, [value for _, value in series])

    def test_public_gruenlandtemperatursumme_calculates(self):
        daily = [[self.ts(2025, 3, 10), 4], [self.ts(2025, 3, 11), 5]]
        self.item(1, 'test')

        with mock.patch.object(self.addon, '_prepare_value_list', return_value=daily):
            self.assertEqual(9, self.addon.gruenlandtemperatursumme('main.num', year=2025))
