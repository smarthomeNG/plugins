"""Connection and events of the call monitor."""

import datetime
import socket
import threading
import time
import unittest
from unittest import mock

from plugins.avm import Callmonitor, FritzDevice
from plugins.avm.tests.test_plugin_lifecycle import Item, create_plugin

INCOMING_CALL = ('RING;0;0891234567;1234;SIP0;', 'CONNECT;0;10;0891234567;', 'DISCONNECT;0;5;')
OUTGOING_CALL = ('CALL;1;10;1234;0891234567;SIP0;', 'CONNECT;1;10;0891234567;', 'DISCONNECT;1;5;')
START_VALUES = (
    'is_call',
    'call_event',
    'last_caller',
    'last_number',
    'last_called_number',
    'last_call_date',
    'call_duration',
)


class TestEvents(unittest.TestCase):
    def create_monitor(self, callback=lambda number: number, **monitor_item_types):
        """Create a call monitor without connection having items by avm_data_type"""
        plugin = create_plugin()
        self.items = {avm_data_type: Item(None) for avm_data_type in monitor_item_types}
        configs = {
            self.items[avm_data_type]: {'avm_data_type': avm_data_type, 'monitor_item_type': monitor_item_type}
            for avm_data_type, monitor_item_type in monitor_item_types.items()
        }
        plugin.get_item_config = configs.get
        plugin.get_item_list = lambda filter_key, filter_value: [
            item for item, config in configs.items() if config.get(filter_key) == filter_value
        ]
        monitor = object.__new__(Callmonitor)
        monitor._plugin_instance = plugin
        monitor.logger = plugin.logger
        monitor.debug_log = False
        monitor._callback = callback
        monitor._call_monitor_incoming_filter = ''
        monitor._calls = {}
        monitor._connected = {}
        monitor._ignored_calls = set()
        monitor._counters = {}
        monitor._counter_lock = threading.RLock()
        monitor._stop_listening = threading.Event()
        return monitor

    def get_values(self, avm_data_type):
        return [value for value, _ in self.items[avm_data_type].writes]

    def test_direction_does_not_change_during_a_call(self):
        for events, direction in ((INCOMING_CALL, 'incoming'), (OUTGOING_CALL, 'outgoing')):
            with self.subTest(direction=direction):
                monitor = self.create_monitor(call_direction='generic', call_event='generic')
                for event in events:
                    monitor._parse_line(f'28.12.26 10:00:00;{event}')
                self.assertEqual(self.get_values('call_direction'), [direction])
                self.assertEqual(self.get_values('call_event')[1:], ['connect', 'disconnect'])

    def test_call_is_processed_without_phonebook(self):
        def callback(number):
            self.assertEqual(self.get_values(state), [True], 'state must not wait for the phonebook')
            raise OSError('timeout')

        for event, direction in ((INCOMING_CALL[0], 'incoming'), (OUTGOING_CALL[0], 'outgoing')):
            with self.subTest(direction=direction), self.assertLogs(level='WARNING'):
                caller, state = f'last_caller_{direction}', f'is_call_{direction}'
                monitor = self.create_monitor(callback, **{caller: direction, state: direction})
                monitor._parse_line(f'28.12.26 10:00:00;{event}')
                self.assertEqual(self.get_values(caller), ['0891234567'])

    def test_values_during_calls(self):
        numbers = {'incoming': ('0891234567', '1234'), 'outgoing': ('1234', '0891234567')}
        for events, direction in ((INCOMING_CALL, 'incoming'), (OUTGOING_CALL, 'outgoing')):
            with self.subTest(direction=direction):
                names = [f'{name}_{direction}' for name in START_VALUES]
                monitor = self.create_monitor(lambda number: 'Anna', **dict.fromkeys(names, 'any'))
                for event in events:
                    monitor._parse_line(f'28.12.26 10:00:00;{event}')

                self.assertEqual(self.get_values(f'is_call_{direction}'), [True, False])
                self.assertEqual(self.get_values(f'call_event_{direction}')[1:], ['connect', 'disconnect'])
                self.assertEqual(self.get_values(f'last_caller_{direction}'), ['Anna'])
                self.assertEqual(self.get_values(f'last_call_date_{direction}'), ['28.12.26 10:00:00'])
                call_from, call_to = numbers[direction]
                self.assertEqual(self.get_values(f'last_number_{direction}'), [call_from])
                self.assertEqual(self.get_values(f'last_called_number_{direction}'), [call_to])
                durations = self.get_values(f'call_duration_{direction}')
                self.assertEqual((durations[0], durations[-1]), (0, 5), 'the device reports the exact duration')
                self.assertEqual((monitor._calls, monitor._connected, monitor._counters), ({}, {}, {}))

    def test_trigger_and_filter(self):
        monitor = self.create_monitor(monitor_trigger='trigger', is_call_incoming='incoming')
        trigger = self.items['monitor_trigger']
        monitor._plugin_instance.get_item_config(trigger).update(avm_incoming_allowed='0891', avm_target_number='1234')
        monitor._call_monitor_incoming_filter = '1234'
        for call_from, call_to, values, states in (
            ('0891', '1234', [0, 1], [True]),
            ('0892', '1234', [0], [True]),
            ('0891', '1235', [], []),
        ):
            with self.subTest(call_from=call_from, call_to=call_to):
                trigger.writes.clear()
                self.items['is_call_incoming'].writes.clear()
                monitor._parse_line(f'28.12.26 10:00:00;RING;0;{call_from};{call_to};SIP0;')
                self.assertEqual(self.get_values('monitor_trigger'), values)
                self.assertEqual(self.get_values('is_call_incoming'), states)

    def feed(self, monitor, *events):
        for event in events:
            monitor._parse_line(f'29.12.26 10:00:00;{event}')

    def test_filtered_call_is_ignored_completely(self):
        names = ('call_event', 'call_direction', 'monitor_trigger', 'is_call_incoming', 'call_event_incoming')
        monitor = self.create_monitor(**dict.fromkeys(names, 'any'))
        monitor._plugin_instance.get_item_config(self.items['monitor_trigger']).update(
            avm_incoming_allowed='0891', avm_target_number='5678'
        )
        monitor._call_monitor_incoming_filter = '1234'
        self.feed(monitor, 'RING;0;0891;5678;SIP0;', 'CONNECT;0;10;0891;', 'DISCONNECT;0;5;')
        self.assertEqual({name: self.get_values(name) for name in names}, dict.fromkeys(names, []))
        self.assertEqual((monitor._calls, monitor._ignored_calls), ({}, set()))

        # outgoing calls are not filtered, even with the ID of a former ignored call
        self.feed(monitor, 'CALL;0;10;5678;0891;SIP0;', 'DISCONNECT;0;0;')
        self.assertEqual(self.get_values('call_event'), ['call', 'disconnect'])

    def create_waiting_monitor(self):
        """Create a call monitor with a connected incoming call and a second one ringing"""
        names = ('is_call_incoming', 'call_event_incoming', 'call_duration_incoming')
        monitor = self.create_monitor(**dict.fromkeys(names, 'any'))
        self.clock = mock.patch('plugins.avm.time.monotonic', return_value=100.0).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(monitor._stop_counter, 'incoming')
        self.feed(monitor, 'RING;0;0111;1234;SIP0;', 'CONNECT;0;10;0111;')
        self.clock.return_value = 130.0
        self.feed(monitor, 'RING;1;0222;1234;SIP0;')
        return monitor

    def test_waiting_call_is_not_answered(self):
        monitor = self.create_waiting_monitor()
        counter = monitor._counters['incoming']
        self.feed(monitor, 'DISCONNECT;1;0;')
        self.assertIs(monitor._counters['incoming'], counter, 'the first call is still counted')
        self.assertFalse(counter[0].is_set())
        self.assertEqual(self.get_values('is_call_incoming'), [True, True])
        self.assertEqual(self.get_values('call_event_incoming')[-1], 'connect')

        self.feed(monitor, 'DISCONNECT;0;60;')
        self.assertEqual(self.get_values('is_call_incoming')[-1], False)
        self.assertEqual(self.get_values('call_event_incoming')[-1], 'disconnect')
        self.assertEqual(self.get_values('call_duration_incoming')[-1], 60)
        self.assertEqual(monitor._counters, {})

    def test_duration_of_first_call_continues_after_the_second_one(self):
        monitor = self.create_waiting_monitor()
        self.feed(monitor, 'CONNECT;1;10;0222;')
        self.clock.return_value = 150.0
        self.items['call_duration_incoming'].written.clear()
        self.feed(monitor, 'DISCONNECT;1;20;')
        self.assertTrue(self.items['call_duration_incoming'].written.wait(5))
        self.assertEqual(self.get_values('call_duration_incoming')[-1], 50)
        self.assertEqual(self.get_values('is_call_incoming')[-1], True)

    def test_first_call_ends_while_second_one_rings(self):
        monitor = self.create_waiting_monitor()
        self.feed(monitor, 'DISCONNECT;0;30;')
        self.assertEqual(self.get_values('call_duration_incoming')[-1], 30)
        self.assertEqual(self.get_values('is_call_incoming'), [True, True])
        self.assertEqual(self.get_values('call_event_incoming')[-1], 'ring')

    def test_no_counter_if_an_item_update_disconnects_during_connect(self):
        monitor = self.create_monitor(call_event='any', call_duration_incoming='any')
        monitor._listen_thread = monitor.conn = None
        self.addCleanup(monitor._stop_counter, 'incoming')
        self.feed(monitor, 'RING;0;0111;1234;SIP0;')
        event = self.items['call_event']
        plugin = monitor._plugin_instance
        get_item_list = plugin.get_item_list

        def disconnecting_item(value, caller):
            monitor.disconnect()

        plugin.get_item_list = lambda filter_key, filter_value: [
            disconnecting_item if item is event else item for item in get_item_list(filter_key, filter_value)
        ]
        self.feed(monitor, 'CONNECT;0;10;0111;')
        self.assertEqual(monitor._counters, {})

    def test_start_without_call_list(self):
        monitor = self.create_monitor(is_call_incoming='any', call_event='any', last_caller_incoming='any')
        monitor._plugin_instance.get_calllist = mock.Mock(side_effect=OSError('timeout'))
        with self.assertLogs(level='WARNING'):
            monitor.set_callmonitor_item_values_initially()
        self.assertEqual(self.get_values('is_call_incoming'), [False])
        self.assertEqual(self.get_values('call_event'), ['disconnect'])
        self.assertEqual(self.get_values('last_caller_incoming'), [])

    def test_filter_of_call_list_with_call_without_called_number(self):
        device = mock.MagicMock()
        device._get_list_url.return_value = 'url'
        device._request.return_value.content = (
            b'<root><Call><Id>1</Id><Type>2</Type><CalledNumber/></Call><Call><Id>2</Id><Type>1</Type>'
            b'<CalledNumber>1234</CalledNumber></Call></root>'
        )
        self.assertEqual([call['Id'] for call in FritzDevice.get_calllist(device, '1234')], ['2'])

    def test_filter_of_call_list_applies_to_all_incoming_types(self):
        calls = ''.join(
            f'<Call><Id>{call_type}-{number}</Id><Type>{call_type}</Type><CalledNumber>{number}</CalledNumber></Call>'
            for call_type in (1, 2, 3, 9, 10, 11)
            for number in (1234, 5678)
        )
        device = mock.MagicMock()
        device._get_list_url.return_value = 'url'
        device._request.return_value.content = f'<root>{calls}</root>'.encode()
        ids = [call['Id'] for call in FritzDevice.get_calllist(device, '1234')]
        # outgoing calls (3, 11) are not filtered
        self.assertEqual(ids, ['1-1234', '2-1234', '3-1234', '3-5678', '9-1234', '10-1234', '11-1234', '11-5678'])

    def get_start_values(self, *calls):
        """Set the values at start for the given calls of the call list, latest first"""
        names = [f'{name}_{direction}' for name in START_VALUES for direction in ('incoming', 'outgoing')]
        monitor = self.create_monitor(**dict.fromkeys((*names, 'call_event', 'call_direction'), 'any'))
        monitor._plugin_instance.get_calllist = lambda: [
            {'Date': datetime.datetime(2026, 12, 28, 10, 5), 'Duration': '0:03', 'Name': None, **call} for call in calls
        ]
        monitor.set_callmonitor_item_values_initially()
        return {name: self.get_values(name)[0] for name in self.items if self.items[name].writes}

    def test_start_values_of_latest_calls(self):
        values = self.get_start_values(
            {'Type': '10', 'Caller': '5', 'CalledNumber': '6'},
            {'Type': '3', 'Caller': 'SIP: 1234', 'Called': '0891', 'Name': 'Anna', 'Duration': '1:12'},
            {'Type': '1', 'Caller': '0892', 'CalledNumber': '1235'},
            {'Type': '2', 'Caller': '0893', 'CalledNumber': '1236', 'Name': 'Bob'},
        )
        expected = {
            'is_call': (False, False),
            'call_event': ('disconnect', 'disconnect'),
            'last_caller': ('0892', 'Anna'),
            'last_number': ('0892', '1234'),
            'last_called_number': ('1235', '0891'),
            'last_call_date': ('28.12.26 10:05:00', '28.12.26 10:05:00'),
            'call_duration': (180, 4320),
        }
        for name, (incoming, outgoing) in expected.items():
            with self.subTest(name=name):
                self.assertEqual((values[f'{name}_incoming'], values[f'{name}_outgoing']), (incoming, outgoing))
        self.assertEqual((values['call_event'], values['call_direction']), ('disconnect', 'outgoing'))

    def test_start_values_of_calls_without_numbers(self):
        values = self.get_start_values(
            {'Type': '1', 'Caller': None, 'CalledNumber': '1234', 'Duration': '10:05'},
            {'Type': '3', 'Caller': None, 'Called': '0891'},
        )
        self.assertEqual((values['last_caller_incoming'], values['last_number_incoming']), ('Unbekannt', ''))
        self.assertEqual((values['last_caller_outgoing'], values['last_number_outgoing']), ('0891', ''))
        self.assertEqual(values['call_duration_incoming'], 36300)

    def test_states_are_reset_without_calls(self):
        values = self.get_start_values()
        states = {'is_call_incoming': False, 'is_call_outgoing': False}
        events = dict.fromkeys(('call_event', 'call_event_incoming', 'call_event_outgoing'), 'disconnect')
        self.assertEqual(values, {**states, **events})


class TestConnection(unittest.TestCase):
    def setUp(self):
        self.server = socket.create_server(('127.0.0.1', 0))
        self.server.settimeout(5)
        self.addCleanup(self.server.close)
        patcher = mock.patch.object(Callmonitor, 'RECONNECT_DELAY', 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin = create_plugin()
        plugin.get_item_list = lambda **kwargs: []
        self.monitor = Callmonitor('127.0.0.1', self.server.getsockname()[1], None, '', plugin)
        self.addCleanup(self.monitor.disconnect)
        self.lines = []
        self.received = threading.Event()
        self.monitor._parse_line = self.receive

    def receive(self, line):
        self.lines.append((threading.current_thread(), line))
        self.received.set()

    def accept(self):
        connection = self.server.accept()[0]
        self.addCleanup(connection.close)
        return connection

    def send(self, connection, *parts):
        self.received.clear()
        for part in parts:
            connection.sendall(part)
            time.sleep(0.05)
        self.assertTrue(self.received.wait(5))

    def test_one_thread_listens_after_reconnects(self):
        thread = self.monitor._listen_thread
        for _ in range(3):
            self.accept().close()
        connection = self.accept()
        for number in range(5):
            self.send(connection, b'line %d\n' % number)
        self.assertEqual(self.lines, [(thread, f'line {number}') for number in range(5)])

    def test_current_calls_are_ended_after_reconnect(self):
        del self.monitor._parse_line  # use the real method
        for event, direction in ((INCOMING_CALL[0], 'incoming'), (OUTGOING_CALL[0], 'outgoing')):
            with self.subTest(direction=direction):
                names = ('call_event', f'is_call_{direction}', f'call_event_{direction}')
                items = {name: Item(None) for name in names}
                self.monitor._plugin_instance.get_item_list = lambda filter_key, filter_value, items=items: (
                    [items[filter_value]] if filter_value in items else []
                )
                connection = self.accept()
                connection.sendall(f'28.12.26 10:00:00;{event}\n'.encode())
                self.assertTrue(items[f'call_event_{direction}'].written.wait(5))
                items[f'is_call_{direction}'].written.clear()
                connection.shutdown(socket.SHUT_RDWR)

                self.assertTrue(items[f'is_call_{direction}'].written.wait(5))
                self.assertEqual([value for value, _ in items[f'is_call_{direction}'].writes], [True, False])
                for name in ('call_event', f'call_event_{direction}'):
                    self.assertEqual(items[name].writes[-1][0], 'disconnect')

    def test_split_line_and_character(self):
        self.send(self.accept(), b'M\xc3', b'\xbcller', b';1\n')
        self.assertEqual([line for _, line in self.lines], ['Müller;1'])

    def test_reconnect_is_repeated_until_successful(self):
        connection = self.accept()
        with mock.patch.object(self.monitor, '_open_connection', side_effect=ConnectionRefusedError) as open_connection:
            connection.close()
            for _ in range(100):
                if open_connection.call_count > 2:
                    break
                time.sleep(0.05)
            self.assertGreater(open_connection.call_count, 2)
            self.assertFalse(self.monitor._listen_active)
        self.send(self.accept(), b'line\n')
        self.assertTrue(self.monitor._listen_active)

    def test_disconnect_ends_thread_and_closes_connection(self):
        connection = self.accept()
        connection.settimeout(5)
        self.monitor.disconnect()
        self.assertFalse(self.monitor._listen_thread.is_alive())
        self.assertEqual(connection.recv(1), b'')
        self.assertEqual(self.monitor.conn.fileno(), -1)

    def test_disconnect_ends_reconnect(self):
        self.server.close()
        with mock.patch.object(self.monitor, '_open_connection', side_effect=ConnectionRefusedError):
            self.monitor._close_connection()
            time.sleep(0.2)
            self.monitor.disconnect()
        self.assertFalse(self.monitor._listen_thread.is_alive())


if __name__ == '__main__':
    unittest.main()
