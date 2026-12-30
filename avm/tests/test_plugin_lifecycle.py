"""Item writes, deferred read after write and plugin stop."""

import logging
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from lib.item._internal._pathresolution import find_attribute_with_instance
from plugins.avm import AVM, FritzAuthorizationError, FritzBoxConnector, FritzDevice, FritzHome, FritzHttpInterfaceError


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

    find_attribute_with_instance = find_attribute_with_instance


def create_plugin():
    plugin = object.__new__(AVM)
    plugin.logger = logging.getLogger(__name__)
    plugin.debug_log = False
    plugin.alive = True
    plugin.fritz_device = None
    plugin.fritz_home = None
    plugin.connector = None
    plugin.monitoring_service = None
    plugin._unreachable_interfaces = set()
    plugin._cycle = 60
    plugin._call_monitor = False
    plugin._smarthome_interfaces = []
    plugin._run_lock = threading.RLock()
    plugin._read_after_write_timers = {}
    plugin._read_after_write_lock = threading.RLock()
    plugin.get_fullname = lambda: 'avm'
    plugin.get_iattr_value = lambda conf, attribute, default=None: conf.get(attribute, default)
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

    def test_unavailable_value_is_logged(self):
        read, item = threading.Event(), Item(21)
        with self.assertLogs(__name__, 'WARNING') as logs:
            self.plugin.schedule_read_after_write(item, 'target_temperature', 0, 21, lambda: read.set())
            self.assertTrue(read.wait(2))
            for _ in range(100):
                if not self.plugin._read_after_write_timers:
                    break
                time.sleep(0.02)
        self.assertEqual(self.plugin._read_after_write_timers, {})
        self.assertEqual(len(logs.output), 1)
        self.assertIn('not available', logs.output[0])
        self.assertEqual(item.writes, [])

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

    def test_index_is_inherited_from_parent_and_checked(self):
        for avm_data_type, attribute, maximum in (
            ('wlanconfig', 'avm_wlan_index', 3),
            ('tam', 'avm_tam_index', 5),
            ('deflection_enable', 'avm_deflection_index', 32),
        ):
            for index, levels, expected in (
                (1, 0, 0),
                (maximum, 1, maximum - 1),
                (1, 2, None),
                (0, 0, None),
                (maximum + 1, 0, None),
            ):
                with self.subTest(attribute=attribute, index=index, levels=levels):
                    self.plugin.add_item.reset_mock()
                    item = Item(None, **{attribute: index})
                    for _ in range(levels):
                        item = Item(None, parent=item)
                    item.conf['avm_data_type'] = avm_data_type
                    self.plugin.parse_item(item)
                    self.assertEqual(self.plugin.add_item.called, expected is not None)
                    if expected is not None:
                        config = self.plugin.add_item.call_args.kwargs['config_data_dict']
                        self.assertEqual(config['index'], expected)

    def test_ignored_items_are_logged_once_with_reason(self):
        self.plugin._call_monitor = True
        for avm_data_type, conf, interfaces, reason in (
            ('tam', {}, (), "attribute 'avm_tam_index' is missing"),
            ('tam', {'avm_tam_index': 6}, (), "attribute 'avm_tam_index' is not in valid range 1-5"),
            ('network_device', {}, (), "attribute 'avm_mac' is missing"),
            ('aha_device', {}, (), "attribute 'avm_ain' is missing or belongs to another instance"),
            ('monitor_trigger', {'avm_incoming_allowed': '1'}, (), "attribute 'avm_target_number' is missing"),
            ('power', {'avm_ain': self.AIN}, (), "plugin parameter 'avm_smarthome' is not set"),
            ('unit_type', {'avm_ain': self.AIN}, ('aha',), 'it needs REST'),
            ('switch_mode', {'avm_ain': self.AIN}, ('rest',), 'it needs AHA'),
            ('unknown', {}, (), 'unknown avm_data_type'),
        ):
            with self.subTest(avm_data_type=avm_data_type, conf=conf):
                self.plugin._smarthome_interfaces = interfaces
                with self.assertLogs(self.plugin.logger, 'WARNING') as logs:
                    self.assertIsNone(self.plugin.parse_item(Item(None, avm_data_type=avm_data_type, **conf)))
                self.assertEqual(len(logs.output), 1)
                self.assertIn(f"avm_data_type '{avm_data_type}' will be ignored: {reason}", logs.output[0])
        self.plugin.add_item.assert_not_called()

    def test_vpn_hostname_is_inherited_from_up_to_two_levels(self):
        for levels, expected in ((0, 'phone'), (2, 'phone'), (3, None)):
            with self.subTest(levels=levels):
                item = Item(None, avm_vpn_hostname='phone')
                for _ in range(levels):
                    item = Item(None, parent=item)
                with mock.patch.object(self.device, '_poll_fritz_device', return_value=True) as poll:
                    self.assertTrue(self.device._update_item_value(item, 'network_device', 'mac'))
                poll.assert_called_once_with('network_device', 'mac', vpn_identifier=expected)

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


class TestRestart(unittest.TestCase):
    PARAMETERS = {
        'host': 'fritz.box',
        'ssl': True,
        'verify': True,
        'cycle': 60,
        'call_monitor': True,
        'avm_smarthome': 'rest+aha',
    }

    def setUp(self):
        self.items = {}
        self.jobs = {}
        patches = {
            'logger': logging.getLogger(__name__),
            'get_fullname': lambda _: 'avm',
            'get_parameter_value': lambda _, name: self.PARAMETERS.get(name, ''),
            'init_webinterface': mock.Mock(),
            'has_iattr': lambda _, conf, attribute: attribute in conf,
            'get_iattr_value': lambda _, conf, attribute, default=None: conf.get(attribute, default),
            'add_item': lambda _, item, config_data_dict: self.items.update({item: config_data_dict}),
            'get_item_config': lambda _, item: self.items[item],
            'get_item_list': lambda _, filter_key, filter_value: [
                item for item, config in self.items.items() if config.get(filter_key) == filter_value
            ],
            'scheduler_get': lambda _, name: self.jobs.get(name),
            'scheduler_add': lambda _, name, fct, **kwargs: self.jobs.update({name: fct}),
            'scheduler_remove': lambda _, name: self.jobs.pop(name, None),
        }
        for name, value in patches.items():
            patcher = mock.patch.object(AVM, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.classes = {}
        for name in ('SmartPlugin.__init__', 'FritzDevice', 'FritzBoxConnector', 'Callmonitor'):
            patcher = mock.patch(f'plugins.avm.{name}', side_effect=None)
            self.classes[name] = patcher.start()
            self.addCleanup(patcher.stop)
        # a new object for each connection
        for name in ('FritzDevice', 'FritzBoxConnector', 'Callmonitor'):
            self.classes[name].side_effect = lambda *args, **kwargs: mock.Mock()
        self.plugin = AVM(None)
        self.uptime = self.parse('uptime')
        self.temperature = self.parse('current_temperature', avm_ain='1')
        self.event = self.parse('call_event')

    def parse(self, avm_data_type, **conf):
        item = Item(None, avm_data_type=avm_data_type, **conf)
        self.plugin.parse_item(item)
        return item

    def test_connections_are_established_by_run(self):
        self.classes['FritzDevice'].assert_not_called()
        self.classes['FritzBoxConnector'].assert_not_called()
        self.assertEqual(set(self.items), {self.uptime, self.temperature, self.event})

        self.plugin.run()
        self.assertTrue(self.plugin.alive)
        self.assertEqual(set(self.jobs), {'poll_tr064', 'poll_smarthome'})
        self.plugin.monitoring_service.set_callmonitor_item_values_initially.assert_called_once_with()

    def test_restart_creates_new_connections(self):
        self.plugin.run()
        first = (
            self.plugin.fritz_device,
            self.plugin.fritz_home,
            self.plugin.connector,
            self.plugin.monitoring_service,
        )
        self.items[self.uptime]['error_count'] = 2
        self.plugin.stop()
        self.assertFalse(self.plugin.alive)
        self.assertEqual(self.jobs, {})
        first[2].logout.assert_called_once_with()
        first[3].disconnect.assert_called_once_with()

        self.plugin.run()
        second = (
            self.plugin.fritz_device,
            self.plugin.fritz_home,
            self.plugin.connector,
            self.plugin.monitoring_service,
        )
        for old, new in zip(first, second):
            self.assertIsNotNone(new)
            self.assertIsNot(old, new)
        self.assertEqual(set(self.jobs), {'poll_tr064', 'poll_smarthome'})
        self.assertIs(self.jobs['poll_tr064'], self.plugin.fritz_device.cyclic_item_update)
        self.assertEqual(self.items[self.uptime]['error_count'], 0)
        AVM.init_webinterface.assert_called_once()

    def test_second_run_does_not_connect_again(self):
        self.plugin.run()
        self.plugin.run()
        self.classes['FritzDevice'].assert_called_once()

    def test_items_are_parsed_while_stopped(self):
        self.plugin.run()
        self.assertFalse(self.plugin.fritz_home.use_device_statistics)
        self.plugin.stop()
        items = [self.parse('wan_ip'), self.parse('statistics_energy', avm_ain='1'), self.parse('call_direction')]
        for item in items:
            self.assertIn(item, self.items)
        self.plugin.run()
        self.assertTrue(self.plugin.fritz_home.use_device_statistics)

    def test_connection_failed_at_start_is_repeated_by_restart(self):
        create = self.classes['FritzDevice'].side_effect
        self.classes['FritzDevice'].side_effect = FritzAuthorizationError('Error 401')
        with self.assertLogs(__name__, 'WARNING'):
            self.plugin.run()
        self.assertIsNone(self.plugin.fritz_device)
        self.assertIsNone(self.plugin.monitoring_service)
        self.assertEqual(self.jobs, {})

        self.classes['FritzDevice'].side_effect = create
        self.plugin.stop()
        self.plugin.run()
        self.assertEqual(set(self.jobs), {'poll_tr064', 'poll_smarthome'})
        self.assertIsNotNone(self.plugin.monitoring_service)

    def test_items_without_cycle_are_read_once(self):
        for item in (self.uptime, self.temperature):
            self.items[item]['avm_data_cycle'] = 0
        with mock.patch.object(AVM, 'scheduler_add') as scheduler_add:
            self.plugin.run()
        self.assertEqual([call.args[0] for call in scheduler_add.call_args_list], ['poll_tr064', 'poll_smarthome'])
        for call in scheduler_add.call_args_list:
            self.assertNotIn('cycle', call.kwargs)
            self.assertTrue(call.kwargs['cron'].startswith('init+'))

    def test_unreachable_device_is_connected_later(self):
        create = self.classes['FritzDevice'].side_effect
        self.classes['FritzDevice'].side_effect = lambda *args: mock.Mock(connected=False)
        self.classes['FritzBoxConnector'].side_effect = lambda *args: mock.Mock(
            login=mock.Mock(side_effect=FritzHttpInterfaceError('offline'))
        )
        with self.assertLogs(__name__, 'WARNING'):
            self.plugin.run()
        self.assertIsNone(self.plugin.fritz_device)
        self.assertIsNone(self.plugin.fritz_home)
        self.assertEqual(set(self.jobs), {'connect'})

        # nothing is done as long as the device is not reachable
        self.classes['FritzDevice'].reset_mock()
        with mock.patch.object(self.plugin, '_is_reachable', return_value=False):
            self.jobs['connect']()
        self.classes['FritzDevice'].assert_not_called()

        self.classes['FritzDevice'].side_effect = create
        self.classes['FritzBoxConnector'].side_effect = lambda *args: mock.Mock()
        with mock.patch.object(self.plugin, '_is_reachable', side_effect=lambda name: name != 'call_monitor'):
            self.jobs['connect']()
        device = self.plugin.fritz_device
        self.assertEqual(set(self.jobs), {'connect', 'poll_tr064', 'poll_smarthome'})
        self.assertIsNone(self.plugin.monitoring_service)

        with mock.patch.object(self.plugin, '_is_reachable', return_value=True):
            self.jobs['connect']()
        self.assertIs(self.plugin.fritz_device, device)
        self.assertEqual(set(self.jobs), {'poll_tr064', 'poll_smarthome'})
        self.plugin.monitoring_service.set_callmonitor_item_values_initially.assert_called_once_with()

    def test_refused_login_is_not_repeated(self):
        self.classes['FritzDevice'].side_effect = FritzAuthorizationError('Error 401')
        self.classes['FritzBoxConnector'].side_effect = lambda *args: mock.Mock(
            login=mock.Mock(side_effect=FritzAuthorizationError('Login failed'))
        )
        with self.assertLogs(__name__, 'WARNING'):
            self.plugin.run()
        self.assertEqual(self.jobs, {})

    def test_stop_ends_tries_to_connect(self):
        self.classes['FritzDevice'].side_effect = lambda *args: mock.Mock(connected=False)
        with self.assertLogs(__name__, 'WARNING'):
            self.plugin.run()
        connect = self.jobs['connect']
        self.plugin.stop()
        self.assertEqual(self.jobs, {})
        connect()
        self.assertIsNone(self.plugin.fritz_device)

    def test_reachable_uses_port_of_interface(self):
        self.classes['FritzBoxConnector']._get_prefixed_host = FritzBoxConnector._get_prefixed_host
        with mock.patch('plugins.avm.socket.create_connection') as create_connection:
            for interface, port in (('smarthome', 443), ('call_monitor', 1012)):
                self.assertTrue(self.plugin._is_reachable(interface))
                self.assertEqual(create_connection.call_args.args, (('fritz.box', port),))
            create_connection.side_effect = ConnectionRefusedError
            self.assertFalse(self.plugin._is_reachable('smarthome'))

    def test_vpn_items_are_ignored_by_repeater(self):
        item = self.parse('device_vpn', avm_mac='00:00:00:00:00:01')
        self.classes['FritzDevice'].side_effect = lambda *args: mock.Mock(is_fritzbox=lambda: False)
        with self.assertLogs(__name__, 'WARNING') as logs:
            self.plugin.run()
        self.assertIn('only supported by FRITZ!Box', logs.output[0])
        self.assertEqual(self.items[item]['error_count'], 2)
        self.assertEqual(self.items[self.uptime]['error_count'], 0)

    def test_stop_waits_for_running_start(self):
        connecting, finish = threading.Event(), threading.Event()

        def connect(*args):
            connecting.set()
            finish.wait(5)
            return mock.Mock()

        self.classes['FritzDevice'].side_effect = connect
        start = threading.Thread(target=self.plugin.run)
        stop = threading.Thread(target=self.plugin.stop)
        start.start()
        self.assertTrue(connecting.wait(5))
        stop.start()
        finish.set()
        start.join(5)
        stop.join(5)
        self.assertFalse(self.plugin.alive)
        self.assertIsNone(self.plugin.fritz_device)
        self.assertEqual(self.jobs, {})


if __name__ == '__main__':
    unittest.main()
