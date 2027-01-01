"""
Messages from tasmota devices, as the plugin turns them into device data and item values.
"""

import os
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock

from .base import TasmotaTestBase


class MessageTestBase(TasmotaTestBase):
    ITEMS_FILE = os.path.join(os.path.dirname(__file__), 'test_items_messages.yaml')

    def setUp(self):
        self.tasmota = self.plugin()

    def state(self, payload: dict, topic: str = 'dev1') -> None:
        """Pass ``payload`` as tele/<topic>/STATE message."""
        self.tasmota.on_mqtt_message(f'tele/{topic}/STATE', payload, 0, False)

    def status0(self, payload: dict, topic: str = 'dev1') -> None:
        """Pass ``payload`` as stat/<topic>/STATUS0 message."""
        self.tasmota.on_mqtt_status0_message(f'stat/{topic}/STATUS0', payload, 0, False)

    def result(self, payload: dict, topic: str = 'dev1') -> None:
        """Pass ``payload`` as tele/<topic>/RESULT message."""
        self.tasmota.on_mqtt_message(f'tele/{topic}/RESULT', payload, 0, False)

    def value(self, path: str):
        return self.item_at(path)()


class TestWifi(MessageTestBase):
    def test_device_of_the_items_is_known(self):
        self.assertIn('dev1', self.tasmota.tasmota_devices)
        self.assertTrue(self.tasmota.tasmota_devices['dev1']['connected_to_item'])

    def test_negative_signal_is_stored(self):
        self.state({'Wifi': {'RSSI': 50, 'Signal': -75}})

        self.assertEqual(-75, self.tasmota.tasmota_devices['dev1']['wifi_signal'])

    def test_signal_as_string_is_stored(self):
        self.state({'Wifi': {'Signal': '-61'}})

        self.assertEqual(-61, self.tasmota.tasmota_devices['dev1']['wifi_signal'])

    def test_message_without_signal_is_ignored(self):
        self.state({'Wifi': {'RSSI': 50}})

        self.assertNotIn('wifi_signal', self.tasmota.tasmota_devices['dev1'])


class TestEmptyMessage(MessageTestBase):
    def test_empty_result_only_shows_the_device_online(self):
        with self.assertNoLogs(self.tasmota.logger, 'ERROR'):
            self.result({})

        self.assertIs(True, self.value('dev1.online'))


class TestRf(MessageTestBase):
    def test_received_rf_key_sets_its_item(self):
        self.result({'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602B8', 'RfKey': 16}})

        self.assertIs(True, self.value('dev1.rf16'))

    def test_rf_key_with_false_resets_its_item(self):
        item = self.item_at('dev1.rf15')
        item(True, 'test')

        self.result({'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602B9', 'RfKey': 15}})

        self.assertIs(False, self.value('dev1.rf15'))


STATUS0 = {
    'Status': {'Module': 75, 'DeviceName': 'Plug', 'FriendlyName': ['Plug 1'], 'Topic': 'dev1'},
    'StatusFWR': {'Version': '14.4.1(tasmota)'},
    'StatusLOG': {'TelePeriod': 300},
    'StatusNET': {'Hostname': 'plug-1', 'IPAddress': '192.168.2.33', 'Mac': '84:CC:A8:AA:1B:0E'},
    'StatusSTS': {'Uptime': '0T23:18:30', 'UptimeSec': 83910},
}


class TestStatus0(MessageTestBase):
    def test_device_data_is_taken_from_the_interview(self):
        self.status0(STATUS0)

        device = self.tasmota.tasmota_devices['dev1']
        self.assertEqual(
            ('Plug 1', '192.168.2.33', '14.4.1', '84:CC:A8:AA:1B:0E', 75),
            (
                device.get('friendly_name'),
                device.get('ip'),
                device.get('fw_ver'),
                device.get('mac'),
                device.get('template'),
            ),
        )
        self.assertEqual('interviewed', device['status'])

    def test_matching_teleperiod_is_kept(self):
        with mock.patch.object(self.tasmota, 'publish_topic') as publish:
            self.status0(STATUS0)

        self.assertEqual(300, self.tasmota.tasmota_devices['dev1']['teleperiod'])
        self.assertEqual([], [call.args[:2] for call in publish.call_args_list])

    def test_other_teleperiod_is_set_to_the_telemetry_period(self):
        with mock.patch.object(self.tasmota, 'publish_topic') as publish:
            self.status0({**STATUS0, 'StatusLOG': {'TelePeriod': 60}})

        self.assertEqual([('cmnd/dev1/teleperiod', 300)], [call.args[:2] for call in publish.call_args_list])

    def test_rf_key_item_with_unknown_parameter_leaves_the_others_set(self):
        self.result({'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602BA', 'RfKey': 14}})

        self.assertEqual((False, True), (self.value('dev1.rf14_unknown'), self.value('dev1.rf14')))

    def test_rf_key_parameter_applies_to_its_own_item_only(self):
        item = self.item_at('dev1.rf12_false')
        item(True, 'test')

        self.result({'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602BB', 'RfKey': 12}})

        self.assertEqual((False, True), (self.value('dev1.rf12_false'), self.value('dev1.rf12')))


class TestStatus0Sensors(MessageTestBase):
    def test_sensor_values_of_the_interview_set_their_items(self):
        sensors = {
            'Time': '2022-11-20T12:28:45',
            'AM2301': {'Temperature': 21.5, 'Humidity': 48.0},
            'ENERGY': {'Power': 12},
            'TempUnit': 'C',
        }

        self.status0({**STATUS0, 'StatusSNS': sensors})

        self.assertEqual((21.5, 48.0, 12), (self.value('dev1.temp'), self.value('dev1.hum'), self.value('dev1.watt')))

    def test_sensor_values_are_read_without_sts_part(self):
        status = {k: v for k, v in STATUS0.items() if k != 'StatusSTS'}

        self.status0({**status, 'StatusSNS': {'AM2301': {'Temperature': 19.0}}})

        self.assertEqual(19.0, self.value('dev1.temp'))


class TestDiscoverySensors(MessageTestBase):
    DEVICE_ID = '2CF432CC2FC5'

    def sensors(self, retain: bool) -> None:
        """Pass the sensor part of the discovery of dev1."""
        self.tasmota.tasmota_devices['dev1']['device_id'] = self.DEVICE_ID
        payload = {'sn': {'Time': '2022-11-19T13:35:59', 'AM2301': {'Temperature': 19.3}}, 'ver': 1}
        self.tasmota.on_mqtt_discovery_message(f'tasmota/discovery/{self.DEVICE_ID}/sensors', payload, 0, retain)

    def test_retained_values_are_from_the_past_and_not_used(self):
        self.sensors(retain=True)

        self.assertEqual(0, self.value('dev1.temp'))
        self.assertEqual({}, self.tasmota.tasmota_devices['dev1']['sensors'])

    def test_values_of_a_device_announcing_itself_are_used(self):
        self.sensors(retain=False)

        self.assertEqual(19.3, self.value('dev1.temp'))


class TestRetainedTelemetry(MessageTestBase):
    def telemetry(self, retain: bool) -> None:
        """Pass the sensor telemetry of dev1."""
        self.tasmota.on_mqtt_message('tele/dev1/SENSOR', {'AM2301': {'Temperature': 19.3}}, 0, retain)

    def test_retained_telemetry_does_not_bring_an_offline_device_online(self):
        self.tasmota.on_mqtt_lwt_message('tele/dev1/LWT', False, 0, True)

        self.telemetry(retain=True)

        self.assertFalse(self.value('dev1.online'))
        self.assertNotIn('last_seen', self.tasmota.tasmota_devices['dev1'])
        self.assertEqual(19.3, self.value('dev1.temp'))

    def test_telemetry_of_the_device_marks_it_online(self):
        self.telemetry(retain=False)

        self.assertTrue(self.value('dev1.online'))
        self.assertIn('last_seen', self.tasmota.tasmota_devices['dev1'])


class TestEnergyChannels(MessageTestBase):
    def power(self, value) -> None:
        """Pass the energy telemetry of dev1."""
        self.tasmota.on_mqtt_message('tele/dev1/SENSOR', {'ENERGY': {'Power': value}}, 0, False)

    def test_item_takes_the_channel_named_by_tasmota_relay(self):
        self.power([12, 30])

        self.assertEqual(30, self.value('dev1.watt_2'))

    def test_item_without_the_channel_stays_unchanged(self):
        with self.assertLogs('plugins.tasmota', 'WARNING') as log:
            self.power([12, 30])

        self.assertEqual((0, 0), (self.value('dev1.watt'), self.value('dev1.watt_3')))
        self.assertIn('dev1.watt_3', ''.join(log.output))

    def test_single_value_goes_to_every_item(self):
        self.power(17)

        self.assertEqual((17, 17), (self.value('dev1.watt'), self.value('dev1.watt_2')))


class TestRfResults(MessageTestBase):
    def rf(self) -> dict:
        return self.tasmota.tasmota_devices['dev1']['rf']

    def answer(self, payload: dict) -> None:
        """Pass ``payload`` as answer of dev1 to a command."""
        self.tasmota.on_mqtt_message('stat/dev1/RESULT', payload, 0, False)

    def test_answers_to_send_commands_are_kept(self):
        for payload, result in (({'RfCode': '#F06104'}, '#F06104'), ({'RfSend': 'Done'}, 'Done')):
            with self.subTest(payload=payload):
                self.answer(payload)

                self.assertEqual(result, self.rf()['rf_send_result'])

    def test_answers_about_a_key_name_the_key(self):
        for payload, result in (
            ({'RfKey3': 'Learned sent'}, 'RfKey3: Learned sent'),
            ({'RfKey1': {'Sync': 10120, 'Data': '3602B8'}}, 'RfKey1: {"Sync": 10120, "Data": "3602B8"}'),
        ):
            with self.subTest(payload=payload):
                self.answer(payload)

                self.assertEqual(result, self.rf()['rfkey_result'])

    def test_rf_columns_read_the_stored_values(self):
        self.answer({'RfReceived': {'Data': '3602B8', 'RfKey': 'None'}})
        self.answer({'RfCode': '#F06104'})
        self.answer({'RfKey1': 'Default sent'})

        page = Path(__file__).parent.parent / 'webif' / 'templates' / 'index.html'
        columns = set(re.findall(r'rf_data\.(\w+)', page.read_text(encoding='utf-8')))
        self.assertEqual(columns, set(self.rf()))


class TestLights(MessageTestBase):
    def test_dimmer_and_white_0_are_set(self):
        for path in ('dev1.dimmer', 'dev1.white'):
            item = self.item_at(path)
            item(50, 'test')

        self.result({'Dimmer': 0, 'White': 0})

        self.assertEqual((0, 0), (self.value('dev1.dimmer'), self.value('dev1.white')))


class TestLightState(MessageTestBase):
    def lights(self, payload: dict) -> tuple:
        self.state(payload)
        lights = self.tasmota.tasmota_devices['dev1']['lights']
        return lights.get('fade'), lights.get('ledtable'), lights.get('scheme')

    def test_switched_off_options_and_scheme_zero_are_stored(self):
        self.assertEqual((True, True, 2), self.lights({'Fade': 'ON', 'LedTable': 'ON', 'Scheme': 2}))
        self.assertEqual((False, False, 0), self.lights({'Fade': 'OFF', 'LedTable': 'OFF', 'Scheme': 0}))

    def test_state_of_a_light_sets_relay_and_light_items(self):
        for power, expected in (('ON', True), ('OFF', False)):
            with self.subTest(power=power):
                self.state({'POWER': power, 'Dimmer': 50})

                self.assertEqual((expected, 50), (self.value('dev1.power'), self.value('dev1.dimmer')))


class TestZigbee(MessageTestBase):
    def test_message_with_the_coordinator_sets_the_devices(self):
        self.tasmota.on_mqtt_message(
            'tele/dev1/SENSOR',
            {'ZbReceived': {'0x0000': {'Device': '0x0000', 'LinkQuality': 80}, 'Fenster_01': {'Contact': 1}}},
            0,
            False,
        )

        self.assertEqual(1, self.value('dev1.window'))
        self.assertNotIn('0x0000', self.tasmota.tasmota_zigbee_devices)


class TestStatus0OfUnknownDevice(MessageTestBase):
    def test_unknown_device_is_learned(self):
        self.status0({**STATUS0, 'Status': {**STATUS0['Status'], 'Topic': 'dev9'}}, topic='dev9')

        device = self.tasmota.tasmota_devices['dev9']
        self.assertEqual(('interviewed', '192.168.2.33'), (device['status'], device.get('ip')))

    def test_device_first_seen_by_its_lwt_takes_the_interview_data(self):
        self.tasmota.on_mqtt_lwt_message('tele/dev9/LWT', True, 0, False)
        self.status0({**STATUS0, 'Status': {**STATUS0['Status'], 'Topic': 'dev9'}}, topic='dev9')

        device = self.tasmota.tasmota_devices['dev9']
        self.assertEqual(('192.168.2.33', '14.4.1'), (device.get('ip'), device.get('fw_ver')))


class TestCapabilities(MessageTestBase):
    def test_capability_of_a_device_is_its_own(self):
        self.result({'Dimmer': 40}, topic='dev1')
        self.tasmota.on_mqtt_message(
            'tele/dev2/SENSOR', {'Time': '2026-12-18T08:00:00', 'SML': {'Total': 1.5}}, 0, False
        )

        self.assertEqual(
            (True, False, True),
            (self.tasmota.has_lights(), self.tasmota.has_lights('dev2'), self.tasmota.has_lights('dev1')),
        )
        self.assertEqual((True, False), (self.tasmota.has_other_sensor('dev2'), self.tasmota.has_other_sensor('dev1')))


class TestStatus0WithoutLog(MessageTestBase):
    def test_status_without_log_part_is_handled(self):
        self.status0({k: v for k, v in STATUS0.items() if k != 'StatusLOG'})

        device = self.tasmota.tasmota_devices['dev1']
        self.assertEqual(('192.168.2.33', '0T23:18:30'), (device.get('ip'), device.get('uptime')))

    def test_status_with_other_sts_part_is_ignored(self):
        self.status0({**STATUS0, 'StatusSTS': 'unexpected'})

        self.assertEqual('-', self.tasmota.tasmota_devices['dev1']['uptime'])


class TestInfoMessages(MessageTestBase):
    def test_info2_sets_the_ip_address(self):
        self.tasmota.on_mqtt_info_message(
            'tele/dev1/INFO2', {'Info2': {'WebServerMode': 'Admin', 'IPAddress': '192.168.2.25'}}, 0, False
        )

        self.assertEqual('192.168.2.25', self.tasmota.tasmota_devices['dev1']['ip'])


class TestDeviceOffline(MessageTestBase):
    def test_offline_zigbee_bridge_stays_the_zigbee_bridge(self):
        self.tasmota.tasmota_devices['dev1']['zigbee']['status'] = 'discovered'
        self.result({'Dimmer': 40})

        self.tasmota._set_device_offline('dev1')

        self.assertEqual('dev1', self.tasmota.get_tasmota_device_w_zigbee())
        self.assertEqual({}, self.tasmota.tasmota_devices['dev1']['lights'])


class TestFailingItem(MessageTestBase):
    def test_failing_item_is_logged_and_the_next_one_is_still_set(self):
        broken = mock.MagicMock(side_effect=RuntimeError('boom'), conf={})
        broken.property.path = 'dev1.broken'
        items = [broken, self.item_at('dev1.power')]

        configs = {'dev1.broken': {}, 'dev1.power': {}}
        get_config = mock.patch.object(self.tasmota, 'get_item_config', side_effect=lambda i: configs[i.property.path])
        with get_config, mock.patch.object(self.tasmota, 'get_items_for_mapping', return_value=items):
            with self.assertLogs('plugins.tasmota', 'WARNING') as logs:
                self.tasmota._set_item_value('dev1', 'relay.1', True, 'POWER')

        self.assertIs(True, self.value('dev1.power'))
        self.assertIn("Could not set item 'dev1.broken' to 'True': RuntimeError: boom", logs.output[0])


class TestSensors(MessageTestBase):
    def sensor(self, payload: dict) -> None:
        """Pass ``payload`` as tele/dev1/SENSOR message."""
        self.tasmota.on_mqtt_message('tele/dev1/SENSOR', {'Time': '2026-12-26T12:00:00', **payload}, 0, False)

    def test_all_sensors_of_a_message_are_read(self):
        self.sensor(
            {
                'ENERGY': {'Power': 5},
                'DS18B20': {'Temperature': 21.5},
                'ESP32': {'Temperature': 44.0},
                'SML': {'Total': 1.5},
                'TempUnit': 'C',
            }
        )

        self.assertEqual(
            (5, 21.5, 44.0, 1.5),
            (self.value('dev1.watt'), self.value('dev1.temp'), self.value('dev1.esp_temp'), self.value('dev1.meter')),
        )

    def test_bme280_is_read(self):
        self.sensor({'BME280': {'Temperature': 19.0, 'Humidity': 50.0}, 'PressureUnit': 'hPa', 'TempUnit': 'C'})

        self.assertEqual((19.0, 50.0), (self.value('dev1.temp'), self.value('dev1.hum')))

    def test_first_of_two_equal_sensors_sets_the_common_item(self):
        self.sensor({'DS18B20-2': {'Temperature': 17.0}, 'DS18B20-1': {'Temperature': 18.0}, 'TempUnit': 'C'})

        self.assertEqual((18.0, 17.0), (self.value('dev1.temp'), self.value('dev1.second_temp')))

    def test_later_sensor_type_wins_the_common_item(self):
        self.sensor({'BMP280': {'Temperature': 20.0}, 'DS18B20': {'Temperature': 18.0}})

        self.assertEqual(20.0, self.value('dev1.temp'))


class TestOnlineStatus(MessageTestBase):
    """The timezone of shNG may differ from the one of the system."""

    def online_after(self, clock_offset: timedelta, silence: timedelta) -> bool:
        start = self.tasmota.shtime.now() + clock_offset
        with mock.patch.object(self.tasmota.shtime, 'now', return_value=start) as now:
            self.tasmota.on_mqtt_lwt_message('tele/dev1/LWT', True, 0, False)
            now.return_value = start + silence
            self.tasmota.check_online_status()
        return self.tasmota.tasmota_devices['dev1']['online']

    def test_recently_seen_device_stays_online(self):
        self.assertTrue(self.online_after(timedelta(hours=-2), timedelta(seconds=10)))

    def test_one_missing_telemetry_message_keeps_the_device_online(self):
        self.assertTrue(self.online_after(timedelta(0), timedelta(seconds=2 * 300)))

    def test_silent_device_goes_offline(self):
        self.assertFalse(self.online_after(timedelta(hours=2), timedelta(seconds=2 * 300 + 60)))

    def test_device_sending_again_is_online_until_it_is_silent_again(self):
        self.online_after(timedelta(0), timedelta(seconds=700))
        self.state({'Uptime': '0T00:10:00'})
        self.assertIs(True, self.tasmota.tasmota_devices['dev1']['online'])

        later = self.tasmota.shtime.now() + timedelta(seconds=700)
        with mock.patch.object(self.tasmota.shtime, 'now', return_value=later):
            self.tasmota.check_online_status()

        self.assertIs(False, self.value('dev1.online'))


class TestSetOption(MessageTestBase):
    def test_option_of_a_normal_device_does_not_make_it_a_zigbee_bridge(self):
        self.result({'SetOption83': 'ON'})

        self.assertFalse(self.tasmota.has_zigbee('dev1'))
        self.assertEqual('', self.tasmota.get_tasmota_device_w_zigbee())

    def test_options_of_a_zigbee_bridge_complete_its_setup(self):
        self.tasmota.tasmota_devices['dev1']['zigbee']['status'] = 'discovered'

        for option, value in self.tasmota.ZIGBEE_BRIDGE_DEFAULT_OPTIONS.items():
            self.result({option: value})

        self.assertEqual('set', self.tasmota.tasmota_devices['dev1']['zigbee']['status'])


class TestSubscriptions(MessageTestBase):
    def test_all_topics_are_subscribed_from_the_start(self):
        expected = {f'tele/+/{detail}' for detail in ('LWT', 'STATE', 'SENSOR', 'RESULT', 'INFO1', 'INFO2', 'INFO3')}
        expected |= {f'stat/+/{detail}' for detail in ('STATUS0', 'RESULT', 'POWER', 'POWER1', 'POWER2', 'POWER3')}
        expected |= {'stat/+/POWER4', 'tasmota/discovery/#'}

        self.assertEqual(expected, set(self.tasmota._subscribed_topics))


class TestStop(MessageTestBase):
    def test_stop_removes_all_schedulers(self):
        with mock.patch.object(self.tasmota, 'scheduler_add') as added:
            with mock.patch.object(self.tasmota, 'scheduler_remove') as removed:
                self.tasmota.run()
                self.tasmota.stop()

        self.assertEqual(
            sorted(call.args[0] for call in added.call_args_list),
            sorted(call.args[0] for call in removed.call_args_list),
        )


class TestSensorTables(MessageTestBase):
    """Which sensor tables the web interface shows, and what they read."""

    def test_energy_columns_read_the_stored_values(self):
        energy = {key: 1 for key in self.tasmota.ENERGY_SENSOR_KEYS}

        self.tasmota.on_mqtt_message('tele/dev1/SENSOR', {'ENERGY': energy}, 0, False)

        page = Path(__file__).parent.parent / 'webif' / 'templates' / 'index.html'
        columns = set(re.findall(r'sensors\.ENERGY\.(\w+)', page.read_text(encoding='utf-8')))
        self.assertIn('voltage', columns)
        self.assertEqual(set(), columns - set(self.tasmota.tasmota_devices['dev1']['sensors']['ENERGY']))

    def test_numbered_and_pressure_sensors_are_environmental_sensors(self):
        self.tasmota.on_mqtt_message(
            'tele/dev1/SENSOR', {'DS18B20-1': {'Temperature': 18.0}, 'BME280': {'Pressure': 1013.2}}, 0, False
        )

        for topic in ('dev1', ''):
            with self.subTest(topic=topic):
                self.assertEqual(
                    (True, False), (self.tasmota.has_env_sensor(topic), self.tasmota.has_other_sensor(topic))
                )


class TestUnusualMessages(MessageTestBase):
    """Messages that differ from the ones of a common device are handled without an exception."""

    def test_answer_to_a_button_setting_is_no_button_press(self):
        for payload in ({'ButtonDebounce': 50}, {'ButtonRetain': 'OFF'}, {'Button1': 'unexpected'}):
            with self.subTest(payload=payload), self.assertNoLogs(self.tasmota.logger, 'ERROR'):
                self.result(payload)

                self.assertEqual({}, self.tasmota.tasmota_devices['dev1']['button'])

    def test_rf_data_of_a_receiver_without_keys(self):
        with self.assertNoLogs(self.tasmota.logger, 'ERROR'):
            self.result({'RfReceived': {'Data': '0x7028D', 'Bits': 24, 'Protocol': 1, 'Pulse': 238}})

        self.assertEqual('0x7028D', self.tasmota.tasmota_devices['dev1']['rf']['rf_received']['Data'])

    def test_status_part_with_a_key_like_rf_is_no_rf_message(self):
        with self.assertNoLogs(self.tasmota.logger, 'ERROR'):
            self.status0({**STATUS0, 'StatusSTS': {'RestartReason': 'x', 'Uptime': '0T01:00:00'}})

        self.assertEqual('0T01:00:00', self.tasmota.tasmota_devices['dev1']['uptime'])

    def test_discovery_without_device_name(self):
        payload = {'t': 'dev1', 'ft': '%prefix%/%topic%/'}
        self.tasmota.tasmota_zb_bridge_topics.add('dev1')

        with self.assertNoLogs(self.tasmota.logger, 'ERROR'):
            self.tasmota.on_mqtt_discovery_message('tasmota/discovery/84CCA8AA1B0E/config', payload, 0, True)

        self.assertEqual('discovered', self.tasmota.tasmota_devices['dev1']['zigbee'].get('status'))

    def test_zigbee_light_without_colour_temperature(self):
        with self.assertNoLogs(self.tasmota.logger, 'ERROR'):
            self.tasmota.on_mqtt_message(
                'tele/dev1/SENSOR', {'ZbReceived': {'Fenster_01': {'CT': 0, 'Contact': 1}}}, 0, False
            )

        self.assertEqual(1, self.value('dev1.window'))

    def test_last_contact_of_a_zigbee_device_has_a_timezone(self):
        for payload in ({'Contact': 1}, {'LastSeenEpoch': 1668953504, 'BatteryLastSeenEpoch': 1668953504}):
            with self.subTest(payload=payload):
                self.tasmota.on_mqtt_message('tele/dev1/SENSOR', {'ZbReceived': {'Fenster_01': payload}}, 0, False)

                seen = self.tasmota.tasmota_zigbee_devices['Fenster_01']['lastseenepoch']
                self.assertIsNotNone(seen.tzinfo)

    def test_network_key_of_a_zigbee_bridge_is_not_stored(self):
        self.result({'ZbConfig': {'Channel': 11, 'PanID': '0x0C84', 'KeyL': '0xAAA8', 'KeyH': '0xBBB8'}})

        self.assertEqual({'Channel': 11, 'PanID': '0x0C84'}, self.tasmota.tasmota_devices['dev1']['zigbee']['zbconfig'])


class TestNewDeviceMeanwhile(MessageTestBase):
    """The MQTT thread may add a device while the plugin goes through the known ones."""

    def test_checks_of_all_devices_survive_a_new_device(self):
        def add_device(*args, **kwargs):
            self.tasmota.tasmota_devices.setdefault('dev9', {'zigbee': {}})

        self.state({'Uptime': '0T00:10:00'})
        later = self.tasmota.shtime.now() + timedelta(seconds=10000)
        for name in ('_set_device_offline', '_invalidate_device_items'):
            self.tasmota.tasmota_devices.pop('dev9', None)
            with self.subTest(name=name), mock.patch.object(self.tasmota, name, side_effect=add_device):
                with mock.patch.object(self.tasmota.shtime, 'now', return_value=later):
                    self.tasmota.check_online_status()

    def test_poll_of_zigbee_devices_survives_a_new_device(self):
        def add_device(*args, **kwargs):
            self.tasmota.tasmota_zigbee_devices['new'] = {}
            return True

        self.tasmota.tasmota_zigbee_devices['Fenster_01'] = {}
        with mock.patch.object(self.tasmota, '_poll_zigbee_device', side_effect=add_device):
            self.assertTrue(self.tasmota._poll_zigbee_devices('dev1'))


class TestDocumentation(MessageTestBase):
    def test_attributes_set_by_the_plugin_are_documented(self):
        doc = (Path(__file__).parent.parent / 'user_doc.rst').read_text(encoding='utf-8')
        documented = set(re.findall(r'^    \* "(\w+)":', doc.split('Bekannte tasmota-Attribute')[1], re.M))
        plugin = self.tasmota
        attributes = {
            *plugin.TASMOTA_ATTR_R_W,
            *plugin.ENERGY_SENSOR_KEYS.values(),
            *plugin.ENV_SENSOR_KEYS.values(),
            *plugin.ANALOG_SENSOR_KEYS.values(),
            *plugin.ESP32_SENSOR_KEYS.values(),
        }

        self.assertEqual(set(), attributes - documented)
