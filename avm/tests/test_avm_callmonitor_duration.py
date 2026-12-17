import logging
import threading
import time
import unittest
from types import SimpleNamespace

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
                    get_item_list=lambda filter_key, filter_value: (
                        [duration_item] if filter_value == item_type else []
                    ),
                    get_fullname=lambda: 'test',
                )
                monitor = Callmonitor.__new__(Callmonitor)
                monitor._plugin_instance = plugin
                monitor.logger = logging.getLogger(__name__)
                monitor.debug_log = False
                monitor._call_active = {'incoming': False, 'outgoing': False}
                monitor._call_active[direction] = True
                monitor._call_connect_timestamp = {
                    'incoming': time.time() - 1,
                    'outgoing': time.time() - 1,
                }

                counter_thread = threading.Thread(target=getattr(monitor, method_name))
                counter_thread.start()
                try:
                    self.assertTrue(duration_item.updated.wait(timeout=2))
                    self.assertGreaterEqual(duration_item.value, 1)
                finally:
                    monitor._call_active[direction] = False
                    counter_thread.join(timeout=2)

                self.assertFalse(counter_thread.is_alive())


if __name__ == '__main__':
    unittest.main(verbosity=2)
