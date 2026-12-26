#!/usr/bin/env python3
"""db_addon's web interface: what its page and data updates show, and what its cache button forgets."""

import datetime
import json
import pathlib
import re
import unittest
from unittest import mock

import jinja2

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon import webif
from plugins.db_addon.tests.base import addon_for, get_item

# the parts of the framework's page which the plugin's template fills
BASE_PAGE = ''.join(
    f'{{% block {block} %}}{{% endblock %}}'
    for block in ('pluginscripts', 'headtable', 'buttons', 'bodytab1', 'bodytab2')
)


class TestWebInterface(unittest.TestCase):
    def setUp(self):
        templates = pathlib.Path(webif.__file__).parent / 'templates'
        loader = jinja2.ChoiceLoader(
            [jinja2.DictLoader({'base_plugin.html': BASE_PAGE}), jinja2.FileSystemLoader(templates)]
        )
        env = jinja2.Environment(loader=loader)
        env.globals['_'] = lambda text: text

        self.item = mock.MagicMock()
        self.item._path = self.item.property.path = 'strom.verbrauch'
        self.item.property.last_update = self.item.property.last_change = datetime.datetime(2026, 1, 5, 10)

        self.plugin = mock.MagicMock()
        self.plugin.log_level = 10
        self.plugin.suspended = False
        self.plugin.active_queue_item = '-'
        self.plugin.queue_backlog.return_value = 3
        self.plugin._db._params = {}
        self.plugin.get_item_list.return_value = [self.item]
        self.plugin.get_item_config.return_value = {
            'db_addon_fct': 'verbrauch_heute',
            'cycle': None,
            'on': 'change',
            'startup': False,
            'suspended': False,
        }

        self.webif = webif.WebInterface.__new__(webif.WebInterface)
        self.webif.plugin, self.webif.logger, self.webif.tplenv = self.plugin, mock.MagicMock(), env

    def shown(self, value):
        """What the data update gives the item table for an item holding *value*."""
        self.item.property.value = value
        data = self.webif.get_data_html()
        assert data is not None
        return json.loads(data)['items']['strom.verbrauch']['value']

    def test_numbers_are_shown_with_two_decimals_and_other_values_as_text(self):
        for value, shown in (
            (12.7, '12.7'),
            (0.05, '0.05'),
            (-3.456, '-3.46'),
            (13.0, '13'),
            (7, '7'),
            (True, 'True'),
            ('2026-01-05 10:00:00', '2026-01-05 10:00:00'),
            ([[1767222000000, 4.2]], '[[1767222000000, 4.2]]'),
        ):
            with self.subTest(value=value):
                self.assertEqual(shown, self.shown(value))

    def test_a_long_value_is_cut_off(self):
        self.assertEqual('x' * 37 + ' ...', self.shown('x' * 41))

    def test_no_password_of_the_database_connection_is_shown(self):
        self.plugin._db._params = {
            'host': 'dbhost',
            'passwd': 'secret-a',
            'password': 'secret-b',
            'dsn': 'password=secret-c',
        }

        page = self.webif.index()

        self.assertIn('dbhost', page)
        self.assertNotIn('secret', page)

    def header_rows(self, *parameters):
        """Names in the three columns of each row of the header table for a connection with *parameters*."""
        self.plugin._db._params = dict.fromkeys(parameters, 60)
        table = self.webif.index().split('</table>')[0]
        rows = []
        for row in re.findall(r'<tr>(.*?)</tr>', table, re.DOTALL):
            names = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)[0::2]
            rows.append([re.sub(r'<.*?>', '', name).strip() for name in names])
        return rows[1:-1]  # without the rows before and after the connection

    def test_connection_parameters_stand_three_per_row_and_the_timeouts_apart(self):
        # in the order pymysql's parameters get through lib.db
        rows = self.header_rows(
            'host', 'user', 'passwd', 'db', 'port', 'connect_timeout', 'read_timeout', 'write_timeout'
        )

        self.assertEqual(
            [['host', 'user', 'passwd'], ['db', 'port', 'connect_timeout'], ['', 'read_timeout', 'write_timeout']], rows
        )

    def test_a_connection_without_timeouts_has_no_row_for_them(self):
        self.assertEqual([['database', 'check_same_thread', '']], self.header_rows('database', 'check_same_thread'))

    def test_the_maintenance_table_is_set_up_at_every_log_level(self):
        # the framework's style sheet hides the table until DataTable() has set it up
        for level in (10, 20):
            with self.subTest(log_level=level):
                self.plugin.log_level = level
                page = self.webif.index()

                self.assertIn('<table id="mtable2"', page)
                self.assertIn("$('#mtable2').DataTable(", page)

    def test_the_length_of_the_queue_is_shown(self):
        self.assertRegex(self.webif.index(), r'id="queue_length">\s*3 ')

    def test_each_debug_checkbox_switches_its_own_option(self):
        options = ['parse', 'execute', 'ondemand', 'onchange', 'prepare', 'sql']

        boxes = re.findall(r'id="debug_(\w+)" name="debug_\w+" value="(\w+)"', self.webif.index())

        self.assertEqual([(option, option) for option in options], boxes)

    def test_each_debug_checkbox_has_a_label_for_screen_readers(self):
        boxes = re.findall(r'<input type="checkbox" id="debug_.*?>', self.webif.index())

        self.assertEqual(6, len(boxes))
        for box in boxes:
            self.assertRegex(box, r'aria-label="[^"]+"')

    def test_on_change_items_show_this_as_their_update_cycle(self):
        page = self.webif.index()

        self.assertIn('>onchange</td>', page)
        self.assertNotIn('>None</td>', page)


class TestCleanItemCache(TestDatabaseBase):
    def test_the_oldest_entry_of_the_database_item_is_read_again(self):
        addon = addon_for(self, self.plugin())
        item = get_item(self, 'main.maxage')
        item.conf.update({'db_addon_fct': 'general_oldest_value', 'db_addon_database_item': 'main.num'})
        addon.parse_item(item)
        addon._update_database_items()
        source = get_item(self, 'main.num')
        addon.item_cache[source] = {'oldest_log': 1, 'oldest_entry': [(1,)]}

        self.assertTrue(addon._clean_item_cache(item))

        self.assertNotIn(source, addon.item_cache)


if __name__ == '__main__':
    unittest.main()
