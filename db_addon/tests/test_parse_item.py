#!/usr/bin/env python3
"""db_addon's parse_item: the query parameters and value filters it derives from the item attributes."""

from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon import ITEM_ATTRIBUTES
from plugins.db_addon.tests.base import addon_for, get_item


class TestParseItem(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def parsed(self, path, fct, **conf) -> dict:
        """Item config after parse_item of *path* with db_addon_fct *fct* on main.num, empty if ignored."""
        item = get_item(self, path)
        item.conf.update({'db_addon_fct': fct, 'db_addon_database_item': 'main.num', **conf})
        if item.conf['db_addon_database_item'] is None:
            del item.conf['db_addon_database_item']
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

    def test_optimized_value_filter_keeps_the_strictest_bounds(self):
        for path, given, optimized in (
            ('main.str', ['< 100', '< 50', '> 0', '>= 5'], ['>= 5', '< 50']),
            ('main.bool', ['<= 50', '< 50', '>= 0', '> 0'], ['> 0', '< 50']),
            ('main.nodb', ['> 0', '!= 0', '!= 10', '!= 10', '!= 60', '< 50'], ['> 0', '< 50', '!= 10']),
        ):
            with self.subTest(given=given):
                config = self.parsed(path, 'minmax_heute_max', db_addon_ignore_value_list=given)
                self.assertEqual(optimized, config['query_params']['ignore_value_list'])

    def test_item_without_database_item_is_ignored(self):
        # neither main.nodb nor its parent main has a database attribute
        self.assertEqual({}, self.parsed('main.nodb', 'minmax_heute_max', db_addon_database_item=None))

    def test_value_filter_attribute_is_not_changed(self):
        given = ['> 0']

        config = self.parsed('main.str', 'minmax_heute_max', db_addon_ignore_value_list=given, db_addon_ignore_value=5)

        self.assertEqual(['> 0'], given)
        self.assertEqual(['> 0', '!= 5'], config['query_params']['ignore_value_list'])

    def test_unknown_function_warning_names_item_and_function(self):
        # in the valid_list of plugin.yaml, so the core lets it pass, but not a function of the plugin
        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            config = self.parsed('main.str', 'minmax_last')

        self.assertEqual({}, config)
        self.assertIn("Item 'main.str' with db_addon_fct='minmax_last' ignored", '\n'.join(logs.output))

    def test_an_item_added_while_the_plugin_runs_is_updated_on_change(self):
        self.addon.alive = True  # run() is done, it will not see the item
        source = get_item(self, 'main.num')

        config = self.parsed('main.str', 'minmax_heute_max')
        self.addon.update_item(source, caller='test')

        self.assertIs(source, config['database_item'])
        self.assertEqual([source], [entry[0] for entry in self.addon.update_item_delay_deque])

    def test_an_item_added_while_the_plugin_runs_needs_an_existing_database_item(self):
        self.addon.alive = True

        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            config = self.parsed('main.str', 'minmax_heute_max', db_addon_database_item='main.gone')

        self.assertEqual({}, config)
        self.assertTrue(self.addon.alive)
        self.assertIn("'main.gone' not found", '\n'.join(logs.output))

    def test_invalid_func_warning_names_the_func(self):
        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            config = self.parsed('main.str', 'db_request', db_addon_params='func=median, timeframe=day')

        self.assertEqual({}, config)
        self.assertIn("Parameter 'func'=median of item", '\n'.join(logs.output))

    def test_year_current_keeps_the_other_parameters(self):
        config = self.parsed(
            'main.str', 'wachstumsgradtage', db_addon_params='year=current, threshold=5, variant=1, result=month'
        )

        self.assertEqual(
            {'year': 'current', 'threshold': 5, 'variant': 1, 'result': 'month'},
            {k: v for k, v in config['query_params'].items() if k != 'ignore_value_list'},
        )

    def test_unparsable_params_ignore_the_item(self):
        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            config = self.parsed('main.str', 'wachstumsgradtage', db_addon_params='year=letztes, threshold=5')

        self.assertEqual({}, config)
        self.assertIn("db_addon_params='year=letztes, threshold=5' could not be parsed", '\n'.join(logs.output))

    def test_invalid_variant_ignores_the_item(self):
        with self.assertLogs(self.addon.logger, 'WARNING') as logs:
            config = self.parsed('main.str', 'wachstumsgradtage', db_addon_params='variant=modifiziert')

        self.assertEqual({}, config)
        self.assertIn("Parameter 'variant'=modifiziert of item", '\n'.join(logs.output))

    def test_missing_parameter_warning_names_the_missing_parameter(self):
        # an attribute of sub_cat 'onchange' whose timeframe does not translate
        unknown_timeframe = dict(ITEM_ATTRIBUTES['db_addon_fct']['verbrauch_heute'])
        with (
            mock.patch.dict(ITEM_ATTRIBUTES['db_addon_fct'], {'verbrauch_gestern': unknown_timeframe}),
            self.assertLogs(self.addon.logger, 'WARNING') as logs,
        ):
            config = self.parsed('main.str', 'verbrauch_gestern')

        self.assertEqual({}, config)
        self.assertIn('Missing mandatory parameters for verbrauch_gestern', '\n'.join(logs.output))
        self.assertIn(': timeframe', '\n'.join(logs.output))
