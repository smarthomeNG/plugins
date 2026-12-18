"""
Messages from tasmota devices, as the plugin turns them into device data and item values.
"""

import os

from .base import TasmotaTestBase


class MessageTestBase(TasmotaTestBase):
    ITEMS_FILE = os.path.join(os.path.dirname(__file__), 'test_items_messages.yaml')

    def setUp(self):
        self.tasmota = self.plugin()

    def state(self, payload: dict, topic: str = 'dev1') -> None:
        """Pass ``payload`` as tele/<topic>/STATE message."""
        self.tasmota.on_mqtt_message(f'tele/{topic}/STATE', payload, 0, False)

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


class TestRf(MessageTestBase):
    def test_received_rf_key_sets_its_item(self):
        self.result({'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602B8', 'RfKey': 16}})

        self.assertIs(True, self.value('dev1.rf16'))

    def test_rf_key_with_false_resets_its_item(self):
        item = self.item_at('dev1.rf15')
        item(True, 'test')

        self.result({'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602B9', 'RfKey': 15}})

        self.assertIs(False, self.value('dev1.rf15'))
