"""Shelly Flood Gen1 status handling."""

from .base import ShellyTestBase

FLOOD_ID = 'shellyflood-AABBCCDDEEFF'
FLOOD_ANNOUNCE = {
    'id': FLOOD_ID,
    'model': 'SHWT-1',
    'mac': 'AABBCCDDEEFF',
    'ip': '192.0.2.10',
    'new_fw': False,
    'fw_ver': '20230913-112632/v1.14.0-gcb84623',
}


class TestFloodStatus(ShellyTestBase):
    def setUp(self) -> None:
        self.device = self.plugin()
        self.device.on_mqtt_announce(f'shellies/{FLOOD_ID}/announce', FLOOD_ANNOUNCE)
        items = self.sh.items
        assert items is not None
        alarm = items.return_item('flood.alarm')
        rain_sensor = items.return_item('flood.rain_sensor')
        assert alarm is not None
        assert rain_sensor is not None
        self.alarm = alarm
        self.rain_sensor = rain_sensor

    def test_sensor_topic_updates_flood_alarm(self) -> None:
        for value in (True, False):
            with self.subTest(value=value), self.assertNoLogs('plugins.shelly', level='INFO'):
                self.device.on_mqtt_gen1_message(f'shellies/{FLOOD_ID}/sensor/flood', value)
                self.assertEqual(self.alarm(), value)

    def test_info_updates_flood_and_rain_sensor(self) -> None:
        for value in (True, False):
            with self.subTest(value=value), self.assertNoLogs('plugins.shelly', level='INFO'):
                self.device.on_mqtt_gen1_message(
                    f'shellies/{FLOOD_ID}/info', {'flood': value, 'rain_sensor': not value}
                )
                self.assertEqual(self.alarm(), value)
                self.assertEqual(self.rain_sensor(), not value)
