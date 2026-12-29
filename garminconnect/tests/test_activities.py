from threading import RLock

from plugins.garminconnect.__init__ import GarminConnect
from tests.plugin_contract import base, with_yaml


class TestGarminConnectContract(base.BasePluginContractTest, with_yaml.YamlPluginContractTest):
    """Validate the Garmin plugin's lifecycle, item registry, and metadata contracts."""

    PLUGIN_CLASS = GarminConnect
    PLUGIN_INIT_PARAMS = {
        'email': 'test@example.com',
        'password': 'test',
        'is_cn': False,
        'cycle': 3600,
        'database_plugin': 'database',
    }
    ITEM_ATTR_SETS = [{'garmin': 'total_steps'}, {'garmin': 'activities'}]


class _Shtime:
    def now(self):
        from datetime import datetime

        return datetime(2026, 12, 29)


class _Api:
    def get_activities(self, start, limit):
        if start != 0:
            return []
        return [
            {
                'activityId': 1,
                'activityName': 'Running',
                'startTimeLocal': '2026-12-29T07:30:00',
                'distance': 5000,
                'calories': 400,
                'duration': 1800,
                'steps': 6500,
            },
            {
                'activityId': 2,
                'activityName': 'Walking',
                'startTimeLocal': '2026-12-29T18:00:00',
                'distance': 2000,
                'calories': 150,
                'duration': 1200,
                'steps': 2500,
            },
        ]


def test_get_activities_sums_all_current_day_activities():
    plugin = object.__new__(GarminConnect)
    plugin._shtime = _Shtime()
    plugin._api_lock = RLock()
    plugin.login = lambda: _Api()

    result = plugin.get_activities()

    assert result['date'] == '2026-12-29'
    assert len(result['activities']) == 2
    assert result['totals'] == {'count': 2, 'distance': 7000, 'calories': 550, 'duration': 3000, 'steps': 9000}
