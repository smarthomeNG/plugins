#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2016-     Oliver Hinckel                  github@ollisnet.de
#########################################################################
#  This file is part of SmartHomeNG.
#
#  database plugin — scheduled maintenance: age-based cleanup and orphan handling
#########################################################################

"""
Scheduled maintenance: age-based log cleanup (delete or compact, per
database_maxage/database_maxage_action) and orphan item/log handling (data left behind
by items removed from the item tree).

See doc/dev/database/database.md §7 for the delete-vs-compact design, and
img/compacting_pruning_flow.svg for the full call sequence including every requeue and
failure branch.
"""

import datetime
import threading
import time

from .constants import COL_ITEM_ID, COL_ITEM_NAME, BufferEntry, QUALITY_VALID


class MaintenanceManager:
    """Owns remove_older_than_maxage()/_compact_maxage() (age-based cleanup, scheduled)
    and build_orphanlist()/remove_orphan_items()/reassign_orphaned_id()/cleanup()
    (orphan handling). Takes a back-reference to the Database plugin instance
    (*plugin*) rather than individual parameters - see maxage.py's MaxageResolver for
    the same pattern and database.md §2's "Dependency wiring" note on why.

    Internal cross-calls to other methods that moved here go through the plugin's own
    delegate (e.g. plugin.build_orphanlist()) rather than calling siblings directly
    (self.build_orphanlist()) - the test suite mocks several of these at the plugin
    level, predating this module's existence, and a direct sibling call would silently
    bypass those mocks (found the hard way while extracting timescale.py).
    """

    def __init__(self, plugin):
        self._plugin = plugin

    def build_orphanlist(self, log_activity=False):
        """
        Create a list of database entries which have no corresponding item in the item tree

        Called once at run() and, if that attempt failed (no DB connection
        yet), retried once per _dump() cycle until it succeeds - see
        self._orphanlist_built.

        :return: True if the list was actually (re)built against a live
                 connection, False if the attempt failed (e.g. DB not
                 connected) - an empty self.orphanlist alone doesn't tell
                 the caller which of those happened.
        :rtype: bool
        """
        plugin = self._plugin
        if log_activity:
            plugin.logger.info('build_orphan_list: Started')
        plugin.orphanitemlist = []
        plugin.orphanlist = []
        # cleared up front, not just left at its previous value: a failed
        # rebuild below wipes the list above regardless, so a stale True
        # here would let remove_orphan_items() mistake "rebuild just
        # failed" for "confirmed empty" on this attempt's now-empty list.
        plugin._orphanlist_built = False

        if not plugin._ensure_db_maint():
            return False

        items = [item.property.path for item in plugin._buffer_mgr.items()]
        # transaction() serializes this against self._db_maint's other
        # users - the scheduler-driven maxage/orphan cleanup also runs on
        # this same connection.
        try:
            with plugin._db_maint.transaction() as cur:
                return_list = plugin.readItems(cur=cur)
                if return_list:
                    for item in return_list:
                        if item[COL_ITEM_NAME] not in items:
                            if log_activity:
                                plugin.logger.info(
                                    f'- Found data for item w/o database attribute: {item[COL_ITEM_NAME]}'
                                )
                            plugin.orphanitemlist.append(item)
                            plugin.orphanlist.append(item[COL_ITEM_NAME])
        except Exception as e:
            plugin._log_db_exception(e, 'Database build_orphan_list failed: {}'.format(e), db=plugin._db_maint)
            return False

        plugin._orphanlist_built = True
        plugin._count_orphanlogentries()
        if log_activity:
            plugin.logger.info('build_orphan_list: Finished')

        return True

    def count_orphanlogentries(self):
        """
        count number of log entries for all items in database

        to be called by eval syntax checker
        """
        plugin = self._plugin
        plugin.logger.info('_count_orphanlogentries: # orphan items = {}'.format(len(plugin.orphanlist)))
        for item in plugin.orphanlist:
            item_id = plugin.id(item, create=False)
            if item_id is None:
                plugin.logger.warning(f'_count_orphanlogentries: No valid id found for orphan item {item} - skipping')
                continue
            logcount = self._read_logcount(item_id)
            if logcount is None:
                continue
            logcount_str = f'{logcount:,}'.replace(',', '.')
            plugin.logger.info(f'Orphan {item} (id={item_id}): {logcount_str} entries')
            plugin._orphan_logcount[item_id] = logcount

        return

    def _read_logcount(self, item_id):
        """
        Count the log entries of an item

        :return: number of entries, or None if they could not be counted (readLogCount() on its own returns 0 then)
        :rtype: int | None
        """
        plugin = self._plugin
        if not plugin._ensure_db_maint():
            return None
        try:
            with plugin._db_maint.transaction() as cur:
                return plugin.readLogCount(item_id, cur=cur)
        except Exception as e:
            plugin._log_db_exception(e, f'Counting the log entries of id {item_id} failed: {e}', db=plugin._db_maint)
            return None

    def _update_logcount(self, item, item_id):
        """
        Refresh the number of log entries shown in the web interface

        Skipped as long as the cleanup of the item isn't finished: counting reads all of its entries.
        """
        plugin = self._plugin
        if not plugin.count_logentries or item in plugin._maxage_backlog:
            return
        logcount = self._read_logcount(item_id)
        webdata = plugin._webdata.get(item.property.path)
        if logcount is None or webdata is None:
            return
        plugin._item_logcount[item_id] = logcount
        webdata.update({'logcount': logcount})

    def reassign_orphaned_id(self, orphan_id, to):
        """
        Reassign values from orphaned item ID to given item ID

        :param orphan_id: item id of the orphaned item
        :param to: item id of the target item
        :type orphan_id: int
        :type to: int
        :return: None on success, else the exception that ended it; entries moved until then stay moved
        """
        plugin = self._plugin
        log_info = plugin.logger.info  # warning  # info
        log_debug = plugin.logger.debug  # error  # debug
        if not plugin._ensure_db_maint():
            return ConnectionError('Database maintenance connection not available, aborting reassign')
        # transaction() serializes this against self._db_maint's other
        # users. One transaction per UPDATE chunk, not one around the whole
        # loop - the LIMIT batching exists to keep individual transactions
        # bounded, and a partially-reassigned state is safe to resume from
        # (remaining rows still carry orphan_id). The item row is only
        # deleted once every log row has moved.
        try:
            orphan_id, to = int(orphan_id), int(to)
            if orphan_id == to:
                raise ValueError('source and target are the same')
            log_info(f'reassigning orphaned data from (old) id {orphan_id} to (new) id {to}')
            with plugin._db_maint.transaction() as cur:
                if plugin.readItem(to, cur=cur) is None:
                    raise ValueError(f'there is no item with the target id {to}')

            ids = {'newid': to, 'orphanid': orphan_id}
            dropped = 0
            while True:
                with plugin._db_maint.transaction() as cur:
                    times = plugin._fetchall(
                        'SELECT time FROM {log} WHERE item_id = :orphanid ORDER BY time LIMIT :limit;',
                        {'orphanid': orphan_id, 'limit': plugin.max_reassign_logentries},
                        cur=cur,
                    )
                    if not times:
                        break
                    chunk = {**ids, 'first': times[0][0], 'last': times[-1][0]}
                    log_debug(f'reassigning {len(times)} log entries')
                    # (item_id, time) is unique: where both have an entry, the one of the target stays
                    duplicates = plugin._fetchall(
                        'SELECT o.time FROM {log} o JOIN {log} n ON n.item_id = :newid AND n.time = o.time '
                        'WHERE o.item_id = :orphanid AND o.time >= :first AND o.time <= :last;',
                        chunk,
                        cur=cur,
                    )
                    for (duplicate,) in duplicates or []:
                        plugin._execute(
                            'DELETE FROM {log} WHERE item_id = :orphanid AND time = :time;',
                            {'orphanid': orphan_id, 'time': duplicate},
                            cur=cur,
                        )
                    dropped += len(duplicates or [])
                    plugin._execute(
                        'UPDATE {log} SET item_id = :newid '
                        'WHERE item_id = :orphanid AND time >= :first AND time <= :last;',
                        chunk,
                        cur=cur,
                    )
            if dropped:
                log_info(f'{dropped} entries of id {orphan_id} dropped, id {to} has entries of the same time')

            with plugin._db_maint.transaction() as cur:
                plugin._execute(
                    plugin._prepare('DELETE FROM {item} WHERE id = :orphanid;'), {'orphanid': orphan_id}, cur=cur
                )
            plugin._evict_item_caches(id=orphan_id)
            log_info(f'reassigned orphaned id {orphan_id} to new id {to}')
            self._unlist_orphans(orphan_id, to)
        except Exception as e:
            plugin._log_db_exception(e, f'error on reassigning id {orphan_id} to {to}: {e}', db=plugin._db_maint)
            return e

    def _unlist_orphans(self, *item_ids):
        """
        Drop the given item ids from the orphan bookkeeping (orphanitemlist, orphanlist, _orphan_logcount).

        Cheaper than build_orphanlist() (a full item-table read plus a log count per orphan) when the
        affected ids are known; an id that is not listed is ignored.
        """
        plugin = self._plugin
        ids = set(item_ids)
        names = {row[COL_ITEM_NAME] for row in plugin.orphanitemlist if row[COL_ITEM_ID] in ids}
        plugin.orphanitemlist[:] = [row for row in plugin.orphanitemlist if row[COL_ITEM_ID] not in ids]
        plugin.orphanlist[:] = [name for name in plugin.orphanlist if name not in names]
        for item_id in ids:
            plugin._orphan_logcount.pop(item_id, None)

    def delete_orphan(self, item_path):
        """
        Delete orphan item or logentries it

        :param item_path: path_name of the (orphan) item to work on
        :param limit: Maximum log entries to delete

        :return: True, if item was deleted; False if only logentries were deleted
        """
        plugin = self._plugin
        # This method deliberately has no except of its own - a failure
        # propagates uncaught to remove_orphan_items()'s own try/except,
        # which logs it and requeues the item for the next cycle. Both
        # branches below use transaction() to serialize against
        # self._db_maint's other users while preserving that.
        if not plugin._ensure_db_maint():
            raise ConnectionError('Database maintenance connection not available')
        item_id = plugin.id(item_path, create=False)
        # with a cursor, as a failed count must raise here instead of passing for "no log entries"
        with plugin._db_maint.transaction() as cur:
            logcount = plugin.readLogCount(item_id, cur=cur)
        if logcount == 0:
            plugin.logger.info(f'_delete_orphan: Item {item_path} has no log entries')
            with plugin._db_maint.transaction() as cur:
                plugin._execute(plugin._prepare('DELETE FROM {item} WHERE id = :id;'), {'id': item_id}, cur=cur)
            plugin._evict_item_caches(item_path=item_path)
            plugin.logger.info(f'_delete_orphan: Deleted item entry for {item_path}')
            return True

        with plugin._db_maint.transaction() as cur:
            # Not a bare DELETE...LIMIT (invalid SQLite syntax without a
            # non-default compile flag) or a rowid-subquery ({log} has no
            # primary key, and MySQL/MariaDB - unlike SQLite - has no
            # queryable row id for a table without one). Matches on
            # (item_id, time) instead, via the UNIQUE KEY
            # {log}_{item}_id_time already on this table (see _setup).
            # Double-wrapped, not single-wrap: MariaDB separately rejects
            # LIMIT directly inside an IN(subquery).
            plugin._execute(
                plugin._prepare(
                    'DELETE FROM {log} WHERE item_id = :id AND time IN (SELECT time FROM '
                    '(SELECT time FROM {log} WHERE item_id = :id LIMIT :maxrecords) AS del_batch);'
                ),
                {'id': item_id, 'maxrecords': plugin.delete_orphan_chunk_size},
                cur=cur,
            )
        delete_orphan_chunk_size_str = f'{plugin.delete_orphan_chunk_size:,}'.replace(',', '.')
        plugin.logger.info(
            f'_delete_orphan: Deleted (up to) {delete_orphan_chunk_size_str} log entries for Item {item_path}'
        )

        return False

    def delete_orphan_now(self, item_path):
        """
        Delete an orphan item and all its log data at once, triggered by a direct
        user action rather than the scheduled cleanup cycle.

        The item row goes last, so that a failure leaves an orphan that can be
        deleted again instead of log rows without an item.

        :param item_path: path_name of the (orphan) item to delete
        """
        plugin = self._plugin
        if not plugin._ensure_db_maint():
            raise ConnectionError('Database maintenance connection not available')
        item_id = plugin.id(item_path, create=False)
        plugin._log_store.delete_range(item_id)
        with plugin._db_maint.transaction() as cur:
            plugin._execute(plugin._prepare('DELETE FROM {item} WHERE id = :id;'), {'id': item_id}, cur=cur)
        plugin._evict_item_caches(item_path=item_path)
        plugin.logger.info(f'delete_orphan_now: Deleted orphan item {item_path} (id={item_id}) and its log data')
        plugin.build_orphanlist()

    def convert_legacy_item_schema(self):
        """
        Rebuilds a legacy sqlite3 item table (see
        store.ItemStore.id_is_autoincrement()) with a real
        ``INTEGER PRIMARY KEY`` id column, copying every existing row
        across unchanged. The old table is renamed to
        ``item_backup_<unix timestamp>`` rather than dropped. Triggered
        from the webif.

        :return: the backup table's name, or None if the table already has the current schema
        """
        plugin = self._plugin
        if plugin._item_store.id_is_autoincrement():
            return None
        if not plugin._ensure_db_maint():
            raise ConnectionError('Database maintenance connection not available')

        backup_name = f'item_backup_{int(plugin.shtime.now().timestamp())}'
        with plugin._db_maint.transaction() as cur:
            plugin._execute(plugin._prepare('ALTER TABLE {item} RENAME TO ' + backup_name + ';'), {}, cur=cur)
            # ALTER TABLE RENAME leaves attached indexes under their old {item}_id/{item}_name names.
            plugin._execute(plugin._prepare('DROP INDEX IF EXISTS {item}_id;'), {}, cur=cur)
            plugin._execute(plugin._prepare('DROP INDEX IF EXISTS {item}_name;'), {}, cur=cur)
            plugin._execute(
                plugin._prepare(
                    'CREATE TABLE {item} (id INTEGER PRIMARY KEY, name varchar(255), time BIGINT,'
                    ' val_str TEXT, val_num REAL, val_bool BOOLEAN, changed BIGINT);'
                ),
                {},
                cur=cur,
            )
            plugin._execute(
                plugin._prepare(
                    'INSERT INTO {item} (id, name, time, val_str, val_num, val_bool, changed) '
                    f'SELECT id, name, time, val_str, val_num, val_bool, changed FROM {backup_name};'
                ),
                {},
                cur=cur,
            )
            plugin._execute(plugin._prepare('CREATE UNIQUE INDEX {item}_id ON {item} (id);'), {}, cur=cur)
            plugin._execute(plugin._prepare('CREATE INDEX {item}_name ON {item} (name);'), {}, cur=cur)

        plugin._item_store._id_autoincrement = True
        plugin.logger.info(f'convert_legacy_item_schema: converted, old table kept as {backup_name}')
        return backup_name

    def remove_orphan_items(self):
        """
        Delete item and logdata of items that have no correspondance in itemtree
        """
        plugin = self._plugin
        if len(plugin.orphanlist) == 0:
            plugin.build_orphanlist()

        if len(plugin.orphanlist) == 0:
            if not plugin._orphanlist_built:
                # build_orphanlist() just failed (e.g. DB not connected) -
                # an empty list here doesn't mean "confirmed no orphans".
                # Leave self.remove_orphan set so the next
                # remove_older_than_maxage() cycle retries this instead of
                # silently disabling cleanup over a connectivity hiccup.
                plugin.logger.warning('remove_orphan_items: could not check for orphans (DB not connected), will retry')
                return
            plugin.remove_orphan = False
            plugin.logger.info('remove_orphan_items: No orphans found, cleanup finished')
            return

        item = plugin.orphanlist.pop(0)
        try:
            deleted = plugin._delete_orphan(item)
        except Exception as e:
            # _db_maint can still drop independently of the main connection - keep the item queued, retry next cycle.
            plugin._log_db_exception(
                e,
                f'remove_orphan_items: Deletion of orphan {item} failed, will retry: {e}',
                db=plugin._db_maint,
                fallback=plugin.logger.warning,
            )
            plugin.orphanlist.append(item)
            return

        if not deleted:
            plugin.orphanlist.append(item)

        if len(plugin.orphanlist) == 0:
            plugin.remove_orphan = False
            plugin.logger.info('remove_orphan_items: Database cleanup finished')

        return

    def cleanup(self):
        """
        Cleanup database
        deletes item/log records in the database if the corresponding item does not exist any more

        This is a public function of the plugin

        :return:
        """
        plugin = self._plugin
        plugin.remove_orphan = True
        plugin.cleanup_active = True
        plugin.logger.info('Database cleanup started (removal of entries without defined item)')
        return

    def compact_maxage(self, item, item_id, itempath, time_end, action):
        """
        Compact log entries older than maxage into one aggregate value per
        database_maxage_interval, instead of deleting them (called from
        remove_older_than_maxage() instead of the delete path when *action*
        is not 'delete').

        No persisted resume cursor is kept: the next interval to compact is
        always simply the oldest remaining raw data for this item
        (self._log_store.oldest_time - an index walk over the already
        compacted rows that stops at the first raw one).
        Compaction always proceeds oldest-first and only deletes an
        interval's raw rows in the same transaction as writing its
        aggregate, so this is self-healing across restarts/crashes by
        construction - there is no separate state file to get out of sync.

        Bounded by self.max_aggregate_intervals per call (the aggregate-mode
        analogue of max_delete_logentries' row-count bound - one interval's
        aggregate query can still cover an arbitrary number of raw rows for
        a hot item, so the bound here is on intervals, not rows).

        Changing an item's database_maxage_interval after some data is
        already compacted is safe for avg/min/max/sum/integrate/duty_cycle -
        an old aggregate row swept into a differently-sized new interval
        still combines correctly (the schema's uniform (time,duration,value)
        shape makes AVG(x)/AVG(y) reduce to SUM(x)/SUM(y) regardless of row
        count, and MIN/MAX/SUM are trivially associative). It is NOT safe
        for countall: an old aggregate row representing N original raw rows
        counts as 1 row, silently undercounting. Accepted as-is - this only
        happens on a deliberate config change, not spontaneously, and is not
        worth a schema change to detect for one action's edge case.

        :param item: the item being compacted
        :param item_id: database id of item
        :param itempath: item.property.path, for logging
        :param time_end: datetime - the maxage cutoff; only intervals
            entirely older than this are touched
        :param action: resolved database_maxage_action (already validated
            via _maxage_action_for - never 'delete' here)
        """
        plugin = self._plugin
        edge_order = plugin._maxage._MAXAGE_EDGE_ACTIONS.get(action)
        expr = None if edge_order else plugin._maxage._MAXAGE_AGGREGATE_EXPR[action]
        interval_ms = plugin._maxage.interval_seconds_for(item) * 1000
        cutoff_ms = plugin._timestamp(time_end)
        item_type = item.type()

        intervals_done = 0
        stalled = False
        connection_failed = False
        while intervals_done < plugin.max_aggregate_intervals:
            try:
                # exclude_duration=interval_ms: without it, oldest_time() can't tell this row apart from raw data and loops forever.
                oldest = plugin._log_store.oldest_time(item_id, exclude_duration=interval_ms)
            except Exception as e:
                # same self-healing case as the transaction() except below - requeue rather than retry inline.
                plugin._log_db_exception(
                    e,
                    f'remove_older_: {itempath} could not read oldest log time, giving up this cycle: {e}',
                    exc_info=True,
                )
                connection_failed = True
                break
            if oldest is None:
                break  # nothing left to compact

            interval_start, interval_end = plugin._maxage.interval_bounds(oldest, interval_ms)
            if interval_end > cutoff_ms:
                break  # this interval isn't entirely past the cutoff yet - leave it raw

            closed_expr = expr
            if action in plugin._maxage._MAXAGE_CLIPPED_ACTIONS:
                rest = f'{interval_end} - time'
                closed_expr = expr.replace('duration', f'CASE WHEN duration > {rest} THEN {rest} ELSE duration END')

            # transaction() ensures a failure here (e.g. a protocol
            # desync/dropped connection mid-statement) triggers a rollback
            # before the lock releases - without it, self._conn's broken
            # state is left uncleaned for the next caller to inherit.
            # timeout=300 preserves the original hardcoded value (still
            # independent of db_query_timeout - a separate, already-
            # documented issue). The value read (edge/aggregate) happens
            # inside this same transaction(), not before it - _dump() runs
            # under a different lock (_dump_lock, not self._db._fdb_lock)
            # and could otherwise write a new row into this exact interval
            # between an earlier read and this delete, which would then be
            # deleted without ever having contributed to the value just
            # computed.
            try:
                with plugin._db.transaction(timeout=300) as cur:
                    # A crash orphan looks identical in storage but matches neither of the two times.
                    open_time = plugin._log_store.find_open(item_id, interval_start, interval_end, cur=cur)
                    open_row = plugin._buffer_mgr.open_row(item)
                    open_is_live = open_time is not None and (
                        plugin._timestamp(item.last_change()) == open_time
                        or (open_row is not None and open_row.time == open_time)
                    )

                    closed_all = open_time is None or plugin._recovery.close_stale_between(
                        item_id, interval_start, interval_end, open_time if open_is_live else None, cur
                    )

                    if edge_order:
                        # 'first'/'last': keep the actual oldest/newest raw
                        # value as-is (works for str too - encode_value/
                        # decode_value round-trip it via val_str, unlike the
                        # val_num-based aggregate expressions).
                        edge = plugin._log_store.edge_value(
                            item_id, edge_order, time_start=interval_start - 1, time_end=interval_end, cur=cur
                        )
                        value = plugin._item_value_tuple_rev(item_type, edge) if edge else None
                    elif not closed_all and action in ('avg', 'integrate', 'duty_cycle'):
                        value = None  # the item's last row, without anything telling how long it was valid
                    elif open_is_live and action in ('avg', 'integrate', 'duty_cycle'):
                        # Clipped to interval_end, not "now" - a provable bound (still open, so
                        # certainly still this value then), same technique as _series()'s duration_now.
                        clipped_expr = closed_expr.replace('duration', f'COALESCE(duration, {interval_end} - time)')
                        value = plugin._log_store.aggregate(
                            item_id, clipped_expr, time_start=interval_start - 1, time_end=interval_end, cur=cur
                        )
                    else:
                        value = plugin._log_store.aggregate(
                            item_id, closed_expr, time_start=interval_start - 1, time_end=interval_end, cur=cur
                        )

                    if value is None and closed_all and action in plugin._maxage._MAXAGE_UNWEIGHTED_EXPR:
                        value = plugin._log_store.aggregate(
                            item_id,
                            plugin._maxage._MAXAGE_UNWEIGHTED_EXPR[action],
                            time_start=interval_start - 1,
                            time_end=interval_end,
                            cur=cur,
                        )

                    if value is None:
                        # Valid rows may remain unrepresented (e.g. a crash orphan) - leave the
                        # interval raw rather than delete without writing anything; gap-only
                        # intervals are still cleaned up.
                        valid_rows = plugin._log_store.count(
                            item_id, time_start=interval_start - 1, time_end=interval_end, exclude_gaps=True, cur=cur
                        )
                        if valid_rows:
                            plugin.logger.warning(
                                f'remove_older_: {itempath} interval at {interval_start} has {valid_rows} '
                                f"valid rows but action '{action}' produced no value (end of the last value unknown?) - "
                                f'leaving interval raw'
                            )
                            stalled = True
                            break

                    # Re-anchor before delete: moving to interval_end makes the delete below
                    # (time < interval_end) naturally skip it - value/quality untouched.
                    if open_is_live:
                        plugin._log_store.reanchor_open(item_id, open_time, interval_end, cur=cur)

                    carried = None
                    if action in plugin._maxage._MAXAGE_CARRY_ACTIONS:
                        carried = self._carried_entry(item_id, item_type, interval_start, interval_end, cur)

                    # delete before insert: interval_start is derived from
                    # the oldest raw row's own timestamp, so a raw row can
                    # legally sit at exactly that timestamp - inserting
                    # the aggregate there first would collide with the
                    # (item_id, time) unique constraint. Both statements
                    # still share one transaction, so a crash between them
                    # can never leave a duplicate aggregate behind on the
                    # next run's self-healing resume.
                    plugin._log_store.delete_range(
                        item_id, time_start=interval_start - 1, time_end=interval_end, cur=cur
                    )
                    if value is not None:
                        now_ms = plugin._timestamp(plugin.shtime.now())
                        entry = BufferEntry(
                            time=interval_start, duration=interval_ms, value=value, quality=QUALITY_VALID
                        )
                        plugin._log_store.insert(item_id, entry, item_type, now_ms, cur=cur)
                        if carried is not None:
                            plugin._log_store.insert(item_id, carried, item_type, now_ms, cur=cur)
            except TimeoutError:
                plugin.logger.info(
                    f'remove_older_: {itempath} could not acquire database lock, giving up this compaction cycle'
                    f'{plugin._db.lock_holder_description()}'
                )
                connection_failed = True
                break
            except Exception as e:
                # transaction() already rolled back and reset connection
                # state - the interval stays raw, exactly like the
                # TimeoutError case above, and the next cycle's oldest_time()
                # picks it back up unchanged. A connection error here is the
                # same self-healing case _dump() already handles quietly;
                # anything else is a real bug worth the loud ERROR - same
                # exc_info=True traceback _dump() already gives that case,
                # since this runs on every scheduler cycle just as often.
                plugin._log_db_exception(
                    e, f'remove_older_: {itempath} compaction failed, giving up this cycle: {e}', exc_info=True
                )
                connection_failed = True
                break

            if open_is_live:
                plugin._buffer_mgr.move_open_row(item, open_time, interval_end)
            intervals_done += 1

        if intervals_done:
            plugin.logger.info(
                f"remove_older_: {itempath} compacted {intervals_done} interval(s) using action='{action}'"
            )

        # more intervals might already be past the cutoff but weren't
        # reached this cycle (max_aggregate_intervals) - requeue like the
        # delete path does. If we stopped because the next interval isn't
        # past the cutoff yet, this correctly does not requeue. A stalled
        # interval (left raw above) blocks everything behind it - requeuing
        # would just spin on it within the same cycle.
        if connection_failed:
            # Can't reliably tell if there's more work without querying the
            # DB again, which is exactly what just failed - requeue
            # unconditionally so this item is retried soon rather
            # than waiting for the worklist to rotate all the way around.
            plugin._maxage_backlog.append(item)
        else:
            oldest = plugin._log_store.oldest_time(item_id, exclude_duration=interval_ms)
            if (
                not stalled
                and oldest is not None
                and plugin._maxage.interval_bounds(oldest, interval_ms)[1] <= cutoff_ms
            ):
                plugin._maxage_backlog.append(item)

    def _carried_entry(self, item_id, item_type, interval_start, interval_end, cur):
        """
        Return the part of an interval's last value that lasts beyond *interval_end* as a log entry of its own,
        so that compacting the interval doesn't drop it.

        :param item_id: database id of the item
        :param item_type: type of the item
        :param interval_start: inclusive start of the interval (ms)
        :param interval_end: exclusive end of the interval (ms)
        :param cur: cursor of the running transaction
        :return: BufferEntry starting at *interval_end*, or None if the last value ends within the interval
        """
        plugin = self._plugin
        last = plugin._log_store.last_closed_row(item_id, interval_start, interval_end, cur=cur)
        if last is None:
            return None
        last_time, duration, *values = last
        value_end = last_time + duration
        next_time = plugin._log_store.next_time(item_id, interval_end - 1, cur=cur)
        if next_time is not None:
            value_end = min(value_end, next_time)
        if value_end <= interval_end:
            return None
        value = plugin._item_value_tuple_rev(item_type, values)
        return BufferEntry(time=interval_end, duration=value_end - interval_end, value=value, quality=QUALITY_VALID)

    def remove_older_than_maxage(self):
        """
        Remove log entries older than maxage of the next item, and of the next one of the backlog

        An item with more to clean up than one cycle handles goes to the backlog. It is worked on in addition
        to the worklist, so that neither has to wait for the other.

        Called by scheduler
        """
        plugin = self._plugin
        if plugin.lock_remove_older:
            if not plugin._remove_older_skipped:
                plugin.logger.info('remove_older_than_maxage task is manually locked')
                plugin._remove_older_skipped = True
            return

        if not plugin._db.connected():
            plugin.logger.warning('remove_older_than_maxage skipped because db is not connected')
            return False

        # prevent creation of more than one thread
        current_thread = threading.current_thread()
        current_thread_name = current_thread.name
        for t in threading.enumerate():
            if t is current_thread:
                continue
            if t.name == current_thread_name:
                if not plugin._remove_older_skipped:
                    plugin.logger.info(
                        'remove_older_than_maxage skipped because a thread with this task is already running'
                    )
                plugin._remove_older_skipped = True
                return

        plugin._remove_older_skipped = False

        if plugin.remove_orphan:
            plugin.remove_orphan_items()

        # go to work
        if plugin._maxage_backlog:
            self._clean_up_item(plugin._maxage_backlog.pop(0))

        if not plugin._maxage_worklist:
            # Fill work list, if it is empty
            items = plugin._items_with_maxage if plugin._default_maxage == 0 else plugin._handled_items
            plugin._maxage_worklist = [i for i in items if i not in plugin._maxage_backlog]
            if plugin._maxage_worklist:
                plugin.logger.info(f'remove_older_: Worklist filled with {len(plugin._maxage_worklist)} items')

        if plugin._maxage_worklist:
            self._clean_up_item(plugin._maxage_worklist.pop(0))

    def _clean_up_item(self, item):
        """
        Delete or compact one cycle's share of an item's log entries older than maxage

        :param item: item to clean up; it is put into the backlog if there is more to do or the attempt failed
        """
        plugin = self._plugin
        itempath = item.property.path
        if item not in plugin._handled_items:
            return  # removed meanwhile

        # plugin.id() returns None on failure rather than raising, so a stuck DB must be checked for explicitly here.
        item_id = plugin.id(item, create=False)
        if item_id is None:
            plugin.logger.info(f'remove_older_: no id for item {itempath}, retrying next cycle')
            plugin._maxage_backlog.append(item)
            return

        time_end = plugin.get_maxage_ts(item)
        if time_end is None:
            # no usable maxage for this item (e.g. an invalid database_maxage
            # value, already logged by get_maxage_ts) - nothing to do
            return
        timestamp_end = plugin._timestamp(time_end)

        maxage_action = plugin._maxage.action_for(item)
        if maxage_action != 'delete':
            # compaction always replaces raw rows with an aggregate row in
            # the same transaction as deleting them, so the item's log can
            # never end up empty as a side effect - the database: init
            # last-value-preservation logic below is a delete-path-only
            # concern and doesn't apply here.
            plugin._compact_maxage(item, item_id, itempath, time_end, maxage_action)
            self._update_logcount(item, item_id)
            return

        # if delete would also remove the last logged value for the item then there might be no chance for
        # ``database: init`` to retrieve the latest value.
        remaining = 1
        if plugin.get_iattr_value(item.conf, 'database').lower() == 'init':
            # find out if there are still log entries after deletion of the logs
            remaining = plugin.readLogCount(
                item_id, time_start=plugin._timestamp(time_end + datetime.timedelta(microseconds=1))
            )
            # remaining can be larger than self._item_logcount[item_id], it depends on the rate of database updates
            # self.logger.info(f"remove_older_: {itempath} has attribute init with {self._item_logcount[item_id]} log entries and will have {remaining} log entries after deletion")

        if remaining <= 0:
            # no log entries will be there after deletion, need to go back in time for the latest logentry
            try:
                new_must_keep_timestamp = plugin.readLatestLog(item_id, timestamp_end)
            except Exception as e:
                # Can't safely proceed without this - deleting blind here
                # risks wiping an item's last remaining value. Requeue and
                # retry next cycle, same as every other connection-loss path
                # in this function.
                plugin._log_db_exception(
                    e,
                    f'remove_older_: {itempath} could not read latest log entry, retrying next cycle: {e}',
                    exc_info=True,
                )
                plugin._maxage_backlog.append(item)
                return
            if new_must_keep_timestamp is None:
                return
            new_must_keep_time = plugin._datetime(new_must_keep_timestamp)
            plugin.logger.info(
                f'remove_older_: {itempath} no remaining log entry between {time_end} and now, thus can not remove log entries older than maxage, latest log is {new_must_keep_time}'
            )
            time_end = new_must_keep_time + datetime.timedelta(microseconds=-1)
            timestamp_end = plugin._timestamp(time_end)

        # readLogCount's time_end is inclusive (time <= time_end) but
        # deleteLog()/delete_range's is exclusive (time < time_end) - the
        # "- 1" (timestamps are integer ms) makes this count match exactly
        # what the deletion below will remove; without it, a log entry
        # landing exactly on timestamp_end would be counted here but left
        # behind by the actual DELETE.
        count_log_records_to_delete = plugin.readLogCount(item_id, time_end=timestamp_end - 1)
        count_log_records_to_delete_str = f'{count_log_records_to_delete:,}'.replace(',', '.')
        max_delete_logentries_str = f'{plugin.max_delete_logentries:,}'.replace(',', '.')
        time_end_str = time_end.strftime('%d.%m.%Y - %H:%M')
        plugin.logger.debug(
            f'remove_older_: {itempath} remove older than {time_end_str} - {count_log_records_to_delete_str} records to delete'
        )

        if count_log_records_to_delete > plugin.max_delete_logentries:
            time_start_deletion = time.time()
            # transaction() commits this DELETE itself, rather than relying
            # on some unrelated later commit()
            # Not a bare DELETE...ORDER BY...LIMIT (invalid SQLite syntax
            # without a non-default compile flag) or a rowid-subquery (the
            # {log} table has no primary key, and MySQL/MariaDB - unlike
            # SQLite - has no queryable row id for a table without one).
            # Matches on (item_id, time) instead, via the UNIQUE KEY
            # Double-wrapped, not single-wrap: MariaDB separately rejects
            # LIMIT directly inside an IN(subquery).
            try:
                with plugin._db.transaction(timeout=300) as cur:
                    plugin._execute(
                        plugin._prepare(
                            'DELETE FROM {log} WHERE item_id = :id AND time IN (SELECT time FROM '
                            '(SELECT time FROM {log} WHERE item_id = :id ORDER BY time ASC LIMIT :maxrecords) '
                            'AS del_batch);'
                        ),
                        {'id': item_id, 'maxrecords': plugin.max_delete_logentries},
                        cur=cur,
                    )
            except TimeoutError:
                plugin.logger.info(
                    f'remove_older_: {itempath} could not acquire database lock for deletion, retrying next cycle'
                    f'{plugin._db.lock_holder_description()}'
                )
                plugin._maxage_backlog.append(item)
                return
            except Exception as e:
                # Same self-healing case as _compact_maxage()'s equivalent
                # except-block - requeue so this item's batch delete is
                # retried next cycle instead of waiting for the worklist to
                # rotate all the way around. Same exc_info=True convention
                # as that block too, for the same reason.
                plugin._log_db_exception(
                    e, f'remove_older_: {itempath} deletion failed, retrying next cycle: {e}', exc_info=True
                )
                plugin._maxage_backlog.append(item)
                return
            time_used_for_deletion = time.time() - time_start_deletion
            plugin.logger.info(
                f'remove_older_: {itempath} deleted {max_delete_logentries_str} of {count_log_records_to_delete_str} log entries - took {time_used_for_deletion:.2f} seconds, averaging {100 * time_used_for_deletion / plugin.max_delete_logentries:.4f} seconds per 100 entries'
            )

            # there are more records to be deleted
            plugin._maxage_backlog.append(item)

        elif count_log_records_to_delete:
            time_start_deletion = time.time()
            plugin.deleteLog(item_id, time_end=timestamp_end)
            time_used_for_deletion = time.time() - time_start_deletion
            time_end_str = time_end.strftime('%d.%m.%Y - %H:%M')
            plugin.logger.info(
                f'remove_older_: {itempath} deleted {count_log_records_to_delete_str} log entries until {time_end_str} took {time_used_for_deletion:.2f} seconds, averaging {100 * time_used_for_deletion / count_log_records_to_delete:.4f} seconds per 100 entries'
            )

        self._update_logcount(item, item_id)

    def audit_maxage(self):
        """
        Check every handled item's effective retention config for two accident-prone
        cases: no maxage in effect at all (unbounded growth), and a maxage in effect
        where the item relies on the inherited database_maxage_action rather than
        setting its own (silently deletes if that default is - or ever becomes -
        'delete', unlike an item that names 'delete' itself).

        :return: (unbounded, silent_delete) - two lists of items
        """
        plugin = self._plugin
        unbounded = []
        silent_delete = []
        for item in plugin._handled_items:
            if plugin.get_maxage_ts(item) is None:
                unbounded.append(item)
            elif not plugin.has_iattr(item.conf, 'database_maxage_action'):
                silent_delete.append(item)
        return unbounded, silent_delete

    def get_maxage_ts(self, item):
        """
        Get the actual maxage-timestamp for a given item

        :param item:

        :return:
        """
        plugin = self._plugin
        maxage = None
        if plugin.has_iattr(item.conf, 'database_maxage'):
            maxage = plugin.get_iattr_value(item.conf, 'database_maxage')
        elif plugin._default_maxage > 0:
            maxage = plugin._default_maxage

        if maxage:
            try:
                maxage = float(maxage)
            except (TypeError, ValueError):
                plugin.logger.warning(
                    f"Item {item.property.path}: database_maxage value '{maxage}' is not a number, ignoring"
                )
                return None
            if maxage > 0:
                dt = plugin.shtime.now()
                dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
                dt = dt - datetime.timedelta(maxage)
                return dt
        return None

    def count_logentries(self):
        """
        count number of log entries for all items in database

        called by scheduler once on start
        """
        plugin = self._plugin
        plugin.logger.info('_count_logentries: # handled items = {}'.format(len(plugin._handled_items)))
        plugin._items_still_counting = True
        plugin._items_total_entries = 0
        for item in list(plugin._handled_items):
            item_id = plugin.id(item, create=False)
            if item_id is None:
                plugin.logger.warning(f'_count_logentries: No valid id found for item {item.property.path} - skipping')
                continue
            logcount = self._read_logcount(item_id)
            webdata = plugin._webdata.get(item.property.path)
            if logcount is None or webdata is None:
                continue
            plugin._item_logcount[item_id] = logcount
            plugin._items_total_entries += logcount
            webdata.update({'logcount': logcount})

        plugin._items_still_counting = False
        return
