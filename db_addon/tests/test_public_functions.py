#!/usr/bin/env python3
"""db_addon's public functions for logics, which take the database item by path."""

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

    def test_clean_item_cache_works_on_a_database_item_with_value_0(self):
        self.item(0, 'test')
        self.addon.previous_values['day'] = {self.item: 5}
        with mock.patch.object(self.addon, 'get_item_config', return_value={'database_item': self.item}):
            self.assertTrue(self.addon._clean_item_cache(get_item(self, 'main.str')))
        self.assertEqual({self.item: None}, self.addon.previous_values['day'])

    def test_fetch_log_with_count_queries_count_timeframes_back_from_end(self):
        self.assertEqual(RESULT, self.addon.fetch_log('max', 'main.num', 'day', count=5))
        self.assertEqual((5, 0), (self.query.call_args.kwargs['start'], self.query.call_args.kwargs['end']))
