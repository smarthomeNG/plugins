#!/usr/bin/env python3
"""The values plugin.yaml allows for db_addon's item attributes against those the plugin knows."""

import os
import unittest

from lib import shyaml
from plugins.db_addon import ITEM_ATTRIBUTES

PLUGIN_YAML = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'plugin.yaml')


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
