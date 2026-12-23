"""Pause item handling of the traffic plugin."""

import unittest

from tests.pause_item_contract import PauseItemContract

from .base import PACKAGE
from .test_contract import PARAMS


class TestTrafficPauseItem(PauseItemContract, unittest.TestCase):
    CLASS_PATH = PACKAGE
    CLASS_NAME = 'Traffic'
    PARAMS = {key: value for key, value in PARAMS.items() if key != 'pause_item'}
