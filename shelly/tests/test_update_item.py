"""Write-back callbacks are only registered for supported controls."""

from unittest import mock

from lib.item.item import Item

from .base import ShellyTestBase
from .test_flood import FLOOD_ANNOUNCE, FLOOD_ID


class TestItemWriteback(ShellyTestBase):
    def test_sensor_items_do_not_register_writeback(self) -> None:
        plugin = self.plugin()
        items = self.sh.items
        assert items is not None
        legacy_flood = Item(
            self.sh,
            items,
            'legacy_flood',
            {'type': 'bool', 'shelly_id': 'AABBCCDDEEFF', 'shelly_type': 'shellyflood', 'shelly_attr': 'flood'},
            items_instance=items,
        )
        items.add_item('legacy_flood', legacy_flood)
        sensors = [legacy_flood]
        for path in ('flood.alarm', 'flood.rain_sensor', 'smoke.alarm', 'smoke.mute', 'trv.battery'):
            item = items.return_item(path)
            assert item is not None
            sensors.append(item)

        for discovered in (False, True):
            if discovered:
                plugin.on_mqtt_announce(f'shellies/{FLOOD_ID}/announce', FLOOD_ANNOUNCE)
            for item in sensors:
                with self.subTest(item=item.id(), discovered=discovered):
                    self.assertIsNone(plugin.parse_item(item))

    def test_controls_publish_and_warn_until_discovered(self) -> None:
        plugin = self.plugin()
        items = self.sh.items
        assert items is not None
        for generation, group, attribute, legacy in (
            ('1', 'switch:0', 'output', False),
            ('1', 'color:0', 'on', False),
            ('1', 'white:0', 'on', False),
            ('1', 'light:0', 'on', False),
            ('1', 'global', 'relay', True),
            ('2', 'switch:0', 'output', False),
            ('3', 'switch:0', 'output', False),
        ):
            with self.subTest(generation=generation, group=group, legacy=legacy):
                conf = {'type': 'bool', 'shelly_id': 'AABBCCDDEEFF', 'shelly_group': group, 'shelly_attr': attribute}
                if legacy:
                    conf['shelly_type'] = 'shelly1'
                path = f'control_{generation}_{group.replace(":", "_")}_{legacy}'
                item = Item(self.sh, items, path, conf, items_instance=items)
                item(True)
                callback = plugin.parse_item(item)
                self.assertIsNotNone(callback)
                assert callback is not None
                with mock.patch.object(plugin, 'publish_topic') as publish:
                    with self.assertLogs('plugins.shelly', level='WARNING') as logs:
                        callback(item, caller='test')
                    self.assertIn('not discovered yet', logs.output[0])
                    publish.assert_not_called()

                    shelly_id = 'shelly1-AABBCCDDEEFF'
                    config = plugin.get_item_config(item)
                    config.update({'shelly_id': shelly_id, 'gen': generation})
                    plugin.shelly_devices[shelly_id] = {'gen': generation}
                    callback(item, caller='test')

                if generation == '1':
                    channel = 'relay' if legacy or group.startswith('switch:') else group.split(':')[0]
                    expected = f'shellies/{shelly_id}/{channel}/0/command'
                    self.assertEqual(publish.call_args.args[:2], (expected, True))
                else:
                    self.assertEqual(publish.call_args.args[0], f'shellies/gen2/{shelly_id}/rpc')
                    self.assertEqual(publish.call_args.args[1]['method'], 'Switch.Set')
                    self.assertEqual(publish.call_args.args[1]['params'], {'id': 0, 'on': True})
