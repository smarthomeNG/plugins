"""
One request at a time on a gateway that several plugin instances talk to.

Every instance runs its own event loop in its own thread, so what they share cannot be an
``asyncio.Lock``.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from types import TracebackType


class BusLock:
    """
    ``async with`` lock for tasks of any thread and event loop, granted in the order asked for.

    Waiting polls instead of blocking the thread, so the loop keeps running and a waiting task
    can be cancelled at any time. Whoever is cancelled, waiting or holding, leaves the queue.

    :param poll: seconds between two looks of a waiting task
    """

    def __init__(self, poll: float = 0.005) -> None:
        self._poll = poll
        self._guard = threading.Lock()
        # one ticket per task asking, the first one holds the lock
        self._queue: deque[object] = deque()

    async def __aenter__(self) -> None:
        """Wait for the turn of the calling task."""
        ticket = object()
        with self._guard:
            self._queue.append(ticket)
        try:
            while self._queue[0] is not ticket:
                await asyncio.sleep(self._poll)
        except BaseException:
            with self._guard:
                self._queue.remove(ticket)
            raise

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Hand the lock to the next in line."""
        with self._guard:
            self._queue.popleft()


_locks: dict[str, BusLock] = {}
_locks_guard = threading.Lock()


def shared_lock(endpoint: str) -> BusLock:
    """The lock of ``endpoint``, the same one for every caller in this process."""
    with _locks_guard:
        return _locks.setdefault(endpoint, BusLock())
