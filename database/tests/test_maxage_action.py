import datetime
import time
from unittest import mock

import dateutil.tz

from plugins.database.constants import COL_LOG_TIME, COL_LOG_DURATION, COL_LOG_VAL_NUM, COL_LOG_VAL_STR, QUALITY_NO_DATA
from plugins.database.tests.base import TestDatabaseBase


class TestMaxageAction(TestDatabaseBase):
    """
    Regression tests for database_maxage_action (compact-instead-of-delete).

    Timestamps here use real epoch-ms (not the self.t() synthetic-seconds
    helper other tests use), since remove_older_than_maxage()/_compact_maxage()
    bucket purely on epoch-ms via floor division - no timezone/calendar
    dependency to worry about, just "old enough to be past the day-1 maxage
    cutoff, and within the same interval_ms-sized bucket".
    """

    def _old_bucket_start(self, interval_ms, days_ago=3):
        base_ms = int(time.time() * 1000) - days_ago * 86400 * 1000
        return (base_ms // interval_ms) * interval_ms

    # -- _maxage_action_for -------------------------------------------------

    def test_maxage_action_resolves_item_attribute(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        self.assertEqual('sum', plugin._maxage_action_for(item))

    def test_maxage_action_duty_cycle_resolves_for_bool_item(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_duty_cycle')
        self.assertEqual('duty_cycle', plugin._maxage_action_for(item))

    def test_maxage_action_falls_back_to_plugin_default_when_unset(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_no_action')
        self.assertEqual('delete', plugin._maxage_action_for(item))

        plugin._default_maxage_action = 'avg'
        self.assertEqual('avg', plugin._maxage_action_for(item))

    def test_maxage_action_duty_cycle_invalid_for_str_falls_back_to_delete(self):
        # 'duty_cycle' computes a time-weighted on-fraction (a float) - for a
        # str item that float would be stored back as the item's string
        # value ('0.37'), replacing real string history with stringified
        # numbers. str items use first/last instead.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_first_str')  # type str
        with mock.patch.object(plugin, 'get_iattr_value', return_value='duty_cycle'):
            with mock.patch.object(plugin, 'has_iattr', return_value=True):
                self.assertEqual('delete', plugin._maxage_action_for(item))

    def test_maxage_action_on_is_legacy_alias_for_duty_cycle(self):
        # 'on' predates 'duty_cycle' (renamed: unquoted 'on' is parsed as
        # YAML bool True, breaking the config) - still accepted and must
        # resolve identically, including the same type check.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_first_str')  # type str
        with mock.patch.object(plugin, 'get_iattr_value', return_value='on'):
            with mock.patch.object(plugin, 'has_iattr', return_value=True):
                self.assertEqual('delete', plugin._maxage_action_for(item))

    def test_maxage_action_invalid_for_item_type_falls_back_to_delete(self):
        # main.maxage_invalid_type is type str with database_maxage_action: sum -
        # sum reads val_num, which is always NULL for str items (utils.encode_value).
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_invalid_type')
        self.assertEqual('delete', plugin._maxage_action_for(item))

    # -- malformed database_maxage --

    def test_parse_item_survives_empty_database_maxage(self):
        # main.maxage_empty has database_maxage: '' - e.g. produced by a
        # struct copy-directive ('..:.') against a parent that doesn't set
        # database_maxage itself. parse_item() must not reach float(maxage)
        # unguarded on this (ValueError: could not convert string to
        # float: '').
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_empty')
        self.assertIsNotNone(item, 'item creation must not have crashed')
        self.assertNotIn(item, plugin._items_with_maxage)

    def test_get_maxage_ts_returns_none_for_empty_maxage(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_empty')
        self.assertIsNone(plugin.get_maxage_ts(item))

    # -- scheduler registration -----------------------------------------------

    def test_start_schedulers_registers_remove_old_for_default_maxage_alone(self):
        # 'Remove old' scheduler registration must not be gated only on
        # len(_items_with_maxage) > 0 (items with their own database_maxage
        # attribute) - a plugin-level default_maxage with zero such items
        # must still get the scheduler registered, since
        # remove_older_than_maxage()'s worklist-fill already falls back to
        # _handled_items for exactly this case (see its len(worklist) == 0
        # branch).
        plugin = self.plugin()
        plugin._items_with_maxage = []
        plugin._default_maxage = 30.0

        with mock.patch.object(plugin, 'scheduler_add') as scheduler_add:
            plugin._start_schedulers()

        names = [call.args[0] for call in scheduler_add.call_args_list]
        self.assertIn('Remove old', names)

    def test_start_schedulers_skips_remove_old_when_neither_configured(self):
        plugin = self.plugin()
        plugin._items_with_maxage = []
        plugin._default_maxage = 0.0

        with mock.patch.object(plugin, 'scheduler_add') as scheduler_add:
            plugin._start_schedulers()

        names = [call.args[0] for call in scheduler_add.call_args_list]
        self.assertNotIn('Remove old', names)

    def test_remove_older_than_maxage_skips_item_with_no_usable_maxage(self):
        # with default_maxage=0 (test default), main.maxage_empty would
        # never reach the worklist in practice - but if it somehow does
        # (e.g. default_maxage > 0, or a future caller), remove_older_than_maxage
        # must not crash trying to use a None time_end.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_empty')
        plugin._maxage_worklist = [item]
        plugin.remove_older_than_maxage()  # must not raise

    def test_remove_older_than_maxage_empty_worklist_does_not_crash(self):
        # Regression: filling the worklist from _handled_items/
        # _items_with_maxage can legitimately produce zero items (e.g. no
        # item routed to this instance yet) - the unconditional pop(0)
        # right after used to raise IndexError in that case.
        plugin = self.plugin()
        plugin._maxage_worklist = []
        plugin._handled_items = []
        plugin._items_with_maxage = []
        plugin.remove_older_than_maxage()  # must not raise

    # -- _maxage_interval_seconds_for ----------------------------------------

    def test_maxage_interval_seconds_for_parses_hours(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        self.assertEqual(3600, plugin._maxage_interval_seconds_for(item))

    def test_maxage_interval_seconds_for_falls_back_on_invalid_string(self):
        # Note: not asserting the warning log itself here - the test
        # logging setup's effective level for this logger (31) sits above
        # stdlib WARNING (30), so .warning() calls are filtered before any
        # handler (including assertLogs') ever sees them; that's a test
        # environment property, not something specific to this code path.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item.conf['database_maxage_interval'] = 'not-a-duration'
        seconds = plugin._maxage_interval_seconds_for(item)
        self.assertEqual(86400, seconds)

    # -- _compact_maxage ------------------------------------------------------

    def test_compact_maxage_sum_replaces_raw_rows_with_one_aggregate(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        values = [10.0, 20.0, 30.0]
        for i, v in enumerate(values):
            plugin.insertLog(item_id, time=bucket_start + i * 1000, duration=1000, val=v, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertEqual(bucket_start, rows[0][COL_LOG_TIME])
        self.assertEqual(interval_ms, rows[0][COL_LOG_DURATION])
        self.assertAlmostEqual(sum(values), rows[0][COL_LOG_VAL_NUM], places=3)

    def test_compact_maxage_avg_computes_duration_weighted_average(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        # two equal-duration samples -> plain average of 10 and 30 is 20
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=10.0, it='num')
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=1000, val=30.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertAlmostEqual(20.0, rows[0][COL_LOG_VAL_NUM], places=3)

    def test_compact_maxage_advances_past_already_compacted_intervals_in_one_call(self):
        # Regression, found live 2026-09-04: oldest_time() can't tell a
        # just-compacted row from raw data (both are plain (time, duration,
        # value) rows) - without excluding rows whose duration already
        # matches interval_ms, the loop re-selects the same first interval
        # on every iteration and never reaches the later ones, even within
        # a single call (max_aggregate_intervals gets burned entirely on
        # interval #1). Four hours of raw data, all past cutoff, must
        # become four distinct aggregate rows in one call, not one.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        first_bucket = self._old_bucket_start(interval_ms)
        for hour in range(4):
            plugin.insertLog(item_id, time=first_bucket + hour * interval_ms, duration=60000, val=float(hour), it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(4, len(rows), 'all four hourly intervals must compact in one call, not just the first')
        self.assertEqual([first_bucket + h * interval_ms for h in range(4)], [r[COL_LOG_TIME] for r in rows])

    def test_compact_maxage_second_call_does_not_retouch_already_compacted_row(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=10.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)

        with mock.patch.object(plugin._log_store, 'delete_range', wraps=plugin._log_store.delete_range) as spy:
            plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)
        spy.assert_not_called()

    def test_maxage_action_first_last_valid_for_str_type(self):
        # the motivating case: avg/sum/min/max/integrate can't work on str
        # (val_num is always NULL there); first/last read back whatever was
        # actually stored, so they're the only meaningful compaction option
        # for str-typed items.
        plugin = self.plugin()
        first_item = self.sh.items.return_item('main.maxage_first_str')
        last_item = self.sh.items.return_item('main.maxage_last_str')
        self.assertEqual('first', plugin._maxage_action_for(first_item))
        self.assertEqual('last', plugin._maxage_action_for(last_item))

    def test_compact_maxage_first_keeps_oldest_raw_value(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_first_str')
        item_id = self.create_item(plugin, 'main.maxage_first_str')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val='idle', it='str')
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=1000, val='heating', it='str')
        plugin.insertLog(item_id, time=bucket_start + 2000, duration=1000, val='error', it='str')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_first_str', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertEqual(bucket_start, rows[0][COL_LOG_TIME])
        self.assertEqual(interval_ms, rows[0][COL_LOG_DURATION])
        self.assertEqual('idle', rows[0][COL_LOG_VAL_STR])

    def test_compact_maxage_last_keeps_newest_raw_value(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_last_str')
        item_id = self.create_item(plugin, 'main.maxage_last_str')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val='idle', it='str')
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=1000, val='heating', it='str')
        plugin.insertLog(item_id, time=bucket_start + 2000, duration=1000, val='error', it='str')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_last_str', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertEqual('error', rows[0][COL_LOG_VAL_STR])

    def test_compact_maxage_first_does_not_lose_real_data_behind_a_gap_row(self):
        # edge_value()'s ORDER BY time ASC LIMIT 1 must not return an
        # all-NULL no-data gap row as the "oldest" value for the interval -
        # a non-empty tuple of Nones is truthy in Python, so the decoded
        # value would come back None, skipping the aggregate insert, while
        # delete_range() (which never excludes gaps, a gap is a real row to
        # clean up too) still removes every row in the interval: gap AND
        # the real value sitting right after it, silently losing data. Put
        # the gap first (so it's picked as "first") and a real value right
        # after it, in the same interval.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_first_str')
        item_id = self.create_item(plugin, 'main.maxage_first_str')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=None, it='str', quality=QUALITY_NO_DATA)
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=1000, val='heating', it='str')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_first_str', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows), 'the real value must survive compaction, not be silently destroyed')
        self.assertEqual('heating', rows[0][COL_LOG_VAL_STR])

    def test_compact_maxage_leaves_interval_raw_when_aggregate_yields_no_value(self):
        # An interval whose valid rows all have duration NULL (crash-orphaned
        # open rows that never got their duration back-filled): a duration-
        # weighted aggregate like avg evaluates to NULL over them. value None
        # must mean "leave the interval untouched" here - deleting the raw
        # rows while inserting nothing would silently destroy real values.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=None, val=10.0, it='num')
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=None, val=30.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(2, len(rows), 'rows the aggregate could not represent must survive compaction')

    def test_compact_maxage_avg_carries_live_open_row_past_interval_instead_of_stalling(self):
        # A value that hasn't changed in longer than database_maxage: its
        # one still-open row (duration=NULL) is confirmed live (matches
        # item.last_change()), so it must be clipped into this interval's
        # aggregate instead of stalling, and survive re-anchored to
        # interval_end - not deleted, not left behind at its old time.
        plugin = self.plugin()
        plugin.max_aggregate_intervals = 1
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=None, val=42.0, it='num')
        plugin._db.commit()
        item.set(42.0, 'test', last_change=plugin._datetime(bucket_start))

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', time_end, action)

        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        self.assertEqual(2, len(rows), 'stalled instead of compacting the closed portion')
        self.assertEqual(bucket_start, rows[0][COL_LOG_TIME])
        self.assertEqual(interval_ms, rows[0][COL_LOG_DURATION])
        self.assertAlmostEqual(42.0, rows[0][COL_LOG_VAL_NUM], places=3)
        self.assertEqual(
            bucket_start + interval_ms, rows[1][COL_LOG_TIME], 're-anchored open row must move to interval_end'
        )
        self.assertIsNone(rows[1][COL_LOG_DURATION], 'carried-forward row must still be open')
        self.assertAlmostEqual(42.0, rows[1][COL_LOG_VAL_NUM], places=3)

    def test_compact_maxage_avg_folds_live_open_row_sharing_interval_with_closed_data(self):
        # Mixed interval: one closed row plus the live open row that
        # followed it. delete_range() has no idea about "open" rows, so the
        # still-live row must be re-anchored past the interval before
        # compaction, not silently deleted along with the closed one - even
        # though its value never contributed to the computed aggregate.
        plugin = self.plugin()
        plugin.max_aggregate_intervals = 1
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=10.0, it='num')
        open_time = bucket_start + 1000
        plugin.insertLog(item_id, time=open_time, duration=None, val=30.0, it='num')
        plugin._db.commit()
        item.set(30.0, 'test', last_change=plugin._datetime(open_time))

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', time_end, action)

        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        self.assertEqual(2, len(rows))
        # weighted avg over (10.0, 1000ms) and (30.0, clipped ~3599000ms) - dominated by 30.0
        expected = (10.0 * 1000 + 30.0 * (interval_ms - 1000)) / interval_ms
        self.assertAlmostEqual(expected, rows[0][COL_LOG_VAL_NUM], places=2)
        self.assertEqual(bucket_start + interval_ms, rows[1][COL_LOG_TIME])
        self.assertIsNone(rows[1][COL_LOG_DURATION])
        self.assertAlmostEqual(30.0, rows[1][COL_LOG_VAL_NUM], places=3)

    def test_compact_maxage_does_not_carry_forward_a_crash_orphaned_open_row(self):
        # Same shape as the live-open-row case, but item.last_change()
        # does NOT match the open row's time (simulating a crash orphan -
        # indistinguishable from a live row in storage alone). Must fall
        # through to the existing stall-and-warn behavior, not fabricate
        # a duration for a row nothing confirms is still current.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=None, val=42.0, it='num')
        plugin._db.commit()
        # last_change deliberately left at the item's default (does not match bucket_start)

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows), 'orphaned row must survive untouched, not be carried forward or deleted')
        self.assertEqual(bucket_start, rows[0][COL_LOG_TIME])
        self.assertIsNone(rows[0][COL_LOG_DURATION])

    def test_compact_maxage_still_removes_gap_only_interval(self):
        # Companion to the test above: an interval containing ONLY no-data
        # gap rows has nothing to preserve - value None with zero valid rows
        # must still delete the gap rows (they are real rows to clean up).
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=None, it='num', quality=QUALITY_NO_DATA)
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(0, len(rows), 'a gap-only interval must still be cleaned up')

    def test_compact_maxage_first_works_for_num_type_too(self):
        # first/last aren't str-only - they're valid for any type, and for
        # num/bool items they mean "the value at the start/end of the
        # interval" rather than a statistic over it.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')  # type num
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=7.0, it='num')
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=1000, val=99.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, 'first')

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertEqual(7.0, rows[0][COL_LOG_VAL_NUM])

    def test_compact_maxage_never_touches_data_inside_raw_window(self):
        # a row from "now" must survive untouched - only data older than the
        # maxage cutoff may be compacted.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        now_ms = int(time.time() * 1000)
        plugin.insertLog(item_id, time=now_ms, duration=1000, val=42.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertEqual(now_ms, rows[0][COL_LOG_TIME])
        self.assertEqual(42.0, rows[0][COL_LOG_VAL_NUM])

    def _compact(self, path, rows, val_type='num', action=None):
        """Compact *rows* of (offset ms, duration ms, value) and return the resulting (hour, duration, row) list."""
        hour = 3600 * 1000
        plugin = self.plugin()
        item = self.sh.items.return_item(path)
        item_id = self.create_item(plugin, path)
        start = self._old_bucket_start(hour, days_ago=5)
        for offset, duration, val in rows:
            plugin.insertLog(item_id, time=start + offset, duration=duration, val=val, it=val_type)
        plugin._db.commit()
        action = action or plugin._maxage_action_for(item)
        plugin._compact_maxage(item, item_id, path, plugin.get_maxage_ts(item), action)
        result = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        return [((r[COL_LOG_TIME] - start) / hour, r[COL_LOG_DURATION] / hour, r) for r in result]

    def test_compact_maxage_avg_splits_a_value_lasting_several_intervals(self):
        minute = 60 * 1000
        rows = [(0, 50 * minute, 100.0), (50 * minute, 160 * minute, 1000.0), (210 * minute, 30 * minute, 0.0)]
        result = self._compact('main.maxage_avg', rows)
        self.assertEqual([(0, 1), (1, 1), (2, 1), (3, 1)], [r[:2] for r in result])
        for expected, (_, _, row) in zip((250.0, 1000.0, 1000.0, 500.0), result):
            self.assertAlmostEqual(expected, row[COL_LOG_VAL_NUM], places=3)

    def test_compact_maxage_min_max_last_keep_a_lasting_value(self):
        minute = 60 * 1000
        rows = [(30 * minute, 120 * minute, 7.0), (150 * minute, 30 * minute, 9.0)]
        for action, expected in (('min', [7, 7, 7]), ('max', [7, 7, 9]), ('last', [7, 7, 9])):
            with self.subTest(action=action):
                result = self._compact('main.maxage_min', rows, action=action)
                self.assertEqual(expected, [r[2][COL_LOG_VAL_NUM] for r in result])
        rows = [(30 * minute, 150 * minute, 'on')]
        result = self._compact('main.maxage_last_str', rows, val_type='str')
        self.assertEqual(['on'] * 3, [r[2][COL_LOG_VAL_STR] for r in result])

    def test_compact_maxage_sum_countall_do_not_count_a_lasting_value_again(self):
        for action, expected in (('sum', 5), ('countall', 1)):
            with self.subTest(action=action):
                result = self._compact('main.maxage_sum', [(0, 3 * 3600 * 1000, 5.0)], action=action)
                self.assertEqual([expected], [r[2][COL_LOG_VAL_NUM] for r in result])

    def test_compact_maxage_carried_value_ends_at_the_next_row_and_at_a_gap(self):
        hour = 3600 * 1000
        rows = [(0, 9 * hour, 4.0), (5 * hour // 2, hour // 2, 8.0)]
        result = self._compact('main.maxage_avg', rows)
        self.assertEqual([(0, 1), (1, 1), (2, 1)], [r[:2] for r in result])
        self.assertAlmostEqual(6.0, result[2][2][COL_LOG_VAL_NUM], places=3)

        result = self._compact('main.maxage_avg', [(0, hour // 2, 4.0), (3 * hour, hour, 8.0)])
        self.assertEqual([0, 3], [r[0] for r in result], 'time without a value stays empty')

    def test_compact_maxage_carried_value_stays_raw_behind_the_cutoff(self):
        hour = 3600 * 1000
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')
        cutoff = plugin._timestamp(plugin.get_maxage_ts(item))
        plugin.insertLog(item_id, time=cutoff - 2 * hour, duration=10 * hour, val=3.0, it='num')
        plugin._db.commit()
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', plugin.get_maxage_ts(item), 'avg')
        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        self.assertEqual(
            [(cutoff - 2 * hour, hour), (cutoff - hour, hour), (cutoff, 8 * hour)],
            [(r[COL_LOG_TIME], r[COL_LOG_DURATION]) for r in rows],
        )

    def test_compact_maxage_closes_a_stale_open_row_at_the_next_row(self):
        hour = 3600 * 1000
        rows = [(0, None, 5.0), (2 * hour, hour // 2, 7.0)]
        for action in ('avg', 'integrate'):
            with self.subTest(action=action):
                result = self._compact('main.maxage_avg', rows, action=action)
                expected = [5.0, 5.0, 7.0] if action == 'avg' else [5.0 * 2 * hour, 7.0 * hour // 2]
                self.assertEqual(expected, [r[2][COL_LOG_VAL_NUM] for r in result])

    def test_close_stale_between_uses_the_last_flush_only_for_rows_of_earlier_runs(self):
        plugin = self.plugin()
        item_id = self.create_item(plugin, 'main.maxage_avg')
        for start in (1000, 5000, 9000):
            plugin.insertLog(item_id, time=start, duration=None, val=1.0, it='num')
        plugin._db.commit()
        plugin._recovery._last_flush = 3000
        plugin._plugin_start_ts = 4000
        with plugin._db.transaction() as cur:
            self.assertTrue(plugin._recovery.close_stale_between(item_id, 1000, 9000, None, cur))
            self.assertTrue(plugin._recovery.close_stale_between(item_id, 9000, 9001, 9000, cur), 'live row')
            self.assertFalse(plugin._recovery.close_stale_between(item_id, 9000, 9001, None, cur), 'last row')
        self.assertEqual([2000, 4000, None], [r[COL_LOG_DURATION] for r in plugin.readLogs(item_id)])

    def test_compact_maxage_avg_of_rows_without_any_duration(self):
        hour = 3600 * 1000
        result = self._compact('main.maxage_avg', [(0, 0, 4.0), (1000, 0, 8.0), (hour, hour, 7.0)])
        self.assertEqual([(0, 1, 6.0), (1, 1, 7.0)], [(*r[:2], r[2][COL_LOG_VAL_NUM]) for r in result])

    def test_compact_maxage_avg_keeps_a_stale_last_row_next_to_closed_ones(self):
        hour = 3600 * 1000
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')
        start = self._old_bucket_start(hour)
        plugin.insertLog(item_id, time=start, duration=1000, val=1.0, it='num')
        plugin.insertLog(item_id, time=start + 1000, duration=None, val=2.0, it='num')
        plugin._db.commit()
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', plugin.get_maxage_ts(item), 'avg')
        self.assertEqual([1.0, 2.0], sorted(r[COL_LOG_VAL_NUM] for r in plugin.readLogs(item_id)))

    def test_backlog_is_worked_on_in_addition_to_the_worklist(self):
        plugin = self.plugin()
        big, other = (self.sh.items.return_item(f'main.maxage_{name}') for name in ('sum', 'min'))
        plugin._items_with_maxage = [big, other]
        cleaned = []

        def clean(item):
            cleaned.append(item)
            if item is big:
                plugin._maxage_backlog.append(item)

        with mock.patch.object(plugin._maintenance, '_clean_up_item', side_effect=clean):
            for _ in range(4):
                plugin.remove_older_than_maxage()
        self.assertEqual([big, big, other, big, other, big, other], cleaned)

    def test_an_item_removed_during_the_cycle_does_not_end_it(self):
        class Emptied(list):
            def pop(self, *args):
                raise IndexError

        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        plugin._maxage_backlog, plugin._maxage_worklist = Emptied([item]), [item]
        with mock.patch.object(plugin._maintenance, '_clean_up_item') as clean:
            plugin.remove_older_than_maxage()
            clean.assert_called_once_with(item)
            plugin._maxage_worklist = Emptied([item])
            plugin.remove_older_than_maxage()
            clean.assert_called_once_with(item)

    def test_only_a_failed_id_lookup_puts_an_item_into_the_backlog(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        plugin._maintenance._clean_up_item(item)
        self.assertEqual([], plugin._maxage_backlog, 'nothing stored yet, so nothing to clean up')
        with mock.patch.object(plugin._db, 'verify', return_value=0):
            plugin._maintenance._clean_up_item(item)
        self.assertEqual([], plugin._maxage_backlog, 'connected again')
        with mock.patch.object(plugin._db, 'fetchone', side_effect=ConnectionError('lost')):
            plugin._maintenance._clean_up_item(item)
        self.assertEqual([item], plugin._maxage_backlog)

    def test_compaction_does_not_search_the_compacted_rows_again_for_every_interval(self):
        hour = 3600 * 1000
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')
        start = self._old_bucket_start(hour)
        for offset in range(3):
            plugin.insertLog(item_id, time=start + offset * hour, duration=1000, val=5.0, it='num')
        store = plugin._log_store
        with mock.patch.object(store, 'oldest_uncompacted_time', wraps=store.oldest_uncompacted_time) as oldest:
            plugin._compact_maxage(item, item_id, 'main.maxage_sum', plugin.get_maxage_ts(item), 'sum')
        self.assertEqual([None] + [start + n * hour for n in (1, 2, 3)], [c.args[2] for c in oldest.call_args_list])

    def test_refill_leaves_out_the_item_just_cleaned_up(self):
        plugin = self.plugin()
        first, second = (self.sh.items.return_item(f'main.maxage_{name}') for name in ('sum', 'min'))
        plugin._items_with_maxage = [first, second]
        plugin._maxage_backlog, plugin._maxage_worklist = [first], []
        with mock.patch.object(plugin._maintenance, '_clean_up_item') as clean:
            plugin.remove_older_than_maxage()
        self.assertEqual([first, second], [call.args[0] for call in clean.call_args_list])

    def test_compact_maxage_requeues_an_item_whose_oldest_row_cannot_be_read(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')
        plugin.insertLog(item_id, time=self._old_bucket_start(3600 * 1000), duration=1000, val=5.0, it='num')
        time_end = plugin.get_maxage_ts(item)
        with mock.patch.object(plugin._db, '_conn', None):
            plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, 'sum')
        self.assertEqual([item], plugin._maxage_backlog)

        plugin._maxage_backlog = []
        plugin.max_aggregate_intervals = 1
        with mock.patch.object(
            plugin._log_store, 'oldest_uncompacted_time', wraps=plugin._log_store.oldest_uncompacted_time
        ) as oldest:
            plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, 'sum')
            self.assertEqual(2, oldest.call_count)
            plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, 'sum')
            self.assertEqual(3, oldest.call_count, 'one look is enough if nothing is left')
        self.assertEqual([], plugin._maxage_backlog)

    def test_compact_maxage_does_not_carry_a_value_across_a_gap_in_its_interval(self):
        hour = 3600 * 1000
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')
        start = self._old_bucket_start(hour)
        plugin.insertLog(item_id, time=start, duration=3 * hour, val=4.0, it='num')
        plugin.insertLog(item_id, time=start + hour // 2, duration=1, val=5.0, it='num')
        plugin.markLogInvalid(item_id, time=start + hour // 2)
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', plugin.get_maxage_ts(item), 'avg')
        self.assertEqual([start], [row[COL_LOG_TIME] for row in plugin.readLogs(item_id)])

    def test_interval_bounds_where_the_clock_is_set_back_across_midnight(self):
        plugin = self.plugin()
        minute = 60 * 1000
        tz = dateutil.tz.gettz('America/St_Johns')
        first = int(datetime.datetime(2010, 11, 5, tzinfo=datetime.timezone.utc).timestamp() * 1000)
        with mock.patch.object(type(plugin.shtime), 'tzinfo', return_value=tz):
            for hours in (2, 3, 6, 24):
                last = None
                for t in range(first, first + 5 * 1440 * minute, 15 * minute):
                    start, end = plugin._maxage.interval_bounds(t, hours * 60 * minute)
                    self.assertTrue(start <= t < end, (hours, t))
                    self.assertTrue(last is None or (start, end) == last or start == last[1], (hours, t))
                    last = (start, end)

    def test_interval_bounds_of_whole_hours_follow_local_time(self):
        plugin = self.plugin()
        hour = 3600 * 1000
        tz = dateutil.tz.gettz('Europe/Berlin')

        def ms(*args):
            return int(datetime.datetime(*args, tzinfo=tz).timestamp() * 1000)

        with mock.patch.object(type(plugin.shtime), 'tzinfo', return_value=tz):
            bounds = plugin._maxage.interval_bounds
            for time_ms, hours, start, end in (
                (ms(2024, 1, 10, 0, 30), 24, ms(2024, 1, 10), ms(2024, 1, 11)),
                (ms(2024, 7, 10, 23, 59), 24, ms(2024, 7, 10), ms(2024, 7, 11)),
                (ms(2024, 3, 31, 12), 24, ms(2024, 3, 31), ms(2024, 4, 1)),
                (ms(2024, 10, 27, 12), 24, ms(2024, 10, 27), ms(2024, 10, 28)),
                (ms(2024, 7, 10, 13), 12, ms(2024, 7, 10, 12), ms(2024, 7, 11)),
                (ms(2024, 7, 10, 13, 5), 1, ms(2024, 7, 10, 13), ms(2024, 7, 10, 14)),
            ):
                with self.subTest(time_ms=time_ms, hours=hours):
                    self.assertEqual((start, end), bounds(time_ms, hours * hour))
            self.assertEqual(23 * hour, bounds(ms(2024, 3, 31, 12), 24 * hour)[1] - ms(2024, 3, 31))

    def test_interval_bounds_always_contain_the_time_and_leave_no_gap(self):
        plugin = self.plugin()
        minute = 60 * 1000
        first = 1711756800000  # 2024-03-30 00:00 UTC
        for zone in ('Europe/Berlin', 'America/New_York', 'Asia/Kolkata', 'Australia/Lord_Howe', 'UTC'):
            tz = dateutil.tz.gettz(zone)
            with mock.patch.object(type(plugin.shtime), 'tzinfo', return_value=tz):
                for interval in (15, 45, 60, 90, 120, 180, 1440, 10080):
                    for day in (0, 7, 211, 218):
                        for t in range(first + day * 1440 * minute, first + (day + 2) * 1440 * minute, 25 * minute):
                            start, end = plugin._maxage.interval_bounds(t, interval * minute)
                            self.assertTrue(start <= t < end, (zone, interval, t))
                            self.assertEqual((start, end), plugin._maxage.interval_bounds(start, interval * minute))

    def test_compact_maxage_day_interval_starts_at_local_midnight(self):
        hour = 3600 * 1000
        tz = dateutil.tz.gettz('Europe/Berlin')
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')
        midnight = int(datetime.datetime(2024, 10, 27, tzinfo=tz).timestamp() * 1000)
        plugin.insertLog(item_id, time=midnight, duration=25 * hour, val=1.0, it='num')
        plugin.insertLog(item_id, time=midnight + 25 * hour, duration=12 * hour, val=3.0, it='num')
        plugin._db.commit()
        with mock.patch.object(type(plugin.shtime), 'tzinfo', return_value=tz):
            with mock.patch.object(plugin._maxage, 'interval_seconds_for', return_value=86400):
                plugin._compact_maxage(item, item_id, 'main.maxage_avg', plugin.get_maxage_ts(item), 'avg')
        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        self.assertEqual(
            [(midnight, 25 * hour, 1.0), (midnight + 25 * hour, 24 * hour, 3.0)],
            [(r[COL_LOG_TIME], r[COL_LOG_DURATION], r[COL_LOG_VAL_NUM]) for r in rows],
        )
        self.assertNotIn(item, plugin._maxage_backlog)

    def test_compact_maxage_does_not_requeue_a_finished_item(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')
        plugin.insertLog(item_id, time=self._old_bucket_start(3600 * 1000), duration=1000, val=5.0, it='num')
        plugin._db.commit()
        plugin._maxage_worklist = []

        time_end = plugin.get_maxage_ts(item)
        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, plugin._maxage_action_for(item))

        self.assertNotIn(item, plugin._maxage_backlog, 'only aggregate rows are left - nothing to requeue')

    def test_compact_maxage_is_self_healing_across_bounded_calls(self):
        # max_aggregate_intervals=1 forces two separate calls to fully
        # process two old buckets - there is no persisted cursor, so the
        # second call must pick up exactly where the first left off (via
        # oldest_time()) without duplicating or losing data.
        plugin = self.plugin()
        plugin.max_aggregate_intervals = 1
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        bucket1 = self._old_bucket_start(interval_ms, days_ago=5)
        bucket2 = self._old_bucket_start(interval_ms, days_ago=3)
        plugin.insertLog(item_id, time=bucket1, duration=1000, val=5.0, it='num')
        plugin.insertLog(item_id, time=bucket2, duration=1000, val=7.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)

        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)
        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        # bucket1 compacted (duration == interval_ms); bucket2 untouched raw
        # row still present (duration == 1000, its original value) - the
        # bound only limits how much work happens per call, not visibility.
        self.assertEqual(2, len(rows), 'bucket1 compacted, bucket2 still raw and present')
        self.assertEqual(interval_ms, rows[0][COL_LOG_DURATION], 'bucket1 must already be an aggregate row')
        self.assertEqual(5.0, rows[0][COL_LOG_VAL_NUM])
        self.assertEqual(1000, rows[1][COL_LOG_DURATION], 'bucket2 must still be the original raw row')
        self.assertEqual(7.0, rows[1][COL_LOG_VAL_NUM])
        self.assertIn(item, plugin._maxage_backlog, 'item must be requeued - a second old bucket remains')

        plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)
        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        self.assertEqual(2, len(rows))
        self.assertEqual(bucket1, rows[0][COL_LOG_TIME])
        self.assertEqual(5.0, rows[0][COL_LOG_VAL_NUM])
        self.assertEqual(bucket2, rows[1][COL_LOG_TIME])
        self.assertEqual(7.0, rows[1][COL_LOG_VAL_NUM])

    def test_compact_maxage_failure_rolls_back_and_leaves_connection_usable(self):
        # A mid-transaction failure here must roll back and leave the
        # connection in a clean, usable state for the next caller -
        # without that, a broken connection stays broken indefinitely.
        # _compact_maxage() must catch this itself, mirroring _dump()'s
        # per-item isolation: one item's failure must not crash the whole
        # scheduled cycle.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        bucket1 = self._old_bucket_start(interval_ms, days_ago=5)
        plugin.insertLog(item_id, time=bucket1, duration=1000, val=5.0, it='num')
        plugin._db.commit()

        time_end = plugin.get_maxage_ts(item)
        action = plugin._maxage_action_for(item)

        with mock.patch.object(
            plugin._log_store, 'insert', side_effect=RuntimeError('simulated failure mid-transaction')
        ):
            plugin._compact_maxage(item, item_id, 'main.maxage_sum', time_end, action)

        self.assertTrue(plugin._db.lock(0), '_fdb_lock left held after _compact_maxage() caught its own exception')
        plugin._db.release()

        # connection must still be genuinely usable afterward, not left
        # in a corrupted-but-marked-connected state
        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows), 'the failed compaction must have rolled back, not left a partial delete')
        self.assertEqual(5.0, rows[0][COL_LOG_VAL_NUM])

    # -- remove_older_than_maxage() integration --------------------------------

    def test_remove_older_than_maxage_default_delete_behavior_unchanged(self):
        # an item with database_maxage but no database_maxage_action must
        # still be plain-deleted through the full scheduler entrypoint.
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage')
        item_id = self.create_item(plugin, 'main.maxage')

        now_ms = int(time.time() * 1000)
        old_ms = now_ms - 40 * 86400 * 1000  # well past the 30-day maxage
        plugin.insertLog(item_id, time=old_ms, duration=1000, val=99.0, it='num')
        # a recent row too: main.maxage is `database: init`, and the existing
        # delete path deliberately keeps the single latest value alive if
        # deleting would otherwise leave the item with no data at all to
        # init from - a recent row already satisfies that, so the old row
        # gets deleted normally instead of exercising that unrelated guard.
        plugin.insertLog(item_id, time=now_ms, duration=1000, val=100.0, it='num')
        plugin._db.commit()

        plugin._maxage_worklist = [item]
        plugin.remove_older_than_maxage()

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows), 'default action must delete the old row, not leave an aggregate behind')
        self.assertEqual(100.0, rows[0][COL_LOG_VAL_NUM])

    def test_remove_older_than_maxage_bulk_delete_uses_transaction(self):
        # The "strategy b" bulk-delete branch (row count over
        # max_delete_logentries) must lock()/commit() its own DELETE via
        # transaction(), not rely on some unrelated later commit() on
        # self._db (e.g. the next _dump() cycle) to actually persist it. A
        # spy on transaction() proves the delete genuinely locks + commits
        # itself.
        plugin = self.plugin()
        plugin.max_delete_logentries = 1
        item = self.sh.items.return_item('main.maxage')
        item_id = self.create_item(plugin, 'main.maxage')

        now_ms = int(time.time() * 1000)
        old_ms = now_ms - 40 * 86400 * 1000
        plugin.insertLog(item_id, time=old_ms, duration=1000, val=98.0, it='num')
        plugin.insertLog(item_id, time=old_ms + 1000, duration=1000, val=99.0, it='num')
        plugin._db.commit()

        calls = []
        orig_transaction = plugin._db.transaction

        def spy_transaction(*a, **kw):
            calls.append((a, kw))
            return orig_transaction(*a, **kw)

        plugin._db.transaction = spy_transaction
        plugin._maxage_worklist = [item]
        plugin.remove_older_than_maxage()

        self.assertTrue(calls, 'bulk-delete branch must go through self._db.transaction()')

    def test_remove_older_than_maxage_bulk_delete_removes_oldest_rows_first(self):
        # The bulk-delete DELETE statement must use a rowid-subquery (same
        # pattern as reassign_orphaned_id()'s UPDATE a few dozen lines above
        # this method), not 'DELETE FROM {log} WHERE item_id = :id ORDER BY
        # time ASC LIMIT :maxrecords' - the latter is not valid SQLite
        # syntax without the non-default SQLITE_ENABLE_UPDATE_DELETE_LIMIT
        # compile flag. This test exercises the real SQL - not a mock - and
        # specifically checks that the OLDEST rows (by time) are the ones
        # removed, since a naive rowid-order rewrite could easily get this
        # backwards.
        plugin = self.plugin()
        plugin.max_delete_logentries = 2
        item_id = self.create_item(plugin, 'main.maxage')

        now_ms = int(time.time() * 1000)
        old_ms = now_ms - 40 * 86400 * 1000
        # 4 old rows, distinct times/values, deliberately inserted out of
        # time order so a rowid-based (insertion-order) mistake would be
        # caught rather than accidentally matching time order.
        plugin.insertLog(item_id, time=old_ms + 3000, duration=1000, val=40.0, it='num')
        plugin.insertLog(item_id, time=old_ms + 1000, duration=1000, val=20.0, it='num')
        plugin.insertLog(item_id, time=old_ms, duration=1000, val=10.0, it='num')
        plugin.insertLog(item_id, time=old_ms + 2000, duration=1000, val=30.0, it='num')
        plugin._db.commit()

        plugin._maxage_worklist = [self.sh.items.return_item('main.maxage')]
        plugin.remove_older_than_maxage()

        remaining = sorted(row[COL_LOG_VAL_NUM] for row in plugin.readLogs(item_id))
        self.assertEqual(
            [30.0, 40.0],
            remaining,
            'must delete exactly the 2 oldest rows (by time, not insertion order) and keep the 2 newest',
        )

    def test_remove_older_than_maxage_dispatches_to_compaction(self):
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_sum')
        item_id = self.create_item(plugin, 'main.maxage_sum')

        interval_ms = 3600 * 1000
        bucket_start = self._old_bucket_start(interval_ms)
        plugin.insertLog(item_id, time=bucket_start, duration=1000, val=11.0, it='num')
        plugin.insertLog(item_id, time=bucket_start + 1000, duration=1000, val=22.0, it='num')
        plugin._db.commit()

        plugin._maxage_worklist = [item]
        plugin.remove_older_than_maxage()

        rows = plugin.readLogs(item_id)
        self.assertEqual(1, len(rows))
        self.assertAlmostEqual(33.0, rows[0][COL_LOG_VAL_NUM], places=3)


class TestLogcountDuringCompaction(TestDatabaseBase):
    def test_entries_are_counted_only_once_the_item_is_finished(self):
        plugin = self.plugin(max_aggregate_intervals=1, count_logentries=True)
        name = 'main.maxage_sum'
        item = self.sh.items.return_item(name)
        item_id = self.create_item(plugin, name)
        interval_ms = plugin._maxage_interval_seconds_for(item) * 1000
        start = plugin._timestamp(plugin.shtime.now()) - 30 * 86400000
        start = plugin._maxage.interval_bounds(start, interval_ms)[0]
        for i in range(3):
            plugin.insertLog(item_id, time=start + i * interval_ms, duration=1000, val=1.0, it='num')
        counted = []
        with mock.patch.object(plugin, 'readLogCount', side_effect=lambda *args, **kwargs: counted.append(args) or 3):
            for _ in range(3):
                self.assertEqual([], counted)
                plugin._maintenance._clean_up_item(item)
                unfinished = bool(plugin._maxage_backlog)
                plugin._maxage_backlog.clear()
        self.assertFalse(unfinished)
        self.assertEqual([(item_id,)], counted)


class TestActiveValueAfterRestart(TestDatabaseBase):
    """After a restart the buffer does not know the open row of a value that is still active. Compaction must keep
    that row over several intervals, while a row left behind by a crash is not the active value."""

    HOUR_MS = 3600 * 1000
    ACTIONS = ('avg', 'integrate', 'duty_cycle', 'sum', 'countall', 'min', 'max', 'first', 'last')

    def setUp(self):
        self.start = ((int(time.time() * 1000) - 5 * 86400 * 1000) // self.HOUR_MS) * self.HOUR_MS

    def restarted_plugin(self, row_time, item_time, last_change):
        """Return plugin, item and item id of an item with one open row, as they are right after a restart.

        :param row_time: start of the open log row
        :param item_time: time stored in the item table
        :param last_change: the item's last_change()
        """
        plugin = self.plugin()
        item = self.sh.items.return_item('main.maxage_avg')
        item_id = self.create_item(plugin, 'main.maxage_avg')
        plugin.insertLog(item_id, time=row_time, duration=None, val=42.0, it='num')
        plugin.updateItem(item_id, item_time, None, 42.0, 'num', item_time)
        plugin._db.commit()
        item.set(42.0, 'Database', last_change=plugin._datetime(last_change))
        self.assertIsNone(plugin._buffer_mgr.open_row(item))
        return plugin, item, item_id

    def compact(self, plugin, item, item_id, action):
        plugin._compact_maxage(item, item_id, 'main.maxage_avg', plugin.get_maxage_ts(item), action)
        return sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])

    def assert_active_row_kept(self, plugin, item, rows):
        open_rows = [r for r in rows if r[COL_LOG_DURATION] is None]
        self.assertEqual(1, len(open_rows))
        self.assertEqual(rows[-1], open_rows[0])
        self.assertEqual(42.0, open_rows[0][COL_LOG_VAL_NUM])
        cutoff = plugin._timestamp(plugin.get_maxage_ts(item))
        self.assertGreater(open_rows[0][COL_LOG_TIME], cutoff - self.HOUR_MS, 'compaction got stuck')
        self.assertEqual(open_rows[0][COL_LOG_TIME], plugin._buffer_mgr.open_row(item).time)

    def test_open_row_survives_several_intervals(self):
        for action in self.ACTIONS:
            with self.subTest(action=action):
                plugin, item, item_id = self.restarted_plugin(self.start, self.start, self.start)
                plugin.max_aggregate_intervals = 200
                rows = self.compact(plugin, item, item_id, action)
                self.assert_active_row_kept(plugin, item, rows)
                if action in plugin._maxage._MAXAGE_ONCE_ACTIONS:
                    # the value counts in the interval it began in, the following ones have nothing to count
                    self.assertEqual([self.start], [r[COL_LOG_TIME] for r in rows[:-1]])
                else:
                    self.assertGreater(len(rows), 70)

    def test_open_row_moved_before_the_restart_survives(self):
        # The item table keeps the time of the value's last change, only the log row was moved.
        moved = self.start + 7 * self.HOUR_MS
        for action in self.ACTIONS:
            with self.subTest(action=action):
                plugin, item, item_id = self.restarted_plugin(moved, self.start, self.start)
                plugin.max_aggregate_intervals = 200
                self.assert_active_row_kept(plugin, item, self.compact(plugin, item, item_id, action))

    def test_startup_keeps_an_open_row_moved_before_the_restart(self):
        moved = self.start + 7 * self.HOUR_MS
        plugin, item, item_id = self.restarted_plugin(moved, self.start, self.start)
        self.assertEqual(0, plugin._close_startup_orphans())
        self.assertIsNone(plugin._log_store.find(item_id, moved)[0][COL_LOG_DURATION])
        self.assertEqual(moved, plugin._buffer_mgr.open_row(item).time)

    def test_next_change_closes_the_moved_row(self):
        plugin, item, item_id = self.restarted_plugin(self.start, self.start, self.start)
        plugin.max_aggregate_intervals = 200
        moved = self.compact(plugin, item, item_id, 'sum')[-1][COL_LOG_TIME]
        now = int(time.time() * 1000)
        item.set(7.0, 'test', prev_change=plugin._datetime(self.start), last_change=plugin._datetime(now))
        plugin.update_item(item)
        plugin._dump(items=[item])
        rows = sorted(plugin.readLogs(item_id), key=lambda r: r[COL_LOG_TIME])
        self.assertEqual(
            [(moved, now - moved, 42.0), (now, None, 7.0)],
            [(r[COL_LOG_TIME], r[COL_LOG_DURATION], r[COL_LOG_VAL_NUM]) for r in rows[-2:]],
        )

    def test_a_crash_orphan_is_not_the_active_value(self):
        # (row time, item table time, last_change): the item changed since, or its state was not restored
        hour = self.HOUR_MS
        now = int(time.time() * 1000)
        for times in (
            (self.start, self.start, now),
            (self.start, self.start, self.start + hour),
            (self.start + 7 * hour, self.start + 7 * hour, self.start),
        ):
            with self.subTest(times=times):
                plugin, item, item_id = self.restarted_plugin(*times)
                rows = self.compact(plugin, item, item_id, 'avg')
                self.assertEqual([(times[0], None)], [(r[COL_LOG_TIME], r[COL_LOG_DURATION]) for r in rows])
                rows = self.compact(plugin, item, item_id, 'sum')
                self.assertEqual([self.HOUR_MS], [r[COL_LOG_DURATION] for r in rows])
                self.assertIsNone(plugin._buffer_mgr.open_row(item))

                plugin, item, item_id = self.restarted_plugin(*times)
                self.assertEqual(1, plugin._close_startup_orphans())

    def test_an_open_row_with_a_newer_row_is_not_the_active_value(self):
        moved = self.start + 7 * self.HOUR_MS
        plugin, item, item_id = self.restarted_plugin(moved, self.start, self.start)
        plugin.insertLog(item_id, time=moved + 2 * self.HOUR_MS, duration=1000, val=1.0, it='num')
        plugin._db.commit()
        rows = self.compact(plugin, item, item_id, 'avg')
        self.assertEqual([42.0, 42.0, 1.0], [r[COL_LOG_VAL_NUM] for r in rows])
        self.assertEqual([self.HOUR_MS] * 3, [r[COL_LOG_DURATION] for r in rows])
        self.assertIsNone(plugin._buffer_mgr.open_row(item))
