"""
Topics built and read according to the plugin parameter `full_topic`.
"""

from unittest import mock

from .base import TasmotaTestBase


class TestFullTopic(TasmotaTestBase):
    # full_topic, and the topic of the message "LWT" of dev1 according to it
    TOPICS = {
        '%prefix%/%topic%/': 'tele/dev1/LWT',
        '%prefix%/%topic%': 'tele/dev1/LWT',
        '%PREFIX%/%Topic%/': 'tele/dev1/LWT',
        '%topic%/%prefix%/': 'dev1/tele/LWT',
        'Home/Tasmota/%prefix%/%topic%/': 'Home/Tasmota/tele/dev1/LWT',
        'Home/%topic%/x/%prefix%/': 'Home/dev1/x/tele/LWT',
        '%prefix%/tasmota_%topic%/': 'tele/tasmota_dev1/LWT',
    }

    def plugin_with(self, full_topic: str):
        self.PARAMETERS = {'full_topic': full_topic}
        return self.plugin()

    def test_message_reaches_the_item_of_its_device(self):
        for full_topic, topic in self.TOPICS.items():
            with self.subTest(full_topic=full_topic):
                self.plugin_with(full_topic).on_mqtt_lwt_message(topic, True, 0, False)

                self.assertIs(True, self.item_at('dev1.online')())

    def test_command_is_sent_to_the_topic_of_the_device(self):
        for full_topic, topic in self.TOPICS.items():
            with self.subTest(full_topic=full_topic):
                plugin = self.plugin_with(full_topic)
                with mock.patch.object(plugin, 'publish_topic') as publish:
                    plugin._interview_device('dev1')

                expected = topic.replace('tele', 'cmnd').replace('LWT', 'Status0')
                self.assertEqual(expected, publish.call_args.args[0])

    def test_subscriptions_use_wildcards_for_whole_levels(self):
        for full_topic, expected in (
            ('Home/%topic%/%prefix%/', 'Home/+/tele/LWT'),
            ('%prefix%/tasmota_%topic%/', 'tele/+/LWT'),
        ):
            with self.subTest(full_topic=full_topic):
                self.assertIn(expected, self.plugin_with(full_topic)._subscribed_topics)

    def test_message_of_another_topic_is_ignored(self):
        plugin = self.plugin_with('%prefix%/tasmota_%topic%/')

        with self.assertNoLogs(plugin.logger, 'ERROR'):
            plugin.on_mqtt_lwt_message('tele/other/LWT', True, 0, True)

        self.assertNotIn('other', plugin.tasmota_devices)
        # else the admin item would delete it from the broker
        self.assertEqual([], plugin.topics_of_retained_messages)

    def test_unusable_full_topic_is_reported_and_replaced(self):
        for full_topic in ('%prefix%/', '%topic%/', '%prefix%/%topic%/%id%/', '%prefix%/%topic%/%topic%/'):
            with self.subTest(full_topic=full_topic):
                plugin = self.plugin_with(full_topic)
                self.assertEqual('%prefix%/%topic%/', plugin.full_topic)

                # creating the plugin resets the logging, so the message is checked with a second call
                with self.assertLogs(plugin.logger, 'WARNING') as logs:
                    plugin._valid_full_topic(full_topic)
                self.assertIn(f"'{full_topic}' is not usable", logs.output[0])

    def test_only_a_deviating_full_topic_of_a_device_is_reported(self):
        for device_topic, reported in (('Home/%prefix%/%topic%', False), ('%prefix%/%topic%/', True)):
            with self.subTest(device_topic=device_topic):
                plugin = self.plugin_with('Home/%prefix%/%topic%/')
                payload = {'t': 'dev1', 'dn': 'Plug', 'fn': ['Plug'], 'ft': device_topic}
                with self.assertLogs(plugin.logger, 'INFO') as logs:
                    plugin.on_mqtt_discovery_message('tasmota/discovery/84CCA8AA1B0E/config', payload, 0, True)

                self.assertEqual(reported, any('FullTopic' in line for line in logs.output))
