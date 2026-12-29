import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event, RLock
from unittest.mock import Mock

import garminconnect
import plugins.garminconnect as garmin_plugin
from garminconnect import GarminConnectAuthenticationError
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance


def test_concurrent_requests_share_authenticated_client_safely(monkeypatch):
    first_started = Event()
    second_started = Event()
    release_first = Event()
    second_request_started = Event()
    clients = []

    class FakeGarmin:
        def __init__(self, *args, **kwargs):
            self.authenticated = False
            self.login_count = 0
            clients.append(self)

        def login(self):
            self.login_count += 1
            self.authenticated = True

        def get_full_name(self):
            return 'test'

        def get_unit_system(self):
            return 'metric'

        def get_stats(self, date):
            if not self.authenticated:
                raise GarminConnectAuthenticationError('not authenticated')
            first_started.set()
            assert release_first.wait(5)
            return {'totalSteps': 12}

        def get_heart_rates(self, date):
            assert self.authenticated
            second_request_started.set()
            return {'heartRateValues': []}

    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin._username = 'test'
    plugin._password = 'test'
    plugin._is_cn = False
    plugin._api = None
    plugin._api_lock = RLock()
    plugin._shtime = None
    plugin.logger = logging.getLogger(__name__)
    monkeypatch.setattr(garminconnect, 'Garmin', FakeGarmin)
    monkeypatch.setattr(garmin_plugin, 'Garmin', FakeGarmin)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(plugin.get_stats)
        try:
            assert first_started.wait(5)

            def read_heart_rates():
                second_started.set()
                return plugin.get_heart_rates()

            second = executor.submit(read_heart_rates)
            assert second_started.wait(5)
            assert not second_request_started.wait(0.1)
            release_first.set()
            assert first.result(timeout=5) == {'totalSteps': 12}
        finally:
            release_first.set()
        assert second.result(timeout=5) == {'heartRateValues': []}

    assert len(clients) == 1
    assert clients[0].login_count == 1


def test_daily_items_are_not_overwritten_after_authentication_error(caplog):
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin.alive = True
    plugin._shtime = None
    plugin._api_lock = RLock()
    plugin.logger = logging.getLogger(__name__)
    item = Mock()
    plugin._items = {'total_steps': [item]}
    api = Mock()
    api.get_stats.side_effect = GarminConnectAuthenticationError('not authenticated')
    plugin.login = Mock(return_value=api)

    plugin._update_daily_items()

    item.assert_not_called()
    assert 'Error retrieving Garmin daily statistics' in caplog.text


def test_missing_field_in_successful_daily_response_is_zero():
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin.alive = True
    plugin._shtime = None
    plugin._api_lock = RLock()
    plugin.logger = logging.getLogger(__name__)
    plugin.get_fullname = Mock(return_value='garminconnect')
    item = Mock()
    plugin._items = {'total_steps': [item]}
    plugin.get_stats = Mock(return_value={})

    plugin._update_daily_items()

    item.assert_called_once_with(0, 'garminconnect')


def test_expired_session_is_discarded_and_next_request_logs_in(monkeypatch):
    clients = []

    class FakeGarmin:
        def __init__(self, *args, **kwargs):
            self.expired = not clients
            clients.append(self)

        def login(self):
            pass

        def get_full_name(self):
            return 'test'

        def get_unit_system(self):
            return 'metric'

        def get_stats(self, date):
            if self.expired:
                raise GarminConnectAuthenticationError('expired')
            return {'totalSteps': 12}

    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin._username = 'test'
    plugin._password = 'test'
    plugin._is_cn = False
    plugin._api = None
    plugin._api_lock = RLock()
    plugin._shtime = None
    plugin.logger = logging.getLogger(__name__)
    monkeypatch.setattr(garmin_plugin, 'Garmin', FakeGarmin)

    assert plugin.get_stats() is None
    assert plugin.get_stats() == {'totalSteps': 12}
    assert len(clients) == 2


def test_moderate_intensity_minutes_update_item_in_seconds():
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin.alive = True
    plugin._shtime = None
    plugin.logger = logging.getLogger(__name__)
    plugin.get_fullname = Mock(return_value='garminconnect')
    item = Mock()
    plugin._items = {'moderately_active_seconds': [item]}
    plugin.get_stats = Mock(return_value={'moderateIntensityMinutes': 23})

    plugin._update_daily_items()

    item.assert_called_once_with(1380, 'garminconnect')
    assert plugin._moderately_active_seconds({'moderatelyActiveSeconds': 0, 'moderateIntensityMinutes': 23}) == 0
    assert plugin._moderately_active_seconds({}) is None


def test_lifetime_items_use_one_request_and_preserve_unavailable_values():
    sh = MockSmartHome()
    plugin = make_plugin_instance(
        garmin_plugin.GarminConnect, sh, {'email': 'test', 'password': 'test', 'is_cn': False, 'cycle': 3600}
    )
    plugin.logger = Mock()
    items = {}
    for field in ('lifetime_distance_meters', 'lifetime_kilocalories', 'lifetime_steps', 'lifetime_active_days'):
        item = sh.items.create_item(f'garmin_test_{field}', {'type': 'num', 'garmin': field}, persist=False)
        item(42)
        assert plugin.parse_item(item) is not None
        items[field] = item
    plugin.alive = True
    api = Mock()
    api.get_lifetime_totals.side_effect = [
        {'totalDistance': 1234.5, 'totalCalories': 321, 'totalSteps': 0, 'totalActiveDays': 13},
        {'totalDistance': 0, 'totalCalories': True, 'totalSteps': float('nan')},
    ]
    plugin.login = Mock(return_value=api)
    plugin.get_stats = Mock()

    plugin._update_daily_items()
    plugin.get_stats.assert_not_called()
    plugin._update_lifetime_items()
    assert [items[field]() for field in items] == [1234.5, 321, 0, 13]
    plugin._update_lifetime_items()
    assert [items[field]() for field in items] == [0, 321, 0, 13]
    assert api.get_lifetime_totals.call_count == 2
    plugin.logger.warning.assert_any_call('Missing or invalid Garmin lifetime value: %s', 'totalCalories')
    plugin.logger.warning.assert_any_call('Missing or invalid Garmin lifetime value: %s', 'totalSteps')


def test_lifetime_authentication_failure_does_not_update_items(caplog):
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin.alive = True
    plugin._api_lock = RLock()
    plugin.logger = logging.getLogger(__name__)
    item = Mock()
    plugin._items = {'lifetime_steps': [item]}
    api = Mock()
    api.get_lifetime_totals.side_effect = GarminConnectAuthenticationError('expired')
    plugin._api = api
    plugin.login = Mock(return_value=api)

    plugin._update_lifetime_items()

    item.assert_not_called()
    assert plugin._api is None
    assert 'Error retrieving Garmin lifetime totals' in caplog.text


def test_invalid_lifetime_response_does_not_update_items(caplog):
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin.alive = True
    plugin._api_lock = RLock()
    plugin.logger = logging.getLogger(__name__)
    item = Mock()
    plugin._items = {'lifetime_steps': [item]}
    api = Mock()
    api.get_lifetime_totals.return_value = []
    plugin.login = Mock(return_value=api)

    plugin._update_lifetime_items()

    item.assert_not_called()
    assert 'Invalid Garmin lifetime totals response' in caplog.text


def test_lifetime_polling_starts_and_stops_with_plugin():
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin._cycle = 3600
    plugin.scheduler_add = Mock()
    plugin.scheduler_remove = Mock()
    plugin._update_daily_items = Mock()
    plugin._update_activity_items = Mock()
    plugin._update_lifetime_items = Mock()
    plugin._update_lifetime_activity_items = Mock()

    plugin.run()
    plugin._update_lifetime_items.assert_called_once_with()
    plugin.scheduler_add.assert_any_call('garmin_lifetime', plugin._update_lifetime_items, cycle=3600, prio=5)

    plugin.stop()
    plugin.scheduler_remove.assert_any_call('garmin_lifetime')
    plugin._update_lifetime_activity_items.assert_called_once_with()
    plugin.scheduler_add.assert_any_call(
        'garmin_lifetime_activities', plugin._update_lifetime_activity_items, cycle=3600, prio=5
    )
    plugin.scheduler_remove.assert_any_call('garmin_lifetime_activities')


def test_activity_lifetime_items_convert_units_and_preserve_missing_values():
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin.alive = True
    plugin._api_lock = RLock()
    plugin._shtime = None
    plugin.logger = Mock()
    plugin.get_fullname = Mock(return_value='garminconnect')
    distance, duration, calories, missing = Mock(), Mock(), Mock(), Mock()
    plugin._items = {
        'lifetime_activity_distance_sum': [distance],
        'lifetime_activity_duration_avg': [duration],
        'lifetime_activity_calories_sum': [calories],
        'lifetime_activity_avgHr_avg': [missing],
    }
    api = Mock()
    api.connectapi.return_value = [
        {'stats': {'all': {'distance': {'sum': 123450}, 'duration': {'avg': 2500}, 'calories': {'sum': 0}}}}
    ]
    plugin.login = Mock(return_value=api)

    plugin._update_lifetime_activity_items()

    distance.assert_called_once_with(1234.5, 'garminconnect')
    duration.assert_called_once_with(2.5, 'garminconnect')
    calories.assert_called_once_with(0, 'garminconnect')
    missing.assert_not_called()
    params = api.connectapi.call_args.kwargs['params']
    assert params['aggregation'] == 'lifetime'
    assert params['groupByParentActivityType'] == 'false'
    assert params['metric'] == list(plugin.ACTIVITY_METRICS)


def test_activity_lifetime_grouping_and_invalid_response(caplog):
    plugin = object.__new__(garmin_plugin.GarminConnect)
    plugin._api_lock = RLock()
    plugin._shtime = None
    plugin.logger = logging.getLogger(__name__)
    api = Mock()
    plugin.login = Mock(return_value=api)
    api.connectapi.return_value = [
        {'stats': {'running': {'elevationGain': {'sum': 1000, 'avg': 500}, 'avgHr': {'avg': 130}}}}
    ]
    assert plugin._get_lifetime_activity_stats(True) == {
        'running': {'elevationGain': {'sum': 10, 'avg': 5}, 'avgHr': {'avg': 130}}
    }
    assert api.connectapi.call_args.kwargs['params']['groupByParentActivityType'] == 'true'
    api.connectapi.return_value = {'stats': {}}
    assert plugin._get_lifetime_activity_stats(False) is None
    assert 'Invalid Garmin lifetime activity statistics response' in caplog.text


def test_lifetime_activity_counts_use_garmin_parent_groups_and_preserve_missing_values():
    sh = MockSmartHome()
    plugin = make_plugin_instance(
        garmin_plugin.GarminConnect, sh, {'email': 'test', 'password': 'test', 'is_cn': False, 'cycle': 3600}
    )
    plugin.logger = Mock()
    plugin.alive = True
    items = {}
    for activity in ('cycling', 'running', 'hiking', 'walking', 'swimming'):
        field = f'lifetime_activity_{activity}_count'
        item = sh.items.create_item(f'garmin_test_{field}', {'type': 'num', 'garmin': field}, persist=False)
        assert plugin.parse_item(item) is not None
        items[activity] = item
    api = Mock()
    overall = [{'stats': {'all': {'duration': {'count': 18}}}}]
    grouped = [{'stats': {activity: {'duration': {'count': count}} for activity, count in zip(items, (7, 5, 3, 2, 1))}}]
    partial = [
        {
            'stats': {
                'cycling': {'duration': {'count': 8}},
                'running': {'duration': {'count': 0}},
                'hiking': {'duration': {'count': True}},
                'walking': {'duration': {'count': -1}},
            }
        }
    ]
    complete = [
        {
            'stats': {
                'cycling': {'duration': {'count': 8}},
                'running': {'duration': {'count': 0}},
                'hiking': {'duration': {'count': 3}},
            }
        }
    ]
    eleven = [{'stats': {'all': {'duration': {'count': 11}}}}]
    api.connectapi.side_effect = [
        overall,
        grouped,
        overall,
        partial,
        eleven,
        complete,
        overall,
        GarminConnectAuthenticationError('expired'),
    ]
    plugin.login = Mock(return_value=api)

    plugin._update_lifetime_activity_items()
    assert [item() for item in items.values()] == [7, 5, 3, 2, 1]
    assert api.connectapi.call_args.kwargs['params']['groupByParentActivityType'] == 'true'

    plugin._update_lifetime_activity_items()
    assert [item() for item in items.values()] == [8, 0, 3, 2, 1]
    plugin._update_lifetime_activity_items()
    assert [item() for item in items.values()] == [8, 0, 3, 0, 0]
    plugin._update_lifetime_activity_items()
    assert [item() for item in items.values()] == [8, 0, 3, 0, 0]
    plugin.logger.warning.assert_any_call('Missing Garmin lifetime activity count: %s', 'swimming')


def test_lifetime_water_sports_count_handles_missing_and_invalid_groups():
    sh = MockSmartHome()
    plugin = make_plugin_instance(
        garmin_plugin.GarminConnect, sh, {'email': 'test', 'password': 'test', 'is_cn': False, 'cycle': 3600}
    )
    plugin.logger = Mock()
    plugin.alive = True
    item = sh.items.create_item(
        'garmin_test_water_sports', {'type': 'num', 'garmin': 'lifetime_activity_water_sports_count'}, persist=False
    )
    assert plugin.parse_item(item) is not None
    api = Mock()
    api.connectapi.side_effect = [
        [{'stats': {'all': {'duration': {'count': 7}}}}],
        [{'stats': {'water_sports': {'duration': {'count': 4}}, 'cycling': {'duration': {'count': 3}}}}],
        [{'stats': {'all': {'duration': {'count': 7}}}}],
        [{'stats': {'water_sports': {'duration': {'count': -1}}, 'cycling': {'duration': {'count': 3}}}}],
        [{'stats': {'all': {'duration': {'count': 3}}}}],
        [{'stats': {'cycling': {'duration': {'count': 3}}}}],
    ]
    plugin.login = Mock(return_value=api)

    plugin._update_lifetime_activity_items()
    assert item() == 4
    plugin._update_lifetime_activity_items()
    assert item() == 4
    plugin._update_lifetime_activity_items()
    assert item() == 0
    plugin.logger.warning.assert_any_call('Missing Garmin lifetime activity count: %s', 'water_sports')
