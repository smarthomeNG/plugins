"""Keep a repeating error from filling the log."""

from __future__ import annotations

import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass


@dataclass
class _Window:
    """Occurrences of one kind of error since ``started``; ``message`` is the latest one."""

    started: float
    message: str
    count: int = 0


class RepeatLimiter:
    """
    Log the first ``first`` occurrences of a kind of error per window, count the rest and sum them up.

    A summary is due ``window`` seconds after the first occurrence. It is logged by the next
    ``report`` of that kind or by ``flush``, whichever comes first; the kind starts over then.
    Not thread safe.

    :param emit: logs a message
    :param first: occurrences logged as they come
    :param window: seconds
    :param verbose: true while every occurrence is to be logged
    :param clock: monotonic seconds
    """

    def __init__(
        self,
        emit: Callable[[str], None],
        first: int = 10,
        window: float = 3600.0,
        verbose: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window = window
        self._emit = emit
        self._first = first
        self._verbose = verbose
        self._clock = clock
        self._windows: dict[Hashable, _Window] = {}

    def report(self, kind: Hashable, message: str) -> None:
        """Log ``message`` unless its kind occurred ``first`` times in the running window."""
        if self._verbose():
            self._emit(message)
            return
        self.flush()
        entry = self._windows.setdefault(kind, _Window(self._clock(), message))
        entry.count += 1
        entry.message = message
        if entry.count < self._first:
            self._emit(message)
        elif entry.count == self._first:
            self._emit(f'{message} [further ones are summed up later]')

    def flush(self, everything: bool = False) -> None:
        """Log the summaries that are due; with ``everything`` those of running windows too."""
        now = self._clock()
        for kind, entry in list(self._windows.items()):
            if not everything and now - entry.started < self.window:
                continue
            del self._windows[kind]
            left_out = entry.count - self._first
            if left_out > 0:
                minutes = max(1, round((now - entry.started) / 60))
                self._emit(f'{entry.message} [{left_out} more like this in {minutes} min were not logged]')
