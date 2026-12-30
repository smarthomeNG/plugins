"""Tests for the compaction column: which rows count as compacted, and what a value's continuation is."""

import datetime
import re
from unittest import mock

import dateutil.tz

from plugins.database.constants import COL_LOG_DURATION, COL_LOG_TIME, COL_LOG_VAL_NUM, BufferEntry
from plugins.database.tests.base import TestDatabaseBase

HOUR = 3600 * 1000
DAY = 24 * HOUR


class CompactionTestCase(TestDatabaseBase):
    """Helpers for compacting the history of one item; times are hours after `self.start`."""

    def prepare(self, path='main.maxage_avg', days_ago=5):
        self.db = self.plugin()
        self.item = self.sh.items.return_item(path)
        self.path = path
        self.item_id = self.create_item(self.db, path)
        now = self.db._timestamp(self.db.shtime.now())
        self.start = now // HOUR * HOUR - days_ago * DAY

    def add(self, hour, duration, value, it='num'):
        """Insert a raw row; *duration* in hours, None for an open row"""
        duration = None if duration is None else int(duration * HOUR)
        self.db.insertLog(self.item_id, time=self.at(hour), duration=duration, val=value, it=it)

    def forget_markers(self):
        """Make all rows look as written before the schema had the column"""
        self.db._execute('UPDATE {log} SET compaction = NULL;', {})
        self.db._db.commit()

    def at(self, hour):
        return self.start + int(hour * HOUR)

    def activate(self, hour, value):
        """Make *value* the item's active value since *hour*"""
        self.item.set(value, 'test', last_change=self.db._datetime(self.at(hour)))

    def compact(self, action, cutoff=None, interval=None):
        time_end = self.db.get_maxage_ts(self.item) if cutoff is None else self.db._datetime(self.at(cutoff))
        if interval is not None:
            self.item.conf['database_maxage_interval'] = interval
        self.db._compact_maxage(self.item, self.item_id, self.path, time_end, action)

    def rows(self):
        """Return (hour, duration in hours, value) of every row"""
        rows = sorted(self.db.readLogs(self.item_id), key=lambda r: r[COL_LOG_TIME])
        return [
            (
                (r[COL_LOG_TIME] - self.start) / HOUR,
                None if r[COL_LOG_DURATION] is None else r[COL_LOG_DURATION] / HOUR,
                r[COL_LOG_VAL_NUM],
            )
            for r in rows
        ]


class TestCompactedRows(CompactionTestCase):
    def test_raw_row_lasting_exactly_one_interval_is_compacted(self):
        self.prepare()
        self.add(0, 1, 5.0)
        self.add(1, 0.5, 7.0)
        self.compact('integrate', cutoff=3)
        self.assertEqual([(0, 1, 5.0 * HOUR), (1, 1, 7.0 * HOUR / 2)], self.rows())

    def test_row_from_before_the_column_is_recognised_by_its_duration(self):
        self.prepare()
        self.add(0, 1, 5.0)
        self.forget_markers()
        self.add(1, 0.5, 7.0)
        self.compact('integrate', cutoff=3)
        self.assertEqual([(0, 1, 5.0), (1, 1, 7.0 * HOUR / 2)], self.rows())

    def test_a_wider_interval_combines_compacted_rows(self):
        day_values = [(hour, 0.25, 2.0) for hour in range(24)] + [(hour + 0.5, 0.25, 2.0) for hour in range(24)]
        for action, expected in (('countall', 48), ('sum', 96), ('integrate', 24 * HOUR), ('avg', 2.0)):
            with self.subTest(action=action):
                self.prepare()
                midnight = self.db.shtime.now().replace(hour=0, minute=0, second=0, microsecond=0)
                self.start = self.db._timestamp(midnight - datetime.timedelta(days=5))
                for row in day_values:
                    self.add(*row)
                self.compact(action, cutoff=24)
                self.assertEqual(24, len(self.rows()))
                self.compact(action, cutoff=24, interval='24h')
                self.assertEqual([(0, 24, expected)], self.rows())

    def test_a_narrower_interval_leaves_compacted_rows_alone(self):
        self.prepare()
        midnight = self.db.shtime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        self.start = self.db._timestamp(midnight - datetime.timedelta(days=5))
        self.add(0, 2, 5.0)
        self.compact('integrate', cutoff=24, interval='24h')
        before = self.rows()
        self.compact('integrate', cutoff=24, interval='1h')
        self.assertEqual([(0, 24, 10.0 * HOUR)], before)
        self.assertEqual(before, self.rows())


class TestDaylightSaving(CompactionTestCase):
    """24 h intervals start at local midnight, so two days a year have 23 or 25 hours."""

    def prepare_day(self, *date):
        self.prepare()
        zone = dateutil.tz.gettz('Europe/Berlin')
        patcher = mock.patch.object(self.db.shtime, 'tzinfo', return_value=zone)
        patcher.start()
        self.addCleanup(patcher.stop)
        utc = datetime.datetime(*date, tzinfo=zone).astimezone(datetime.timezone.utc)
        self.start = int(utc.timestamp() * 1000)

    def test_compacted_row_lasts_as_long_as_its_day(self):
        for date, hours in (((2025, 3, 30), 23), ((2025, 10, 26), 25), ((2025, 6, 1), 24)):
            with self.subTest(date=date):
                self.prepare_day(*date)
                self.add(0, hours, 4.0)
                self.add(hours, 24, 6.0)
                for _ in range(2):
                    self.compact('avg', cutoff=hours + 24, interval='24h')
                    self.assertEqual([(0, hours, 4.0), (hours, 24, 6.0)], self.rows())

    def test_first_local_day_starts_at_the_end_of_the_last_utc_day(self):
        self.prepare_day(2025, 6, 2)
        self.add(-22, 24, 4.0)
        self.forget_markers()
        self.add(2, 22, 6.0)
        self.compact('avg', cutoff=24, interval='24h')
        self.assertEqual([(-22, 24, 4.0), (2, 22, 6.0)], self.rows())


class TestActiveValue(CompactionTestCase):
    """The active value has an open row, which compaction moves from interval to interval."""

    def test_active_value_counts_only_where_it_began(self):
        for action, expected in (('sum', 5.0), ('countall', 1), ('first', 5.0)):
            with self.subTest(action=action):
                self.prepare('main.maxage_sum')
                self.add(0.5, None, 5.0)
                self.activate(0.5, 5.0)
                self.compact(action, cutoff=4)
                self.assertEqual([(0, 1, expected), (4, None, 5.0)], self.rows())

    def test_a_moved_value_does_not_count_after_it_has_ended(self):
        self.prepare('main.maxage_sum')
        self.add(0.5, None, 5.0)
        self.activate(0.5, 5.0)
        self.compact('sum', cutoff=2)
        self.db._log_store.close_open(self.item_id, self.at(2), HOUR // 2)
        self.add(2.5, 0.5, 7.0)
        self.activate(3, 7.0)
        self.compact('sum', cutoff=4)
        self.assertEqual([(0, 1, 5.0), (2, 1, 7.0)], self.rows())

    def test_value_ended_but_not_yet_dumped_is_not_written_twice(self):
        self.prepare()
        self.add(0, None, 5.0)
        self.activate(0, 5.0)
        self.db._buffer_mgr.set_open_row(self.item, BufferEntry(self.at(0), None, 5.0))
        self.db._buffer_mgr.close_open(self.item, self.at(10))
        self.db._buffer_mgr.push(self.item, BufferEntry(self.at(10), None, 6.0))
        self.activate(10, 6.0)
        self.compact('avg', cutoff=2)
        self.db._dump()
        self.assertEqual([(0, 1, 5.0), (1, 1, 5.0), (2, 8, 5.0), (10, None, 6.0)], self.rows())

    def test_value_ended_before_a_failed_dump_is_still_the_live_one(self):
        self.prepare()
        self.add(0, None, 5.0)
        self.activate(0, 5.0)
        manager = self.db._buffer_mgr
        manager.set_open_row(self.item, BufferEntry(self.at(0), None, 5.0))
        manager.close_open(self.item, self.at(10))
        manager.push(self.item, BufferEntry(self.at(10), None, 6.0))
        self.activate(10, 6.0)
        manager.restore(self.item, manager.pop_all(self.item))
        self.compact('avg', cutoff=2)
        self.db._dump()
        self.assertEqual([(0, 1, 5.0), (1, 1, 5.0), (2, 8, 5.0), (10, None, 6.0)], self.rows())

    def test_compaction_waits_for_a_running_dump(self):
        self.prepare()
        self.add(0, 1, 5.0)
        self.add(1, 0.5, 5.0)
        with mock.patch.object(self.db._maintenance, 'dump_lock_timeout', 0.01), self.db._dump_lock:
            self.compact('avg', cutoff=3)
        self.assertEqual([(0, 1, 5.0), (1, 0.5, 5.0)], self.rows())
        self.assertIn(self.item, self.db._maxage_backlog)


class TestRestart(CompactionTestCase):
    """`database: init` restores the time of the last change, which can be before a moved row's start."""

    def restart(self, value, change_hour):
        self.db._buffer_mgr.deregister(self.item)
        self.db._buffer_mgr.register(self.item)
        self.activate(change_hour, value)
        changed = self.at(change_hour)
        self.db.updateItem(self.db.id(self.item), changed, None, value, 'num', changed)
        other = self.create_item(self.db, 'main.str')
        self.db.updateItem(other, self.at(50), None, 'x', 'str', self.at(50))
        self.db._close_startup_orphans()

    def test_compaction_continues_after_a_restart(self):
        for action, expected in (
            ('avg', [(0, 1, 5.0), (1, 1, 5.0), (2, 1, 5.0), (3, 1, 5.0), (4, None, 5.0)]),
            ('max', [(0, 1, 5.0), (1, 1, 5.0), (2, 1, 5.0), (3, 1, 5.0), (4, None, 5.0)]),
            ('sum', [(0, 1, 5.0), (4, None, 5.0)]),
        ):
            with self.subTest(action=action):
                self.prepare()
                self.add(0, None, 5.0)
                self.activate(0, 5.0)
                self.compact(action, cutoff=2)
                self.restart(5.0, change_hour=0)
                self.compact(action, cutoff=4)
                self.assertEqual(expected, self.rows())

    def test_next_change_after_a_restart_ends_the_moved_row(self):
        self.prepare()
        self.add(0, None, 5.0)
        self.activate(0, 5.0)
        self.compact('avg', cutoff=2)
        self.restart(5.0, change_hour=0)
        self.item.set(6.0, 'test', prev_change=self.db._datetime(self.at(0)), last_change=self.db._datetime(self.at(9)))
        self.db.update_item(self.item)
        self.db._dump()
        self.assertEqual([(0, 1, 5.0), (1, 1, 5.0), (2, 7, 5.0), (9, None, 6.0)], self.rows())


class TestDutyCycle(CompactionTestCase):
    def test_compacted_fraction_is_read_back(self):
        self.prepare('main.maxage_duty_cycle')
        self.add(0, 0.25, True, it='bool')
        self.add(0.25, 0.75, False, it='bool')
        self.compact('duty_cycle', cutoff=1)
        for func in ('on', 'duty_cycle'):
            with self.subTest(func=func):
                single = self.db._single(func, self.at(0) - 1, self.at(1), self.path)
                self.assertAlmostEqual(0.25, single)
                series = self.db._series(func, self.at(0) - 1, self.at(1), 1, item=self.path)
                self.assertAlmostEqual(0.25, series['series'][0][1])


class TestSchemaUpdate(CompactionTestCase):
    def test_existing_database_gets_the_column_and_keeps_its_rows(self):
        self.prepare()
        self.add(0, 1, 5.0)
        self.db._execute('ALTER TABLE {log} DROP COLUMN compaction;', {})
        version_table = re.sub('[^a-z0-9_]', '', self.db._db._name.lower()) + '_version'
        self.db._execute(f'DELETE FROM {version_table} WHERE version = 12;', {})
        self.db._db.commit()
        self.db._db_initialized = False
        self.assertTrue(self.db._initialize_db())
        self.assertEqual([(0, 1, 5.0)], self.rows())
        self.assertEqual([(None,)], [tuple(r) for r in self.db._fetchall('SELECT compaction FROM {log};')])
        self.add(1, 0.5, 7.0)
        self.compact('avg', cutoff=3)
        self.assertEqual([(0, 1, 5.0), (1, 1, 7.0)], self.rows())
