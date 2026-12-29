import logging
from threading import RLock
from unittest.mock import Mock, call

import pytest
from garminconnect import GarminConnectAuthenticationError, GarminConnectConnectionError
from plugins.garminconnect.__init__ import GarminConnect
from tests.plugin_contract import base, with_yaml


class TestGarminConnectContract(base.BasePluginContractTest, with_yaml.YamlPluginContractTest):
    """Validate the Garmin plugin's lifecycle, item registry, and metadata contracts."""

    PLUGIN_CLASS = GarminConnect
    PLUGIN_INIT_PARAMS = {'email': 'test@example.com', 'password': 'test', 'is_cn': False, 'cycle': 3600}
    ITEM_ATTR_SETS = [
        {'garmin': 'total_steps'},
        {'garmin': 'activities'},
        {'garmin': 'lifetime_steps'},
        {'garmin': 'lifetime_activity_distance_sum'},
    ]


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


def test_get_activities_filters_full_pages_before_stopping_at_older_dates():
    first = {'startTimeLocal': '2026-12-29T10:00:00', 'distance': 0, 'duration': 1.5, 'calories': None}
    second = {'startTimeLocal': '2026-12-29T09:00:00', 'distance': 10, 'duration': 'invalid', 'steps': True}
    future = {'startTimeLocal': '2026-12-30T10:00:00'}
    older = {'startTimeLocal': '2026-12-28T10:00:00'}
    api = Mock()
    api.get_activities.side_effect = [
        [first, None, {'startTimeLocal': None}] + [future] * 97,
        [older, second] + [None] * 98,
    ]
    plugin = object.__new__(GarminConnect)
    plugin._shtime = _Shtime()
    plugin._api_lock = RLock()
    plugin.login = Mock(return_value=api)

    result = plugin.get_activities()

    assert result == {
        'date': '2026-12-29',
        'activities': [first, second],
        'totals': {'count': 2, 'distance': 10, 'calories': 0, 'duration': 1.5, 'steps': 1},
    }
    assert api.get_activities.call_args_list == [call(0, 100), call(100, 100)]


@pytest.mark.parametrize(
    ('error_type', 'discard_client'),
    [(GarminConnectAuthenticationError, True), (GarminConnectConnectionError, False), (RuntimeError, False)],
)
def test_get_activities_logs_errors_and_discards_only_expired_clients(error_type, discard_client, caplog):
    api = Mock()
    api.get_activities.side_effect = error_type('failure')
    plugin = object.__new__(GarminConnect)
    plugin._shtime = _Shtime()
    plugin._api_lock = RLock()
    plugin._api = api
    plugin.logger = logging.getLogger(__name__)
    plugin.login = Mock(return_value=api)

    assert plugin.get_activities() is None

    assert (plugin._api is None) is discard_client
    assert 'Error retrieving activities: failure' in caplog.text
