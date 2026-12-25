import logging
from unittest import TestCase
from unittest.mock import Mock, patch

import plugins.nuki as nuki
import pytest
from tests.plugin_contract import base, mqtt, with_yaml
from tests.plugin_contract._mockitem import MockItem


class RecordingItem(MockItem):
    def __init__(self, path, conf):
        super().__init__(path, conf)
        self.writes = []

    def __call__(self, *args, **kwargs):
        if args or kwargs:
            self.writes.append((args, kwargs))
        return super().__call__(*args, **kwargs)


class TestNukiContract(base.BasePluginContractTest, with_yaml.YamlPluginContractTest, mqtt.MqttPluginContractTest):
    PLUGIN_CLASS = nuki.Nuki
    PLUGIN_INIT_PARAMS = {
        'mode': 1,
        'protocol': 'http',
        'bridge_ip': '127.0.0.1',
        'bridge_port': 8080,
        'bridge_api_token': 'test',
        'no_wait': True,
    }
    ITEM_ATTR_SETS = [
        {'nuki_id': '1', 'nuki_trigger': trigger}
        for trigger in ('state', 'doorstate', 'battery', 'action', 'mqtt_state')
    ]

    def setUp(self):
        http_patcher = patch.object(nuki.Nuki, 'mod_http', Mock(), create=True)
        http_patcher.start()
        self.addCleanup(http_patcher.stop)
        for name in ('init_webinterfaces', 'init_webinterface'):
            patcher = patch.object(nuki.Nuki, name, return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        for items in (nuki.nuki_event_items, nuki.nuki_door_items, nuki.nuki_battery_items, nuki.nuki_action_items):
            patcher = patch.dict(items, clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        super().setUp()

    def test_missing_bridge_state_does_not_stop_other_locks(self):
        self.plugin._mode = 2
        self.plugin.logger = logging.getLogger('test.nuki')
        missing = [
            RecordingItem(f'missing.{trigger}', {'nuki_id': '1', 'nuki_trigger': trigger})
            for trigger in ('state', 'doorstate', 'battery')
        ]
        present = [
            RecordingItem(f'present.{trigger}', {'nuki_id': '2', 'nuki_trigger': trigger})
            for trigger in ('state', 'doorstate', 'battery')
        ]
        for item in missing + present:
            item(42)
            item.writes.clear()
            self.plugin.parse_item(item)

        response = [
            {'nukiId': 1},
            {'nukiId': 2, 'lastKnownState': {'state': 3, 'doorsensorState': 2, 'batteryCritical': True}},
        ]
        with (
            patch.object(nuki, 'paired_nukis', [1, 2]),
            patch.object(self.plugin, '_api_call', return_value=response),
            self.assertLogs('test.nuki', level='WARNING') as logs,
        ):
            self.plugin._get_nuki_status_via_list()

        self.assertIn('lastKnownState', logs.output[0])
        self.assertIn('1', logs.output[0])
        self.assertEqual([item() for item in missing], [42, 42, 42])
        self.assertEqual([item.writes for item in missing], [[], [], []])
        self.assertEqual([item() for item in present], [3, 2, 1])

    def test_removing_item_cleans_up_nuki_data_and_subscription(self):
        for trigger, items in (
            ('state', nuki.nuki_event_items),
            ('doorstate', nuki.nuki_door_items),
            ('battery', nuki.nuki_battery_items),
            ('action', nuki.nuki_action_items),
            ('mqtt_state', nuki.nuki_event_items),
        ):
            with self.subTest(trigger=trigger):
                item = self._make_item(f'nuki.{trigger}', {'nuki_id': '1', 'nuki_trigger': trigger})
                self.plugin.parse_item(item)
                self.assertIn(item, self.plugin.get_item_list())
                self.assertIn(item, items)
                self.assertTrue(self.plugin.remove_item(item))
                self.assertNotIn(item, self.plugin.get_item_list())
                self.assertNotIn(item, items)
                if trigger == 'mqtt_state':
                    self.assertNotIn('nuki/1/state', self.plugin._subscribed_topics)

    def test_unparse_item_unsubscribes_active_topics_and_preserves_other_items(self):
        target = self._make_item('nuki.target', {'nuki_id': '1', 'nuki_trigger': 'mqtt_state'})
        shared = self._make_item('nuki.shared', {'nuki_id': '1', 'nuki_trigger': 'mqtt_state'})
        other = self._make_item('nuki.other', {'nuki_id': '2', 'nuki_trigger': 'mqtt_state'})
        for item in (target, shared, other):
            self.plugin.parse_item(item)
        for topic in ('nuki/extra/one', 'nuki/extra/two'):
            self.plugin.add_subscription(topic, 'str', item=target)
        self.plugin.start_subscriptions()
        topics = ('nuki/1/state', 'nuki/extra/one', 'nuki/extra/two')
        expected = [(self.plugin._subscriber_name(topic, target.property.path), topic) for topic in topics]

        self.plugin.unparse_item(target)

        self.assertNotIn(target, nuki.nuki_event_items)
        self.assertIn(shared, nuki.nuki_event_items)
        self.assertIn(other, nuki.nuki_event_items)
        self.assertNotIn(target.property.path, self.plugin._subscribed_topics['nuki/1/state'])
        self.assertIn(shared.property.path, self.plugin._subscribed_topics['nuki/1/state'])
        self.assertIn(other.property.path, self.plugin._subscribed_topics['nuki/2/state'])
        self.assertNotIn('nuki/extra/one', self.plugin._subscribed_topics)
        self.assertNotIn('nuki/extra/two', self.plugin._subscribed_topics)
        self.assertCountEqual(self.mock_mqtt.unsubscribed, expected)

    def test_unparse_item_before_start_does_not_unsubscribe(self):
        target = self._make_item('nuki.target', {'nuki_id': '1', 'nuki_trigger': 'mqtt_state'})
        other = self._make_item('nuki.other', {'nuki_id': '1', 'nuki_trigger': 'mqtt_state'})
        self.plugin.parse_item(target)
        self.plugin.parse_item(other)

        self.plugin.unparse_item(target)
        self.assertNotIn(target, nuki.nuki_event_items)
        self.assertIn(other.property.path, self.plugin._subscribed_topics['nuki/1/state'])
        self.assertEqual(self.mock_mqtt.unsubscribed, [])

        self.plugin.unparse_item(other)
        self.assertNotIn('nuki/1/state', self.plugin._subscribed_topics)
        self.assertEqual(self.mock_mqtt.unsubscribed, [])

    def test_unparse_item_reports_missing_mqtt_module(self):
        target = self._make_item('nuki.target', {'nuki_id': '1', 'nuki_trigger': 'mqtt_state'})
        self.plugin.parse_item(target)
        self.plugin.start_subscriptions()
        self.plugin.mod_mqtt = None
        self.plugin.logger = logging.getLogger('test.nuki.mqtt')

        with self.assertLogs('test.nuki.mqtt', level='ERROR') as logs:
            self.plugin.unparse_item(target)

        self.assertNotIn(target, nuki.nuki_event_items)
        self.assertNotIn('nuki/1/state', self.plugin._subscribed_topics)
        self.assertTrue(any('MQTT' in message and 'nuki/1/state' in message for message in logs.output))

    def test_mqtt_battery_logs_include_plugin_name_and_payload(self):
        self.plugin.logger = logging.getLogger('test.nuki.logs')
        critical = self._make_item('nuki.critical', {'nuki_id': '1', 'nuki_trigger': 'mqtt_battery_critical'})
        charge = self._make_item('nuki.charge', {'nuki_id': '1', 'nuki_trigger': 'mqtt_battery_charge_state'})
        self.plugin.parse_item(critical)
        self.plugin.parse_item(charge)

        with self.assertLogs('test.nuki.logs', level='DEBUG') as logs:
            self.plugin.on_change('nuki/1/batteryCritical', True)
            self.plugin.on_change('nuki/1/batteryChargeState', 85)

        messages = [record.getMessage() for record in logs.records]
        self.assertTrue(all(message.startswith("Plugin 'nuki': ") for message in messages))
        self.assertIn("Plugin 'nuki': Setting battery critical via mqtt True", messages)
        self.assertIn("Plugin 'nuki': Setting battery charge state via mqtt 85", messages)
        self.assertTrue(critical())
        self.assertEqual(charge(), 85)

    def test_paired_nuki_debug_logs_include_plugin_name(self):
        self.plugin.logger = logging.getLogger('test.nuki.logs')
        response = [{'nukiId': 1, 'name': 'Front door'}]
        with (
            patch.object(nuki, 'paired_nukis', []),
            patch.object(self.plugin, '_api_call', return_value=response),
            self.assertLogs('test.nuki.logs', level='DEBUG') as logs,
        ):
            self.plugin._get_paired_nukis()
            self.assertEqual(self.plugin.get_paired_nukis(), [1])

        self.assertTrue(all(record.getMessage().startswith("Plugin 'nuki': ") for record in logs.records))

    def test_web_interface_missing_parameters_log_plugin_name(self):
        self.plugin.logger = logging.getLogger('test.nuki.logs')
        webif = object.__new__(nuki.WebInterface)
        webif.plugin = self.plugin

        with self.assertLogs('test.nuki.logs', level='ERROR') as logs:
            webif.triggerAction(None, '1')
            webif.triggerAction('nuki.action', None)

        self.assertTrue(all(record.getMessage().startswith("Plugin 'nuki': ") for record in logs.records))
        self.assertIn('Path parameter is missing', logs.records[0].getMessage())
        self.assertIn('Value parameter is missing', logs.records[1].getMessage())

    def test_web_service_logs_include_plugin_name(self):
        self.plugin.logger = logging.getLogger('test.nuki.logs')
        webservice = nuki.NukiWebServiceInterface('', self.plugin)
        request = Mock(json={'nukiId': 1, 'stateName': 'locked'})

        with patch.object(nuki.cherrypy, 'request', request), self.assertLogs('test.nuki.logs', level='DEBUG') as logs:
            webservice.index()
            request.json = {}
            webservice.index()

        self.assertEqual(len(logs.records), 4)
        self.assertTrue(all(record.getMessage().startswith("Plugin 'nuki': ") for record in logs.records))
        self.assertIn('Error parsing nuki response', logs.records[-1].getMessage())

    def test_start_survives_callback_registration_timeout(self):
        self.plugin._mode = 2
        self.plugin._nuki_lock = nuki.threading.Lock()
        self.plugin._callback_ip = '127.0.0.1'
        self.plugin._callback_url = 'http://127.0.0.1/nuki_callback/'
        self.plugin.logger = logging.getLogger('test.nuki.callback')
        response = nuki.requests.Response()
        response.status_code = 200
        response._content = b'{"callbacks": []}'
        with (
            patch.object(nuki.requests, 'get', side_effect=[response, response, nuki.requests.ReadTimeout('timeout')]),
            patch.object(self.plugin, 'scheduler_add') as scheduler_add,
            self.assertLogs('test.nuki.callback', level='WARNING') as logs,
        ):
            self.plugin.run()

        self.assertTrue(self.plugin.alive)
        scheduler_add.assert_called_once()
        self.assertFalse(self.plugin._nuki_lock.locked())
        self.assertTrue(any('timeout' in message for message in logs.output))
        self.assertTrue(any('callback' in message.lower() for message in logs.output))
        self.assertTrue(all(record.getMessage().startswith("Plugin 'nuki': ") for record in logs.records))

    def test_clear_callbacks_survives_removal_timeout(self):
        self.plugin._mode = 2
        self.plugin._nuki_lock = nuki.threading.Lock()
        self.plugin.logger = logging.getLogger('test.nuki.callback')
        response = nuki.requests.Response()
        response.status_code = 200
        response._content = b'{"callbacks": [{"id": 42}]}'
        with (
            patch.object(nuki.requests, 'get', side_effect=[response, nuki.requests.ReadTimeout('timeout')]),
            self.assertLogs('test.nuki.callback', level='WARNING') as logs,
        ):
            self.plugin._clear_callbacks()

        self.assertFalse(self.plugin._nuki_lock.locked())
        self.assertTrue(any('timeout' in message for message in logs.output))
        self.assertTrue(any('callback' in message.lower() for message in logs.output))

    def test_callback_registration_succeeds(self):
        self.plugin._mode = 2
        self.plugin._nuki_lock = nuki.threading.Lock()
        self.plugin._callback_ip = '127.0.0.1'
        self.plugin._callback_url = 'http://127.0.0.1/nuki_callback/'
        self.plugin.logger = logging.getLogger('test.nuki.callback')
        responses = []
        for content in (b'{"callbacks": []}', b'{"success": true}'):
            response = nuki.requests.Response()
            response.status_code = 200
            response._content = content
            responses.append(response)
        with (
            patch.object(nuki.requests, 'get', side_effect=responses) as get,
            self.assertLogs('test.nuki.callback', level='INFO') as logs,
        ):
            self.plugin._register_callback()

        self.assertEqual(get.call_count, 2)
        self.assertTrue(any('Callback URL registered' in message for message in logs.output))


@pytest.mark.parametrize('registry_available', [False, True])
def test_missing_http_stops_initialization(registry_available):
    modules = None
    if registry_available:
        modules = Mock()
        modules.get_module.side_effect = lambda name: mqtt.MockMqttModule() if name == 'mqtt' else None
    params = {**TestNukiContract.PLUGIN_INIT_PARAMS, 'mode': 2}
    sh = base.MockSmartHome()

    with (
        patch.object(nuki.Modules, 'get_instance', return_value=modules),
        patch.object(nuki.Nuki, 'init_webinterface') as init_webinterface,
        TestCase().assertLogs('lib.model.smartplugin', level='ERROR') as logs,
    ):
        plugin = base.make_plugin_instance(nuki.Nuki, sh, params)

    assert plugin._init_complete is False
    assert plugin.mod_http is None
    assert any('Not initializing the web interface' in message for message in logs.output)
    init_webinterface.assert_not_called()
