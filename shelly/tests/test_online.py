"""
The online topic of a device sets the item with shelly_attr online.
"""

from unittest import mock

from tests import common

from .base import ShellyTestBase
from .test_trv import TRV_ANNOUNCE, TRV_ID


class TestOnlineItem(ShellyTestBase):
    ITEMS_FILE = common.BASE + '/plugins/shelly/tests/test_items_invalidate.yaml'

    def setUp(self):
        self.plugin = self.plugin()
        self.plugin.on_mqtt_announce(f'shellies/{TRV_ID}/announce', TRV_ANNOUNCE)

    def publish_online(self, online: bool) -> None:
        self.plugin.on_mqtt_online(f'shellies/{TRV_ID}/online', online, 0, False)

    def test_online_false_sets_online_item_false(self):
        self.publish_online(False)

        self.assertFalse(self.sh.items.return_item('trv.online')())

    def test_online_true_sets_online_item_true(self):
        self.publish_online(False)

        self.publish_online(True)

        self.assertTrue(self.sh.items.return_item('trv.online')())


class TestOnlineBeforeAnnounce(ShellyTestBase):
    ITEMS_FILE = common.BASE + '/plugins/shelly/tests/test_items_invalidate.yaml'

    def test_announce_sets_online_item_to_state_received_before_it(self):
        plugin = self.plugin()
        plugin.on_mqtt_online(f'shellies/{TRV_ID}/online', False, 0, False)

        plugin.on_mqtt_announce(f'shellies/{TRV_ID}/announce', TRV_ANNOUNCE)

        self.assertFalse(self.sh.items.return_item('trv.online')())


class TestStartupUpdates(ShellyTestBase):
    def test_startup_updates_only_confirmed_gen1_devices(self) -> None:
        plugin = self.plugin()
        plugin.shelly_devices = {
            TRV_ID: {'gen': '1'},
            'shellyplussmoke-9454c510614c': {'gen': '2'},
            'shelly1g3-aabbccddeeff': {'gen': '3'},
        }

        with mock.patch.object(plugin, 'start_subscriptions'), mock.patch.object(plugin, 'publish_topic') as publish:
            plugin.run()

        self.assertEqual(
            publish.call_args_list,
            [mock.call('shellies/command', 'announce'), mock.call(f'shellies/{TRV_ID}/command', 'update')],
        )

    def test_retained_gen2_online_before_announce_does_not_trigger_gen1_update(self) -> None:
        for online in (False, True):
            with self.subTest(online=online):
                plugin = self.plugin()
                shelly_id = 'shellyplussmoke-9454c510614c'
                with (
                    mock.patch.object(
                        plugin,
                        'start_subscriptions',
                        side_effect=lambda: plugin.on_mqtt_online(f'shellies/gen2/{shelly_id}/online', online, 0, True),
                    ),
                    mock.patch.object(plugin, 'publish_topic') as publish,
                ):
                    plugin.run()

                self.assertEqual(plugin.shelly_devices[shelly_id], {'online': online})
                self.assertEqual(
                    publish.call_args_list,
                    [
                        mock.call(f'shellies/gen2/{shelly_id}/command', 'announce'),
                        mock.call('shellies/command', 'announce'),
                    ],
                )

    def test_gen2_announce_topic_is_subscribed(self):
        plugin = self.plugin()
        subscriptions = plugin._subscribed_topics['shellies/gen2/+/announce']

        self.assertTrue(
            any(subscription['callback'] == plugin.on_mqtt_announce for subscription in subscriptions.values())
        )
