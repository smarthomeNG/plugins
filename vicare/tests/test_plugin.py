"""Contract and regression tests of vicare, without a connection to the backend."""

import copy
import json
import logging
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from ruamel.yaml import YAML

from plugins.vicare import Vicare
from plugins.vicare.auth import ViCareError
from plugins.vicare.features import CommandError, build_command
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest
from tests.sdp_harness import load_plugin

PLUGIN_DIR = Path(__file__).resolve().parents[1]
FEATURES = json.loads((Path(__file__).parent / 'features.json').read_text(encoding='utf-8'))
GATEWAY = '1111111111111111'
SERIAL = '2222222222222222'
INSTALLATIONS = [{'id': 1234567, 'gateways': [{'serial': GATEWAY, 'devices': [{'id': '0', 'boilerSerial': None}]}]}]
PARAMS = {'clientID': 'client', 'redirectUrl': 'http://localhost:4210', 'pause_item': ''}
HEATING = 'heating.circuits.1'


def answer(status=200, content=None):
    response = mock.Mock(status_code=status, ok=status < 400)
    response.json.return_value = content if content is not None else {}
    return response


class Backend:
    """Stands in for the session, answers like the backend."""

    def __init__(self):
        self.features = {GATEWAY: copy.deepcopy(FEATURES)}
        self.installations = copy.deepcopy(INSTALLATIONS)
        self.requests = []
        self.commands = []
        self.logins = []
        self.valid_token = 'access-1'
        self.token_answer = None
        self.failure = None

    def post(self, url, data, timeout):
        self.logins.append(data)
        if self.token_answer is not None:
            return self.token_answer
        self.valid_token = f'access-{len(self.logins)}'
        return answer(
            content={
                'access_token': self.valid_token,
                'refresh_token': f'refresh-{len(self.logins)}',
                'expires_in': 3600,
            }
        )

    def request(self, method, url, headers, timeout, params=None, json=None):
        self.requests.append(url)
        if headers['Authorization'] != f'Bearer {self.valid_token}':
            return answer(401, {'errorType': 'UNAUTHORIZED', 'message': 'EXPIRED TOKEN'})
        if isinstance(self.failure, Exception):
            raise self.failure
        if self.failure is not None:
            return self.failure
        if method == 'POST':
            self.commands.append((url.rsplit('/features/', 1)[1], json))
            return answer(content={'data': {'success': True}})
        if url.endswith('/equipment/installations'):
            return answer(content={'data': self.installations})
        return answer(content={'data': self.features[url.split('/gateways/')[1].split('/')[0]]})

    def close(self):
        pass


class PluginTestCase(unittest.TestCase):
    """Loads the plugin with real items."""

    ITEMS = 'test:\n    type: foo\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.backend = Backend()
        for patcher in (
            mock.patch('plugins.vicare.requests.Session', return_value=self.backend),
            mock.patch.object(MockSmartHome, 'get_vardir', return_value=str(self.tmp)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def load(self, items=ITEMS, **params):
        params = {**PARAMS, 'refreshToken': 'old', **params}
        self.rig = load_plugin(str(self.tmp), 'plugins.vicare', 'Vicare', items, params=params)
        self.plugin = self.rig.plugin
        self.plugin.run()
        self.addCleanup(self.plugin.stop)
        return self.plugin

    @property
    def token_file(self):
        return self.tmp / 'plugin_data' / self.plugin.get_fullname() / 'tokens.json'

    def value(self, path):
        return self.rig.item(path)()

    def send(self, path, value):
        """Change an item from outside and wait until its command is processed."""
        self.rig.item(path)(value, 'test')
        if self.plugin._sender is not None:
            self.plugin._sender.submit(lambda: None).result(5)

    def warnings(self, function):
        """Return the messages with at least level WARNING while the function runs."""
        with self.assertLogs(self.plugin.logger.name, logging.DEBUG) as logs:
            self.plugin.logger.debug('start')
            function()
        return [record.getMessage() for record in logs.records if record.levelno >= logging.WARNING]


class TestContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Vicare
    PLUGIN_INIT_PARAMS = {**PARAMS, 'cycle': 120}
    ITEM_ATTR_SETS = [
        {'vicare_feature': 'onlineStatus'},
        {'vicare_feature': 'heating.dhw', 'vicare_property': 'active'},
        {'vicare_feature': 'heating.dhw.temperature.main', 'vicare_command': 'setTargetTemperature'},
        {
            'vicare_feature': 'heating.dhw.temperature.main',
            'vicare_command': 'setTargetTemperature',
            'vicare_read_after_write': 10,
        },
        {'vicare_rx_key': 'onlineStatus'},
        {'vicare_rx_key': 'heating.dhw', 'vicare_path': ['active', 'value']},
        {'vicare_tx_key': 'heating.dhw.oneTimeCharge', 'vicare_tx_path': ['activate']},
        {'vicare_device_id': '0', 'vicare_device_data': 'modelId'},
    ]

    def setUp(self):
        patcher = mock.patch('plugins.vicare.requests.Session', return_value=Backend())
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()


class TestRead(PluginTestCase):
    ITEMS = """
online: {type: bool, vicare_rx_key: onlineStatus}
api_online: {type: bool, vicare_rx_key: APIonlineStatus, vicare_path: [value, value]}
serial: {type: str, vicare_rx_key: boilerSerial}
outside: {type: num, vicare_rx_key: Heating.Sensors.Temperature.OUTSIDE, vicare_path: [value, value]}
year: {type: num, vicare_rx_key: heating.power.consumption.total, vicare_path: [year, value, 0]}
days: {type: list, vicare_rx_key: heating.power.consumption.total, vicare_path: [day, value]}
wifi: {type: num, vicare_rx_key: tcu.wifi, vicare_path: [strength, value]}
wifi_gateway: {type: num, vicare_rx_key: tcu.wifi, vicare_path: [strength, value], vicare_device_id: gateway}
model: {type: str, vicare_device_id: '0', vicare_device_data: modelId}
hems_online: {type: bool, vicare_device_id: HEMS, vicare_device_data: online}
"""

    def get_feature(self, name, device='0'):
        return next(f for f in self.backend.features[GATEWAY] if f['feature'] == name and f.get('deviceId') == device)

    def test_values(self):
        self.get_feature('tcu.wifi', 'gateway')['properties']['strength']['value'] = -50
        plugin = self.load(self.ITEMS)
        self.assertEqual(self.backend.requests, [], 'run() must not wait for the backend')
        self.assertEqual(self.warnings(plugin.poll), [])
        values = [self.value(path) for path in ('online', 'api_online', 'serial', 'outside', 'year')]
        self.assertEqual(values, [True, True, SERIAL, 25.5, 15.1])
        self.assertEqual(self.value('days')[:2], [0, 1.1])
        self.assertEqual((self.value('wifi'), self.value('wifi_gateway')), (-120, -50))
        self.assertEqual((self.value('model'), self.value('hems_online')), ('E3_Vitocal_17', True))

    def test_one_request_per_poll(self):
        plugin = self.load(self.ITEMS)
        plugin.poll()
        self.assertEqual(len(self.backend.requests), 2)
        plugin.poll()
        self.assertEqual(len(self.backend.requests), 3)
        self.assertEqual(plugin.api.request_count, 3)

    def test_boiler_serial_of_device_list(self):
        self.backend.installations[0]['gateways'][0]['devices'][0]['boilerSerial'] = '333'
        self.load(self.ITEMS).poll()
        self.assertEqual(self.value('serial'), '333')

    def test_failure_keeps_values_and_warns_once(self):
        plugin = self.load(self.ITEMS)
        plugin.poll()
        self.backend.failure = answer(500)
        messages = [self.warnings(plugin.poll) for _ in range(5)]
        self.assertEqual([len(entry) for entry in messages], [0, 0, 1, 0, 0])
        self.assertEqual((self.value('online'), self.value('outside')), (False, 25.5))
        self.backend.failure = None
        plugin.poll()
        self.assertTrue(self.value('online'))

    def test_missing_feature_warns_once(self):
        self.get_feature('heating.sensors.temperature.outside')['isEnabled'] = False
        plugin = self.load(self.ITEMS)
        messages = self.warnings(plugin.poll)
        self.assertEqual(len(messages), 1)
        self.assertIn('outside gets no value', messages[0])
        self.assertEqual(self.warnings(plugin.poll), [])

    def test_reported_problem_follows_the_item(self):
        self.get_feature('heating.sensors.temperature.outside')['isEnabled'] = False
        plugin = self.load(self.ITEMS)
        plugin.poll()
        item = self.rig.item('outside')
        plugin.rename_item(item, 'outside', 'garden')
        self.assertEqual(list(plugin._problems), ['garden'])
        self.assertIn('garden', plugin._plg_item_dict)
        plugin.rename_item(item, 'garden', 'outside')
        plugin.remove_item(item)
        self.assertEqual(plugin._problems, {})

    def test_unknown_names_are_explained(self):
        plugin = self.load("""
a: {type: num, vicare_rx_key: heating.sensors.temperature.outsid, vicare_path: [value, value]}
b: {type: num, vicare_rx_key: heating.dhw, vicare_path: [active, value], vicare_device_id: '7'}
""")
        messages = self.warnings(plugin.poll)
        self.assertIn('similar: heating.sensors.temperature.outside', messages[0])
        self.assertIn('device 7 not found, known devices: 0, HEMS', messages[1])

    def test_replaced_gateway_is_found(self):
        plugin = self.load(self.ITEMS)
        plugin.poll()
        self.backend.failure = answer(404)
        plugin.poll()
        self.backend.failure = None
        self.backend.installations[0]['gateways'][0]['serial'] = 'new'
        self.backend.features = {'new': FEATURES}
        plugin.poll()
        self.assertEqual({device.gateway for device in plugin.devices}, {'new'})

    def test_two_gateways(self):
        self.backend.installations.append({'id': 2, 'gateways': [{'serial': 'second', 'devices': []}]})
        self.backend.features['second'] = copy.deepcopy(FEATURES)
        for feature in self.backend.features['second']:
            if feature['feature'] == 'heating.sensors.temperature.outside':
                feature['properties']['value']['value'] = -3
        plugin = self.load("""
a: {type: num, vicare_rx_key: heating.sensors.temperature.outside, vicare_path: [value, value], vicare_device_id: second/0}
b: {type: bool, vicare_tx_key: heating.dhw.oneTimeCharge, vicare_tx_path: [activate]}
""")
        plugin.poll()
        self.assertEqual(self.value('a'), -3)
        messages = self.warnings(lambda: self.send('b', True))
        self.assertIn('set vicare_device_id', messages[0])
        self.assertEqual(self.backend.commands, [])

    def test_too_many_requests_are_announced(self):
        self.backend.installations.append({'id': 2, 'gateways': [{'serial': 'second', 'devices': []}]})
        self.backend.features['second'] = FEATURES
        plugin = self.load(self.ITEMS, cycle=60)
        self.assertTrue(any('increase cycle' in message for message in self.warnings(plugin.poll)))


class TestCommands(PluginTestCase):
    ITEMS = f"""
mode:
    type: str
    vicare_rx_key: {HEATING}.operating.modes.active
    vicare_path: [value, value]
    vicare_tx_key: {HEATING}.operating.modes.active
    vicare_tx_path: [setMode, params, mode]
charge: {{type: bool, vicare_tx_key: heating.dhw.oneTimeCharge, vicare_tx_path: [activate], enforce_updates: true}}
slope: {{type: num, vicare_tx_key: {HEATING}.heating.curve, vicare_tx_path: [setCurve, params, slope]}}
schedule: {{type: dict, vicare_tx_key: heating.dhw.schedule, vicare_tx_path: [setSchedule, params, newSchedule]}}
other: {{type: bool, vicare_tx_key: heating.dhw.oneTimeCharge, vicare_tx_path: [activate], vicare_device_id: HEMS}}
"""

    def setUp(self):
        super().setUp()
        self.load(self.ITEMS).poll()

    def test_value_is_sent(self):
        self.send('mode', 'heating')
        self.assertEqual(
            self.backend.commands, [(f'{HEATING}.operating.modes.active/commands/setMode', {'mode': 'heating'})]
        )

    def test_received_value_is_not_sent(self):
        self.assertEqual(self.value('mode'), 'standby')
        self.assertEqual(self.backend.commands, [])

    def test_invalid_value_is_reset_by_next_poll(self):
        messages = self.warnings(lambda: self.send('mode', 'party'))
        self.assertIn('possible values: cooling, heating', messages[0])
        self.plugin.poll()
        self.assertEqual((self.value('mode'), self.backend.commands), ('standby', []))

    def test_command_without_parameter_needs_true(self):
        self.send('charge', False)
        self.assertEqual(self.backend.commands, [])
        self.send('charge', True)
        self.assertEqual(self.backend.commands, [('heating.dhw.oneTimeCharge/commands/activate', {})])

    def test_other_device_never_gets_the_command(self):
        messages = self.warnings(lambda: self.send('other', True))
        self.assertIn('command not sent', messages[0])
        self.assertEqual(self.backend.commands, [])

    def test_missing_parameter_is_completed(self):
        self.send('slope', 0.7)
        self.assertEqual(self.backend.commands[0][1], {'slope': 0.7, 'shift': 0})

    def test_schedule(self):
        schedule = {'mon': [{'mode': 'on', 'start': '06:00', 'end': '08:00', 'position': 0}]}
        self.send('schedule', schedule)
        self.assertEqual(self.backend.commands[0][1], {'newSchedule': schedule})

    def test_nothing_is_sent_after_stop(self):
        self.plugin.stop()
        self.send('charge', True)
        self.assertEqual(self.backend.commands, [])

    def block_backend(self):
        """Let commands wait in the backend, return the events for started and go on."""
        started, go_on = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)
        request = self.backend.request

        def slow_request(*args, **kwargs):
            started.set()
            go_on.wait(5)
            return request(*args, **kwargs)

        self.backend.request = slow_request
        return started, go_on

    def test_caller_does_not_wait_and_order_is_kept(self):
        started, go_on = self.block_backend()
        for slope in (0.7, 0.8, 0.9):
            self.rig.item('slope')(slope, 'test')
        self.assertTrue(started.wait(5))
        self.assertEqual(self.backend.commands, [])
        go_on.set()
        self.plugin._sender.submit(lambda: None).result(5)
        self.assertEqual([params['slope'] for _, params in self.backend.commands], [0.7, 0.8, 0.9])

    def test_waiting_commands_are_dropped_by_stop(self):
        started, go_on = self.block_backend()
        for slope in (0.7, 0.8):
            self.rig.item('slope')(slope, 'test')
        self.assertTrue(started.wait(5))
        threading.Timer(0.2, go_on.set).start()
        messages = self.warnings(self.plugin.stop)
        self.assertEqual([params['slope'] for _, params in self.backend.commands], [0.7])
        self.assertEqual(messages, ['slope: command not sent, the plugin is being stopped'])

    def test_commands_are_sent_after_restart(self):
        self.plugin.stop()
        self.plugin.run()
        self.send('charge', True)
        self.assertEqual(len(self.backend.commands), 1)

    def test_unexpected_error_is_logged(self):
        self.backend.failure = RuntimeError('broken')
        messages = self.warnings(lambda: self.send('charge', True))
        self.assertEqual(messages, ['charge: command not sent'])

    def test_refused_command_is_reported(self):
        self.backend.failure = answer(502, {'errorType': 'DEVICE_COMMUNICATION_ERROR', 'message': 'no answer'})
        messages = self.warnings(lambda: self.send('charge', True))
        self.assertIn('DEVICE_COMMUNICATION_ERROR, no answer, HTTP 502', messages[0])


class TestFeatureAttributes(PluginTestCase):
    """Notation with vicare_feature, vicare_property and vicare_command."""

    ITEMS = f"""
online: {{type: bool, vicare_feature: onlineStatus}}
serial: {{type: str, vicare_feature: boilerSerial}}
outside: {{type: num, vicare_feature: heating.sensors.temperature.outside}}
wifi: {{type: num, vicare_feature: tcu.wifi}}
status: {{type: str, vicare_feature: heating.dhw, vicare_property: STATUS}}
year: {{type: num, vicare_feature: heating.power.consumption.total, vicare_property: year.0}}
target: {{type: num, vicare_feature: heating.dhw.temperature.main, vicare_command: setTargetTemperature}}
slope: {{type: num, vicare_feature: {HEATING}.heating.curve, vicare_property: slope, vicare_command: setCurve.slope}}
charge: {{type: bool, vicare_feature: heating.dhw.oneTimeCharge, vicare_property: none, vicare_command: activate}}
"""

    def test_values(self):
        plugin = self.load(self.ITEMS)
        self.assertEqual(self.warnings(plugin.poll), [])
        values = [self.value(path) for path in ('online', 'serial', 'outside', 'wifi', 'status', 'year', 'target')]
        self.assertEqual(values, [True, SERIAL, 25.5, -120, 'on', 15.1, 47])
        self.assertIsNone(plugin.get_item_config(self.rig.item('charge')).get('source'))
        self.assertEqual(self.backend.commands, [])

    def test_commands(self):
        self.load(self.ITEMS).poll()
        self.send('target', 50)
        self.send('slope', 0.7)
        self.send('charge', True)
        self.assertEqual(
            self.backend.commands,
            [
                ('heating.dhw.temperature.main/commands/setTargetTemperature', {'temperature': 50}),
                (f'{HEATING}.heating.curve/commands/setCurve', {'slope': 0.7, 'shift': 0}),
                ('heating.dhw.oneTimeCharge/commands/activate', {}),
            ],
        )

    def test_missing_property_is_explained(self):
        plugin = self.load('a: {type: num, vicare_feature: heating.dhw}\n')
        self.assertEqual(
            self.warnings(plugin.poll),
            ['a gets no value: heating.dhw: vicare_property has to be one of: active, status'],
        )

    def test_both_notations(self):
        plugin = self.load("""
a:
    type: num
    vicare_feature: heating.sensors.temperature.outside
    vicare_rx_key: heating.dhw
    vicare_tx_key: heating.dhw.oneTimeCharge
    vicare_tx_path: [activate]
b: {type: num, vicare_feature: heating.dhw, vicare_property: none}
""")
        plugin.poll()
        self.assertEqual(self.value('a'), 25.5)
        self.send('a', 1)
        self.assertEqual(self.backend.commands, [])
        plugin.remove_item(self.rig.item('a'))
        self.assertEqual(
            self.warnings(lambda: [plugin.parse_item(self.rig.item(path)) for path in ('a', 'b')]),
            [
                'a: vicare_feature is used, vicare_rx_key, vicare_tx_key, vicare_tx_path ignored',
                'b: vicare_property none needs vicare_command',
            ],
        )


class TestReadAfterWrite(PluginTestCase):
    ITEMS = """
target:
    type: num
    vicare_feature: heating.dhw.temperature.main
    vicare_command: setTargetTemperature
    vicare_read_after_write: 10
short:
    type: num
    vicare_feature: heating.circuits.1.heating.curve
    vicare_property: slope
    vicare_command: setCurve.slope
    vicare_read_after_write: 1
without:
    type: num
    vicare_feature: heating.circuits.1.heating.curve
    vicare_property: shift
    vicare_command: setCurve.shift
"""

    def setUp(self):
        super().setUp()
        self.load(self.ITEMS).poll()
        self.now = self.plugin.shtime.now()
        for patcher in (
            mock.patch.object(self.plugin.shtime, 'now', side_effect=lambda: self.now),
            mock.patch.object(self.plugin, 'scheduler_add'),
        ):
            self.added = patcher.start()
            self.addCleanup(patcher.stop)

    def delays(self):
        return [(call.kwargs['next'] - self.now).total_seconds() for call in self.added.call_args_list]

    def test_read_after_the_last_command(self):
        self.send('target', 50)
        self.send('short', 0.7)
        self.assertEqual(self.delays(), [10, 10], 'the job is replaced and keeps the latest time')
        self.assertEqual({call.args[0] for call in self.added.call_args_list}, {'read_after_write'})

        feature = next(f for f in self.backend.features[GATEWAY] if f['feature'] == 'heating.dhw.temperature.main')
        feature['properties']['value']['value'] = 49
        self.added.call_args.args[1]()
        self.assertEqual(self.value('target'), 49)

    def test_shortest_time(self):
        self.send('short', 0.7)
        self.assertEqual(self.delays(), [2])

    def test_only_with_attribute(self):
        self.send('without', 1)
        self.assertEqual((len(self.backend.commands), self.delays()), (1, []))

    def test_invalid_value_is_replaced_without_request(self):
        requests = len(self.backend.requests)
        self.send('target', 99)
        self.assertEqual(self.value('target'), 47)
        self.assertEqual((len(self.backend.requests), self.delays()), (requests, []))

    def test_refused_command(self):
        self.backend.failure = answer(502, {'errorType': 'X', 'message': 'no answer'})
        self.send('target', 50)
        self.assertEqual(self.delays(), [2])

    def test_read_waits_for_a_running_poll(self):
        requests = len(self.backend.requests)
        self.plugin._poll_lock.acquire()
        self.plugin.poll()
        self.assertEqual(len(self.backend.requests), requests)
        threading.Timer(0.1, self.plugin._poll_lock.release).start()
        self.plugin._read_after_write()
        self.assertEqual(len(self.backend.requests), requests + 1)


class TestCheckOfValues(unittest.TestCase):
    def build(self, spec, value, path=('set', 'params', 'x')):
        spec = {'required': True, **spec}
        feature = {'commands': {'set': {'uri': 'u', 'isExecutable': True, 'params': {'x': spec}}}}
        command = build_command(feature, list(path), value)
        assert command is not None
        return command[1]['x']

    def test_number(self):
        spec = {'type': 'number', 'constraints': {'min': 0, 'max': 3.5, 'stepping': 0.1}}
        self.assertEqual([self.build(spec, value) for value in (0, 1.26, '2')], [0, 1.3, 2])
        for value in (-1, 3.6, 'warm', None, float('nan')):
            with self.assertRaises(CommandError):
                self.build(spec, value)

    def test_bool(self):
        self.assertEqual([self.build({'type': 'boolean'}, value) for value in (False, 1, 'off')], [False, True, False])
        with self.assertRaises(CommandError):
            self.build({'type': 'boolean'}, 'maybe')

    def test_string(self):
        self.assertEqual(
            self.build({'type': 'string', 'constraints': {'enum': ['heatingCooling']}}, 'heatingcooling'),
            'heatingCooling',
        )
        date = {'type': 'string', 'constraints': {'regEx': r'^[\d]{4}-[\d]{2}-[\d]{2}$'}}
        self.assertEqual(self.build(date, '2027-01-01'), '2027-01-01')
        for spec, value in ((date, '1.1.27'), ({'type': 'string', 'constraints': {'minLength': 1}}, '')):
            with self.assertRaises(CommandError):
                self.build(spec, value)

    def test_schedule(self):
        spec = {'type': 'Schedule', 'constraints': {'modes': ['on'], 'maxEntries': 1}}
        entry = {'mode': 'on', 'start': '06:00', 'end': '07:00'}
        self.assertEqual(self.build(spec, json.dumps({'mon': [entry]})), {'mon': [entry]})
        for value in ('x', [], {'mon': 1}, {'mon': [entry, entry]}, {'mon': [{**entry, 'mode': 'off'}]}, {'mon': [{}]}):
            with self.assertRaises(CommandError):
                self.build(spec, value)

    def test_path_without_parameter(self):
        self.assertEqual(self.build({'type': 'number'}, 5, ['set']), 5)
        self.assertEqual(self.build({'type': 'number'}, {'X': 5}, ['SET']), 5)

    def test_problems_of_the_command(self):
        feature = {'commands': {'set': {'uri': 'u', 'isExecutable': False, 'params': {}}}}
        for path in (['set'], ['get']):
            with self.assertRaises(CommandError):
                build_command(feature, path, True)
        two = {'commands': {'set': {'uri': 'u', 'params': {'a': {'required': True}, 'b': {'required': True}}}}}
        for path, value in ((['set'], 5), (['set', 'params', 'c'], 5), (['set', 'params', 'a'], 5)):
            with self.assertRaises(CommandError):
                build_command(two, path, value)


class TestLogin(PluginTestCase):
    def test_token_of_version_1_is_taken_over(self):
        self.load().poll()
        self.assertEqual(self.backend.logins[0]['refresh_token'], 'old')
        self.assertEqual(json.loads(self.token_file.read_text())['refresh_token'], 'refresh-1')
        self.load().poll()
        self.assertEqual(len(self.backend.logins), 1, 'the stored token is still valid')

    def test_tokens_are_not_logged(self):
        plugin = self.load()
        with self.assertLogs(plugin.logger.name, 1) as logs:
            plugin.poll()
        text = '\n'.join(logs.output)
        self.assertNotIn('access-1', text)
        self.assertNotIn('refresh-1', text)

    def test_refused_token_is_renewed(self):
        plugin = self.load()
        plugin.poll()
        self.backend.valid_token = 'other'
        self.assertEqual(self.warnings(plugin.poll), [])
        self.assertEqual((len(self.backend.logins), plugin.online), (2, True))

    def test_expired_token_is_renewed_before_the_request(self):
        plugin = self.load()
        plugin.poll()
        requests_before = len(self.backend.requests)
        plugin.auth._expires_at = time.time() + 30
        plugin.poll()
        self.assertEqual((len(self.backend.logins), len(self.backend.requests) - requests_before), (2, 1))

    def test_ended_login_is_reported_once(self):
        plugin = self.load()
        self.backend.token_answer = answer(400, {'error': 'invalid_grant'})
        messages = [self.warnings(plugin.poll) for _ in range(3)]
        self.assertEqual([len(entry) for entry in messages], [1, 0, 0])
        self.assertEqual((len(self.backend.logins), plugin.auth.logged_in), (1, False))

    def test_failure_of_the_login_server_keeps_the_login(self):
        plugin = self.load()
        self.backend.token_answer = answer(503)
        plugin.poll()
        self.assertTrue(plugin.auth.logged_in)

    def test_login(self):
        plugin = self.load(refreshToken='')
        self.assertIn('log in with the web interface', self.warnings(plugin.poll)[0])
        url = plugin.auth.create_auth_url()
        self.assertIn('redirect_uri=http%3A%2F%2Flocalhost%3A4210', url)
        plugin.login('http://localhost:4210/?code=a%2Fb&state=1')
        self.assertEqual(self.backend.logins[0]['code'], 'a/b')
        self.assertTrue(plugin.online)

    def test_login_problems(self):
        plugin = self.load()
        for code in ('', 'http://localhost:4210/?error=x', 'code'):
            with self.assertRaises(ViCareError):
                plugin.login(code)
        self.assertEqual(self.backend.logins, [])

    def test_token_goes_only_to_the_backend(self):
        api = self.load().api
        with self.assertRaises(ViCareError):
            api.request('POST', 'https://api.viessmann-climatesolutions.com.example.org/x')
        self.assertEqual(self.backend.requests, [])

    def test_limit_of_requests(self):
        plugin = self.load()
        plugin.poll()
        count = len(self.backend.requests)
        reset = (time.time() + 1000) * 1000
        self.backend.failure = answer(429, {'message': 'limit', 'extendedPayload': {'limitReset': reset}})
        plugin.poll()
        plugin.poll()
        self.assertEqual(len(self.backend.requests), count + 1)
        self.backend.failure = None
        plugin.api.limited_until = time.time() - 1
        plugin.poll()
        self.assertTrue(plugin.online)


class TestStructs(PluginTestCase):
    def setUp(self):
        super().setUp()
        self.structs = YAML(typ='safe').load((PLUGIN_DIR / 'plugin.yaml').read_text(encoding='utf-8'))['item_structs']

    def load_struct(self, name, **attributes):
        lines = json.dumps({'parent': {**self.structs[name], **attributes}}, default=str)
        return self.load(lines + '\n')

    def test_device(self):
        plugin = self.load_struct('device', _device_id='0')
        self.assertEqual(self.warnings(plugin.poll), [])
        self.assertEqual(self.value('parent.model_id'), 'E3_Vitocal_17')
        self.assertTrue(self.value('parent.online'))

    def test_energy(self):
        plugin = self.load_struct('energy_total', _rx_key='heating.power.consumption.summary.dhw')
        self.assertEqual(self.warnings(plugin.poll), [])
        self.assertEqual(self.value('parent.letzter_monat'), 10.5)

    def test_all_structs_have_valid_attributes(self):
        attributes = set(
            YAML(typ='safe').load((PLUGIN_DIR / 'plugin.yaml').read_text(encoding='utf-8'))['item_attributes']
        )

        def check(path, content):
            if 'type' in content:
                used = {name for name in content if name.startswith('vicare_')}
                self.assertTrue(used and used <= attributes, path)
                self.assertEqual('{n}' in content.get('vicare_feature', ''), 'vicare_number' in used, path)
                if 'vicare_command' in used:
                    self.assertEqual(content['visu_acl'], 'rw', path)
            for name, child in content.items():
                if isinstance(child, dict):
                    check(f'{path}.{name}', child)

        for name, content in self.structs.items():
            check(name, content)

    def test_circuit(self):
        self.load_struct('heizkreis', _nummer=1).poll()
        self.assertEqual((self.value('parent.betriebsart'), self.value('parent.heizkurve_neigung')), ('standby', 0.6))
        self.assertEqual(self.backend.commands, [], 'reading must not send commands')
        self.send('parent.heizkurve_neigung', 0.7)
        self.assertEqual(
            self.backend.commands, [('heating.circuits.1.heating.curve/commands/setCurve', {'slope': 0.7, 'shift': 0})]
        )

    def test_device_of_struct_is_used_in_groups(self):
        plugin = self.load_struct('funkgeraet', _device_id='trv-1')
        for path in ('batterie', 'thermostat.soll'):
            self.assertEqual(plugin.get_item_config(self.rig.item(f'parent.{path}'))['device_id'], 'trv-1')

    def test_many_missing_features_are_one_warning(self):
        plugin = self.load_struct('lueftung')
        messages = self.warnings(plugin.poll)
        self.assertEqual(len(messages), 1)
        self.assertIn('items get no value', messages[0])
        self.assertEqual(self.warnings(plugin.poll), [])

    def test_missing_number(self):
        plugin = self.load('a: {type: num, vicare_feature: "heating.circuits.{n}.temperature"}\n')
        messages = self.warnings(lambda: plugin.parse_item(self.rig.item('a')))
        self.assertEqual(messages, ['a: {n} in vicare_feature needs vicare_number'])

    def test_struct_of_version_1(self):
        plugin = self.load_struct('heizung_Vitodens_200')
        plugin.poll()
        self.assertEqual((self.value('parent.serial'), self.value('parent.online_status')), (SERIAL, True))
        self.assertEqual(self.value('parent.heating_power_consumption_total_year'), 15.1)
        self.assertEqual(self.value('parent.hw_set_temperature'), 47)
        self.assertEqual(self.backend.commands, [], 'reading must not send commands')


class TestWebInterface(PluginTestCase):
    def setUp(self):
        super().setUp()
        self.plugin = self.load(TestCommands.ITEMS + 'evil: {type: str}\n')

    def make_webif(self):
        from plugins.vicare.webif import WebInterface

        with mock.patch.object(WebInterface, 'init_template_environment'):
            return WebInterface(str(PLUGIN_DIR / 'webif'), self.plugin)

    def render(self):
        import jinja2

        base = '{% block pluginscripts %}{% endblock %}{% block headtable %}{% endblock %}' + ''.join(
            f'{{{{ tab{i}title }}}}{{% block bodytab{i} %}}{{% endblock %}}' for i in range(1, 6)
        )
        loader = jinja2.ChoiceLoader(
            [
                jinja2.FileSystemLoader(PLUGIN_DIR / 'webif' / 'templates'),
                jinja2.DictLoader({'base_plugin.html': base + '[start {{ start_tab }}]'}),
            ]
        )
        env = jinja2.Environment(loader=loader, autoescape=lambda name: name == 'index.html')
        env.globals['_'] = lambda text: text
        webif = self.make_webif()
        webif.tplenv = env
        return webif.index()

    def test_page(self):
        self.plugin.poll()
        for feature in self.plugin.devices[1].features.values():
            feature['properties']['x'] = {'value': '<script>'}
        page = self.render()
        for text in ('setTargetTemperature', 'setCurve.slope', 'setSchedule', 'slope'):
            self.assertIn(f'<td class="py-1">{text}</td>', page)
        self.assertNotIn('<script>"', page)
        self.assertIn('&lt;script&gt;', page)
        self.assertNotIn('access-1', page)
        self.assertNotIn('refresh-1', page)
        self.assertIn('[start ]', page)

    def test_login_is_visible_until_finished(self):
        self.plugin.auth._refresh_token = ''
        self.assertIn('[start 5]', self.render())
        url = self.plugin.auth.create_auth_url()
        page = self.render()
        self.assertIn(url.replace('&', '&amp;'), page)
        self.assertIn('[start 5]', page)

    def test_login_actions_redirect(self):
        import cherrypy

        webif = self.make_webif()
        with mock.patch('cherrypy.url', return_value='http://localhost/x'):
            for arguments in ({'action': 'start'}, {'code': 'abc'}, {'code': 'again'}):
                with self.assertRaises(cherrypy.HTTPRedirect):
                    webif.index(**arguments)
        self.assertTrue(self.plugin.online)
        self.assertIn('already finished', webif.login_error)

    def test_update_data(self):
        self.plugin.poll()
        data = json.loads(self.make_webif().get_data_html('all'))
        self.assertEqual((data['online'], data['requests']), ('true', '2'))
        self.assertEqual(data['cells']['maintable']['mode_value'], 'standby')
        self.assertEqual(
            data['cells']['valuetable'][f'value_{GATEWAY}_0_heating.sensors.temperature.outside_value'], '25.5'
        )
