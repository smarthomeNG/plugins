"""Contract tests of the traffic plugin."""

from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest

from .. import Traffic

PARAMS = {'pause_item': '', 'apikey': 'test-key', 'language': 'de', 'timeout': 10}


class TestTrafficContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Traffic
    PLUGIN_INIT_PARAMS = PARAMS
    ITEM_ATTR_SETS = [
        {'traffic_destination': 'Berlin'},
        {'traffic_destination': 'Berlin', 'traffic_value': 'travel_time'},
        {'traffic_destination': 'Berlin', 'traffic_value': 'update'},
    ]
