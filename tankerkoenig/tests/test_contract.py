import unittest

from plugins.tankerkoenig import TankerKoenig
from tests.pause_item_contract import PauseItemContract
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestTankerkoenigContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = TankerKoenig
    PLUGIN_INIT_PARAMS = {
        'apikey': 'key',
        'price_update_cycle': 900,
        'details_update_cycle': 'weekly',
        'pause_item': '',
    }
    ITEM_ATTR_SETS = [
        {'tankerkoenig_id': '24a381e3-0d72-416d-bfd8-b2f65f6e5802', 'tankerkoenig_attr': 'E10'},
        {'tankerkoenig_admin': 'update'},
    ]


class TestTankerkoenigPauseItem(PauseItemContract, unittest.TestCase):
    CLASS_PATH = 'plugins.tankerkoenig'
    CLASS_NAME = 'TankerKoenig'
    PARAMS = {'apikey': 'key'}
