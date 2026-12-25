#!/usr/bin/env python3
"""db_addon's execute_items and admin items."""

from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestExecuteItems(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def test_unknown_option_is_refused_with_a_warning(self):
        with mock.patch.object(self.addon.logger, 'warning') as warning:
            self.assertFalse(self.addon.execute_items(option='alle'))
        warning.assert_called_once()
        self.assertIn('alle', warning.call_args.args[0])
        self.assertTrue(self.addon.item_queue.empty())

    def test_known_option_is_accepted(self):
        with mock.patch.object(self.addon.logger, 'warning') as warning:
            self.assertTrue(self.addon.execute_items(option='all'))
        warning.assert_not_called()


class TestAdminItem(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.alive = True

    def test_recalc_all_queues_all_items_and_resets_the_admin_item(self):
        item = mock.MagicMock()
        item.conf = {'db_addon_admin': 'recalc_all'}
        due = get_item(self, 'main.num')
        with mock.patch.object(self.addon, '_all_items', return_value=[due]):
            self.addon.update_item(item, caller='test')
        self.assertIs(due, self.addon.item_queue.get_nowait())
        item.assert_called_once_with(False, self.addon.get_fullname())
