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

    def test_fetch_log_with_count_queries_count_timeframes_back_from_end(self):
        self.assertEqual(RESULT, self.addon.fetch_log('max', 'main.num', 'day', count=5))
        self.assertEqual((5, 0), (self.query.call_args.kwargs['start'], self.query.call_args.kwargs['end']))
