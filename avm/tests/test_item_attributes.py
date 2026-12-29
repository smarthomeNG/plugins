"""Consistency of item_attributes_master.py, item_attributes.py and the structs in plugin.yaml."""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import ruamel.yaml

import lib.config
import lib.item.structs
import lib.shyaml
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
        self.assertEqual(item_attributes.SMARTHOME_ATTRIBUTES, master.get_attrs(['smarthome']))

    def test_api_of_smarthome_attributes(self):
        for avm_data_type, properties in master.AVM_DATA_TYPES['smarthome'].items():
            with self.subTest(avm_data_type=avm_data_type):
                self.assertIn(properties['api'], (['AHA'], ['REST'], ['AHA', 'REST']))
                self.assertEqual(
                    avm_data_type in item_attributes.SMARTHOME_REST_ATTRIBUTES, 'REST' in properties['api']
                )
                self.assertEqual(
                    avm_data_type in item_attributes.SMARTHOME_REST_ONLY_ATTRIBUTES, properties['api'] == ['REST']
                )


if __name__ == '__main__':
    unittest.main()


class TestDeprecatedStructNames(unittest.TestCase):
    """The structs aha_* have to give the same items as the structs smarthome_*"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

        self.definitions = lib.shyaml.yaml_load(master.FILENAME_PLUGIN, ordered=True)['item_structs']
        smarthome = mock.Mock()
        smarthome.get_config_dir.return_value = self.directory
        # these attributes belong to the class and would keep their content for the next test
        with mock.patch.multiple(
            lib.item.structs.Structs, _struct_definitions=type(self.definitions)(), _finalized_structs=[]
        ):
            structs = lib.item.structs.Structs(smarthome)
            structs.logger = mock.Mock()  # log levels of SmartHomeNG are not defined in tests
            for name, struct in self.definitions.items():
                structs.add_struct_definition('avm', name, struct, 'plugins')
            structs.load_struct_definitions()
            self.structs = structs._struct_definitions

    def get_items(self, struct, instance):
        filename = os.path.join(self.directory, 'items.yaml')
        with open(filename, 'w', encoding='utf-8') as file:
            file.write(f'device:\n    struct: avm.{struct}\n')
            if instance:
                file.write(f'    instance: {instance}\n')
        items = lib.config.parse_yaml(filename, None, parseitems=True, struct_dict=self.structs)['device']
        items.pop('struct', None)
        return items

    def test_names_are_complete(self):
        names = {prefix: set() for prefix in ('aha', 'smarthome')}
        for name in self.definitions:
            prefix, _, suffix = name.partition('_')
            if prefix in names:
                names[prefix].add(suffix)
        self.assertEqual(len(names['aha']), 12)
        self.assertEqual(names['aha'], names['smarthome'])

    def test_same_items(self):
        for name in [name for name in self.definitions if name.startswith('aha_')]:
            for instance in ('', 'fritzbox_1'):
                with self.subTest(struct=name, instance=instance):
                    items = self.get_items(name, instance)
                    self.assertTrue(list(struct_items({'device': items})))
                    self.assertEqual(items, self.get_items(name.replace('aha_', 'smarthome_', 1), instance))
