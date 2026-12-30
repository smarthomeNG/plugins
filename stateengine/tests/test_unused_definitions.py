#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Definitions at the rules item that no state uses are found, whatever value the rules item has."""

import tempfile
import unittest
from unittest import mock

from tests.mock.core import MockSmartHome
from tests.sdp_harness import load_plugin

ITEMS = """
room:
    brightness:
        type: num
    presence:
        type: bool
    light:
        type: num
    automatic:
        rules:
            se_plugin: active
            se_item_brightness: room.brightness
            se_item_presence: room.presence
            se_item_light: room.light
            se_item_forgotten: room.brightness
"""
STATE_WITH_CONDITIONS = """
            dark:
                enter:
                    se_max_brightness: 100
                    se_value_presence: True
                on_enter:
                    se_set_light: 80
"""
STATE_WITHOUT_CONDITIONS = """
            standard:
                on_enter:
                    se_set_light: 0
"""


class TestUnusedDefinitions(unittest.TestCase):
    def setUp(self):
        sky = mock.MagicMock()
        sky.pos.return_value = (1.0, 0.5)
        for name in ('sun', 'moon'):
            patcher = mock.patch.object(MockSmartHome, name, sky, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def unused(self, states: str) -> set[str]:
        """Names of the definitions that the plugin finds unused."""
        with tempfile.TemporaryDirectory() as tmp:
            rig = load_plugin(tmp, 'plugins.stateengine', 'StateEngine', ITEMS + states)
            rig.plugin.run()
            try:
                (abitem,) = rig.plugin.abitems.values()
                return set(abitem._SeItem__unused_attributes)
            finally:
                rig.plugin.stop()

    def test_only_the_unused_definition_is_found(self):
        self.assertEqual({'forgotten'}, self.unused(STATE_WITH_CONDITIONS + STATE_WITHOUT_CONDITIONS))

    def test_order_of_states_does_not_matter(self):
        self.assertEqual({'forgotten'}, self.unused(STATE_WITHOUT_CONDITIONS + STATE_WITH_CONDITIONS))


if __name__ == '__main__':
    unittest.main(verbosity=2)
