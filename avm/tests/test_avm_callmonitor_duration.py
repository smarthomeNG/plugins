import datetime
import logging
import threading
import time
import unittest
from itertools import chain, repeat
from types import SimpleNamespace
from unittest import mock

from plugins.avm import Callmonitor


class ZeroValuedItem:
    def __init__(self):
        self.value = 0
        self.updated = threading.Event()

    def __bool__(self):
        return bool(self.value)

    def __call__(self, value=None, caller=None):
        if value is not None:
            self.value = value
            self.updated.set()
        return self.value


class TestCallMonitorDurationCounter(unittest.TestCase):
    def create_monitor(self, direction):
        """Create a call monitor without connection, which knows call '1' and has an item for its duration"""
        self.duration_item = ZeroValuedItem()
        monitor = Callmonitor.__new__(Callmonitor)
        monitor._plugin_instance = SimpleNamespace(
            get_item_list=lambda filter_key, filter_value: (
                [self.duration_item] if filter_value == f'call_duration_{direction}' else []
            ),
            get_fullname=lambda: 'test',
            get_instance_name=lambda: 'test',
        )
        monitor.logger = logging.getLogger(__name__)
        monitor.debug_log = False
        monitor._calls = {'2': 'incoming', '3': 'outgoing', '1': direction}
        monitor._connected = {}
        monitor._ignored_calls = set()
        monitor._counters = {}
        monitor._counter_lock = threading.RLock()
        monitor._stop_listening = threading.Event()
        self.addCleanup(monitor._stop_counter, direction)
        return monitor

    @staticmethod
    def get_counter_threads():
        return [thread for thread in threading.enumerate() if thread.name.startswith('MonitoringService_Duration')]

    def test_counter_ends_with_the_call(self):
        for direction in ('incoming', 'outgoing'):
            with self.subTest(direction=direction):
                monitor = self.create_monitor(direction)
                monitor._parse_line('28.12.26 10:00:00;CONNECT;1;0;123;')
                self.assertTrue(self.duration_item.updated.wait(timeout=2))
                # a parallel call replaces the counter
                monitor._parse_line('28.12.26 10:00:00;CONNECT;1;0;123;')
                threads = self.get_counter_threads()
                self.assertTrue(threads)

                start = time.monotonic()
                monitor._parse_line('28.12.26 10:00:05;DISCONNECT;1;5;')
                self.assertLess(time.monotonic() - start, 0.5, 'must not wait for the counter')
                for thread in threads:
                    thread.join(timeout=2)
                self.assertEqual(self.get_counter_threads(), [])

    def test_no_counter_without_item(self):
        monitor = self.create_monitor('incoming')
        monitor._start_counter('outgoing', time.monotonic())
        self.assertEqual(monitor._counters, {})

    def test_connect_duration_is_independent_of_fritzbox_clock(self):
        for direction in ('incoming', 'outgoing'):
            for offset in (-3600, 3600):
                with self.subTest(direction=direction, clock_offset=offset):
                    monitor = self.create_monitor(direction)
                    timestamp = (datetime.datetime.now() + datetime.timedelta(seconds=offset)).strftime(
                        '%d.%m.%y %H:%M:%S'
                    )
                    clock = mock.Mock(wraps=time)
                    clock.monotonic.side_effect = chain((100.0, 100.0, 105.0), repeat(105.0))

                    with mock.patch('plugins.avm.time', clock):
                        try:
                            monitor._parse_line(f'{timestamp};CONNECT;1;0;123;')
                            self.assertTrue(self.duration_item.updated.wait(timeout=2))
                            self.assertEqual(self.duration_item.value, 0)
                            self.duration_item.updated.clear()
                            self.assertTrue(self.duration_item.updated.wait(timeout=2))
                            self.assertEqual(self.duration_item.value, 5)
                        finally:
                            monitor._stop_counter(direction)


if __name__ == '__main__':
    unittest.main(verbosity=2)
