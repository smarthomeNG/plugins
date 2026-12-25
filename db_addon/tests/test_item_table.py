#!/usr/bin/env python3
"""db_addon's lookup of items in the item table of the database."""

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for


class TestReadItemTable(TestDatabaseBase):
    def setUp(self):
        database = self.plugin()
        self.item_id = self.create_item(database, 'main.num')
        self.addon = addon_for(self, database)

    def test_item_is_found_by_path_and_id(self):
        self.assertEqual(self.item_id, self.addon._read_item_table(item_path='main.num')[0])
        self.assertEqual('main.num', self.addon._read_item_table(item_id=self.item_id)[1])

    def test_item_path_is_passed_as_parameter(self):
        self.assertIsNone(self.addon._read_item_table(item_path="nothing' OR '1'='1"))
