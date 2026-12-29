"""Item writes, deferred read after write and plugin stop."""

import logging
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from plugins.avm import AVM, FritzBoxConnector, FritzDevice, FritzHome


class Item:
    def __init__(self, value, parent=None, **conf):
        self.value = value
        self.parent = parent
        self.conf = conf
        self.property = SimpleNamespace(path='test.item')
        self.written = threading.Event()
        self.writes = []

    def __call__(self, value=None, caller=None):
        if caller is not None:
            self.writes.append((value, caller))
            self.written.set()
        return self.value

    def return_parent(self):
        # the parent of a top level item is no item and has no conf
        return self.parent or object()

    def _is_top_of_item_tree(self):
        return self.parent is None


def create_plugin():
    plugin = object.__new__(AVM)
    plugin.logger = logging.getLogger(__name__)
    plugin.debug_log = False
    plugin.alive = True
    plugin.fritz_device = None
    plugin.fritz_home = None
    plugin.connector = None
    plugin.monitoring_service = None
    plugin._cycle = 60
    plugin._read_after_write_timers = {}
    plugin._read_after_write_lock = threading.RLock()
    plugin.get_fullname = lambda: 'avm'
    plugin.get_iattr_value = lambda conf, attribute: conf.get(attribute)
    plugin.has_iattr = lambda conf, attribute: attribute in conf
    plugin.scheduler_remove = mock.Mock()
    plugin.add_item = mock.Mock()
    return plugin


def create_device(plugin):
    device = object.__new__(FritzDevice)
    device._plugin_instance = plugin
    device.logger = plugin.logger
    device.debug_log = False
    device._data_cache = {}
    device._session = mock.Mock()
    device.default_connection_service = 'IP'
    device.connected = True
    plugin.fritz_device = device
    return device


class TestReadAfterWrite(unittest.TestCase):
    def setUp(self):
        self.plugin = create_plugin()
        self.addCleanup(self.plugin._cancel_read_after_write)

    def test_value_is_read_without_blocking(self):
        item = Item(True)
        start = time.monotonic()
        self.plugin.schedule_read_after_write(item, 'tam', 0.3, True, lambda: True)
        self.assertLess(time.monotonic() - start, 0.2)
        self.assertEqual(item.writes, [])

        self.assertTrue(item.written.wait(5))
        self.assertEqual(item.writes, [(True, 'avm')])
        self.assertEqual(self.plugin._read_after_write_timers, {})

    def test_new_write_replaces_pending_read(self):
        item = Item(True)
        outdated = mock.Mock(return_value=False)
        self.plugin.schedule_read_after_write(item, 'tam', 0.2, False, outdated)
        self.plugin.schedule_read_after_write(item, 'tam', 0.4, True, lambda: True)

        self.assertTrue(item.written.wait(5))
        outdated.assert_not_called()
        self.assertEqual(item.writes, [(True, 'avm')])

    def test_stop_cancels_pending_read(self):
        item = Item(True)
        read = mock.Mock(return_value=True)
        self.plugin.schedule_read_after_write(item, 'tam', 0.2, True, read)
        self.plugin.stop()

        time.sleep(0.4)
        read.assert_not_called()

    def test_result_is_dropped_if_plugin_stops_while_reading(self):
        item = Item(True)
        reading, finish = threading.Event(), threading.Event()

        def read():
            reading.set()
            finish.wait(5)
            return True

        self.plugin.schedule_read_after_write(item, 'tam', 0, True, read)
        timer = next(t for t in threading.enumerate() if t.name == 'avm_read_after_write')
        self.assertTrue(reading.wait(5))
        self.plugin.stop()
        finish.set()
        timer.join(5)
        self.assertEqual(item.writes, [])

    def test_result_of_running_read_does_not_replace_newer_value(self):
        for newer_write in (
            lambda item: self.plugin.schedule_read_after_write(item, 'tam', 0, True, lambda: True),
            lambda item: self.plugin.update_item(item, caller='test'),
        ):
            with self.subTest():
                item = Item(True, avm_data_type='unknown')
                reading, finish = threading.Event(), threading.Event()

                def read(reading=reading, finish=finish):
                    reading.set()
                    finish.wait(5)
                    return False

                self.plugin.schedule_read_after_write(item, 'tam', 0, False, read)
                timer = self.plugin._read_after_write_timers[item]
                self.assertTrue(reading.wait(5))
                newer_write(item)
                finish.set()
                timer.join(5)
                deadline = time.monotonic() + 5
                while self.plugin._read_after_write_timers and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertNotIn((False, 'avm'), item.writes)

    def test_mismatch_and_errors_are_logged(self):
        for read, level, text in (
            (lambda: False, 'WARNING', 'FAILED'),
            (mock.Mock(side_effect=KeyError('ain')), 'ERROR', 'KeyError'),
        ):
            with self.subTest(text=text), self.assertLogs(self.plugin.logger, level) as logs:
                self.plugin.schedule_read_after_write(Item(True), 'tam', 0, True, read)
                deadline = time.monotonic() + 5
                while not logs.output and time.monotonic() < deadline:
                    time.sleep(0.01)
            self.assertIn(text, logs.output[0])

    def test_aha_write_schedules_read(self):
        home = object.__new__(FritzHome)
        home._plugin_instance = self.plugin
        home.logger = self.plugin.logger
        home.debug_log = False
        home.update_items_of_ain = mock.Mock()
        self.plugin.get_item_config = lambda item: {'index': '12345'}
        item = Item(True)
        with (
            mock.patch.object(home, 'set_switch_state', return_value=True),
            mock.patch.object(home, 'get_switch_state', return_value=True) as getter,
        ):
            home.handle_updated_item(item, 'switch_state', 0.1)
            self.assertTrue(item.written.wait(5))
        getter.assert_called_once_with('12345')


class TestTr064Items(unittest.TestCase):
    AIN = '11657 0123456'

    def setUp(self):
        self.plugin = create_plugin()
        self.device = create_device(self.plugin)

    def test_reboot_item_reboots_only_on_true(self):
        reboot = mock.Mock(return_value={})
        self.device.client = SimpleNamespace(
            InternetGatewayDevice=SimpleNamespace(DeviceConfig=SimpleNamespace(Reboot=reboot))
        )
        self.plugin.update_item(Item(False, avm_data_type='reboot'), caller='test')
        reboot.assert_not_called()
        self.plugin.update_item(Item(True, avm_data_type='reboot'), caller='test')
        reboot.assert_called_once_with()

    def test_reboot_without_tr064_is_logged(self):
        self.plugin.fritz_device = None
        with self.assertLogs(self.plugin.logger, 'WARNING'):
            self.plugin.update_item(Item(True, avm_data_type='reboot'), caller='test')

    def test_aha_device_is_parsed_written_and_read(self):
        item = Item(True, avm_data_type='aha_device', avm_ain=self.AIN, avm_read_after_write=0.1)
        self.assertEqual(self.plugin.parse_item(item), self.plugin.update_item)
        config = self.plugin.add_item.call_args.kwargs['config_data_dict']
        self.assertEqual(config['index'], self.AIN)
        self.plugin.get_item_config = lambda _: config

        service = SimpleNamespace(
            SetSwitch=mock.Mock(return_value={}),
            GetSpecificDeviceInfos=mock.Mock(return_value={'NewSwitchState': 'ON'}),
        )
        self.device.client = SimpleNamespace(InternetGatewayDevice=SimpleNamespace(X_AVM_DE_Homeauto=service))
        self.plugin.update_item(item, caller='test')

        service.SetSwitch.assert_called_once_with(NewAIN=self.AIN, NewSwitchState='ON')
        self.assertTrue(item.written.wait(5))
        service.GetSpecificDeviceInfos.assert_called_once_with(NewAIN=self.AIN)
        self.assertEqual(item.writes, [(True, 'avm')])

    def test_failed_read_of_aha_device_is_not_taken_for_off(self):
        self.plugin.get_item_config = lambda _: {'index': self.AIN}
        for response in (714, {}, {'NewSwitchState': 'UNDEFINED'}):
            service = SimpleNamespace(GetSpecificDeviceInfos=mock.Mock(return_value=response))
            self.device.client = SimpleNamespace(InternetGatewayDevice=SimpleNamespace(X_AVM_DE_Homeauto=service))
            with self.subTest(response=response):
                self.assertIsNot(self.device._poll_fritz_device('aha_device', self.AIN, enforce_read=True), False)
                if response == {'NewSwitchState': 'UNDEFINED'}:
                    continue
                item = Item(False)
                with self.assertLogs(self.plugin.logger, 'ERROR'):
                    self.plugin.schedule_read_after_write(
                        item, 'aha_device', 0, False, lambda: self.device._read_back('aha_device', self.AIN)
                    )
                    timer = self.plugin._read_after_write_timers.get(item)
                    if timer:
                        timer.join(5)
                self.assertEqual(item.writes, [])

    def test_aha_device_without_ain_is_ignored(self):
        with self.assertLogs(self.plugin.logger, 'WARNING'):
            self.assertIsNone(self.plugin.parse_item(Item(True, avm_data_type='aha_device')))
        self.plugin.add_item.assert_not_called()

    def test_ain_is_inherited_from_up_to_five_levels(self):
        for levels, expected in ((0, True), (1, True), (5, True), (6, False)):
            with self.subTest(levels=levels):
                self.plugin.add_item.reset_mock()
                conf = {'avm_data_type': 'aha_device'}
                item = Item(None, avm_ain=self.AIN)
                for _ in range(levels):
                    item = Item(None, parent=item)
                item.conf.update(conf)
                self.plugin.parse_item(item)
                self.assertEqual(self.plugin.add_item.called, expected)
                if expected:
                    self.assertEqual(self.plugin.add_item.call_args.kwargs['config_data_dict']['index'], self.AIN)

    def test_closest_ain_wins(self):
        top = Item(None, avm_ain='far')
        item = Item(True, parent=Item(None, parent=top, avm_ain='near'), avm_data_type='aha_device')
        self.plugin.parse_item(item)
        self.assertEqual(self.plugin.add_item.call_args.kwargs['config_data_dict']['index'], 'near')

    def test_tam_and_deflection_send_index(self):
        tam = mock.Mock(return_value={})
        deflection = mock.Mock(return_value={})
        self.device.client = SimpleNamespace(
            InternetGatewayDevice=SimpleNamespace(
                X_AVM_DE_TAM=SimpleNamespace(SetEnable=tam),
                X_AVM_DE_OnTel=SimpleNamespace(SetDeflectionEnable=deflection),
            )
        )
        self.plugin.get_item_config = lambda _: {'index': 1}
        self.device.handle_updated_item(Item(True), 'tam', 0)
        self.device.handle_updated_item(Item(False), 'deflection_enable', 0)
        tam.assert_called_once_with(NewIndex=1, NewEnable=1)
        deflection.assert_called_once_with(NewDeflectionId=1, NewEnable=0)


class TestSwallowedErrors(unittest.TestCase):
    def test_attribute_error_is_logged(self):
        plugin = create_plugin()
        plugin.fritz_device = object()
        with self.assertLogs(plugin.logger, 'DEBUG') as logs:
            self.assertIsNone(plugin.cancel_call())
        self.assertIn('AVM.cancel_call: AttributeError', logs.output[0])

    def test_key_error_is_logged(self):
        home = object.__new__(FritzHome)
        home.logger = logging.getLogger(__name__)
        with (
            mock.patch.object(home, 'get_devices_as_dict', return_value={}),
            self.assertLogs(home.logger, 'DEBUG') as logs,
        ):
            self.assertIsNone(home.get_level('unknown'))
        self.assertIn("FritzHome.get_level: KeyError('unknown')", logs.output[-1])


class TestStop(unittest.TestCase):
    def test_failing_logout_does_not_prevent_cleanup(self):
        plugin = create_plugin()
        device = create_device(plugin)
        connector = FritzBoxConnector('fritz.box', False, False, 'user', 'password', plugin.logger)
        connector.sid = '1234567890abcdef'
        session = connector.session = mock.Mock()
        session.get.side_effect = requests.exceptions.ConnectionError('offline')
        monitor = mock.Mock()
        plugin.connector = connector
        plugin.fritz_home = FritzHome(connector, 0, plugin)
        plugin.monitoring_service = monitor

        with self.assertLogs(plugin.logger, 'WARNING'):
            plugin.stop()

        self.assertEqual(session.get.call_args.kwargs['timeout'], 10)
        device._session.close.assert_called_once_with()
        session.close.assert_called_once_with()
        monitor.disconnect.assert_called_once_with()
        self.assertIsNone(plugin.fritz_device)
        self.assertIsNone(plugin.fritz_home)
        self.assertIsNone(plugin.connector)
        self.assertIsNone(plugin.monitoring_service)
        plugin.stop()


if __name__ == '__main__':
    unittest.main()
