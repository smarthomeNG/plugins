from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest
from plugins.openmeteo import OpenMeteo


class TestOpenMeteo(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = OpenMeteo
    PLUGIN_INIT_PARAMS = dict(
        latitude=52.52,
        longitude=13.41,
        cycle=900,
        timezone='auto',
        temperature_unit='celsius',
        wind_speed_unit='kmh',
        lang='de',
        pause_item='',
    )
    ITEM_ATTR_SETS = [{'om_matchstring': 'current/temperature_2m'}, {'om_matchstring': 'daily/0/sunrise'}]
