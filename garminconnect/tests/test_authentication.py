import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event, RLock
from unittest.mock import Mock

import garminconnect
import plugins.garminconnect as garmin_plugin
from garminconnect import GarminConnectAuthenticationError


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
