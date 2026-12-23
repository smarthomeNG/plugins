"""Contract tests of the snmp plugin."""

from plugins.snmp import Snmp
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest

PARAMS = {
    'pause_item': '',
    'cycle': 300,
    'snmp_host': '127.0.0.1',
    'snmp_port': 161,
    'snmp_version': '2c',
    'snmp_community': 'public',
    'snmp_timeout': 1,
    'snmp_retries': 0,
    'snmp_max_oids': 10,
}


class TestSnmpContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Snmp
    PLUGIN_INIT_PARAMS = PARAMS
    ITEM_ATTR_SETS = [
        {'snmp_oid': '1.3.6.1.2.1.1.1.0', 'snmp_prop': 'string'},
        {'snmp_oid': '1.3.6.1.2.1.1.3.0'},
        {'snmp_oid': '1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5.8.0', 'snmp_prop': 'brother', 'snmp_brother_code': '6f'},
        {'snmp_status': 'reachable'},
    ]
