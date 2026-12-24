"""Contract tests for the dlms plugin."""

from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest

from plugins.dlms import DLMS


class TestDlmsContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = DLMS
    PLUGIN_INIT_PARAMS = {'serialport': '/dev/null'}
