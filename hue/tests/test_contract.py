"""Contract tests for the hue plugin."""

from plugins.hue import HUE
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestHue(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = HUE
    PLUGIN_INIT_PARAMS = {
        'hue_ip': ['127.0.0.1'],
        'hue_port': [80],
        'hue_user': ['testuser'],
        'cycle_lamps': 10,
        'cycle_bridges': 60,
        'default_transitionTime': 0.4,
    }
