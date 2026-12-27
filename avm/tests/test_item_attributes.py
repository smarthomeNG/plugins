"""Consistency of item_attributes_master.py, item_attributes.py and the structs in plugin.yaml."""

import contextlib
import io
import unittest
from unittest import mock

import ruamel.yaml

from plugins.avm import item_attributes
from plugins.avm import item_attributes_master as master


def struct_items(node):
    """Yield data type and item type of all items in structs"""
    for value in node.values():
        if isinstance(value, dict):
            for attribute in value:
                if attribute.split('@')[0] == master.ATTRIBUTE:
                    yield value[attribute], value.get('type')
            yield from struct_items(value)


class TestItemAttributes(unittest.TestCase):
    def setUp(self):
        with open(master.FILENAME_PLUGIN, encoding='utf-8') as file:
            self.metadata = ruamel.yaml.YAML(typ='safe').load(file)

    def test_struct_check_accepts_plugin_yaml(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(master.check_plugin_yaml_structs())

    def test_struct_check_finds_invalid_data_type(self):
        content = 'item_structs:\n    alarm:\n        state:\n            avm_data_type@instance: alert\n'
        with (
            mock.patch.object(master, 'open', mock.mock_open(read_data=content), create=True),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertFalse(master.check_plugin_yaml_structs())
        self.assertIn('alert not a valid value', output.getvalue())

    def test_struct_item_types_match_master(self):
        items = list(struct_items(self.metadata['item_structs']))
        self.assertTrue(items)
        for data_type, item_type in items:
            types = {attrs[data_type]['type'] for attrs in master.AVM_DATA_TYPES.values() if data_type in attrs}
            with self.subTest(data_type=data_type):
                self.assertEqual({item_type}, types)

    def test_generated_lists_are_up_to_date(self):
        valid_list = self.metadata['item_attributes'][master.ATTRIBUTE]['valid_list']
        self.assertEqual(valid_list, master.get_attrs())
        self.assertEqual(item_attributes.TR064_ATTRIBUTES, master.get_attrs(['tr064']))
        self.assertEqual(item_attributes.AHA_ATTRIBUTES, master.get_attrs(['aha']))


if __name__ == '__main__':
    unittest.main()
