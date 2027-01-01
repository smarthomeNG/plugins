#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Pause item handling of the openmeteo plugin."""

import unittest

from tests.pause_item_contract import PauseItemContract


class TestOpenMeteoPauseItem(PauseItemContract, unittest.TestCase):
    CLASS_PATH = 'plugins.openmeteo'
    CLASS_NAME = 'OpenMeteo'
    PARAMS = {'latitude': 52.52, 'longitude': 13.41}


if __name__ == '__main__':
    unittest.main(verbosity=2)
