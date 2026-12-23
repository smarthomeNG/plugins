"""
Removing an item while the plugin is loaded drops everything the plugin keeps about it.
"""

from .base import Zigbee2MqttTestBase


class TestRemoveItem(Zigbee2MqttTestBase):
    def setUp(self):
        self.zigbee = self.plugin()
        self.zigbee.alive = False

    def item(self, path: str):
        return self.sh.items.return_item(path)

    def test_removed_item_is_not_registered_any_more(self):
        self.assertTrue(self.zigbee.remove_item(self.item('dev1.temp')))

        self.assertNotIn('dev1.temp', self.zigbee.get_item_path_list())
        self.assertEqual([], self.zigbee.get_items_for_mapping('dev1#temperature'))

    def test_received_values_do_not_reach_a_removed_item(self):
        temp, setpoint = self.item('dev1.temp'), self.item('dev1.setpoint')
        self.zigbee.remove_item(temp)

        self.zigbee.on_mqtt_msg('zigbee2mqtt/dev1', {'temperature': 21, 'setpoint': 23})

        self.assertEqual(0, temp())
        self.assertEqual(23, setpoint())

    def test_removed_item_is_not_marked_invalid(self):
        temp = self.item('dev1.temp')
        self.zigbee.remove_item(temp)

        self.zigbee._invalidate_device_items('test')

        self.assertEqual([], self.gaps['dev1.temp'].calls)
        self.assertEqual(1, len(self.gaps['dev2.temp'].calls))

    def test_device_is_dropped_with_its_last_item(self):
        self.zigbee.remove_item(self.item('dev2.temp'))

        self.assertNotIn('dev2', self.zigbee._devices)

    def test_bridge_messages_are_handled_after_removing_the_last_bridge_item(self):
        self.zigbee.remove_item(self.item('bridge.online'))

        self.zigbee.on_mqtt_msg('zigbee2mqtt/bridge/state', 'online', 0, True)

        self.assertTrue(self.zigbee.bridge_online())

    def test_removed_item_can_be_parsed_again(self):
        temp = self.item('dev2.temp')
        self.zigbee.remove_item(temp)
        self.zigbee.parse_item(temp)

        self.zigbee.on_mqtt_msg('zigbee2mqtt/dev2', {'temperature': 19})

        self.assertEqual(19, temp())

    def test_item_unknown_to_the_plugin_is_refused(self):
        self.assertFalse(self.zigbee.remove_item(self.item('dev1')))
