#!/usr/bin/env python3
"""db_addon's parse_item: the query parameters and value filters it derives from the item attributes."""

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item


class TestParseItem(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def parsed(self, path, fct, **conf) -> dict:
        """Item config after parse_item of *path* with db_addon_fct *fct* on main.num, empty if ignored."""
        item = get_item(self, path)
        item.conf.update({'db_addon_fct': fct, 'db_addon_database_item': 'main.num', **conf})
        self.addon.parse_item(item)
        try:
            return self.addon.get_item_config(item)
        except KeyError:
            return {}

    def test_serie_minmax_item_gets_its_query_parameters(self):
        config = self.parsed('main.str', 'serie_minmax_monat_min_15m')

        self.assertTrue(config)
        self.assertEqual(
            {'func': 'min', 'timeframe': 'month', 'start': 15, 'end': 0, 'group': 'month'}, config['query_params']
        )

    def test_ignore_value_0_is_filtered(self):
        config = self.parsed('main.str', 'minmax_heute_max', db_addon_ignore_value=0)

        self.assertEqual(['!= 0'], config['query_params']['ignore_value_list'])
