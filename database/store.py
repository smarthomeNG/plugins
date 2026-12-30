#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2016-     Oliver Hinckel                  github@ollisnet.de
#########################################################################
#  This file is part of SmartHomeNG.
#
#  database plugin — SQL CRUD layer
#########################################################################

"""
SQL CRUD layer for the database plugin.

:class:`ItemStore` manages the ``{prefix}item`` table (one row per tracked
item, holding the latest value).

:class:`LogStore` manages the ``{prefix}log`` table (historical time-series,
one row per value-duration pair).

Both classes accept a ``lib.db.Database`` connection and a ``table_names``
dict (``{'log': '...', 'item': '...', ...}``) as constructor arguments and
are otherwise fully independent of the plugin lifecycle.
"""

import contextlib
import logging
from time import sleep

from lib.db import NO_CURSOR
from .constants import COL_ITEM_ID, COL_LOG_TIME, COMPACTION_CONTINUED, BufferEntry, LogHead, QUALITY_VALID
from .utils import encode_value, apply_table_names, build_where_clause


@contextlib.contextmanager
def _self_healing_transaction(db):
    """``db.transaction()``, but verifies/reconnects first.

    Every write method below only reaches this when its own ``cur`` was
    omitted - i.e. no caller upstream already holds a verified connection
    for it (see each method's docstring: "otherwise the store acquires its
    own lock"). ``transaction()`` itself never self-heals - by design, per
    its own docstring, since calling verify() from inside it would
    re-acquire the same non-reentrant lock it already holds - so whoever
    opens one standalone, as every branch here does, is responsible for
    calling verify() first. Without this, a connection that dropped after
    the store was constructed raises ConnectionError straight out of this
    branch on every call, forever, instead of reconnecting once and moving on.
    """
    db.verify(2)
    with db.transaction() as cur:
        yield cur


class ItemStore:
    """CRUD operations for the ``{prefix}item`` table.

    The item table holds one row per tracked item, storing its most
    recently written value.  It is used to initialise items on startup
    (``database: init``) and by the web interface.

    :param db:          A :class:`lib.db.Database` connection (with lock
                        already acquired by the caller when ``cur`` is
                        passed; otherwise the store acquires its own lock).
    :param table_names: Dict mapping ``'item'``, ``'log'``,
                        ``'item_columns'``, ``'log_columns'`` to their
                        fully-qualified names.
    :param logger:      Logger instance.
    """

    def __init__(self, db, table_names: dict, logger=None) -> None:
        self._db = db
        self._tn = table_names
        self.logger = logger or logging.getLogger(__name__)
        self._id_autoincrement = None

    def _sql(self, query: str) -> str:
        return apply_table_names(query, self._tn)

    def _execute(self, query, params, cur=NO_CURSOR):
        self._db.execute(self._sql(query), params, cur=cur)

    def _fetchone(self, query, params=None, cur=NO_CURSOR):
        return self._db.fetchone(self._sql(query), params or {}, cur=cur)

    def _fetchall(self, query, params=None, cur=NO_CURSOR):
        result = self._db.fetchall(self._sql(query), params or {}, cur=cur)
        return [] if result is None else list(result)

    # ── write ────────────────────────────────────────────────────────────────

    def insert(self, name: str, cur=NO_CURSOR) -> int:
        """Insert a new item row and return its database ID.

        Uses ``INTEGER PRIMARY KEY`` autoincrement behaviour: the INSERT
        omits ``id`` and lets the database assign it.  On sqlite3/MySQL, the
        cursor's own ``lastrowid`` is read right after the INSERT rather
        than a follow-up ``SELECT id WHERE name=`` - the database connection
        can be shared across threads, and a concurrent caller could
        interleave between the two statements and cause the lookup to miss,
        leaving the item permanently id-less. ``lastrowid`` is scoped to
        this cursor and immune to that race. psycopg2/psycopg cursors don't
        populate ``lastrowid`` at all (it's tied to the long-deprecated,
        often-disabled Postgres OID mechanism, not the SERIAL column) - for
        those, ``INSERT ... RETURNING id`` gets the same race-free guarantee
        in the same round-trip instead.

        Falls back to :meth:`_insert_legacy_sqlite` when
        :meth:`id_is_autoincrement` is false.

        :param name: Full item path (e.g. ``'solar.power'``).
        :param cur:  Optional cursor for transaction batching.
        :returns:    The new integer item ID.
        :rtype:      int
        """
        if getattr(self._db._dbapi, '__name__', '') in self._db._psycopg_driver_names:
            if cur is not NO_CURSOR:
                row = self._fetchone('INSERT INTO {item}(name) VALUES(:name) RETURNING id;', {'name': name}, cur=cur)
            else:
                with _self_healing_transaction(self._db) as tcur:
                    row = self._fetchone(
                        'INSERT INTO {item}(name) VALUES(:name) RETURNING id;', {'name': name}, cur=tcur
                    )
            return int(row[0])
        if not self.id_is_autoincrement(cur=cur):
            return self._insert_legacy_sqlite(name, cur=cur)
        if cur is not NO_CURSOR:
            self._execute('INSERT INTO {item}(name) VALUES(:name);', {'name': name}, cur=cur)
            return int(cur.lastrowid)
        # No cur passed: acquires its own lock and commits via
        # transaction() - the class docstring above promises exactly this
        # ("otherwise the store acquires its own lock"), so this path
        # must actually do it, not just read from the table.
        with _self_healing_transaction(self._db) as tcur:
            self._execute('INSERT INTO {item}(name) VALUES(:name);', {'name': name}, cur=tcur)
            return int(tcur.lastrowid)

    def id_is_autoincrement(self, cur=NO_CURSOR) -> bool:
        """Whether the ``item`` table's ``id`` column is sqlite3's
        ``INTEGER PRIMARY KEY`` rowid alias, as opposed to a plain column.
        Always true for every other driver. Checked once via
        ``PRAGMA table_info`` and cached for the life of this instance.

        :param cur: Optional cursor to run the check on.
        :returns:   True if ``id`` autoincrements (or the driver isn't sqlite3).
        """
        if getattr(self._db._dbapi, '__name__', '') != 'sqlite3':
            return True
        if self._id_autoincrement is None:
            rows = self._fetchall('PRAGMA table_info({item});', cur=cur)
            self._id_autoincrement = any(row[1] == 'id' and row[5] for row in rows)
        return self._id_autoincrement

    def _insert_legacy_sqlite(self, name: str, cur=NO_CURSOR) -> int:
        """Assigns ``id`` as ``MAX(id)+1`` instead of relying on
        autoincrement, for a sqlite3 ``item`` table where
        :meth:`id_is_autoincrement` is false. The read and the insert
        always run inside one held lock - the caller's transaction if
        *cur* is given, otherwise one opened here.

        :param name: Full item path.
        :param cur:  Optional cursor for transaction batching.
        :returns:    The new integer item ID.
        """

        def _do(c):
            row = self._fetchone('SELECT MAX(id) FROM {item};', cur=c)
            new_id = 1 if row[0] is None else row[0] + 1
            self._execute('INSERT INTO {item}(id, name) VALUES(:id, :name);', {'id': new_id, 'name': name}, cur=c)
            return new_id

        if cur is not NO_CURSOR:
            return _do(cur)
        with _self_healing_transaction(self._db) as tcur:
            return _do(tcur)

    def update(self, item_id: int, time: int, val, item_type: str, changed: int, cur=NO_CURSOR) -> None:
        """Update the latest-value row for *item_id*.

        :param item_id:   Database item ID.
        :param time:      Timestamp of the value (milliseconds).
        :param val:       The new value.
        :param item_type: SmartHomeNG item type (``'num'``, ``'bool'``, etc.).
        :param changed:   Current time (milliseconds) — when the row was written.
        :param cur:       Optional cursor.
        """
        params = {'id': item_id, 'time': time, 'changed': changed}
        params.update(encode_value(item_type, val))
        stmt = (
            'UPDATE {item} SET time=:time, val_str=:val_str, val_num=:val_num,'
            ' val_bool=:val_bool, changed=:changed WHERE id=:id;'
        )
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        with _self_healing_transaction(self._db) as tcur:
            self._execute(stmt, params, cur=tcur)

    def rename(self, item_id: int, new_name: str, cur=NO_CURSOR) -> bool:
        """Change the name of the item row *item_id*; its log rows stay attached to it.

        Nothing is changed if another row already carries *new_name*.

        :param item_id:  Database item ID.
        :param new_name: The new item path.
        :param cur:      Optional cursor for transaction batching.
        :returns:        True if the row was renamed, False if *new_name* belongs to another row.
        """

        def _rename(c):
            existing = self.find(new_name, cur=c)
            if existing is not None and existing[COL_ITEM_ID] != item_id:
                return False
            self._execute('UPDATE {item} SET name=:name WHERE id=:id;', {'id': item_id, 'name': new_name}, cur=c)
            return True

        if cur is not NO_CURSOR:
            return _rename(cur)
        with _self_healing_transaction(self._db) as tcur:
            return _rename(tcur)

    def delete(self, item_id: int, cur=NO_CURSOR) -> None:
        """Delete the item row *and* all its log rows.

        With ``cur`` omitted the log rows are deleted in chunks (see
        :meth:`LogStore.delete_range`), the last of them together with the
        item row - a failure can never leave log rows without their item.

        :param item_id: Database item ID.
        :param cur:     Optional cursor for transaction batching.
        """
        log_store = LogStore(self._db, self._tn, self.logger)
        if cur is not NO_CURSOR:
            log_store.delete_range(item_id, cur=cur)
            self._execute('DELETE FROM {item} WHERE id=:id;', {'id': item_id}, cur=cur)
            return
        log_store.delete_range(item_id)
        with _self_healing_transaction(self._db) as tcur:
            log_store.delete_range(item_id, cur=tcur)
            self._execute('DELETE FROM {item} WHERE id=:id;', {'id': item_id}, cur=tcur)

    # ── read ─────────────────────────────────────────────────────────────────

    def find(self, id_or_name, cur=NO_CURSOR):
        """Return the item row for *id_or_name*, or ``None``.

        Accepts either an integer database ID or a string item path.

        :param id_or_name: Integer ID or string path.
        :param cur:        Optional cursor.
        :returns:          Row tuple or ``None``.
        """
        params = {'id': id_or_name}
        if isinstance(id_or_name, str):
            return self._fetchone('SELECT {item_columns} FROM {item} WHERE name=:id;', params, cur=cur)
        return self._fetchone('SELECT {item_columns} FROM {item} WHERE id=:id;', params, cur=cur)

    def find_all(self, cur=NO_CURSOR) -> list:
        """Return all item rows.

        :param cur: Optional cursor.
        :rtype:     list
        """
        return self._fetchall('SELECT {item_columns} FROM {item};', cur=cur)

    def max_changed(self, cur=NO_CURSOR) -> 'int | None':
        """Return the newest ``changed`` timestamp over all item rows, or ``None`` if none is set.

        ``changed`` is written when an item is flushed, so the maximum is the last time any item was flushed.

        :param cur: Optional cursor.
        :rtype:     int | None
        """
        rows = self._fetchall('SELECT MAX(changed) FROM {item};', cur=cur)
        return rows[0][0] if rows else None

    def count(self, cur=NO_CURSOR) -> int:
        """Return the total number of item rows.

        :param cur: Optional cursor.
        :rtype:     int
        """
        if not self._db.connected():
            return 0
        result = self._fetchall('SELECT count(*) FROM {item};', cur=cur)
        return result[0][0] if result else 0


class LogStore:
    """CRUD operations for the ``{prefix}log`` table.

    The log table is the historical time-series store.  Each row records:

    - the timestamp when a value became active (``time``),
    - how long it was active (``duration``, or NULL if still active),
    - the value itself (one of ``val_str``, ``val_num``, ``val_bool``),
    - a data-quality flag (``val_quality``, schema version 7+).

    :param db:          A :class:`lib.db.Database` connection.
    :param table_names: Table-name mapping dict.
    :param logger:      Logger instance.
    """

    delete_chunk_rows = 10000  # log rows deleted per transaction
    delete_chunk_pause = 0.05  # seconds between two of them
    read_chunk_rows = 10000  # log rows read per query by iter_range()

    def __init__(self, db, table_names: dict, logger=None) -> None:
        self._db = db
        self._tn = table_names
        self.logger = logger or logging.getLogger(__name__)

    def _sql(self, query: str) -> str:
        return apply_table_names(query, self._tn)

    def _execute(self, query, params, cur=NO_CURSOR):
        self._db.execute(self._sql(query), params, cur=cur)

    def _fetchone(self, query, params=None, cur=NO_CURSOR):
        return self._db.fetchone(self._sql(query), params or {}, cur=cur)

    def _fetchall(self, query, params=None, cur=NO_CURSOR):
        result = self._db.fetchall(self._sql(query), params or {}, cur=cur)
        return [] if result is None else list(result)

    # ── write ────────────────────────────────────────────────────────────────

    def insert(self, item_id: int, entry: BufferEntry, item_type: str, changed: int, cur=NO_CURSOR) -> None:
        """Insert a new log row from a :class:`~constants.BufferEntry`.

        For entries with ``quality=QUALITY_NO_DATA`` all value columns are
        stored as ``NULL``; ``val_quality`` is set to ``1`` so analytics
        queries can exclude these rows.

        :param item_id:   Database item ID.
        :param entry:     Buffer entry to persist.
        :param item_type: SmartHomeNG item type string.
        :param changed:   Write timestamp (milliseconds).
        :param cur:       Optional cursor.
        """
        params = {
            'id': item_id,
            'time': entry.time,
            'duration': entry.duration,
            'changed': changed,
            'quality': entry.quality,
            'compaction': entry.compaction,
        }
        params.update(encode_value(item_type, entry.value))
        stmt = (
            'INSERT INTO {log}(item_id, time, val_str, val_num, val_bool,'
            ' duration, changed, val_quality, compaction)'
            ' VALUES(:id, :time, :val_str, :val_num, :val_bool,'
            '        :duration, :changed, :quality, :compaction);'
        )
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        with _self_healing_transaction(self._db) as tcur:
            self._execute(stmt, params, cur=tcur)

    def update(self, item_id: int, entry: BufferEntry, item_type: str, changed: int, cur=NO_CURSOR) -> None:
        """Update an existing log row matching ``(item_id, time)``; its ``compaction`` stays as it is.

        :param item_id:   Database item ID.
        :param entry:     Buffer entry containing the new duration / value.
        :param item_type: SmartHomeNG item type string.
        :param changed:   Write timestamp (milliseconds).
        :param cur:       Optional cursor.
        """
        params = {
            'id': item_id,
            'time': entry.time,
            'duration': entry.duration,
            'changed': changed,
            'quality': entry.quality,
        }
        params.update(encode_value(item_type, entry.value))
        stmt = (
            'UPDATE {log} SET duration=:duration, val_str=:val_str,'
            ' val_num=:val_num, val_bool=:val_bool, changed=:changed,'
            ' val_quality=:quality'
            ' WHERE item_id=:id AND time=:time;'
        )
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        with _self_healing_transaction(self._db) as tcur:
            self._execute(stmt, params, cur=tcur)

    def upsert(self, item_id: int, entry: BufferEntry, item_type: str, changed: int, cur=NO_CURSOR) -> None:
        """Insert *or* update a log row depending on whether it already exists.

        Replaces the ``if len(readLog(...)): updateLog else insertLog``
        pattern in ``_dump()``.

        :param item_id:   Database item ID.
        :param entry:     Buffer entry.
        :param item_type: SmartHomeNG item type.
        :param changed:   Write timestamp (milliseconds).
        :param cur:       Optional cursor.
        """
        if cur is not NO_CURSOR:
            existing = self.find(item_id, entry.time, cur=cur)
            if existing:
                self.update(item_id, entry, item_type, changed, cur=cur)
            else:
                self.insert(item_id, entry, item_type, changed, cur=cur)
            return
        # check-then-act: find and the write must share one transaction,
        # not run as two independently-committing calls.
        with _self_healing_transaction(self._db) as tcur:
            existing = self.find(item_id, entry.time, cur=tcur)
            if existing:
                self.update(item_id, entry, item_type, changed, cur=tcur)
            else:
                self.insert(item_id, entry, item_type, changed, cur=tcur)

    def delete_range(
        self,
        item_id: int,
        *,
        time=None,
        time_start=None,
        time_end=None,
        changed=None,
        changed_start=None,
        changed_end=None,
        cur=NO_CURSOR,
    ) -> None:
        """Delete log rows matching the given criteria.

        All criteria are optional; if none are given, *all* rows for
        *item_id* are deleted.

        No ``commit`` parameter: with ``cur`` omitted this deletes in chunks
        of :attr:`delete_chunk_rows`, each in a transaction of its own, so
        that others get the lock in between; a failure raises and leaves the
        chunks before it deleted. With an explicit ``cur``, the caller
        already holds the lock and owns the commit/rollback decision, so
        this never touches it.

        :param item_id:       Database item ID.
        :param time:          Exact timestamp to match (optional).
        :param time_start:    Lower bound on ``time`` (exclusive, optional).
        :param time_end:      Upper bound on ``time`` (exclusive, optional).
        :param changed:       Exact ``changed`` match (optional).
        :param changed_start: Lower bound on ``changed`` (optional).
        :param changed_end:   Upper bound on ``changed`` (optional).
        :param cur:           Optional cursor for transaction batching.
        """
        where, params = build_where_clause(
            item_id,
            time=time,
            time_start=time_start,
            time_end=time_end,
            changed=changed,
            changed_start=changed_start,
            changed_end=changed_end,
        )
        stmt = 'DELETE FROM {log} WHERE ' + where + ';'
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        chunk_end = 'SELECT time FROM {log} WHERE ' + where + ' ORDER BY time LIMIT 1 OFFSET :chunk_offset;'
        chunk_stmt = 'DELETE FROM {log} WHERE ' + where + ' AND time <= :chunk_end;'
        while True:
            with _self_healing_transaction(self._db) as tcur:
                rows = self._fetchall(chunk_end, {**params, 'chunk_offset': self.delete_chunk_rows - 1}, cur=tcur)
                if not rows:
                    self._execute(stmt, params, cur=tcur)
                    return
                self._execute(chunk_stmt, {**params, 'chunk_end': rows[0][0]}, cur=tcur)
            # the lock is not fair: without a pause, waiting threads would hardly get it
            sleep(self.delete_chunk_pause)

    def set_quality(
        self,
        item_id: int,
        quality: int,
        *,
        time=None,
        time_start=None,
        time_end=None,
        changed=None,
        changed_start=None,
        changed_end=None,
        cur=NO_CURSOR,
    ) -> None:
        """Set ``val_quality`` on matching log rows without touching their values.

        Used for reversible invalidate/restore (e.g. the webif's "delete"
        action), as opposed to :meth:`delete_range` which permanently
        removes rows. ``duration``/``val_str``/``val_num``/``val_bool`` are
        left untouched.

        Commits like :meth:`delete_range`: on its own without ``cur``, not
        at all with one. A failure is raised to the caller.

        :param item_id:       Database item ID.
        :param quality:       New ``val_quality`` value.
        :param time:          Exact timestamp to match (optional).
        :param time_start:    Lower bound on ``time`` (exclusive, optional).
        :param time_end:      Upper bound on ``time`` (exclusive, optional).
        :param changed:       Exact ``changed`` match (optional).
        :param changed_start: Lower bound on ``changed`` (optional).
        :param changed_end:   Upper bound on ``changed`` (optional).
        :param cur:           Optional cursor.
        """
        where, params = build_where_clause(
            item_id,
            time=time,
            time_start=time_start,
            time_end=time_end,
            changed=changed,
            changed_start=changed_start,
            changed_end=changed_end,
        )
        params['quality'] = quality
        stmt = 'UPDATE {log} SET val_quality=:quality WHERE ' + where + ';'
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        with _self_healing_transaction(self._db) as tcur:
            self._execute(stmt, params, cur=tcur)

    # ── read ─────────────────────────────────────────────────────────────────

    def find(self, item_id: int, time: int, cur=NO_CURSOR) -> list:
        """Return all log rows for *item_id* at exact timestamp *time*.

        :param item_id: Database item ID.
        :param time:    Exact timestamp (milliseconds).
        :param cur:     Optional cursor.
        :rtype:         list
        """
        return self._fetchall(
            'SELECT {log_columns} FROM {log} WHERE item_id=:id AND time=:time;', {'id': item_id, 'time': time}, cur=cur
        )

    def find_range(
        self,
        item_id: int,
        *,
        time=None,
        time_start=None,
        time_end=None,
        changed=None,
        changed_start=None,
        changed_end=None,
        cur=NO_CURSOR,
    ) -> list:
        """Return log rows matching the given criteria.

        :param item_id:       Database item ID.
        :param time:          Exact timestamp (optional).
        :param time_start:    Lower bound on ``time`` (exclusive, optional).
        :param time_end:      Upper bound on ``time`` (exclusive, optional).
        :param changed:       Exact ``changed`` match (optional).
        :param changed_start: Lower bound on ``changed`` (optional).
        :param changed_end:   Upper bound on ``changed`` (optional).
        :param cur:           Optional cursor.
        :rtype:               list
        """
        where, params = build_where_clause(
            item_id,
            time=time,
            time_start=time_start,
            time_end=time_end,
            changed=changed,
            changed_start=changed_start,
            changed_end=changed_end,
        )
        return self._fetchall('SELECT {log_columns} FROM {log} WHERE ' + where + ';', params, cur=cur)

    def iter_range(self, item_id: int, *, newest_first=False, cur=NO_CURSOR, **criteria):
        """Yield the log rows matching the given criteria in the order of their ``time``.

        Reads :attr:`read_chunk_rows` rows per query, so that the history of an item doesn't have to fit into memory
        and others get the lock in between. A failed read raises, also without ``cur``.

        :param item_id:      Database item ID.
        :param newest_first: Yield the newest row first instead of the oldest.
        :param cur:          Optional cursor.
        :param criteria:     Same optional criteria as :meth:`find_range`.
        """
        where, params = build_where_clause(item_id, **criteria)
        params['chunk_rows'] = self.read_chunk_rows
        order, beyond = ('DESC', '<') if newest_first else ('ASC', '>')
        page = ''
        while True:
            stmt = (
                'SELECT {log_columns} FROM {log} WHERE ' + where + page + f' ORDER BY time {order} LIMIT :chunk_rows;'
            )
            if cur is not NO_CURSOR:
                rows = self._fetchall(stmt, params, cur=cur)
            else:
                with _self_healing_transaction(self._db) as tcur:
                    rows = self._fetchall(stmt, params, cur=tcur)
            yield from rows
            if len(rows) < params['chunk_rows']:
                return
            page = f' AND time {beyond} :last_time'
            params['last_time'] = rows[-1][COL_LOG_TIME]

    def count(
        self,
        item_id: int,
        *,
        time_start=None,
        time_end=None,
        exclude_gaps=False,
        exclude_continued=False,
        cur=NO_CURSOR,
    ) -> int:
        """Return the number of log rows for *item_id* in the given range.

        :param item_id:    Database item ID.
        :param time_start: Lower bound on ``time`` (exclusive, optional).
        :param time_end:   Upper bound on ``time`` (exclusive, optional).
        :param exclude_gaps: If True, count only valid-quality rows (see
                           build_where_clause).
        :param exclude_continued: See build_where_clause.
        :param cur:        Optional cursor.
        :rtype:            int
        """
        where, params = build_where_clause(
            item_id,
            time_start=time_start,
            time_end=time_end,
            exclude_gaps=exclude_gaps,
            exclude_continued=exclude_continued,
        )
        result = self._fetchall('SELECT count(*) FROM {log} WHERE ' + where + ';', params, cur=cur)
        if not result:
            return 0
        try:
            return result[0][0] or 0
        except (IndexError, TypeError) as e:
            self.logger.error('LogStore.count: result={} - {}'.format(result, e))
            return 0

    def count_all(self, cur=NO_CURSOR) -> int:
        """Return the total number of log rows across all items.

        :param cur: Optional cursor.
        :rtype:     int
        """
        result = self._fetchall('SELECT count(*) FROM {log};', cur=cur)
        return result[0][0] if result else 0

    def oldest_time(self, item_id: int, cur=NO_CURSOR) -> 'int | None':
        """Return the earliest ``time`` value for *item_id*, or ``None``.

        :param item_id: Database item ID.
        :param cur:     Optional cursor.
        :rtype:         int | None
        """
        rows = self._fetchall('SELECT min(time) FROM {log} WHERE item_id=:id;', {'id': item_id}, cur=cur)
        return rows[0][0] if rows else None

    def oldest_uncompacted_time(
        self, item_id: int, interval_ms: int, time_start: 'int | None' = None, cur=NO_CURSOR
    ) -> 'int | None':
        """Return the ``time`` of the oldest row of *item_id* that compaction with *interval_ms* has to work on.

        That is every row but those already compacted with this interval or a wider one. A row without a value in
        ``compaction`` counts as compacted if it lasts exactly *interval_ms*.

        :param item_id:     Database item ID.
        :param interval_ms: Compaction interval in milliseconds.
        :param time_start:  Inclusive lower bound on ``time`` (optional), saves reading the compacted rows before it.
        :param cur:         Optional cursor.
        :rtype:             int | None
        """
        params = {'id': item_id, 'interval': interval_ms}
        lower_bound = ''
        if time_start is not None:
            lower_bound = ' AND time >= :time_start'
            params['time_start'] = time_start
        # not min(time): MariaDB then reads every row of the item, as neither column is indexed
        rows = self._fetchall(
            'SELECT time FROM {log} WHERE item_id=:id' + lower_bound + ' AND (compaction < :interval'
            ' OR (compaction IS NULL AND (duration IS NULL OR duration != :interval))) ORDER BY time LIMIT 1;',
            params,
            cur=cur,
        )
        return rows[0][0] if rows else None

    def compacted_until(self, item_id: int, interval_ms: int, before: int, cur=NO_CURSOR) -> 'int | None':
        """Return the end of the newest row of *item_id* before *before* if it is a compacted one, else ``None``.

        :param item_id:     Database item ID.
        :param interval_ms: Compaction interval in milliseconds, see :meth:`oldest_uncompacted_time`.
        :param before:      Exclusive upper bound on ``time``.
        :param cur:         Optional cursor.
        :rtype:             int | None
        """
        rows = self._fetchall(
            'SELECT time, duration, compaction FROM {log} WHERE item_id=:id AND time < :before'
            ' ORDER BY time DESC LIMIT 1;',
            {'id': item_id, 'before': before},
            cur=cur,
        )
        if not rows:
            return None
        time, duration, compaction = rows[0]
        compacted = duration == interval_ms if compaction is None else compaction > 0
        return time + duration if compacted else None

    def latest_time(self, item_id: int, before: 'int | None' = None, cur=NO_CURSOR) -> 'int | None':
        """Return the most recent ``time`` value for *item_id*, or ``None``.

        :param item_id: Database item ID.
        :param before:  If given, only consider rows with ``time <= before``.
        :param cur:     Optional cursor.
        :rtype:         int | None
        """
        if before is None:
            rows = self._fetchall('SELECT max(time) FROM {log} WHERE item_id=:id;', {'id': item_id}, cur=cur)
        else:
            rows = self._fetchall(
                'SELECT max(time) FROM {log} WHERE item_id=:id AND time<=:before;',
                {'id': item_id, 'before': before},
                cur=cur,
            )
        return rows[0][0] if rows else None

    def find_open(self, item_id: int, time_start: int, time_end: int, cur=NO_CURSOR) -> 'int | None':
        """Return the ``time`` of the still-open (``duration IS NULL``,
        valid-quality) row of *item_id* in [*time_start*, *time_end*), or
        ``None`` if there is none.

        A no-data gap row (``val_quality != 0``) is also duration-NULL but
        is not "open" in this sense, so it is excluded.

        :param item_id:    Database item ID.
        :param time_start: Inclusive lower bound on ``time``.
        :param time_end:   Exclusive upper bound on ``time``.
        :param cur:        Optional cursor.
        :rtype:            int | None
        """
        rows = self._fetchall(
            'SELECT time FROM {log} WHERE item_id=:id AND time>=:time_start AND time<:time_end'
            ' AND duration IS NULL AND val_quality=:quality ORDER BY time DESC;',
            {'id': item_id, 'time_start': time_start, 'time_end': time_end, 'quality': QUALITY_VALID},
            cur=cur,
        )
        return rows[0][0] if rows else None

    def last_closed_row(self, item_id: int, time_start: int, time_end: int, cur=NO_CURSOR) -> 'tuple | None':
        """Return ``(time, duration, val_str, val_num, val_bool)`` of the newest valid-quality row with a duration
        in [*time_start*, *time_end*), or ``None`` if there is none.

        :param item_id:    Database item ID.
        :param time_start: Inclusive lower bound on ``time``.
        :param time_end:   Exclusive upper bound on ``time``.
        :param cur:        Optional cursor.
        :rtype:            tuple | None
        """
        where, params = build_where_clause(item_id, time_start=time_start - 1, time_end=time_end, exclude_gaps=True)
        rows = self._fetchall(
            'SELECT time, duration, val_str, val_num, val_bool FROM {log} WHERE '
            + where
            + ' AND duration IS NOT NULL ORDER BY time DESC LIMIT 1;',
            params,
            cur=cur,
        )
        return rows[0] if rows else None

    def last_row(self, item_id: int, cur=NO_CURSOR) -> 'LogHead | None':
        """Return the row with the newest ``time`` for *item_id*, or ``None`` if the item has no rows.

        :param item_id: Database item ID.
        :param cur:     Optional cursor.
        :rtype:         LogHead | None
        """
        rows = self._fetchall(
            'SELECT time, duration, COALESCE(val_quality, :quality) FROM {log} WHERE item_id=:id'
            ' ORDER BY time DESC LIMIT 1;',
            {'id': item_id, 'quality': QUALITY_VALID},
            cur=cur,
        )
        return LogHead(*rows[0]) if rows else None

    def window_end(self, item_id: int, after: int, rows: int, cur=NO_CURSOR) -> 'int | None':
        """Return the ``time`` of the *rows*-th row of *item_id* after *after*, or ``None`` if fewer remain.

        Answered from the ``(item_id, time)`` index alone, so a window of *rows* rows is bounded by that many index
        entries rather than by a time span.

        :param item_id: Database item ID.
        :param after:   Exclusive lower bound on ``time``.
        :param rows:    Window size in rows (at least 1).
        :param cur:     Optional cursor.
        :rtype:         int | None
        """
        result = self._fetchall(
            'SELECT time FROM {log} WHERE item_id=:id AND time > :after ORDER BY time LIMIT 1 OFFSET :offset;',
            {'id': item_id, 'after': after, 'offset': rows - 1},
            cur=cur,
        )
        return result[0][0] if result else None

    def open_row_times(self, item_id: int, after: int, upto: 'int | None', before: int, cur=NO_CURSOR) -> 'list[int]':
        """Return the ``time`` of every valid-quality open row of *item_id* in (*after*, *upto*], below *before*.

        :param item_id: Database item ID.
        :param after:   Exclusive lower bound on ``time``.
        :param upto:    Inclusive upper bound on ``time``; ``None`` for no bound.
        :param before:  Exclusive upper bound on ``time``.
        :param cur:     Optional cursor.
        :rtype:         list[int]
        """
        rows = self._fetchall(
            'SELECT time FROM {log} WHERE item_id=:id AND time > :after AND time <= :upto AND time < :before'
            ' AND duration IS NULL AND COALESCE(val_quality, :quality)=:quality ORDER BY time;',
            {
                'id': item_id,
                'after': after,
                'upto': before if upto is None else upto,
                'before': before,
                'quality': QUALITY_VALID,
            },
            cur=cur,
        )
        return [row[0] for row in rows]

    def next_time(self, item_id: int, time: int, cur=NO_CURSOR) -> 'int | None':
        """Return the ``time`` of the first row of *item_id* after *time*, or ``None`` if there is none.

        :param item_id: Database item ID.
        :param time:    Exclusive lower bound on ``time``.
        :param cur:     Optional cursor.
        :rtype:         int | None
        """
        rows = self._fetchall(
            'SELECT MIN(time) FROM {log} WHERE item_id=:id AND time > :time;', {'id': item_id, 'time': time}, cur=cur
        )
        return rows[0][0] if rows else None

    def close_open(self, item_id: int, time: int, duration: int, cur=NO_CURSOR) -> None:
        """Set *duration* on the open row at *time*.

        Guarded by ``duration IS NULL``: a row that is already closed stays untouched.

        :param item_id:  Database item ID.
        :param time:     ``time`` of the open row.
        :param duration: Duration in milliseconds.
        :param cur:      Optional cursor.
        """
        stmt = 'UPDATE {log} SET duration=:duration WHERE item_id=:id AND time=:time AND duration IS NULL;'
        params = {'id': item_id, 'time': time, 'duration': duration}
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        with _self_healing_transaction(self._db) as tcur:
            self._execute(stmt, params, cur=tcur)

    def reanchor_open(self, item_id: int, old_time: int, new_time: int, cur=NO_CURSOR) -> None:
        """Move the still-open row's ``time`` forward to *new_time*.

        Used by maxage compaction to carry a long-open row past an
        interval it has just been partially aggregated into, without
        deleting it - the row keeps its value/quality and is marked as
        continued. Guarded by ``duration IS NULL`` so this
        can never touch a closed row even under a stale *old_time*.

        :param item_id:  Database item ID.
        :param old_time: The row's current ``time``.
        :param new_time: The ``time`` to move it to.
        :param cur:      Optional cursor.
        """
        stmt = (
            'UPDATE {log} SET time=:new_time, compaction=:continued'
            ' WHERE item_id=:id AND time=:old_time AND duration IS NULL;'
        )
        params = {'id': item_id, 'old_time': old_time, 'new_time': new_time, 'continued': COMPACTION_CONTINUED}
        if cur is not NO_CURSOR:
            self._execute(stmt, params, cur=cur)
            return
        with _self_healing_transaction(self._db) as tcur:
            self._execute(stmt, params, cur=tcur)

    def edge_value(
        self, item_id: int, order: str, *, time_start=None, time_end=None, exclude_continued=False, cur=NO_CURSOR
    ):
        """Return the raw ``(val_str, val_num, val_bool)`` tuple of the
        first or last row (by ``time``) for *item_id* in the given range.

        Unlike :meth:`aggregate`, this reads the actual stored value rather
        than computing a scalar over ``val_num``/``val_bool`` - the only way
        to get a meaningful compacted value for ``str``-typed items (and the
        correct choice for ``num``/``bool`` items too, when the desired
        value is literally "the value at the start/end of the interval"
        rather than a statistic over it).

        :param item_id: Database item ID.
        :param order:   ``'ASC'`` for the first (oldest) row, ``'DESC'`` for
                        the last (newest) row in the range.
        :param time_start: Exclusive lower bound on ``time`` (optional).
        :param time_end:   Exclusive upper bound on ``time`` (optional).
        :param exclude_continued: See build_where_clause.
        :param cur:        Optional cursor.
        :returns:          ``(val_str, val_num, val_bool)`` tuple, or ``None``
                           if the range is empty (or contains only no-data
                           gap rows - see build_where_clause's exclude_gaps).
        """
        where, params = build_where_clause(
            item_id, time_start=time_start, time_end=time_end, exclude_gaps=True, exclude_continued=exclude_continued
        )
        result = self._fetchall(
            'SELECT val_str, val_num, val_bool FROM {log} WHERE ' + where + f' ORDER BY time {order} LIMIT 1;',
            params,
            cur=cur,
        )
        return result[0] if result else None

    def aggregate(
        self, item_id: int, expr: str, *, time_start=None, time_end=None, exclude_continued=False, cur=NO_CURSOR
    ):
        """Return one aggregate value for *item_id* in the given range.

        *expr* must be a caller-controlled SQL aggregate expression (e.g.
        ``'SUM(val_num)'``) - it is interpolated directly into the query, so
        it must never come from user/item-config input, only from a fixed,
        code-defined set of fragments.

        :param item_id:    Database item ID.
        :param expr:       SQL aggregate expression over ``val_num``/``val_bool``/``duration``.
        :param time_start: Exclusive lower bound on ``time`` (optional).
        :param time_end:   Exclusive upper bound on ``time`` (optional).
        :param exclude_continued: See build_where_clause.
        :param cur:        Optional cursor.
        :returns:          The aggregate result, or ``None`` if the range is empty
                           (or the aggregate itself evaluates to NULL).
        """
        where, params = build_where_clause(
            item_id, time_start=time_start, time_end=time_end, exclude_gaps=True, exclude_continued=exclude_continued
        )
        result = self._fetchall(f'SELECT {expr} FROM {{log}} WHERE ' + where + ';', params, cur=cur)
        if not result:
            return None
        return result[0][0]
