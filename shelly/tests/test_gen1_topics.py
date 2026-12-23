"""Gen1 light topic handling."""

from lib.item.item import Item

from .base import ShellyTestBase


class TestGen1LightTopics(ShellyTestBase):
    def setUp(self) -> None:
        self.device = self.plugin()
        self.shelly_id = 'shellyrgbw2-aabbcc'
        self.device.on_mqtt_announce(
            f'shellies/{self.shelly_id}/announce',
            {'id': self.shelly_id, 'mac': 'aabbcc', 'ip': '192.0.2.1', 'new_fw': False, 'fw_ver': '1.0'},
        )

    def test_missing_channel_is_logged_and_ignored(self) -> None:
        for debug in (False, True):
            self.device.gen1debug = debug
            for group in ('color', 'white', 'light'):
                for suffix in ('', '/'):
                    topic = f'shellies/{self.shelly_id}/{group}{suffix}'
                    with (
                        self.subTest(debug=debug, topic=topic),
                        self.assertLogs('plugins.shelly', level='WARNING') as logs,
                    ):
                        self.device.handle_gen1_message(topic, 1)
                    self.assertIn(topic, logs.output[0])

    def test_valid_channel_updates_item(self) -> None:
        items = self.sh.items
        assert items is not None
        for group in ('color', 'white', 'light'):
            with self.subTest(group=group):
                item = Item(
                    self.sh,
                    items,
                    f'test_{group}',
                    {'type': 'num', 'shelly_id': 'aabbcc', 'shelly_group': f'{group}:0', 'shelly_attr': 'power'},
                    items_instance=items,
                )
                items.add_item(f'test_{group}', item)
                self.device.parse_item(item)

                self.device.handle_gen1_message(f'shellies/{self.shelly_id}/{group}/0/power', 42)

                self.assertEqual(item(), 42)
