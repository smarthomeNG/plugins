import base64
import hashlib
import json
import time
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from lib import shyaml
from lib.config import add_struct_to_item_template
from lib.item.item import Item
from plugins.cardata import CarData, CarDataError
from tests.mock.core import MockSmartHome
from tests.plugin_contract._mockitem import MockItem
from tests.plugin_contract.base import BasePluginContractTest, make_plugin_instance
from tests.plugin_contract.with_yaml import YamlPluginContractTest


VIN = 'WBA12345678901234'
PARAMETERS = {'client_id': 'test-client', 'vin': VIN}


class TestCarDataContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = CarData
    PLUGIN_INIT_PARAMS = PARAMETERS
    ITEM_ATTR_SETS = [{'cardata': 'vehicle.vehicle.travelledDistance'}]


@pytest.fixture
def plugin():
    return make_plugin_instance(CarData, MockSmartHome(), PARAMETERS)


def test_renamed_plugin_requires_new_authorization(plugin, tmp_path):
    old_token = tmp_path / 'plugin_data' / 'bmw_cardata' / 'tokens.json'
    old_token.parent.mkdir(parents=True)
    old_token.write_text(json.dumps({'client_id': 'test-client', 'refresh_token': 'old-token'}), encoding='utf-8')

    with patch.object(plugin.get_sh(), 'get_vardir', return_value=str(tmp_path)):
        assert plugin._token_path() == tmp_path / 'plugin_data' / 'cardata' / 'tokens.json'
        assert plugin._load_tokens() is None

    assert old_token.exists()


def test_vehicle_struct_expands_and_stream_updates_its_items(plugin):
    metadata = shyaml.yaml_load(str(Path(__file__).parents[1] / 'plugin.yaml'), ordered=True)
    template = OrderedDict()
    add_struct_to_item_template(
        'bmw', 'cardata.vehicle', template, {'cardata.vehicle': metadata['item_structs']['vehicle']}, ''
    )
    vehicle = template['bmw']

    def item_definitions(node):
        if 'cardata' in node:
            yield node
        else:
            for value in node.values():
                yield from item_definitions(value)

    definitions = list(item_definitions(vehicle))
    assert definitions
    assert all(item['cardata_description_de'] and item['cardata_description_en'] for item in definitions)
    assert all(item['cardata_description_fr'] for item in definitions)
    charge = MockItem('bmw.battery.state_of_charge', vehicle['battery']['state_of_charge'])
    door = Item(plugin.get_sh(), plugin.get_sh(), 'bmw.doors.front_driver', vehicle['doors']['front_driver'])
    inspection = MockItem('bmw.service.inspection_date_legal', vehicle['service']['inspection_date_legal'])
    voltage = MockItem('bmw.electrical_system.battery_voltage', vehicle['electrical_system']['battery_voltage'])
    assert vehicle['service']['inspection_date_legal']['type'] == 'str'
    assert vehicle['electrical_system']['battery_voltage']['type'] == 'num'
    plugin.parse_item(charge)
    plugin.parse_item(door)
    plugin.parse_item(inspection)
    plugin.parse_item(voltage)
    plugin.alive = True
    message = SimpleNamespace(
        payload=json.dumps(
            {
                'vin': VIN,
                'data': {
                    'vehicle.powertrain.electric.battery.stateOfCharge.displayed': {'value': 65},
                    'vehicle.cabin.door.row1.driver.isOpen': {'value': True},
                    'vehicle.status.serviceTime.inspectionDateLegal': {'value': '30.09.2027 23:00 UTC'},
                    'vehicle.electricalSystem.battery.voltage': {'value': 14.4},
                },
            }
        ).encode()
    )
    plugin._on_message(None, None, message)
    assert charge() == 65
    assert door() is True
    assert inspection() == '30.09.2027 23:00 UTC'
    assert voltage() == 14.4
    plugin.alive = False


@pytest.mark.parametrize('status', ['ASN_isTrue', 'ASN_isFalse', 'ASN_isUnknown'])
def test_motion_status_struct_receives_stream_values(plugin, status):
    metadata = shyaml.yaml_load(str(Path(__file__).parents[1] / 'plugin.yaml'), ordered=True)
    template = OrderedDict()
    add_struct_to_item_template(
        'bmw', 'cardata.vehicle', template, {'cardata.vehicle': metadata['item_structs']['vehicle']}, ''
    )
    definition = template['bmw']['is_moving']
    assert definition['type'] == 'str'
    item = MockItem('bmw.is_moving', definition)
    plugin.parse_item(item)
    plugin.alive = True
    message = SimpleNamespace(
        payload=json.dumps({'vin': VIN, 'data': {'vehicle.isMoving': {'value': status}}}).encode()
    )

    plugin._on_message(None, None, message)

    assert item() == status
    plugin.alive = False


def test_additional_struct_items_receive_stream_values(plugin):
    cases = [
        ('battery.battery_management.header', 'vehicle.drivetrain.batteryManagement.header', 'num', 42.5),
        ('security.alarm_active', 'vehicle.vehicle.antiTheftAlarmSystem.alarm.isOn', 'bool', True),
        ('service.distance_to_next', 'vehicle.status.serviceDistance.next', 'num', 1000),
        ('navigation.destination_distance', 'vehicle.cabin.infotainment.navigation.destinationSet.distance', 'num', 20),
        (
            'infotainment.mobile_phone_connected',
            'vehicle.cabin.infotainment.isMobilePhoneConnected',
            'str',
            'ASN_isTrue',
        ),
        ('location.altitude', 'vehicle.cabin.infotainment.navigation.currentLocation.altitude', 'foo', 250.5),
        (
            'climate.remaining_running_time',
            'vehicle.cabin.hvac.preconditioning.status.remainingRunningTime',
            'num',
            120,
        ),
        ('doors.front_driver', 'vehicle.cabin.door.row1.driver.isOpen', 'bool', True),
        ('doors.front_passenger', 'vehicle.cabin.door.row1.passenger.isOpen', 'bool', True),
        ('doors.rear_driver', 'vehicle.cabin.door.row2.driver.isOpen', 'bool', True),
        ('doors.rear_passenger', 'vehicle.cabin.door.row2.passenger.isOpen', 'bool', True),
        ('doors.hood', 'vehicle.body.hood.isOpen', 'bool', True),
        ('doors.trunk', 'vehicle.body.trunk.isOpen', 'bool', True),
        ('doors.trunk_locked', 'vehicle.body.trunk.isLocked', 'bool', False),
        ('teleservice.status', 'vehicle.channel.teleservice.status', 'str', 'SUCCESSFUL'),
        ('navigation.arrival_time', 'vehicle.cabin.infotainment.navigation.destinationSet.arrivalTime', 'str', '14:30'),
        ('lights.is_running_on', 'vehicle.body.lights.isRunningOn', 'str', 'ASN_isFalse'),
        (
            'charging.port_is_plugged',
            'vehicle.powertrain.tractionBattery.charging.port.anyPosition.isPlugged',
            'bool',
            True,
        ),
        (
            'charging.port_flap_is_open',
            'vehicle.powertrain.tractionBattery.charging.port.anyPosition.flap.isOpen',
            'bool',
            False,
        ),
        (
            'charging.grid_energy_total',
            'vehicle.drivetrain.electricEngine.charging.consumptionOverLifeTime.overall.gridEnergy',
            'num',
            25.5,
        ),
        ('charging.mode', 'vehicle.drivetrain.electricEngine.charging.chargingMode', 'str', 'STEP_BASED'),
        ('electric_consumption', 'vehicle.drivetrain.avgElectricRangeConsumption', 'num', 18.5),
        ('charging.time_remaining_estimate', 'vehicle.drivetrain.electricEngine.charging.timeRemaining', 'num', 42),
        ('tire_pressure_target.rear_left', 'vehicle.chassis.axle.row2.wheel.left.tire.pressureTarget', 'foo', 240),
        ('tire_pressure_target.rear_right', 'vehicle.chassis.axle.row2.wheel.right.tire.pressureTarget', 'foo', 240),
        ('tire_pressure_target.front_left', 'vehicle.chassis.axle.row1.wheel.left.tire.pressureTarget', 'foo', 230),
        ('tire_pressure_target.front_right', 'vehicle.chassis.axle.row1.wheel.right.tire.pressureTarget', 'foo', 230),
        ('tire_temperature.rear_left', 'vehicle.chassis.axle.row2.wheel.left.tire.temperature', 'num', 21.5),
        ('tire_temperature.rear_right', 'vehicle.chassis.axle.row2.wheel.right.tire.temperature', 'num', 22.5),
        ('tire_temperature.front_left', 'vehicle.chassis.axle.row1.wheel.left.tire.temperature', 'num', 23.5),
        ('tire_temperature.front_right', 'vehicle.chassis.axle.row1.wheel.right.tire.temperature', 'num', 24.5),
    ]
    metadata = shyaml.yaml_load(str(Path(__file__).parents[1] / 'plugin.yaml'), ordered=True)
    template = OrderedDict()
    add_struct_to_item_template(
        'bmw', 'cardata.vehicle', template, {'cardata.vehicle': metadata['item_structs']['vehicle']}, ''
    )
    sh = plugin.get_sh()
    items = {}
    for path, descriptor, item_type, value in cases:
        definition = template['bmw']
        for segment in path.split('.'):
            definition = definition[segment]
        assert definition['cardata'] == descriptor
        assert definition['type'] == item_type
        item = Item(sh, sh, f'bmw.{path}', definition)
        plugin.parse_item(item)
        items[descriptor] = item

    plugin.alive = True
    data = {descriptor: {'value': value} for _, descriptor, _, value in cases}
    plugin._on_message(None, None, SimpleNamespace(payload=json.dumps({'vin': VIN, 'data': data}).encode()))
    for _, descriptor, item_type, value in cases:
        assert items[descriptor]() == (str(value) if item_type == 'str' else value)

    booleans = {descriptor: {'value': not value} for _, descriptor, item_type, value in cases if item_type == 'bool'}
    plugin._on_message(None, None, SimpleNamespace(payload=json.dumps({'vin': VIN, 'data': booleans}).encode()))
    for descriptor, entry in booleans.items():
        assert items[descriptor]() is entry['value']

    unavailable = {descriptor: {'value': '-NA-'} for _, descriptor, item_type, _ in cases if item_type == 'foo'}
    plugin._on_message(None, None, SimpleNamespace(payload=json.dumps({'vin': VIN, 'data': unavailable}).encode()))
    assert all(items[descriptor]() == '-NA-' for descriptor in unavailable)
    plugin.alive = False


def test_stream_updates_only_matching_vehicle_and_descriptor(plugin):
    item = MockItem('bmw.charge', {'cardata': 'vehicle.battery'})
    other = MockItem('bmw.other', {'cardata': 'vehicle.other'})
    plugin.parse_item(item)
    plugin.parse_item(other)
    plugin.alive = True
    message = SimpleNamespace(payload=json.dumps({'vin': VIN, 'data': {'vehicle.battery': {'value': 0}}}).encode())
    plugin._on_message(None, None, message)
    assert item() == 0
    assert other() is None

    message.payload = json.dumps({'vin': 'WBA98765432109876', 'data': {'vehicle.battery': {'value': 80}}}).encode()
    plugin._on_message(None, None, message)
    assert item() == 0
    plugin.alive = False


def test_stopped_plugin_ignores_messages(plugin):
    item = MockItem('bmw.charge', {'cardata': 'vehicle.battery'})
    plugin.parse_item(item)
    message = SimpleNamespace(payload=json.dumps({'vin': VIN, 'data': {'vehicle.battery': {'value': 50}}}).encode())
    plugin._on_message(None, None, message)
    assert item() is None


def test_stream_connects_subscribes_and_delivers_items(plugin):
    item = MockItem('bmw.charge', {'cardata': 'vehicle.battery'})
    plugin.parse_item(item)
    plugin.alive = True
    tokens = {'gcid': 'account', 'id_token': 'token'}
    client = MagicMock()
    client.subscribe.return_value = (0, 1)

    def loop(timeout):
        client.on_connect(client, None, {}, 0)
        message = SimpleNamespace(payload=json.dumps({'vin': VIN, 'data': {'vehicle.battery': {'value': 65}}}).encode())
        client.on_message(client, None, message)
        plugin._stop_event.set()
        return 0

    client.loop.side_effect = loop
    with patch('plugins.cardata.mqtt.Client', return_value=client):
        plugin._stream(tokens, time.monotonic() + 3600)
    client.username_pw_set.assert_called_once_with('account', 'token')
    client.tls_set.assert_called_once()
    assert 0 < client.connect.call_args.kwargs['keepalive'] <= 30
    client.subscribe.assert_called_once_with(f'account/{VIN}')
    client.disconnect.assert_called_once()
    assert item() == 65
    plugin.alive = False


def test_tokens_are_rotated_and_reloadable(plugin, tmp_path):
    path = tmp_path / 'tokens.json'
    tokens = {'id_token': 'id-token', 'refresh_token': 'new-token', 'gcid': 'account', 'expires_in': 3600}
    with patch.object(plugin, '_token_path', return_value=path):
        returned, deadline = plugin._validate_tokens(tokens)
        assert returned == tokens
        assert deadline > time.monotonic()
        assert plugin._load_tokens()['refresh_token'] == 'new-token'
        assert 'id_token' not in json.loads(path.read_text(encoding='utf-8'))
        plugin._client_id = 'another-client'
        with pytest.raises(CarDataError, match='does not match'):
            plugin._load_tokens()


def test_bad_token_response_does_not_replace_saved_token(plugin, tmp_path):
    path = tmp_path / 'tokens.json'
    with patch.object(plugin, '_token_path', return_value=path):
        plugin._save_tokens({'refresh_token': 'old-token'})
        with pytest.raises(CarDataError, match='incomplete'):
            plugin._validate_tokens({'refresh_token': 'new-token'})
        assert plugin._load_tokens()['refresh_token'] == 'old-token'


def test_refresh_authorization_expired_starts_device_flow(plugin):
    with (
        patch.object(plugin, '_post', return_value=(400, {'error': 'invalid_grant'})),
        patch.object(plugin, '_authorize', return_value=('tokens', 123)) as authorize,
    ):
        assert plugin._refresh('expired') == ('tokens', 123)
        authorize.assert_called_once()


def test_device_flow_polls_and_uses_matching_pkce_challenge(plugin):
    device = {
        'verification_uri': 'https://customer.bmwgroup.com/authorize',
        'user_code': 'example',
        'device_code': 'device',
        'expires_in': 300,
        'interval': 5,
    }
    tokens = {'id_token': 'id-token', 'refresh_token': 'refresh-token', 'gcid': 'account', 'expires_in': 3600}
    with (
        patch.object(
            plugin, '_post', side_effect=[(200, device), (400, {'error': 'slow_down'}), (200, tokens)]
        ) as post,
        patch.object(plugin._stop_event, 'wait', return_value=False) as wait,
        patch.object(plugin, '_save_tokens'),
    ):
        result, _ = plugin._authorize()
    assert result == tokens
    assert [call.args[0] for call in wait.call_args_list] == [5, 10]
    request = post.call_args_list[0].args[1]
    exchange = post.call_args_list[-1].args[1]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange['code_verifier'].encode()).digest())
    assert request['code_challenge'] == challenge.rstrip(b'=').decode()


def test_stream_reconnect_does_not_refresh_valid_token(plugin):
    tokens = {'refresh_token': 'refresh-token'}
    with (
        patch.object(plugin, '_load_tokens', return_value={'refresh_token': 'old-token'}),
        patch.object(plugin, '_refresh', return_value=(tokens, time.monotonic() + 3600)) as refresh,
        patch.object(plugin, '_stream') as stream,
        patch.object(plugin._stop_event, 'wait', return_value=False),
    ):

        def fake_stream(*args):
            if stream.call_count == 1:
                raise CarDataError('connection lost')
            plugin._stop_event.set()

        stream.side_effect = fake_stream
        plugin._worker()
    assert refresh.call_count == 1
    assert stream.call_count == 2
