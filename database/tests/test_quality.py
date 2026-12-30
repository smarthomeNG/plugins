#!/usr/bin/env python3
"""Tests for the val_quality / missing-value feature.

- TestQualityBufferLevel / TestQualityStoreLevel: isolated unit tests of
  buffer.BufferManager / store.LogStore, the modules the live plugin's
  quality tracking is built on.
- TestQualityEndToEnd: exercises the real plugin (Database.update_item(),
  db_mark_invalid()/db_mark_valid(), _dump()) via TestDatabaseBase's
  in-memory-SQLite harness and asserts on actual database rows - not a
  reimplementation of the logic under test.
"""

import unittest
from unittest import mock

from lib.db import NO_CURSOR
from plugins.database.buffer import BufferManager
from plugins.database.constants import BufferEntry, QUALITY_NO_DATA, QUALITY_VALID
from plugins.database.store import ItemStore, LogStore
from plugins.database.tests.base import TestDatabaseBase


# ──────────────────────────────────────────────────────────────────────────────
# Unit tests that only need the buffer + store layer (no SmartHomeNG mock)
# ──────────────────────────────────────────────────────────────────────────────


class TestQualityBufferLevel(unittest.TestCase):
    """Verify gap lifecycle purely at the buffer level."""

    def _item(self):
        class _I:
            pass

        return _I()

    def test_open_gap_creates_no_data_entry(self):
        mgr = BufferManager()
        item = self._item()
        mgr.register(item)
        mgr.push(item, BufferEntry(time=1000, duration=None, value=250.0))
        mgr.push_invalid(item, start_ts=1500)
        entries = mgr.pop_all(item)
        self.assertEqual(len(entries), 2)
        # first entry closed
        self.assertEqual(entries[0].duration, 500)
        self.assertEqual(entries[0].quality, QUALITY_VALID)
        # gap entry
        self.assertEqual(entries[1].quality, QUALITY_NO_DATA)
        self.assertIsNone(entries[1].value)
        self.assertIsNone(entries[1].duration)

    def test_close_gap_sets_duration(self):
        mgr = BufferManager()
        item = self._item()
        mgr.register(item)
        mgr.push_invalid(item, start_ts=2000)
        mgr.close_open(item, end_ts=3000)
        last = mgr.last_entry(item)
        self.assertEqual(last.quality, QUALITY_NO_DATA)
        self.assertEqual(last.duration, 1000)

    def test_valid_entry_default_quality(self):
        mgr = BufferManager()
        item = self._item()
        mgr.register(item)
        mgr.push(item, BufferEntry(time=100, duration=None, value=42.0))
        last = mgr.last_entry(item)
        self.assertEqual(last.quality, QUALITY_VALID)


class TestQualityStoreLevel(unittest.TestCase):
    """Verify gap storage at the LogStore level."""

    def setUp(self):
        import sqlite3

        class _DB:
            # Matches lib.db.Database's real class attribute - ItemStore.insert()
            # reads this to decide between lastrowid and INSERT...RETURNING.
            _psycopg_driver_names = frozenset({'psycopg2', 'psycopg'})

            def __init__(self):
                import types

                self._dbapi = types.SimpleNamespace(__name__='sqlite3')
                self._conn = sqlite3.connect(':memory:')
                c = self._conn.cursor()
                c.execute(
                    'CREATE TABLE item (id INTEGER PRIMARY KEY AUTOINCREMENT,'
                    ' name VARCHAR(255), time BIGINT, val_str TEXT,'
                    ' val_num REAL, val_bool BOOLEAN, changed BIGINT)'
                )
                c.execute(
                    'CREATE TABLE log (time BIGINT, item_id INTEGER,'
                    ' duration BIGINT, val_str TEXT, val_num REAL,'
                    ' val_bool BOOLEAN, changed BIGINT, val_quality TINYINT DEFAULT 0, compaction BIGINT)'
                )
                self._conn.commit()

            def execute(self, s, p=(), cur=NO_CURSOR):
                c = self._conn.cursor() if cur is NO_CURSOR else cur
                c.execute(s, p)
                if cur is NO_CURSOR:
                    self._conn.commit()
                    c.close()
                return c

            def fetchone(self, s, p=(), cur=NO_CURSOR):
                c = self._conn.cursor() if cur is NO_CURSOR else cur
                c.execute(s, p)
                r = c.fetchone()
                if cur is NO_CURSOR:
                    c.close()
                return tuple(r) if r else None

            def fetchall(self, s, p=(), cur=NO_CURSOR):
                c = self._conn.cursor() if cur is NO_CURSOR else cur
                c.execute(s, p)
                rows = c.fetchall()
                if cur is NO_CURSOR:
                    c.close()
                return [tuple(r) for r in rows]

            def commit(self):
                self._conn.commit()

            def rollback(self):
                self._conn.rollback()

            def close(self):
                self._conn.close()

            def connected(self):
                return True

            def verify(self, retry=2):
                """Mock is always connected - mirrors lib.db.Database.verify()'s
                return contract (nonzero = healthy) without real reconnect logic."""
                return -1

            def cursor(self):
                return self._conn.cursor()

            def transaction(self):
                """Mirrors lib.db.Database.transaction()'s observable
                contract - commit on clean exit, rollback + re-raise on
                any exception."""
                import contextlib

                @contextlib.contextmanager
                def _tx():
                    c = self._conn.cursor()
                    try:
                        yield c
                    except Exception:
                        c.close()
                        self._conn.rollback()
                        raise
                    else:
                        c.close()
                        self._conn.commit()

                return _tx()

        tn = {
            'item': 'item',
            'log': 'log',
            'item_columns': 'id, name, time, val_str, val_num, val_bool, changed',
            'log_columns': 'time, item_id, duration, val_str, val_num, val_bool, changed',
        }
        self.db = _DB()
        self.item_store = ItemStore(self.db, tn)
        self.log_store = LogStore(self.db, tn)
        self.item_id = self.item_store.insert('solar.power')

    def tearDown(self):
        self.db.close()

    def test_gap_entry_val_quality_is_one(self):
        gap = BufferEntry(time=5000, duration=600, value=None, quality=QUALITY_NO_DATA)
        self.log_store.insert(self.item_id, gap, 'num', changed=5600)
        rows = self.db.fetchall(
            'SELECT val_quality, val_num, val_str, val_bool FROM log WHERE item_id=? AND time=?', (self.item_id, 5000)
        )
        self.assertEqual(rows[0][0], QUALITY_NO_DATA)
        self.assertIsNone(rows[0][1])  # val_num
        self.assertIsNone(rows[0][2])  # val_str
        self.assertIsNone(rows[0][3])  # val_bool

    def test_valid_entry_val_quality_is_zero(self):
        e = BufferEntry(time=1000, duration=500, value=250.0, quality=QUALITY_VALID)
        self.log_store.insert(self.item_id, e, 'num', changed=1500)
        rows = self.db.fetchall('SELECT val_quality FROM log WHERE item_id=? AND time=?', (self.item_id, 1000))
        self.assertEqual(rows[0][0], QUALITY_VALID)


# ──────────────────────────────────────────────────────────────────────────────
# End-to-end tests against the real plugin
# ──────────────────────────────────────────────────────────────────────────────


class TestQualityEndToEnd(TestDatabaseBase):
    """Drives the real Database plugin - update_item(), db_mark_invalid(),
    db_mark_valid(), _dump() - and asserts on actual database rows."""

    def test_db_mark_invalid_opens_gap_in_buffer(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        plugin._buffer_mgr.push(item, BufferEntry(time=self.t(1000), duration=None, value=250.0))
        item.db_mark_invalid()

        entries = plugin._buffer_mgr.pop_all(item)
        self.assertEqual(2, len(entries))
        self.assertEqual(QUALITY_VALID, entries[0].quality)
        self.assertEqual(self.t(1000), entries[0].time)
        self.assertIsNotNone(entries[0].duration)  # closed by push_invalid
        self.assertEqual(QUALITY_NO_DATA, entries[1].quality)
        self.assertIsNone(entries[1].value)
        self.assertIsNone(entries[1].duration)  # still open

    def test_db_mark_invalid_then_dump_persists_quality_flag(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        id = self.create_item(plugin, 'main.num')

        plugin._buffer_mgr.push(item, BufferEntry(time=self.t(1000), duration=None, value=250.0))
        item.db_mark_invalid()
        plugin._buffer_mgr.close_open(item, self.t(2000))  # close the open gap so _dump() writes it

        plugin._dump(items=[item])

        rows = plugin.readLogs(id)
        gap_rows = [r for r in rows if r[7] == QUALITY_NO_DATA]
        valid_rows = [r for r in rows if r[7] == QUALITY_VALID]
        self.assertEqual(1, len(gap_rows), f'expected exactly one gap row, got: {rows}')
        self.assertIsNone(gap_rows[0][4])  # val_num NULL for the gap
        self.assertEqual(1, len(valid_rows))
        self.assertEqual(250.0, valid_rows[0][4])

    def test_db_mark_valid_closes_open_gap(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        plugin._buffer_mgr.push_invalid(item, self.t(2000))
        with mock.patch.object(plugin.shtime, 'now', return_value=plugin._datetime(self.t(3000))):
            item.db_mark_valid()

        last = plugin._buffer_mgr.last_entry(item)
        self.assertEqual(QUALITY_NO_DATA, last.quality)
        self.assertEqual(self.t(1000), last.duration)

    def test_db_mark_valid_is_a_noop_without_an_open_gap(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        plugin._buffer_mgr.push(item, BufferEntry(time=self.t(1000), duration=None, value=250.0))
        item.db_mark_valid()  # no gap open - must not touch the valid entry

        last = plugin._buffer_mgr.last_entry(item)
        self.assertEqual(QUALITY_VALID, last.quality)
        self.assertIsNone(last.duration)  # still open, untouched

    def test_db_is_invalid_reflects_open_gap_state(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        plugin._buffer_mgr.push(item, BufferEntry(time=self.t(1000), duration=None, value=250.0))
        self.assertFalse(item.db_is_invalid())

        item.db_mark_invalid()
        self.assertTrue(item.db_is_invalid())

        item.db_mark_valid()
        self.assertFalse(item.db_is_invalid())

    def test_implicit_revalidation_uses_gap_start_not_prev_change(self):
        """A new value arriving while a gap is open must close the gap using
        the gap's own start time, not item.prev_change() - which points
        back to the item's last real Python-level value change and would
        overstate the gap's duration if connectivity was lost some time
        after that change, not at the exact same instant."""
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        # Item became 250.0 at t=1000 (already an open buffer entry).
        plugin._buffer_mgr.push(item, BufferEntry(time=self.t(1000), duration=None, value=250.0))

        # Connectivity lost later, at t=2000 - a full 1000s after the value
        # last actually changed at the Python level.
        with mock.patch.object(plugin.shtime, 'now', return_value=plugin._datetime(self.t(2000))):
            item.db_mark_invalid()

        # New value arrives at t=5000. item.prev_change() still reflects the
        # last real change (t=1000) since db_mark_invalid() never touches
        # the item's own Python-level value/history.
        item.set(180.0, 'test', prev_change=plugin._datetime(self.t(1000)), last_change=plugin._datetime(self.t(5000)))
        plugin.update_item(item)

        entries = plugin._buffer_mgr.pop_all(item)
        gap_entries = [e for e in entries if e.quality == QUALITY_NO_DATA]
        self.assertEqual(1, len(gap_entries), f'expected exactly one gap entry, got: {entries}')
        gap = gap_entries[0]
        self.assertEqual(self.t(2000), gap.time)
        correct_duration = self.t(5000) - self.t(2000)
        wrong_duration = self.t(5000) - self.t(1000)  # old bug: end - item.prev_change()
        self.assertEqual(
            correct_duration,
            gap.duration,
            f'gap duration must be relative to its own start ({correct_duration}), '
            f'not item.prev_change() ({wrong_duration})',
        )

        # No stale prev_value entry should have been emitted for the gap period:
        # [valid_250 (closed), gap (closed), new_valid_180 (open)] - not 4 entries.
        self.assertEqual(3, len(entries), f'expected [valid_250, gap, new_valid], got {len(entries)} entries')
        self.assertEqual(180.0, entries[2].value)
        self.assertIsNone(entries[2].duration)  # still open

    def test_subsequent_mark_valid_is_noop_after_implicit_close(self):
        """After a new value implicitly closes the gap, a later
        db_mark_valid() call must be a no-op - not close the new valid
        entry using a stale notion of "still in a gap"."""
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        plugin._buffer_mgr.push(item, BufferEntry(time=self.t(1000), duration=None, value=250.0))
        with mock.patch.object(plugin.shtime, 'now', return_value=plugin._datetime(self.t(2000))):
            item.db_mark_invalid()

        item.set(180.0, 'test', prev_change=plugin._datetime(self.t(1000)), last_change=plugin._datetime(self.t(3000)))
        plugin.update_item(item)

        with mock.patch.object(plugin.shtime, 'now', return_value=plugin._datetime(self.t(3500))):
            item.db_mark_valid()  # must be a no-op: gap already closed implicitly

        last = plugin._buffer_mgr.last_entry(item)
        self.assertEqual(180.0, last.value)
        self.assertIsNone(last.duration, 'new valid entry must remain open after the (no-op) db_mark_valid() call')

    def test_normal_update_unaffected_by_gap_detection(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.num')
        self.create_item(plugin, 'main.num')

        item.set(250.0, 'test', prev_change=plugin._datetime(self.t(0)), last_change=plugin._datetime(self.t(1000)))
        plugin.update_item(item)
        item.set(260.0, 'test', prev_change=plugin._datetime(self.t(1000)), last_change=plugin._datetime(self.t(2000)))
        plugin.update_item(item)

        entries = plugin._buffer_mgr.pop_all(item)
        self.assertTrue(all(e.quality == QUALITY_VALID for e in entries), f'no gap should appear: {entries}')


class TestGapAcrossDumps(TestDatabaseBase):
    """An open gap outlives the periodic _dump() that writes and empties the buffer."""

    def setUp(self):
        self.db_plugin = self.plugin()
        self.item = self.sh.items.return_item('main.num')
        self.item_id = self.create_item(self.db_plugin, 'main.num')

    def set_value(self, value, prev_change, last_change):
        self.item.set(
            value,
            'test',
            prev_change=self.db_plugin._datetime(self.t(prev_change)),
            last_change=self.db_plugin._datetime(self.t(last_change)),
        )

    def seed_dumped_value(self):
        """Leave an open row 10.0 from t=1000 in the database and nothing in the buffer."""
        self.set_value(10.0, 1000, 1000)
        self.db_plugin._buffer_mgr.push(self.item, BufferEntry(time=self.t(1000), duration=None, value=10.0))
        self.db_plugin._dump()

    def at(self, seconds):
        return mock.patch.object(self.db_plugin.shtime, 'now', return_value=self.db_plugin._datetime(self.t(seconds)))

    def rows(self):
        """All log rows as (time, duration, val_num, val_quality), times in seconds."""
        return [
            (row[0] / 1000, None if row[2] is None else row[2] / 1000, row[4], row[7])
            for row in sorted(self.db_plugin.readLogs(self.item_id))
        ]

    def test_gap_is_still_open_after_dump(self):
        self.seed_dumped_value()
        self.item.db_mark_invalid()
        self.db_plugin._dump()

        self.assertTrue(self.item.db_is_invalid())

    def test_repeated_marking_with_dumps_in_between_opens_one_gap(self):
        self.seed_dumped_value()

        with self.assertLogs(self.db_plugin.logger, level='INFO') as log:
            for seconds in (2000, 2060, 2120):
                with self.at(seconds):
                    self.item.db_mark_invalid()
                    self.db_plugin._dump()

        self.assertEqual(1, sum('opening no-data gap' in line for line in log.output))
        self.assertEqual([(1000, 1000, 10.0, QUALITY_VALID), (2000, None, None, QUALITY_NO_DATA)], self.rows())

    def test_new_value_after_dump_closes_the_gap_and_keeps_the_previous_duration(self):
        self.seed_dumped_value()
        with self.at(2000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()

        self.set_value(20.0, 1000, 5000)
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()

        self.assertFalse(self.item.db_is_invalid())
        self.assertEqual(
            [(1000, 1000, 10.0, QUALITY_VALID), (2000, 3000, None, QUALITY_NO_DATA), (5000, None, 20.0, QUALITY_VALID)],
            self.rows(),
        )

    def test_unchanged_update_after_the_gap_keeps_the_previous_duration(self):
        self.seed_dumped_value()
        with self.at(2000):
            self.item.db_mark_invalid()
        self.set_value(20.0, 1000, 5000)
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()

        self.db_plugin.update_item(self.item)  # called by the item itself if enforce_updates is set
        self.db_plugin._dump()

        self.assertEqual(
            [(1000, 1000, 10.0, QUALITY_VALID), (2000, 3000, None, QUALITY_NO_DATA), (5000, None, 20.0, QUALITY_VALID)],
            self.rows(),
        )

    def test_unchanged_updates_after_a_gap_that_ended_with_the_same_value(self):
        """The gap ends with an unchanged value, so last_change() lies before the gap."""
        self.set_value(20.0, 1000, 1000)
        self.db_plugin._buffer_mgr.push(self.item, BufferEntry(time=self.t(1000), duration=None, value=20.0))
        with self.at(2000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()
        with self.at(5000):
            self.item.db_mark_valid()
        self.db_plugin._buffer_mgr.push(self.item, BufferEntry(time=self.t(5000), duration=None, value=20.0))
        expected = [
            (1000, 1000, 20.0, QUALITY_VALID),
            (2000, 3000, None, QUALITY_NO_DATA),
            (5000, None, 20.0, QUALITY_VALID),
        ]

        for flushed in (False, True):
            with self.subTest(flushed=flushed):
                if flushed:
                    self.db_plugin._dump()
                self.db_plugin.update_item(self.item)
                self.db_plugin._dump()
                self.assertEqual(expected, self.rows())

        self.set_value(30.0, 1000, 7000)
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()
        self.assertEqual(
            [*expected[:2], (5000, 2000, 20.0, QUALITY_VALID), (7000, None, 30.0, QUALITY_VALID)], self.rows()
        )

    def test_mark_valid_after_dump_closes_the_gap(self):
        self.seed_dumped_value()
        with self.at(2000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()

        with self.at(3000):
            self.item.db_mark_valid()
        self.db_plugin._dump()

        self.assertFalse(self.item.db_is_invalid())
        self.assertEqual((2000, 1000, None, QUALITY_NO_DATA), self.rows()[-1])

    def test_second_outage_opens_a_second_gap(self):
        self.seed_dumped_value()
        with self.at(2000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()
        self.set_value(20.0, 1000, 3000)
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()

        with self.at(4000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()

        self.assertEqual([2000, 4000], [row[0] for row in self.rows() if row[3] == QUALITY_NO_DATA])

    def test_gap_survives_a_failed_dump(self):
        self.seed_dumped_value()
        with self.at(2000):
            self.item.db_mark_invalid()
        with mock.patch.object(self.db_plugin._db, 'verify', return_value=0):
            self.db_plugin._dump()

        self.assertTrue(self.item.db_is_invalid())
        self.db_plugin._dump()
        self.assertEqual([(1000, 1000, 10.0, QUALITY_VALID), (2000, None, None, QUALITY_NO_DATA)], self.rows())

    def test_value_restored_after_a_crash_ends_where_the_gap_starts(self):
        self.db_plugin.insertLog(self.item_id, time=self.t(1000), duration=None, val=10.0, it='num')
        self.db_plugin.updateItem(self.item_id, self.t(1000), None, 10.0, 'num', self.t(1500))
        self.set_value(10.0, 1000, 1000)
        self.db_plugin._plugin_start_ts = self.t(1800)
        self.db_plugin._recovery.close_startup_orphans()

        with self.at(2000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()

        self.assertEqual([(1000, 1000, 10.0, QUALITY_VALID), (2000, None, None, QUALITY_NO_DATA)], self.rows())

    # ── shutdown, restart, item removal ───────────────────────────────────────

    def open_dumped_gap(self):
        """Value 10.0 from t=1000, gap from t=2000, both dumped."""
        self.seed_dumped_value()
        with self.at(2000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()

    def restore_item_from_db(self):
        """Give the item the state `database: init` restores, with an empty buffer as after a restart."""
        self.db_plugin._buffer_mgr.deregister(self.item)
        self.db_plugin._handled_items.remove(self.item)
        self.db_plugin.parse_item(self.item)

    def test_shutdown_during_a_gap_keeps_the_previous_duration(self):
        self.open_dumped_gap()

        with self.at(9000):
            self.db_plugin._dump(finalize=True)

        self.assertEqual([(1000, 1000, 10.0, QUALITY_VALID), (2000, None, None, QUALITY_NO_DATA)], self.rows())

    def test_gap_continues_across_a_restart(self):
        self.open_dumped_gap()
        with self.at(9000):
            self.db_plugin._dump(finalize=True)
        self.db_plugin.alive = False
        self.restore_item_from_db()
        self.db_plugin._plugin_start_ts = self.t(9500)
        self.db_plugin._close_startup_orphans()
        self.db_plugin.alive = True
        self.db_plugin._dump()
        self.assertTrue(self.item.db_is_invalid())

        self.set_value(20.0, 1000, 10000)
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()

        self.assertEqual(
            [
                (1000, 1000, 10.0, QUALITY_VALID),
                (2000, 8000, None, QUALITY_NO_DATA),
                (10000, None, 20.0, QUALITY_VALID),
            ],
            self.rows(),
        )

    def test_gap_is_not_ended_by_the_initial_value_of_a_new_item_object(self):
        self.db_plugin.insertLog(
            self.item_id, time=self.t(2000), duration=None, val=None, it='num', quality=QUALITY_NO_DATA
        )
        self.db_plugin.updateItem(self.item_id, self.t(1000), None, 10.0, 'num', self.t(3000))
        self.db_plugin._plugin_start_ts = self.t(9500)
        self.db_plugin._close_startup_orphans()  # the item still has its creation-time history
        self.assertTrue(self.item.property.last_update_by.startswith('Init:'))

        self.db_plugin._dump()

        self.assertTrue(self.item.db_is_invalid())

    def test_gap_continues_when_the_item_is_removed_and_recreated(self):
        self.open_dumped_gap()

        with self.at(3000):
            self.db_plugin.remove_item(self.item)
        self.db_plugin.parse_item(self.item)

        self.assertTrue(self.item.db_is_invalid())
        self.assertEqual([(1000, 1000, 10.0, QUALITY_VALID), (2000, None, None, QUALITY_NO_DATA)], self.rows())

    # ── recovery with an unchanged value ──────────────────────────────────────

    def write_same_value(self, seconds):
        """Write the current value again: advances last_update() only, update_item() is not called."""
        with self.at(seconds):
            self.item(self.item(), 'device')

    RECOVERED = [
        (1000, 1000, 10.0, QUALITY_VALID),
        (2000, 3000, None, QUALITY_NO_DATA),
        (5000, None, 10.0, QUALITY_VALID),
    ]

    def test_unchanged_value_ends_the_gap(self):
        self.open_dumped_gap()

        self.write_same_value(5000)

        self.assertFalse(self.item.db_is_invalid())
        self.db_plugin._dump()
        self.assertEqual(self.RECOVERED, self.rows())

    def test_unchanged_value_with_enforce_updates_ends_the_gap(self):
        self.open_dumped_gap()

        self.write_same_value(5000)
        self.db_plugin.update_item(self.item)  # called by the item itself if enforce_updates is set
        self.db_plugin._dump()

        self.assertEqual(self.RECOVERED, self.rows())

    def test_change_after_an_unchanged_recovery_keeps_the_gap(self):
        for dump_before_change in (True, False):
            with self.subTest(dump_before_change=dump_before_change):
                self.setUp()
                self.open_dumped_gap()
                self.write_same_value(5000)
                self.db_plugin._end_gap_if_updated(self.item)
                if dump_before_change:
                    self.db_plugin._dump()

                self.set_value(20.0, 1000, 7000)
                self.db_plugin.update_item(self.item)
                self.db_plugin._dump()

                self.assertEqual(
                    self.RECOVERED[:2] + [(5000, 2000, 10.0, QUALITY_VALID), (7000, None, 20.0, QUALITY_VALID)],
                    self.rows(),
                )

    def test_second_outage_after_an_unchanged_recovery_opens_a_second_gap(self):
        self.open_dumped_gap()
        self.write_same_value(5000)

        with self.at(6000):
            self.item.db_mark_invalid()
        self.db_plugin._dump()

        self.assertEqual(
            self.RECOVERED[:2] + [(5000, 1000, 10.0, QUALITY_VALID), (6000, None, None, QUALITY_NO_DATA)], self.rows()
        )

    def test_shutdown_after_an_unchanged_recovery_keeps_the_gap(self):
        self.open_dumped_gap()
        self.write_same_value(5000)

        with self.at(9000):
            self.db_plugin._dump(finalize=True)

        self.assertEqual(self.RECOVERED[:2] + [(5000, 4000, 10.0, QUALITY_VALID)], self.rows())

    def test_change_after_crash_after_an_unchanged_recovery_keeps_the_gap(self):
        self.open_dumped_gap()
        self.write_same_value(5000)
        self.db_plugin._dump()
        self.restore_item_from_db()
        self.db_plugin._plugin_start_ts = self.t(6000)
        self.db_plugin._close_startup_orphans()

        with self.at(7000):
            self.item(20.0, 'device')
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()

        self.assertEqual(
            self.RECOVERED[:2] + [(5000, 2000, 10.0, QUALITY_VALID), (7000, None, 20.0, QUALITY_VALID)], self.rows()
        )

    def test_compaction_keeps_the_open_row_of_a_resumed_value(self):
        hour = 3600
        day = 24 * hour
        self.item = self.sh.items.return_item('main.maxage_avg')  # maxage 1 day, interval 1 h
        self.item_id = self.create_item(self.db_plugin, 'main.maxage_avg')
        self.set_value(10.0, 0, 0)
        resumed = BufferEntry(time=self.t(600), duration=None, value=10.0)
        self.db_plugin._buffer_mgr.push(self.item, resumed)
        self.db_plugin._dump()

        self.db_plugin._compact_maxage(
            self.item, self.item_id, 'main.maxage_avg', self.db_plugin._datetime(self.t(2 * hour)), 'avg'
        )
        self.set_value(20.0, 0, day)
        self.db_plugin.update_item(self.item)
        self.db_plugin._dump()

        self.assertEqual(
            [
                (0, hour, 10.0, QUALITY_VALID),
                (hour, hour, 10.0, QUALITY_VALID),
                (2 * hour, day - 2 * hour, 10.0, QUALITY_VALID),
                (day, None, 20.0, QUALITY_VALID),
            ],
            self.rows(),
        )


if __name__ == '__main__':
    unittest.main(verbosity=2)
