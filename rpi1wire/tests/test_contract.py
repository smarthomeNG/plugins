#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Contract and pause item tests of the rpi1wire plugin."""

import unittest
from unittest import mock

from plugins.rpi1wire import Rpi1Wire
from tests.pause_item_contract import PauseItemContract
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class OnRaspberryPi:
    """Lets the plugin start on other computers, too."""

    def setUp(self):
        patcher = mock.patch.object(Rpi1Wire, '_is_raspberrypi', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()


class TestRpi1Wire(OnRaspberryPi, BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Rpi1Wire
    PLUGIN_INIT_PARAMS = {'cycle': 120, 'dirname': '/nonexistent', 'pause_item': ''}
    ITEM_ATTR_SETS = [{'rpi1wire_id': '28-0215018970ff'}, {'rpi1wire_sys': 'count'}]


class TestPauseItem(OnRaspberryPi, PauseItemContract, unittest.TestCase):
    CLASS_PATH = 'plugins.rpi1wire'
    CLASS_NAME = 'Rpi1Wire'
