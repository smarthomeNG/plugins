"""Regression tests for the openmeteo plugin. Only the HTTP session is replaced."""

import os
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import lib.shyaml as shyaml
from plugins.openmeteo import OpenMeteo
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance

NOW = datetime(2026, 12, 17, 20, 45)
PARAMS = {
    'latitude': 52.52,
    'longitude': 13.41,
    'cycle': 900,
    'timezone': 'auto',
    'temperature_unit': 'celsius',
    'wind_speed_unit': 'kmh',
    'lang': 'de',
    'pause_item': '',
}


PLANES = ['roof, 45, 15, 8', 'dormer, 26, -90, 2']


class FakeSession:
    """Answers like the API: the value of each hourly or daily field is its own timestamp."""

    def __init__(self, code=3):
        self.code = code
        self.failure = None
        self.params = None
        self.during_request = None

    def get(self, url, params: dict, timeout=None):
        self.params = params
        if self.during_request:
            self.during_request()
        if self.failure == 'json':
            return SimpleNamespace(ok=True, json=lambda: int('no json'))
        if self.failure == 'status':
            return SimpleNamespace(ok=False, status_code=400, text='error')
        start = datetime(NOW.year, NOW.month, NOW.day) - timedelta(days=params.get('past_days', 0))
        days = params.get('past_days', 0) + params['forecast_days']
        hours = [(start + timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M') for h in range(days * 24)]
        dates = [(start + timedelta(days=d)).strftime('%Y-%m-%d') for d in range(days)]
        data = {
            'elevation': 38.0,
            'current': {'time': NOW.strftime('%Y-%m-%dT%H:%M'), 'weather_code': self.code, 'temperature_2m': 8.0},
            'daily': {'time': dates, **{f: dates for f in params['daily'].split(',')}},
        }
        if 'hourly' in params:
            data['hourly'] = {'time': hours, **{f: hours for f in params['hourly'].split(',')}}
        if 'moonset' in data['daily']:
            data['daily']['moonset'] = [None] * days
        return SimpleNamespace(ok=True, json=lambda: data)

    def close(self):
        pass


class FakeItem:
    def __init__(self, path, matchstring=None, item_type='str'):
        self.property = SimpleNamespace(path=path, type=item_type)
        self.conf = {'om_matchstring': matchstring} if matchstring else {}
        self.value = None

    def __call__(self, value=None, caller=None, source=None, dest=None):
        if value is not None:
            self.value = value
        return self.value


@pytest.fixture
def make_plugin():
    def make(**params):
        plugin = make_plugin_instance(OpenMeteo, MockSmartHome(), {**PARAMS, **params})
        plugin._session = FakeSession()
        plugin.alive = True
        return plugin

    return make


def poll(plugin, *matchstrings, item_type='str'):
    items = [FakeItem(f'i{n}', m, item_type) for n, m in enumerate(matchstrings)]
    for item in items:
        plugin.parse_item(item)
    plugin._update_loop()
    return [item() for item in items]


def test_offsets_are_relative_to_now_with_forecast_and_review(make_plugin):
    values = poll(
        make_plugin(),
        'hourly/0/temperature_2m',
        'hourly/1/time',
        'hourly/-1/temperature_2m',
        'hourly_time/30',
        'daily/0/sunrise',
        'daily/6/sunrise',
        'daily/-1/time',
        'daily/-7/sunrise',
    )
    assert values == [
        '2026-12-17T20:00',
        '2026-12-17T21:00',
        '2026-12-17T19:00',
        '2026-12-19T02:00',
        '2026-12-17',
        '2026-12-23',
        '2026-12-16',
        '2026-12-10',
    ]


@pytest.mark.parametrize('hour', [1, 23, 24, 30, 360])
def test_hourly_index_alone_requests_enough_days(make_plugin, hour):
    expected = (NOW.replace(minute=0) + timedelta(hours=hour)).strftime('%Y-%m-%dT%H:%M')
    plugin = make_plugin()
    assert poll(plugin, f'hourly/{hour}/temperature_2m') == [expected]
    assert plugin._session.params['forecast_days'] <= 16


@pytest.mark.parametrize(
    'matchstring',
    [
        'current/moonrise',
        'hourly/0/wet_bulb_temperature',
        'daily/16/sunrise',
        'daily/-93/sunrise',
        'hourly/361/rain',
        'hourly/x/rain',
        'hourly/0',
        'location/foo',
        'foo',
    ],
)
def test_invalid_matchstrings_are_rejected(make_plugin, matchstring):
    plugin = make_plugin()
    plugin.parse_item(FakeItem('i', matchstring))
    assert plugin.get_item_list() == []
    assert (plugin._max_day, plugin._max_past_day) == (0, 0)


def test_location_and_time(make_plugin):
    assert poll(make_plugin(), 'elevation', 'location/elevation', 'current/time') == [38.0, 38.0, '2026-12-17T20:45']


def test_weather_code_is_text_for_str_and_code_for_num(make_plugin):
    plugin = make_plugin()
    num, text = FakeItem('n', 'current/weather_code', 'num'), FakeItem('s', 'current/weather_code')
    plugin.parse_item(text)
    plugin.parse_item(num)
    plugin._update_loop()
    assert (num(), text()) == (3, 'Bewölkt')
    assert plugin._get_wmo_text(0, 'en') == 'Clear sky'


def test_null_value_clears_str_item_and_keeps_num_item(make_plugin):
    plugin = make_plugin()
    text, num = FakeItem('s', 'daily/0/moonset'), FakeItem('n', 'daily/0/moonset', 'num')
    text('2026-12-16T23:59')
    num(5)
    plugin.parse_item(text)
    plugin.parse_item(num)
    plugin._update_loop()
    assert (text(), num()) == ('', 5)


def test_missing_value_keeps_item(make_plugin):
    plugin = make_plugin()
    item = FakeItem('s', 'location/timezone')
    item('Europe/Berlin')
    plugin.parse_item(item)
    plugin._update_loop()
    assert item() == 'Europe/Berlin'


@pytest.mark.parametrize('failure', ['json', 'status'])
def test_failed_request_keeps_data(make_plugin, failure):
    plugin = make_plugin()
    poll(plugin, 'current/temperature_2m')
    data = plugin._data
    plugin._session.failure = failure
    plugin._update_loop()
    assert plugin._data is data


def test_hourly_data_is_requested_only_for_hourly_items(make_plugin):
    plugin = make_plugin()
    assert poll(plugin, 'daily/-92/temperature_2m_max') == ['2026-09-16']
    assert 'hourly' not in plugin._session.params


def test_hourly_time_alone_requests_one_hourly_field(make_plugin):
    plugin = make_plugin()
    assert poll(plugin, 'hourly_time/1') == ['2026-12-17T21:00']
    assert plugin._session.params['hourly'] == OpenMeteo._hourly_time_field


def test_without_items_default_fields_are_requested(make_plugin):
    plugin = make_plugin()
    plugin._update_loop()
    assert set(plugin._session.params['hourly'].split(',')) == OpenMeteo._default_hourly_fields


def test_response_is_discarded_if_plugin_stops_during_request(make_plugin):
    plugin = make_plugin()
    item = FakeItem('i', 'current/temperature_2m')
    plugin.parse_item(item)
    plugin._session.during_request = plugin.stop
    plugin._update_loop()
    assert (item(), plugin._data, plugin.last_fetch_ts) == (None, {}, None)


def test_forced_refresh_waits_for_running_refresh(make_plugin):
    plugin = make_plugin()
    entered, release = threading.Event(), threading.Event()
    requests_in_progress = []
    most_in_progress = []

    def block_first_request():
        requests_in_progress.append(1)
        most_in_progress.append(len(requests_in_progress))
        if not entered.is_set():
            entered.set()
            release.wait(5)
        requests_in_progress.pop()

    plugin._session.during_request = block_first_request
    scheduled = threading.Thread(target=plugin._update_loop)
    scheduled.start()
    assert entered.wait(5)
    forced = threading.Thread(target=plugin.force_update)
    forced.start()
    forced.join(0.2)
    release.set()
    scheduled.join(5)
    forced.join(5)
    assert most_in_progress == [1, 1]
    assert plugin._data


def test_coordinate_zero_is_valid(make_plugin):
    plugin = make_plugin(longitude=0)
    assert (plugin._lat, plugin._lon) == (52.52, 0)


def test_pause_item_stops_and_runs_plugin(make_plugin):
    plugin = make_plugin(pause_item='pause')
    item = FakeItem('pause', item_type='bool')
    update = plugin.parse_item(item)
    item(True)
    update(item, 'test')
    assert plugin.alive is False
    item(False)
    update(item, 'test')
    assert plugin.alive is True


def test_structs_are_valid_and_defined_before_use(make_plugin):
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'plugin.yaml')
    defined = set()

    def walk(node):
        for key, value in node.items():
            if key == 'struct':
                for name in [value] if isinstance(value, str) else value:
                    assert name.lstrip('.') in defined, f'{name} is used before its definition'
            elif key.startswith('om_matchstring'):
                matchstring = value.replace('{..:_hour}', '0').replace('{..:_day}', '0').replace('{..:_plane}', 'total')
                assert plugin._register_field_demand(matchstring), matchstring
            elif isinstance(value, dict):
                walk(value)

    metadata = shyaml.yaml_load(path, ordered=True)
    assert metadata is not None
    plugin = make_plugin(pv_planes=PLANES)
    for name, struct in metadata['item_structs'].items():
        walk(struct)
        defined.add(name)
