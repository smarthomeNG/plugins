#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Reading of sensors by the rpi1wire plugin, with files as written by the 1-Wire driver."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugins.rpi1wire import Rpi1Wire
from tests.sdp_harness import load_plugin

SENSOR = '28-0215018970ff'
OTHER = '10-000802b5a3c1'
ITEMS = f"""
w1:
    living:
        type: num
        rpi1wire_id: {SENSOR}
    copy:
        type: num
        rpi1wire_id: {SENSOR}
    count:
        type: num
        rpi1wire_sys: count
    list:
        type: str
        rpi1wire_sys: list
    update:
        type: bool
        rpi1wire_sys: update
"""


class TestSensors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = Path(tmp.name) / 'devices'
        (self.bus / 'w1_bus_master1').mkdir(parents=True)
        patcher = mock.patch.object(Rpi1Wire, '_is_raspberrypi', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rig = load_plugin(
            tmp.name, 'plugins.rpi1wire', 'Rpi1Wire', ITEMS, params={'dirname': str(self.bus), 'cycle': 120}
        )
        self.plugin = self.rig.plugin
        self.plugin.alive = True

    def write(self, sensor, millidegrees, checksum='YES'):
        folder = self.bus / sensor
        folder.mkdir(exist_ok=True)
        data = '53 01 4b 46 7f ff 0d 10 e9'
        (folder / 'w1_slave').write_text(f'{data} : crc=e9 {checksum}\n{data} t={millidegrees}\n')

    def value(self, name):
        return self.rig.item(f'w1.{name}')()

    def test_sensor_sets_all_its_items(self):
        self.write(SENSOR, 21187)
        self.write(OTHER, -1250)
        self.plugin.update_sensors()
        self.assertEqual([21.2, 21.2], [self.value('living'), self.value('copy')])
        self.assertEqual(2, self.value('count'))
        self.assertEqual(f'{OTHER}, {SENSOR}', self.value('list'))
        self.assertEqual(-1.2, self.plugin._sensordata[OTHER]['value'])

    def test_wrong_checksum_and_missing_sensor_keep_the_value(self):
        self.write(SENSOR, 21187)
        self.plugin.update_sensors()
        with mock.patch.object(self.plugin.logger, 'warning') as warning:
            self.write(SENSOR, 0, checksum='NO')
            self.plugin.update_sensors()
            self.plugin.update_sensors()
            self.assertEqual(1, self.value('count'))
            (self.bus / SENSOR / 'w1_slave').unlink()
            self.plugin.update_sensors()
        self.assertEqual(21.2, self.value('living'))
        warning.assert_called_once()
        self.write(SENSOR, 0)
        self.plugin.update_sensors()
        self.assertEqual(0, self.value('living'))

    def test_missing_directory_is_reported_once(self):
        self.plugin.dirname = str(self.bus / 'missing')
        with mock.patch.object(self.plugin.logger, 'warning') as warning:
            self.plugin.get_sensors()
            self.plugin.get_sensors()
        warning.assert_called_once()

    def test_update_item_triggers_reading_and_is_reset(self):
        with mock.patch.object(self.plugin, 'scheduler_trigger') as trigger:
            self.rig.item('w1.update')(True, 'test')
            trigger.assert_called_once()
            self.plugin.update_sensors()
            self.assertFalse(self.value('update'))
            trigger.assert_called_once()

    def test_stop_removes_the_scheduler_and_the_plugin_can_run_again(self):
        jobs = []
        self.plugin.scheduler_add = lambda name, *args, **kwargs: jobs.append(name)
        self.plugin.scheduler_remove_all = jobs.clear
        for _ in range(2):
            self.plugin.run()
            self.assertEqual(['rpi1wire'], jobs)
            self.plugin.stop()
            self.assertEqual([], jobs)
