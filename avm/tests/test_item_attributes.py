"""Consistency of item_attributes_master.py and plugin.yaml."""

import os
import tempfile
import unittest
from unittest import mock

import lib.config
import lib.item.structs
import lib.shyaml
import ruamel.yaml

from plugins.avm import (
    ATTRIBUTES,
    SMARTHOME_ATTRIBUTES,
    SMARTHOME_REST_ATTRIBUTES,
    SMARTHOME_REST_ONLY_ATTRIBUTES,
    update_plugin_yaml,
)
from plugins.avm.item_attributes_master import AVM_DATA_TYPES


def struct_items(node):
    """Yield data type and item type of all items in structs"""
    for value in node.values():
        if isinstance(value, dict):
            for attribute in value:
                if attribute.split('@')[0] == 'avm_data_type':
                    yield value[attribute], value.get('type')
            yield from struct_items(value)


class TestItemAttributes(unittest.TestCase):
    def setUp(self):
        with open(update_plugin_yaml.PLUGIN_YAML, encoding='utf-8') as file:
            self.content = file.read()
        self.metadata = ruamel.yaml.YAML(typ='safe').load(self.content)

    def test_plugin_yaml_is_up_to_date(self):
        self.assertTrue(
            update_plugin_yaml.update(self.content) == self.content,
            'plugin.yaml does not match item_attributes_master.py, please run update_plugin_yaml.py',
        )

    def test_comments_are_transferred_to_plugin_yaml(self):
        comments = update_plugin_yaml.get_comments()
        self.assertEqual(comments['statistics_energy_week'], '# since 2.4.0')
        self.assertNotIn('switch_state', comments)
        for name, comment in comments.items():
            with self.subTest(name=name):
                self.assertIn(f'- {name}  {comment}\n', self.content)

    def test_plugin_yaml_contains_all_values_and_descriptions(self):
        definition = self.metadata['item_attributes']['avm_data_type']
        self.assertEqual(definition['valid_list'], list(ATTRIBUTES))
        self.assertEqual(
            definition['valid_list_description'],
            [update_plugin_yaml.get_description(attribute) for attribute in ATTRIBUTES.values()],
        )

    def test_update_changes_just_the_lists(self):
        begin, end = update_plugin_yaml.BEGIN, update_plugin_yaml.END
        self.assertEqual(update_plugin_yaml.update(f'a\n{begin}old\n{end}b\n').splitlines()[0], 'a')
        self.assertTrue(update_plugin_yaml.update(f'a\n{begin}old\n{end}b\n').endswith(f'{end}b\n'))
        for content in ('a\n', begin, begin + end + begin + end):
            with self.subTest(content=content), self.assertRaises(ValueError):
                update_plugin_yaml.update(content)

    def test_structs_use_valid_values_and_types(self):
        items = list(struct_items(self.metadata['item_structs']))
        self.assertTrue(items)
        for data_type, item_type in items:
            with self.subTest(data_type=data_type):
                self.assertIn(data_type, ATTRIBUTES)
                self.assertEqual(item_type, ATTRIBUTES[data_type]['type'])

    def test_names_are_unique(self):
        self.assertEqual(len(ATTRIBUTES), sum(len(attributes) for attributes in AVM_DATA_TYPES.values()))

    def test_properties_are_complete_and_valid(self):
        keys = {
            'interface',
            'group',
            'sub_group',
            'access',
            'type',
            'deprecated',
            'supported_by_repeater',
            'description',
        }
        for interface, attributes in AVM_DATA_TYPES.items():
            for name, attribute in attributes.items():
                with self.subTest(name=name):
                    self.assertEqual(attribute['interface'], interface)
                    self.assertIn(attribute['access'], ('ro', 'wo', 'rw'))
                    self.assertIn(attribute['type'], ('bool', 'num', 'str', 'list', 'dict'))
                    self.assertTrue(attribute['description'])
                    if interface == 'smarthome':
                        self.assertEqual(set(attribute), keys | {'api'})
                        self.assertIn(attribute['api'], (['AHA'], ['REST'], ['AHA', 'REST']))
                    else:
                        self.assertEqual(set(attribute), keys)

    def test_lists_of_interfaces(self):
        for name in SMARTHOME_ATTRIBUTES:
            api = ATTRIBUTES[name]['api']
            with self.subTest(name=name):
                self.assertEqual(name in SMARTHOME_REST_ATTRIBUTES, 'REST' in api)
                self.assertEqual(name in SMARTHOME_REST_ONLY_ATTRIBUTES, api == ['REST'])


class TestDeprecatedStructNames(unittest.TestCase):
    """The structs aha_* have to give the same items as the structs smarthome_*"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

        self.definitions = lib.shyaml.yaml_load(str(update_plugin_yaml.PLUGIN_YAML), ordered=True)['item_structs']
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


if __name__ == '__main__':
    unittest.main()
