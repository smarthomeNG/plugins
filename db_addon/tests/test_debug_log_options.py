#!/usr/bin/env python3
"""db_addon's DebugLogOptions: debug logging per area, all off above log level DEBUG."""

import dataclasses
import unittest

from plugins.db_addon import DebugLogOptions


class TestDebugLogOptions(unittest.TestCase):
    def test_all_areas_are_off_above_debug(self):
        options = DebugLogOptions(20)
        self.assertEqual({}, {f.name: True for f in dataclasses.fields(options) if getattr(options, f.name)})

    def test_all_areas_are_on_at_debug(self):
        options = DebugLogOptions(10)
        self.assertTrue(all(getattr(options, f.name) for f in dataclasses.fields(options)))
