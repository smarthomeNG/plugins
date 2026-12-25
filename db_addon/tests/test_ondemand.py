#!/usr/bin/env python3
"""db_addon's handle_ondemand: which calculation an item's category leads to, and the value it gets."""

from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item

SERIES = [[1_700_000_000_000, 1.5], [1_700_086_400_000, 2.5]]


class TestHandleOndemand(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def ondemand(self, fct, cat, sub_cat, query_params=None, **patches):
        """Value handle_ondemand sets for an item of *cat*/*sub_cat*, None if it sets none."""
        config = {
            'db_addon_fct': fct,
            'cat': cat,
            'sub_cat': sub_cat,
            'database_item': get_item(self, 'main.num'),
            'query_params': query_params or {'timeframe': 'day', 'start': 1, 'end': 0},
        }
        with (
            mock.patch.object(self.addon, 'get_item_config', return_value=config),
            mock.patch.multiple(self.addon, **patches),
        ):
            self.addon.handle_ondemand(mock.MagicMock())
        return config.get('value')

    def test_query_series_items_get_the_whole_series(self):
        for fct, sub_cat in (
            ('serie_minmax_monat_min_15m', 'minmax'),
            ('serie_tagesmittelwert_0d', 'mittel_d'),
            ('serie_tagesmittelwert_stunde_0d', 'mittel_h'),
        ):
            with self.subTest(sub_cat=sub_cat):
                value = self.ondemand(fct, 'serie', sub_cat, _query_item=mock.Mock(return_value=SERIES))
                self.assertEqual(SERIES, value)

    def test_value_list_items_get_their_timestamps_in_milliseconds(self):
        value_list = [[timestamp // 1000, value] for timestamp, value in SERIES]  # calculated in seconds
        for fct, cat, sub_cat in (
            ('serie_tagesmittelwert_stunde_30_0d', 'serie', 'mittel_h1'),
            ('serie_tagesmittelwert_tag_stunde_30d', 'serie', 'mittel_d_h'),
            ('tagesmittelwert', 'tagesmittel', 'complex'),
            ('tagesmitteltemperatur', 'tagesmittel', 'complex'),
        ):
            with self.subTest(fct=fct):
                value = self.ondemand(fct, cat, sub_cat, _prepare_value_list=mock.Mock(return_value=value_list))
                self.assertEqual(SERIES, value)

    def test_value_list_item_keeps_its_value_without_data(self):
        for cat, sub_cat in (('serie', 'mittel_h1'), ('tagesmittel', 'complex')):
            with self.subTest(sub_cat=sub_cat):
                value = self.ondemand('', cat, sub_cat, _prepare_value_list=mock.Mock(return_value=None))
                self.assertIsNone(value)

    def test_query_series_item_without_data_gets_an_empty_series(self):
        value = self.ondemand(
            'serie_minmax_monat_min_15m', 'serie', 'minmax', _query_item=mock.Mock(return_value=[[0, 0]])
        )
        self.assertEqual([], value)

    def test_query_series_item_keeps_its_value_on_query_error(self):
        value = self.ondemand(
            'serie_minmax_monat_min_15m', 'serie', 'minmax', _query_item=mock.Mock(return_value=[[None, None]])
        )
        self.assertIsNone(value)
