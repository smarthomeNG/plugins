#!/usr/bin/env python3
"""Cancelling a logic that is inside a buffer dump, as ``item.db()`` runs one."""

import time
import unittest

from plugins.database.constants import BufferEntry
from plugins.database.tests.base import TestDatabaseBase
from tests.mock.cancellable import CancellableWorker


class TestCancelDuringDump(TestDatabaseBase):
    def test_cancel_during_a_dump_writes_the_buffer_and_frees_the_dump_lock(self):
        plugin = self.plugin()
        plugin._dump()
        item = self.sh.items.return_item('main.num')
        plugin._buffer_mgr.push(item, BufferEntry(time=1000, duration=500, value=1.0))

        self.assertTrue(plugin._db.lock(1))
        worker = CancellableWorker(lambda: plugin._dump(items=[item]))
        time.sleep(0.2)  # the worker is now blocked inside the dump
        worker.cancel()
        plugin._db.release()
        worker.join()

        self.assertTrue(worker.cancelled)
        self.assertEqual(1, len(plugin.readLogs(plugin.id(item, False))), 'buffered entry lost')
        self.assertTrue(plugin._dump_lock.acquire(timeout=1), 'dump lock leaked')
        plugin._dump_lock.release()


if __name__ == '__main__':
    unittest.main()
