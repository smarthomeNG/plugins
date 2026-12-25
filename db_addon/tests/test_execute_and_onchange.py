#!/usr/bin/env python3
"""db_addon's handle_onchange, execute_items, admin items and the pickle it writes."""

import os
import tempfile
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestHandleOnchange(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def onchange(self, value, cached):
        """The item mock after a change to *value* of a day maximum which is *cached* so far."""
        database_item = get_item(self, 'main.num')
        config = {
            'cat': 'wertehistorie',
            'sub_cat': 'onchange',
            'database_item': database_item,
            'query_params': {'timeframe': 'day', 'func': 'max'},
        }
        self.addon.current_values['day'] = {database_item: {'max': cached}}
        item = mock.MagicMock()
        with (
            mock.patch.object(self.addon, 'get_item_config', return_value=config),
            mock.patch.object(self.addon, 'get_item_list', return_value=[item]),
        ):
            self.addon.handle_onchange(database_item, value)
        return item

    def test_item_gets_a_new_maximum(self):
        item = self.onchange(12.0, 10.0)
        item.assert_called_once_with(12.0, self.addon.get_fullname())

    def test_item_is_left_alone_without_a_new_maximum(self):
        item = self.onchange(8.0, 10.0)
        item.assert_not_called()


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


class TestSavePickle(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def test_data_is_written_and_read_back(self):
        self.addon.data_storage_path = os.path.join(self.directory, 'sub', 'data.pkl')
        self.addon._save_pickle({'a': 1})
        self.assertEqual({'a': 1}, self.addon._read_pickle())

    def test_directory_which_cannot_be_created_is_not_an_error(self):
        blocker = os.path.join(self.directory, 'file')
        with open(blocker, 'w') as f:
            f.write('x')
        self.addon.data_storage_path = os.path.join(blocker, 'data.pkl')
        self.addon._save_pickle({'a': 1})
        self.assertFalse(os.path.exists(self.addon.data_storage_path))
