"""
Items receive their values from a readout, however many parts of `dlms_obis_code` are given.
"""

import logging
import os
import unittest

from lib.metadata import Metadata
from tests import common
from tests.mock.core import MockSmartHome

from plugins.dlms import DLMS

READOUT = '/ISk5MT174-0001\r\n\r\n1-1:1.8.1(00051206*kWh)(00000042*kWh)\r\n1-1:2.8.1(00000007*kWh)\r\n!\r\n'


class TestObisCode(unittest.TestCase):
    def setUp(self):
        self.sh = MockSmartHome()
        # registers the item attributes of the plugin, which are checked when the items are created
        Metadata(self.sh, 'dlms', 'plugin', 'plugins.dlms')
        self.sh.with_items_from(common.BASE + '/plugins/dlms/tests/test_items.yaml')

        self.dlms = DLMS.__new__(DLMS)
        self.dlms.logger = logging.getLogger('plugins.dlms')
        self.dlms._set_shortname('dlms')
        self.dlms._set_classname('DLMS')
        self.dlms._set_sh(self.sh)
        self.dlms._set_plugin_dir(os.path.join(common.BASE, 'plugins', 'dlms'))
        self.dlms._parameters = {'serialport': '/dev/null', 'update_cycle': 60, 'update_crontab': '', 'instance': ''}
        self.dlms.__init__(self.sh)
        for item in self.sh.items.return_items():
            self.dlms.parse_item(item)

        self.dlms._update_values(READOUT)

    def value(self, path: str):
        return self.sh.items.return_item(path)()

    def test_single_code_receives_the_first_value(self):
        self.assertEqual('00051206', self.value('single'))

    def test_code_with_index_receives_the_indexed_value(self):
        self.assertEqual('00000042', self.value('code_and_index'))

    def test_code_without_converter_receives_the_unit(self):
        self.assertEqual('kWh', self.value('unit'))

    def test_complete_definition_receives_the_converted_value(self):
        self.assertEqual(51206, self.value('complete'))
