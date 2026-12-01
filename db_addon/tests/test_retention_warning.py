#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Startup warning when native retention of the database plugin drops raw data db_addon needs."""

import unittest

from plugins.db_addon.retention import DbAddonFunction, native_retention_warning


class TestNativeRetentionWarning(unittest.TestCase):
    def test_warns_about_consumption_items_without_aggregate(self):
        functions = [DbAddonFunction('strom.verbrauch_jahr_minus1', 'verbrauch', 'timeframe', False)]
        warning = native_retention_warning(True, functions)
        self.assertIn('strom.verbrauch_jahr_minus1', warning)

    def test_silent_without_native_retention(self):
        functions = [DbAddonFunction('strom.verbrauch_jahr_minus1', 'verbrauch', 'timeframe', False)]
        self.assertIsNone(native_retention_warning(False, functions))

    def test_silent_when_readings_come_from_the_aggregate(self):
        functions = [DbAddonFunction('strom.verbrauch_jahr_minus1', 'verbrauch', 'timeframe', True)]
        self.assertIsNone(native_retention_warning(True, functions))

    def test_only_meter_reading_functions_count(self):
        functions = [
            DbAddonFunction('strom.zaehlerstand_monat_minus1', 'zaehler', 'timeframe', False),
            DbAddonFunction('strom.serie_verbrauch_tag_30d', 'serie', 'verbrauch', False),
            DbAddonFunction('aussen.tagesmitteltemperatur_tag_minus1', 'tagesmittel', 'timeframe', False),
            DbAddonFunction('aussen.serie_minmax_tag_max_30d', 'serie', 'minmax', False),
        ]
        warning = native_retention_warning(True, functions)
        self.assertIn('2 consumption/meter reading item(s)', warning)
        self.assertIn('strom.serie_verbrauch_tag_30d', warning)
        self.assertNotIn('aussen.', warning)

    def test_silent_without_meter_reading_functions(self):
        functions = [DbAddonFunction('aussen.serie_minmax_tag_max_30d', 'serie', 'minmax', False)]
        self.assertIsNone(native_retention_warning(True, functions))


if __name__ == '__main__':
    unittest.main(verbosity=2)
