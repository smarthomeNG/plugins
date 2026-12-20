"""Pause item handling of the snmp plugin."""

import unittest

from plugins.snmp.tests.test_contract import PARAMS
from tests.pause_item_contract import PauseItemContract


class TestSnmpPauseItem(PauseItemContract, unittest.TestCase):
    CLASS_PATH = 'plugins.snmp'
    CLASS_NAME = 'Snmp'
    PARAMS = {key: value for key, value in PARAMS.items() if key != 'pause_item'}
    MULTI_INSTANCE = True
