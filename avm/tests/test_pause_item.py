"""Pause item handling and restart of the plugin with the items of the core."""

import unittest
from unittest import mock

from tests.pause_item_contract import PauseItemContract


class TestAvmPauseItem(PauseItemContract, unittest.TestCase):
    CLASS_PATH = 'plugins.avm'
    CLASS_NAME = 'AVM'
    PARAMS = {'host': 'fritz.box', 'username': 'user', 'password': 'password'}
    MULTI_INSTANCE = True

    def test_pause_closes_and_resume_establishes_the_connection(self):
        del self.plugin.stop, self.plugin.run
        with mock.patch('plugins.avm.FritzDevice') as device:
            self.pause(True, 'test')
            self.plugin.run()
            device.assert_not_called()

            self.pause(False, 'test')
            device.assert_called_once()
            self.assertTrue(self.plugin.alive)

            self.pause(True, 'test')
            device.return_value.close.assert_called_once_with()
            self.assertFalse(self.plugin.alive)


if __name__ == '__main__':
    unittest.main()
