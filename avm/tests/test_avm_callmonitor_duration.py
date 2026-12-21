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
    def test_counters_update_zero_valued_items(self):
        for direction, method_name, item_type in (
            ('incoming', '_count_duration_incoming', 'duration_in'),
            ('outgoing', '_count_duration_outgoing', 'duration_out'),
        ):
            with self.subTest(direction=direction):
                duration_item = ZeroValuedItem()
                plugin = SimpleNamespace(
                    get_item_list=lambda filter_key, filter_value: [duration_item] if filter_value == item_type else [],
                    get_fullname=lambda: 'test',
                )
                monitor = Callmonitor.__new__(Callmonitor)
                monitor._plugin_instance = plugin
                monitor.logger = logging.getLogger(__name__)
                monitor.debug_log = False
                monitor._call_active = {'incoming': False, 'outgoing': False}
                monitor._call_active[direction] = True
                monitor._call_connect_timestamp = {'incoming': time.monotonic() - 1, 'outgoing': time.monotonic() - 1}

                counter_thread = threading.Thread(target=getattr(monitor, method_name))
                counter_thread.start()
                try:
                    self.assertTrue(duration_item.updated.wait(timeout=2))
                    self.assertGreaterEqual(duration_item.value, 1)
                finally:
                    monitor._call_active[direction] = False
                    counter_thread.join(timeout=2)

                self.assertFalse(counter_thread.is_alive())

    def test_connect_duration_is_independent_of_fritzbox_clock(self):
        for direction, item_type in (('incoming', 'duration_in'), ('outgoing', 'duration_out')):
            for offset in (-3600, 3600):
                with self.subTest(direction=direction, clock_offset=offset):
                    duration_item = ZeroValuedItem()
                    plugin = SimpleNamespace(
                        get_item_list=lambda filter_key, filter_value: (
                            [duration_item] if filter_value == item_type else []
                        ),
                        get_fullname=lambda: 'test',
                        get_instance_name=lambda: 'test',
                    )
                    monitor = Callmonitor.__new__(Callmonitor)
                    monitor._plugin_instance = plugin
                    monitor.logger = logging.getLogger(__name__)
                    monitor.debug_log = False
                    monitor._call_active = {'incoming': False, 'outgoing': False}
                    monitor._call_connect_timestamp = {'incoming': 0.0, 'outgoing': 0.0}
                    monitor._duration_counter_thread_incoming = None
                    monitor._duration_counter_thread_outgoing = None
                    monitor._call_incoming_cid = '1' if direction == 'incoming' else 'other'
                    monitor._call_outgoing_cid = '1' if direction == 'outgoing' else 'other'
                    timestamp = (datetime.datetime.now() + datetime.timedelta(seconds=offset)).strftime(
                        '%d.%m.%y %H:%M:%S'
                    )
                    clock = mock.Mock(wraps=time)
                    clock.monotonic.side_effect = chain((100.0, 100.0, 105.0), repeat(105.0))

                    with mock.patch('plugins.avm.time', clock):
                        try:
                            monitor._parse_line(f'{timestamp};CONNECT;1;0;123;')
                            self.assertTrue(duration_item.updated.wait(timeout=2))
                            self.assertEqual(duration_item.value, 0)
                            duration_item.updated.clear()
                            self.assertTrue(duration_item.updated.wait(timeout=2))
                            self.assertEqual(duration_item.value, 5)
                        finally:
                            monitor._stop_counter(direction)


if __name__ == '__main__':
    unittest.main(verbosity=2)
