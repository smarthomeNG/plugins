"""
The plugin tells whether the zigbee2mqtt bridge is online, as last published by the bridge.
"""

from .base import Zigbee2MqttTestBase

STATE_TOPIC = 'zigbee2mqtt/bridge/state'


class TestBridgeOnline(Zigbee2MqttTestBase):
    def test_unknown_before_the_bridge_is_heard(self):
        self.assertIsNone(self.plugin().bridge_online())

    def test_follows_the_published_state(self):
        plugin = self.plugin()
        for payload, online in (('online', True), ('offline', False), ('{"state": "online"}', True)):
            with self.subTest(payload=payload):
                plugin.on_mqtt_msg(STATE_TOPIC, payload, 0, True)
                self.assertIs(online, plugin.bridge_online())
