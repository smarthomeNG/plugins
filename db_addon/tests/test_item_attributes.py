#!/usr/bin/env python3
"""The values plugin.yaml allows for db_addon's item attributes against those the plugin knows."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from lib import shyaml
from plugins.db_addon import ITEM_ATTRIBUTES, item_attributes_master

PLUGIN_DIR = os.path.dirname(os.path.dirname(__file__))
PLUGIN_YAML = os.path.join(PLUGIN_DIR, 'plugin.yaml')


class TestValidLists(unittest.TestCase):
    """The core replaces a value which is not in the valid_list by the first one of the list."""

    def setUp(self):
        self.declared = (shyaml.yaml_load(PLUGIN_YAML) or {})['item_attributes']

    def test_valid_list_has_the_values_of_item_attributes_master(self):
        for attribute, values in ITEM_ATTRIBUTES.items():
            with self.subTest(attribute=attribute):
                self.assertEqual(list(values), list(self.declared[attribute]['valid_list']))

    def test_lists_parallel_to_the_valid_list_have_its_length(self):
        for attribute in ITEM_ATTRIBUTES:
            for name in ('valid_list_description', 'valid_list_item_type', 'valid_list_calculation'):
                with self.subTest(attribute=attribute, name=name):
                    declared = self.declared[attribute]
                    self.assertEqual(len(declared['valid_list']), len(declared[name]))


class TestUserDoc(unittest.TestCase):
    def test_the_attribute_chapter_is_the_one_item_attributes_master_writes(self):
        user_doc = os.path.join(PLUGIN_DIR, 'user_doc.rst')
        with tempfile.TemporaryDirectory() as directory, mock.patch('builtins.print'):
            copy = shutil.copy(user_doc, directory)
            item_attributes_master.update_user_doc(copy)
            with open(user_doc, encoding='utf-8') as expected, open(copy, encoding='utf-8') as written:
                self.assertEqual(expected.read().splitlines(), written.read().splitlines())
