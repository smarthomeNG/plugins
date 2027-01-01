#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Contract and pause item tests of the rpi_info plugin."""

import unittest
from unittest import mock

from plugins.rpi_info import RPi_Info
from tests.pause_item_contract import PauseItemContract
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class OnRaspberryPi:
    """Lets the plugin start on other computers, too."""

    def setUp(self):
        patcher = mock.patch.object(RPi_Info, '_is_rpi', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()


class TestRPiInfo(OnRaspberryPi, BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = RPi_Info
    PLUGIN_INIT_PARAMS = {'poll_cycle': 120, 'webif_pagelength': 0, 'pause_item': ''}
    ITEM_ATTR_SETS = [{'rpiinfo_func': 'uptime'}, {'rpiinfo_sys': 'update'}]


class TestPauseItem(OnRaspberryPi, PauseItemContract, unittest.TestCase):
    CLASS_PATH = 'plugins.rpi_info'
    CLASS_NAME = 'RPi_Info'
