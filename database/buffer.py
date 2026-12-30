#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2016-     Oliver Hinckel                  github@ollisnet.de
#########################################################################
#  This file is part of SmartHomeNG.
#
#  database plugin — in-memory write buffer
#########################################################################

"""
Write-buffer for the database plugin.

The database plugin does not write every item change immediately to the
database.  Instead it batches pending writes in an in-memory buffer and
flushes them periodically (default every 60 seconds) via the scheduler.
This reduces I/O load significantly on busy systems.

The buffer stores :class:`~constants.BufferEntry` named tuples, one list
per item.  Each entry represents one *log row*:

- The ``duration`` field is ``None`` while the value is still active
  (its duration is not yet known).
- When the item changes, the duration of the *previous* entry is
  back-filled: ``duration = new_timestamp - entry.time``.
- On ``_dump()``, the full list is removed from the buffer and written to
  the database.  If the write fails, the entries are restored.
- An entry flushed while still open is remembered as the item's *open row*,
  so an open gap stays known, and the row can still be closed, after the
  buffer was emptied.
"""

import threading
import logging
from typing import Dict, List

from .constants import BufferEntry, QUALITY_VALID, QUALITY_NO_DATA

logger = logging.getLogger(__name__)


class BufferManager:
    """Thread-safe in-memory buffer for pending database writes.

    One :class:`BufferManager` instance is shared between the plugin's
    ``update_item()`` callback (which pushes entries) and the scheduler-
    driven ``_dump()`` method (which pops and writes them).

    All public methods acquire the internal lock themselves; callers do
    not need to hold any lock.

    :Example usage::

        mgr = BufferManager()
        mgr.register(item)

        # on item change:
        mgr.close_open(item, new_ts)
        mgr.push(item, BufferEntry(new_ts, None, new_value))

        # on dump:
        entries = mgr.pop_all(item)
        # ... write to DB ...
        # on failure:
        mgr.restore(item, entries)
    """

    def __init__(self) -> None:
        self._buffer: Dict[object, List[BufferEntry]] = {}
        # Last entry popped per item, if its duration was unknown; superseded by any buffered entry.
        self._open_rows: Dict[object, BufferEntry] = {}
        self._lock = threading.Lock()

    # ── registration ──────────────────────────────────────────────────────────

    def register(self, item) -> None:
        """Allocate an empty buffer list for a newly registered item.

        Must be called once per item in ``parse_item()`` before any
        ``push()`` calls.

        :param item: SmartHomeNG item object.
        """
        with self._lock:
            if item not in self._buffer:
                self._buffer[item] = []

    def deregister(self, item) -> None:
        """Drop all bookkeeping for *item* (e.g. when it is removed/deleted).

        Does nothing if *item* was never registered.

        :param item: SmartHomeNG item object.
        """
        with self._lock:
            self._buffer.pop(item, None)
            self._open_rows.pop(item, None)

    def set_open_row(self, item, entry: BufferEntry) -> None:
        """Record *entry* as the item's log row that is already in the database and still open.

        :param item:  SmartHomeNG item object.
        :param entry: The row's content, with ``duration=None``.
        """
        with self._lock:
            self._open_rows[item] = entry

    def open_row(self, item) -> 'BufferEntry | None':
        """Return the item's last flushed entry if it was open then, or ``None``.

        :param item: SmartHomeNG item object.
        :rtype:      BufferEntry | None
        """
        with self._lock:
            return self._open_rows.get(item)

    def move_open_row(self, item, row: BufferEntry, new_time: int) -> None:
        """Follow a change of the open row's start time in the database (maxage compaction).

        Covers the open row itself and an entry that is buffered to update it. If neither is known, the row is
        recorded as the open row, unless newer entries are buffered.

        :param item:     SmartHomeNG item object.
        :param row:      The row's content before the move, with ``duration=None``.
        :param new_time: New start time (milliseconds).
        """
        with self._lock:
            open_row = self._open_rows.get(item)
            buf = self._buffer.get(item, [])
            if open_row is None and not buf:
                open_row = row
            if open_row is not None and open_row.time == row.time:
                self._open_rows[item] = open_row._replace(time=new_time)
            for index, entry in enumerate(buf):
                if entry.time == row.time:
                    duration = entry.duration
                    if duration is not None:
                        duration = max(0, duration - (new_time - row.time))
                    buf[index] = entry._replace(time=new_time, duration=duration)

    def holds_row(self, item, time: int) -> bool:
        """Tell whether the log row of *item* starting at *time* is its open row or has a buffered update.

        :param item: SmartHomeNG item object.
        :param time: Start time of the row (milliseconds).
        """
        with self._lock:
            open_row = self._open_rows.get(item)
            if open_row is not None and open_row.time == time:
                return True
            return any(entry.time == time for entry in self._buffer.get(item, []))

    # ── writing ───────────────────────────────────────────────────────────────

    def push(self, item, entry: BufferEntry) -> None:
        """Append *entry* to the item's pending-write list.

        :param item:  SmartHomeNG item object (must have been registered).
        :param entry: :class:`~constants.BufferEntry` to append.
        :raises KeyError: if *item* was not registered first.
        """
        with self._lock:
            self._buffer[item].append(entry)

    def set_last_duration(self, item, duration) -> None:
        """Overwrite the duration of the last open entry (duration=None).

        Unlike :meth:`close_open`, the caller supplies the duration value
        directly rather than an end timestamp to compute it from - used
        where the duration is derived from the item's own change-tracking
        (``item.last_change() - item.prev_change()``) rather than the
        buffered entry's own recorded start time.

        Does nothing if the buffer is empty or the last entry is already
        closed.

        :param item:     SmartHomeNG item.
        :param duration: Duration to set, in milliseconds.
        """
        with self._lock:
            buf = self._buffer.get(item)
            if buf and buf[-1].duration is None:
                buf[-1] = buf[-1]._replace(duration=duration)

    def close_open(self, item, end_ts: int) -> None:
        """Set the duration on the last open entry (duration=None) for *item*.

        When an item's value changes, the *previous* value's duration
        becomes known.  This method back-fills it before pushing the new
        entry.

        If the open entry was already flushed, a closed copy is buffered; the
        next dump updates the log row with the same start time.

        Does nothing if there is no open entry.

        :param item:   SmartHomeNG item.
        :param end_ts: Timestamp at which the previous value ended
                       (milliseconds since epoch).
        """
        with self._lock:
            self._close_open(item, end_ts)

    def _open_entry(self, item) -> 'BufferEntry | None':
        """Return the item's open entry, buffered or already flushed; the caller holds the lock."""
        buf = self._buffer.get(item)
        if buf:
            return buf[-1] if buf[-1].duration is None else None
        return self._open_rows.get(item)

    def _close_open(self, item, end_ts: int) -> None:
        """See :meth:`close_open`; the caller holds the lock."""
        entry = self._open_entry(item)
        if entry is None:
            return
        closed = entry._replace(duration=end_ts - entry.time)
        buf = self._buffer[item]
        if buf:
            buf[-1] = closed
        else:
            buf.append(closed)

    def push_invalid(self, item, start_ts: int) -> bool:
        """Open a *no-data* gap entry for *item*.

        Call this when a data source signals that it has lost connectivity.
        The gap entry is stored with ``quality=QUALITY_NO_DATA`` and all
        value fields ``None``.  Its duration remains open (``None``) until
        :meth:`close_open` is called when connectivity is restored.

        Does nothing if a gap is already open.

        :param item:     SmartHomeNG item.
        :param start_ts: Timestamp when the gap started (milliseconds).
        :return:         ``True`` if a gap was opened, ``False`` if one was already open.
        """
        with self._lock:
            entry = self._open_entry(item)
            if entry is not None and entry.quality == QUALITY_NO_DATA:
                return False
            self._close_open(item, start_ts)
            self._buffer[item].append(BufferEntry(time=start_ts, duration=None, value=None, quality=QUALITY_NO_DATA))
            return True

    # ── reading / introspection ────────────────────────────────────────────────

    def has_open_entry(self, item) -> bool:
        """Return ``True`` if the last entry for *item* is still open.

        An "open" entry has ``duration=None``, meaning the value is still
        active and its duration is not yet known.

        :param item: SmartHomeNG item.
        :rtype:      bool
        """
        with self._lock:
            buf = self._buffer.get(item, [])
            return bool(buf) and buf[-1].duration is None

    def open_entry(self, item) -> 'BufferEntry | None':
        """Return the open entry of *item*, whether still buffered or already flushed, or ``None``.

        :param item: SmartHomeNG item.
        :rtype:      BufferEntry | None
        """
        with self._lock:
            return self._open_entry(item)

    def open_gap(self, item) -> 'BufferEntry | None':
        """Return the open no-data gap of *item*, or ``None``.

        A gap is open from ``push_invalid()`` until ``close_open()``, whether or not it was flushed
        to the database in between.

        :param item: SmartHomeNG item.
        :rtype:      BufferEntry | None
        """
        entry = self.open_entry(item)
        return entry if entry is not None and entry.quality == QUALITY_NO_DATA else None

    def has_open_gap(self, item) -> bool:
        """Return ``True`` if *item* has an open no-data gap, see :meth:`open_gap`.

        :param item: SmartHomeNG item.
        :rtype:      bool
        """
        return self.open_gap(item) is not None

    def last_entry(self, item) -> 'BufferEntry | None':
        """Return the last buffered entry for *item*, or ``None``.

        :param item: SmartHomeNG item.
        :rtype:      BufferEntry | None
        """
        with self._lock:
            buf = self._buffer.get(item, [])
            return buf[-1] if buf else None

    def items(self) -> list:
        """Return a snapshot list of all registered items.

        :rtype: list
        """
        with self._lock:
            return list(self._buffer.keys())

    def pending_count(self, item) -> int:
        """Return the number of pending entries for *item*.

        :param item: SmartHomeNG item.
        :rtype:      int
        """
        with self._lock:
            return len(self._buffer.get(item, []))

    # ── dump support ──────────────────────────────────────────────────────────

    def pop_all(self, item) -> List[BufferEntry]:
        """Remove and return all pending entries for *item*.

        The returned entries are removed from the buffer atomically.
        If the subsequent database write fails, call :meth:`restore` to
        put them back.

        :param item: SmartHomeNG item.
        :returns:    List of :class:`~constants.BufferEntry` objects.
        :rtype:      list[BufferEntry]
        """
        with self._lock:
            entries = list(self._buffer.get(item, []))
            if item in self._buffer:
                del self._buffer[item][: len(entries)]
            if entries:
                if entries[-1].duration is None:
                    self._open_rows[item] = entries[-1]
                else:
                    self._open_rows.pop(item, None)
            return entries

    def restore(self, item, entries: List[BufferEntry]) -> None:
        """Prepend *entries* back into the buffer after a failed dump.

        The restored entries are placed before any new entries that may
        have arrived while the dump was running.

        :param item:    SmartHomeNG item.
        :param entries: Entries to restore (previously returned by
                        :meth:`pop_all`).
        """
        with self._lock:
            if item in self._buffer:
                self._buffer[item] = entries + self._buffer[item]
            else:
                self._buffer[item] = list(entries)
