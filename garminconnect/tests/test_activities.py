import logging
from threading import RLock
from unittest.mock import Mock

import pytest
from garminconnect import Garmin, GarminConnectAuthenticationError, GarminConnectConnectionError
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
    def get_activities_by_date(self, start, end):
        assert start == end == '2026-12-29'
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


def test_get_activities_filters_date_results_across_pages(monkeypatch):
    first = {'startTimeLocal': '2026-12-29T10:00:00', 'distance': 0, 'duration': 1.5, 'calories': None}
    second = {'startTimeLocal': '2026-12-29T09:00:00', 'distance': 10, 'duration': 'invalid', 'steps': True}
    future = {'startTimeLocal': '2026-12-30T10:00:00'}
    older = {'startTimeLocal': '2026-12-28T10:00:00'}
    api = Garmin()
    pages = iter([[first, None, {'startTimeLocal': None}] + [future] * 17, [older, second] + [None] * 18, []])
    requests = []

    def fetch(path, *, params):
        requests.append((path, dict(params)))
        return next(pages)

    monkeypatch.setattr(api, 'connectapi', fetch)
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
    assert requests == [
        (
            api.garmin_connect_activities,
            {'startDate': '2026-12-29', 'endDate': '2026-12-29', 'start': str(start), 'limit': '20'},
        )
        for start in (0, 20, 40)
    ]


def test_get_activities_requests_an_old_day_and_handles_empty_results():
    plugin = object.__new__(GarminConnect)
    plugin._shtime = None
    plugin._api_lock = RLock()
    api = Mock()
    api.get_activities_by_date.return_value = []
    plugin.login = Mock(return_value=api)

    assert plugin.get_activities('2001-02-03') == {
        'date': '2001-02-03',
        'activities': [],
        'totals': {'count': 0, 'distance': 0, 'calories': 0, 'duration': 0, 'steps': 0},
    }
    api.get_activities_by_date.assert_called_once_with('2001-02-03', '2001-02-03')


def test_get_activities_rejects_invalid_date_response(caplog):
    plugin = object.__new__(GarminConnect)
    plugin._shtime = _Shtime()
    plugin._api_lock = RLock()
    plugin.logger = logging.getLogger(__name__)
    api = Mock()
    api.get_activities_by_date.return_value = None
    plugin.login = Mock(return_value=api)

    assert plugin.get_activities() is None
    assert 'Invalid Garmin activities response' in caplog.text


@pytest.mark.parametrize(
    ('error_type', 'discard_client'),
    [(GarminConnectAuthenticationError, True), (GarminConnectConnectionError, False), (RuntimeError, False)],
)
def test_get_activities_logs_errors_and_discards_only_expired_clients(error_type, discard_client, caplog):
    api = Mock()
    api.get_activities_by_date.side_effect = error_type('failure')
    plugin = object.__new__(GarminConnect)
    plugin._shtime = _Shtime()
    plugin._api_lock = RLock()
    plugin._api = api
    plugin.logger = logging.getLogger(__name__)
    plugin.login = Mock(return_value=api)

    assert plugin.get_activities() is None

    assert (plugin._api is None) is discard_client
    assert 'Error retrieving activities: failure' in caplog.text
