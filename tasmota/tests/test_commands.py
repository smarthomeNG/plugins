"""
Item changes in SmartHomeNG, as the plugin publishes them as commands to tasmota devices.
"""

import os
from unittest import mock

from .base import TasmotaTestBase


class CommandTestBase(TasmotaTestBase):
    ITEMS_FILE = os.path.join(os.path.dirname(__file__), 'test_items_commands.yaml')

    def setUp(self):
        self.tasmota = self.plugin()
        self.published = mock.patch.object(self.tasmota, 'publish_topic').start()
        self.addCleanup(mock.patch.stopall)

    def change(self, path: str, value) -> list:
        """Set the item at ``path`` to ``value`` from outside the plugin; the (topic, payload) published."""
        item = self.item_at(path)
        item(value, 'test')
        self.tasmota.update_item(item, caller='test')
        return [call.args[:2] for call in self.published.call_args_list]


class TestRfSend(CommandTestBase):
    def test_rf_data_is_sent_as_backlog(self):
        published = self.change('dev1.rf_send', {'RfSync': 12220, 'RfLow': 440, 'RfHigh': 1210, 'RfCode': '#F06104'})

        self.assertEqual([('cmnd/dev1/Backlog', 'RfSync 12220; RfLow 440; RfHigh 1210; RfCode #F06104')], published)

    def test_rf_code_with_hash_is_sent_with_one(self):
        published = self.change('dev1.rf_send', {'rfsync': 12220, 'rflow': 440, 'rfhigh': 1210, 'rfcode': '#F06104'})

        self.assertEqual([('cmnd/dev1/Backlog', 'RfSync 12220; RfLow 440; RfHigh 1210; RfCode #F06104')], published)

    def test_rf_code_without_hash_is_sent_with_one(self):
        published = self.change('dev1.rf_send', {'rfsync': 12220, 'rflow': 440, 'rfhigh': 1210, 'rfcode': 'F06104'})

        self.assertEqual([('cmnd/dev1/Backlog', 'RfSync 12220; RfLow 440; RfHigh 1210; RfCode #F06104')], published)

    def test_incomplete_rf_data_is_not_sent(self):
        self.assertEqual([], self.change('dev1.rf_send', {'RfSync': 12220}))


class TestZigbeeDeviceCommands(CommandTestBase):
    def test_forget_and_ping_are_sent_for_the_device_of_the_item_value(self):
        self.tasmota.tasmota_zigbee_devices['Fenster_01'] = {}
        for attr, command in (('zb_forget', 'ZbForget'), ('zb_ping', 'ZbPing')):
            with self.subTest(attr=attr):
                self.published.reset_mock()
                self.assertEqual([(f'cmnd/dev1/{command}', 'Fenster_01')], self.change(f'dev1.{attr}', 'Fenster_01'))

    def test_unknown_device_is_not_sent(self):
        self.assertEqual([], self.change('dev1.zb_forget', 'Fenster_99'))


class TestDimmer(CommandTestBase):
    def test_value_is_sent_within_its_range(self):
        for value, sent in ((70.0, 70), (150, 100), (-5, 0)):
            with self.subTest(value=value):
                self.published.reset_mock()

                self.assertEqual([('cmnd/dev1/Dimmer', sent)], self.change('dev1.brightness', value))


class TestNumbers(CommandTestBase):
    def test_float_value_is_sent_as_int(self):
        self.assertEqual([('cmnd/dev1/CT', 300)], self.change('dev1.ct', 300.0))

    def test_float_rf_key_is_sent_as_int(self):
        self.assertEqual([('cmnd/dev1/RfKey3', 6)], self.change('dev1.rf_key_send', 3.0))

    def test_value_below_min_0_is_limited(self):
        self.assertEqual([('cmnd/dev1/White', 0)], self.change('dev1.white', -5))

    def test_zigbee_value_below_min_0_is_limited(self):
        self.assertEqual(
            [('cmnd/dev1/ZbSend', {'Device': 'Lamp', 'Send': {'Dimmer': 0}})], self.change('dev1.lamp_dimmer', -5)
        )


class TestClearRetainedMessages(CommandTestBase):
    def test_all_retained_messages_are_cleared(self):
        topics = ['tele/dev1/LWT', 'tele/dev2/LWT', 'tele/dev3/LWT']
        for topic in topics:
            self.tasmota._handle_retained_message(topic, True)
        # the cleared message comes back without retain flag, as from the broker
        self.published.side_effect = lambda topic, **_: self.tasmota._handle_retained_message(topic, False)

        self.tasmota.clear_retained_messages()

        self.assertEqual(topics, [call.kwargs['topic'] for call in self.published.call_args_list])


class TestAttributeCase(CommandTestBase):
    def test_attribute_in_other_case_is_sent(self):
        self.assertEqual([('cmnd/dev1/Power', True)], self.change('dev1.power', True))


class TestButton(CommandTestBase):
    def test_button_change_is_not_sent(self):
        self.assertEqual([], self.change('dev1.button2', 'SINGLE'))

    def test_button_reset_after_a_press_is_not_sent(self):
        self.tasmota.on_mqtt_message('stat/dev1/RESULT', {'Button2': {'Action': 'SINGLE'}}, 0, False)
        self.assertEqual('SINGLE', self.item_at('dev1.button2')())

        self.assertEqual([], self.change('dev1.button2', ''))


class TestRfKey(CommandTestBase):
    def test_value_of_the_received_key_sends_the_key(self):
        for path, value, key in (('rf12', True, 12), ('rf16_true', True, 16), ('rf15_false', False, 15)):
            with self.subTest(path=path):
                self.published.reset_mock()
                self.assertEqual([(f'cmnd/dev1/RfKey{key}', 1)], self.change(f'dev1.{path}', value))

    def test_reset_is_not_sent(self):
        for path, value in (('rf12', False), ('rf16_true', False), ('rf15_false', True)):
            with self.subTest(path=path):
                self.published.reset_mock()
                self.assertEqual([], self.change(f'dev1.{path}', value))

    def test_toggle_item_sends_the_key_on_every_change(self):
        for value in (True, False):
            with self.subTest(value=value):
                self.published.reset_mock()
                self.assertEqual([('cmnd/dev1/RfKey13', 1)], self.change('dev1.rf13_toggle', value))
