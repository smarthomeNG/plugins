"""PV yield forecast. Only the HTTP session is replaced."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from plugins.openmeteo import PV_HEATING, PV_TEMPERATURE_COEFFICIENT, OpenMeteo
from plugins.openmeteo.tests.test_openmeteo import NOW, PARAMS, PLANES, FakeItem, FakeSession, poll
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance

# at this air temperature the modules have 25 °C at an irradiance of 500 W/m²
AIR = 25 - PV_HEATING * 500


class PvSession(FakeSession):
    """Irradiance of 500 W/m² with the timestamps 11:00 to 14:00, which are the hours from 10:00 to 14:00."""

    def __init__(self):
        super().__init__()
        self.pv_params = []
        self.irradiance = {hour: 500 for hour in range(11, 15)}
        self.fail_tilt = None
        self.drop_field = None

    def get(self, url, params: dict, timeout=None):
        if 'tilt' not in params:
            return super().get(url, params, timeout)
        self.pv_params.append(params)
        if params['tilt'] == self.fail_tilt:
            return SimpleNamespace(ok=False, status_code=400, text='error')
        past = params.get('past_days', 0)
        start = datetime(NOW.year, NOW.month, NOW.day) - timedelta(days=past)
        times = [start + timedelta(hours=h) for h in range((past + params['forecast_days']) * 24)]
        hourly = {
            'time': [t.strftime('%Y-%m-%dT%H:%M') for t in times],
            'global_tilted_irradiance': [self.irradiance.get(t.hour, 0) for t in times],
            'temperature_2m': [AIR] * len(times),
        }
        hourly.pop(self.drop_field, None)
        data = {'current': {'time': NOW.strftime('%Y-%m-%dT%H:%M')}, 'hourly': hourly}
        return SimpleNamespace(ok=True, json=lambda: data)


@pytest.fixture
def make_pv_plugin():
    def make(**params):
        parameters = {**PARAMS, 'pv_planes': PLANES, 'pv_loss': 0, **params}
        plugin = make_plugin_instance(OpenMeteo, MockSmartHome(), parameters)
        plugin._session = PvSession()
        plugin.alive = True
        return plugin

    return make


def test_energy_of_planes_and_total(make_pv_plugin):
    plugin = make_pv_plugin()
    # 4 h x 0.5 kW/m² x kWp
    assert poll(plugin, 'pv/roof/daily/0', 'pv/dormer/daily/1', 'pv/total/daily/0', 'pv/total/daily/-1') == [
        16.0,
        4.0,
        20.0,
        20.0,
    ]
    assert [(p['tilt'], p['azimuth']) for p in plugin._session.pv_params] == [(45, 15), (26, -90)]


def test_losses_and_temperature_reduce_the_yield(make_pv_plugin):
    assert poll(make_pv_plugin(pv_loss=14), 'pv/total/daily/0') == [17.2]
    plugin = make_pv_plugin()
    plugin._session.irradiance = {12: 1000}
    expected = 10 * (1 + PV_TEMPERATURE_COEFFICIENT * PV_HEATING * 500)
    assert poll(plugin, 'pv/total/daily/0') == [round(expected, 2)]


def test_irradiance_belongs_to_the_hour_before_the_timestamp(make_pv_plugin):
    # it is 20:45, tomorrow 10:00 is 14 hours after the start of the current hour
    plugin = make_pv_plugin()
    values = poll(plugin, 'pv/total/hourly/0', 'pv/total/hourly/13', 'pv/total/hourly/14', 'pv/total/hours/0')
    assert values[:3] == [0, 0, 5000]
    assert values[3] == {hour: 5000 if 10 <= hour < 14 else 0 for hour in range(24)}


def test_last_hour_of_a_day_is_included(make_pv_plugin):
    plugin = make_pv_plugin()
    plugin._session.irradiance = {0: 500}
    assert poll(plugin, 'pv/total/hours/1')[0][23] == 5000


@pytest.mark.parametrize('day, forecast_days', [(0, 3), (5, 7), (14, 16), (15, 16)])
def test_requested_days(make_pv_plugin, day, forecast_days):
    plugin = make_pv_plugin()
    assert poll(plugin, f'pv/total/daily/{day}') == [20.0]
    assert plugin._session.pv_params[0]['forecast_days'] == forecast_days
    # the request of the weather data is not extended
    assert plugin._session.params['forecast_days'] == 1


def test_day_with_missing_values_is_not_available(make_pv_plugin):
    plugin = make_pv_plugin()
    plugin._session.irradiance = {12: None}
    assert poll(plugin, 'pv/total/daily/0', 'pv/total/hours/0') == [None, None]
    assert plugin.get_pv_overview() == []


def test_last_hour_may_only_be_missing_on_the_last_day_of_the_api(make_pv_plugin):
    plugin = make_pv_plugin()
    plugin._session.irradiance[0] = None
    values = poll(plugin, 'pv/total/daily/0', 'pv/total/hours/0', 'pv/total/daily/14', 'pv/total/daily/15')
    assert values == [None, None, None, 20.0]


@pytest.mark.parametrize('failure', [{'fail_tilt': 26}, {'drop_field': 'temperature_2m'}])
def test_failed_request_of_one_plane_keeps_all_pv_items(make_pv_plugin, failure):
    plugin = make_pv_plugin()
    item, weather = FakeItem('pv', 'pv/total/daily/0', 'num'), FakeItem('w', 'current/temperature_2m', 'num')
    item(7)
    for name, value in failure.items():
        setattr(plugin._session, name, value)
    plugin.parse_item(item)
    plugin.parse_item(weather)
    plugin._update_loop()
    assert (item(), weather()) == (7, 8.0)


@pytest.mark.parametrize(
    'entry',
    ['roof, 45, 15', 'roof, 45, 15, 8, 1', 'roof, a, 15, 8', 'total, 45, 15, 8', 'a/b, 45, 15, 8', ', 45, 15, 8']
    + ['dormer, 45, 15, 8', 'roof, 91, 15, 8', 'roof, 45, 195, 8', 'roof, 45, 15, 0', 'roof, 45, 15, nan'],
)
def test_invalid_plane_disables_only_the_pv_forecast(make_pv_plugin, entry):
    plugin = make_pv_plugin(pv_planes=['dormer, 26, -90, 2', entry])
    assert plugin._pv_planes == {}
    assert poll(plugin, 'pv/dormer/daily/0', 'current/temperature_2m') == [None, 8.0]
    assert plugin._session.pv_params == []


@pytest.mark.parametrize(
    'matchstring',
    ['pv', 'pv/total', 'pv/total/daily', 'pv/other/daily/0', 'pv/total/foo/0', 'pv/total/daily/x']
    + ['pv/total/daily/16', 'pv/total/hours/-93'],
)
def test_invalid_matchstrings_are_rejected(make_pv_plugin, matchstring):
    plugin = make_pv_plugin()
    plugin.parse_item(FakeItem('i', matchstring))
    assert plugin.get_item_list() == []


def test_overview_for_the_web_interface(make_pv_plugin):
    plugin = make_pv_plugin()
    assert plugin.get_pv_overview() == []
    plugin._update_loop()
    energy = {'roof': 16.0, 'dormer': 4.0, 'total': 20.0}
    assert plugin.get_pv_overview() == [('2026-12-17', energy), ('2026-12-18', energy)]
