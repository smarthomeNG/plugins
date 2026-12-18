"""Shelly Plus Smoke: read alarm and mute through Gen2 MQTT callbacks."""

from pathlib import Path
from tempfile import TemporaryDirectory

from lib.config import parse
from lib.item.item import Item
from lib.shyaml import yaml_load

from .base import ShellyTestBase

SMOKE_ID = 'shellyplussmoke-aabbcc112233'
SMOKE_ANNOUNCE = {
    'id': SMOKE_ID,
    'gen': 2,
    'mac': 'AABBCC112233',
    'model': 'SNSN-0031Z',
    'ver': '1.0.0',
    'app': 'PlusSmoke',
}


class TestSmokeStatus(ShellyTestBase):
    def setUp(self) -> None:
        self.device = self.plugin()
        self.device.on_mqtt_announce(f'shellies/{SMOKE_ID}/announce', SMOKE_ANNOUNCE)
        items = self.sh.items
        assert items is not None
        alarm_item = items.return_item('smoke.alarm')
        mute_item = items.return_item('smoke.mute')
        assert alarm_item is not None
        assert mute_item is not None
        self.alarm_item = alarm_item
        self.mute_item = mute_item

    def test_status_notification_sets_and_clears_alarm_and_mute(self) -> None:
        for method in ('NotifyStatus', 'NotifyFullStatus'):
            for active in (True, False):
                with self.subTest(method=method, active=active):
                    with self.assertNoLogs('plugins.shelly', level='INFO'):
                        self.device.on_mqtt_gen2_events(
                            f'shellies/gen2/{SMOKE_ID}/events/rpc',
                            {
                                'src': SMOKE_ID,
                                'method': method,
                                'params': {'smoke:0': {'id': 0, 'alarm': active, 'mute': active}},
                            },
                        )

                    self.assertEqual(self.alarm_item(), active)
                    self.assertEqual(self.mute_item(), active)

    def test_partial_status_preserves_attribute_not_in_payload(self) -> None:
        self.device.on_mqtt_gen2_status(
            'shellies/gen2/status/rpc', {'src': SMOKE_ID, 'result': {'smoke:0': {'id': 0, 'alarm': True, 'mute': True}}}
        )

        self.device.on_mqtt_gen2_events(
            f'shellies/gen2/{SMOKE_ID}/events/rpc',
            {'src': SMOKE_ID, 'method': 'NotifyStatus', 'params': {'smoke:0': {'alarm': False}}},
        )

        self.assertFalse(self.alarm_item())
        self.assertTrue(self.mute_item())

    def test_unknown_smoke_attribute_is_logged_as_unhandled(self) -> None:
        with self.assertLogs('plugins.shelly', level='INFO') as captured:
            self.device.on_mqtt_gen2_status(
                'shellies/gen2/status/rpc', {'src': SMOKE_ID, 'result': {'smoke:0': {'unknown_smoke_attribute': True}}}
            )

        self.assertTrue(any('unknown_smoke_attribute' in message for message in captured.output))

    def test_struct_inherits_device_id_and_updates_status(self) -> None:
        metadata = yaml_load(str(Path(__file__).resolve().parents[1] / 'plugin.yaml'), ordered=True)
        assert metadata is not None
        struct = metadata['item_structs']['shellyplussmoke']
        with TemporaryDirectory() as directory:
            filename = Path(directory) / 'items.yaml'
            filename.write_text(
                'structured:\n    shelly_id: aabbcc112233\n    struct: shelly.shellyplussmoke\n', encoding='utf-8'
            )
            config = parse(str(filename), parseitems=True, struct_dict={'shelly.shellyplussmoke': struct})

        items = self.sh.items
        assert items is not None
        parent = Item(self.sh, items, 'structured', config['structured'], items_instance=items)
        items.add_item('structured', parent)
        children = {child.property.path: child for child in parent.return_children()}
        self.assertEqual(
            set(children),
            {
                'structured.alarm',
                'structured.mute',
                'structured.battery',
                'structured.voltage',
                'structured.available_updates',
                'structured.ip',
            },
        )
        for child in children.values():
            self.assertEqual(child.conf['shelly_id'], 'aabbcc112233')
            self.assertNotIn('shelly_type', child.conf)
            self.device.parse_item(child)
        self.device.on_mqtt_announce(f'shellies/{SMOKE_ID}/announce', SMOKE_ANNOUNCE)

        for active in (True, False):
            updates = {'stable': {'version': '1.7.0'}} if active else {}
            ip = '192.0.2.10' if active else '192.0.2.11'
            self.device.on_mqtt_gen2_events(
                f'shellies/gen2/{SMOKE_ID}/events/rpc',
                {
                    'src': SMOKE_ID,
                    'method': 'NotifyStatus',
                    'params': {
                        'smoke:0': {'id': 0, 'alarm': active, 'mute': active},
                        'devicepower:0': {'id': 0, 'battery': {'V': 3.00, 'percent': 100}},
                        'sys': {'available_updates': updates},
                        'wifi': {'sta_ip': ip},
                    },
                },
            )

            self.assertEqual(children['structured.alarm'](), active)
            self.assertEqual(children['structured.mute'](), active)
            self.assertEqual(children['structured.battery'](), 100)
            self.assertEqual(children['structured.voltage'](), 3.00)
            self.assertEqual(children['structured.available_updates'](), updates)
            self.assertEqual(children['structured.ip'](), ip)
            self.assertEqual(self.device.shelly_devices[SMOKE_ID]['new_fw'], '1.7.0' if active else False)

            self.device.on_mqtt_gen2_events(
                f'shellies/gen2/{SMOKE_ID}/events/rpc',
                {'src': SMOKE_ID, 'method': 'NotifyStatus', 'params': {'sys': {'uptime': 2}, 'wifi': {'rssi': -50}}},
            )

            self.assertEqual(children['structured.available_updates'](), updates)
            self.assertEqual(children['structured.ip'](), ip)

        self.device.on_mqtt_gen2_status(
            'shellies/gen2/status/rpc', {'src': SMOKE_ID, 'result': {'wifi': {'sta_ip': None}}}
        )

        self.assertEqual(children['structured.ip'](), '')
