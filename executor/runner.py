#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019-2022 Bernd Meiners                Bernd.Meiners@mail.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This is the executor plugin to run with SmartHomeNG version 1.9 and
#  upwards.
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

"""Execution of Python code entered by the user, with its output captured."""

import contextlib
import ctypes
import io
import logging
import sys
import threading
import time
import traceback
from collections.abc import Iterator
from typing import Any

CODE_NAME = '<executor>'  # file name of the executed code in tracebacks
CANCEL_PAUSE = 5  # seconds the cancelled code has for its cleanup until it can be cancelled again


class _ThreadOutput:
    """Replacement for ``sys.stdout``/``sys.stderr``: captures registered threads, passes on all other output."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self.buffers: dict[int, io.StringIO] = {}

    def write(self, text: str) -> int:
        return (self.buffers.get(threading.get_ident()) or self._stream).write(text)

    def flush(self) -> None:
        if threading.get_ident() not in self.buffers and self._stream is not None:
            self._stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


_capture_lock = threading.Lock()


@contextlib.contextmanager
def capture_output(buffer: io.StringIO) -> Iterator[None]:
    """
    Write everything the current thread prints to ``buffer``. Other threads keep their output.

    :param buffer: receives the output to stdout and stderr
    """
    ident = threading.get_ident()
    with _capture_lock:
        for name in ('stdout', 'stderr'):
            if not isinstance(getattr(sys, name), _ThreadOutput):
                setattr(sys, name, _ThreadOutput(getattr(sys, name)))
        streams = (sys.stdout, sys.stderr)
        for stream in streams:
            stream.buffers[ident] = buffer
    try:
        yield
    finally:
        with _capture_lock:
            for name, stream in zip(('stdout', 'stderr'), streams):
                stream.buffers.pop(ident, None)
                if not stream.buffers and getattr(sys, name) is stream:
                    setattr(sys, name, stream._stream)


def create_logger(buffer: io.StringIO) -> logging.Logger:
    """
    Return a logger for the executed code which writes all levels to ``buffer`` and nothing to the logs.

    :param buffer: receives the log messages
    :return: logger with all level methods of SmartHomeNG
    """
    logger = logging.getLoggerClass()('executor')  # not registered: no parent, no handlers of the log configuration
    logger.setLevel(1)
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
    logger.addHandler(handler)
    return logger


def _leave_code(code: Any = None) -> None:
    """``exit()`` / ``quit()`` for the executed code. The builtins would close ``sys.stdin`` of the whole process."""
    raise SystemExit(code)


def _describe_error(error: BaseException, code: str) -> tuple[str, int | None]:
    """
    Return the traceback of an error, starting in the executed code, and the line of the code that failed.

    :param error: exception raised by the code
    :param code: the executed code
    :return: traceback, line number (None if unknown)
    """
    message = ''.join(traceback.format_exception_only(type(error), error))
    if isinstance(error, SyntaxError) and error.filename == CODE_NAME:
        return message, error.lineno

    source = code.splitlines()
    frames = list(traceback.extract_tb(error.__traceback__))
    while frames and frames[0].filename != CODE_NAME:
        frames.pop(0)
    line = None
    shown = []
    for frame in frames:
        if frame.filename == CODE_NAME and frame.lineno:
            line = frame.lineno
            text = source[line - 1] if line <= len(source) else ''
            frame = traceback.FrameSummary(CODE_NAME, line, frame.name, lookup_line=False, line=text)
        shown.append(frame)
    if shown:
        message = 'Traceback (most recent call last):\n' + ''.join(traceback.format_list(shown)) + message
    return message, line


class CodeCancelled(BaseException):
    """Raised in the executed code to cancel it. No ``Exception``, so ``except Exception`` does not stop it."""


class _Cancellation:
    """Raises CodeCancelled in the thread that executes the code, but only while it executes the code."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread_id: int | None = None
        self._cancelled_at: float | None = None

    def begin(self) -> None:
        """Allow cancelling the current thread."""
        with self._lock:
            self._thread_id = threading.get_ident()

    def end(self) -> None:
        """Rule out that a cancellation reaches the current thread from now on."""
        while True:
            try:
                with self._lock:
                    self._thread_id = None
                # An exception already on its way is raised within this loop. Withdrawing it instead would leave
                # the signal for it set in the interpreter, which makes Python 3.11 hang when it is being traced.
                for _ in range(100):
                    pass
                return
            except CodeCancelled:
                continue

    def cancel(self) -> bool:
        """
        Cancel the code. It ends as soon as it executes the next Python instruction.

        Further calls have no effect for CANCEL_PAUSE seconds, so that they do not interrupt its ``finally`` blocks.
        After that, code which has caught the first cancellation can be cancelled again.

        :return: False if no code is being executed
        """
        with self._lock:
            if self._thread_id is None:
                return False
            now = time.monotonic()
            if self._cancelled_at is None or now - self._cancelled_at >= CANCEL_PAUSE:
                self._cancelled_at = now
                ctypes.pythonapi.PyThreadState_SetAsyncExc(
                    ctypes.c_ulong(self._thread_id), ctypes.py_object(CodeCancelled)
                )
            return True


def run_code(
    code: str, namespace: dict[str, Any], buffer: io.StringIO | None = None, cancellation: _Cancellation | None = None
) -> dict[str, Any]:
    """
    Execute Python code like a logic, in one namespace for globals and locals.

    :param code: code to execute
    :param namespace: names available to the code, ``logger``, ``exit`` and ``quit`` are added
    :param buffer: receives the output while the code is running (optional)
    :param cancellation: allows another thread to cancel the code (optional)
    :return: dict with ``output``, ``error`` (traceback, empty without error), ``line`` (of the error, or None),
             ``cancelled`` and ``duration`` in seconds
    """
    if buffer is None:
        buffer = io.StringIO()
    if cancellation is None:
        cancellation = _Cancellation()
    environment = {
        '__name__': '__main__',
        **namespace,
        'logger': create_logger(buffer),
        'exit': _leave_code,
        'quit': _leave_code,
    }
    error, line, cancelled = '', None, False
    start = time.perf_counter()
    with capture_output(buffer):
        try:
            compiled = compile(code, CODE_NAME, 'exec')
            try:
                cancellation.begin()
                exec(compiled, environment)
            finally:
                cancellation.end()
        except CodeCancelled:
            cancelled = True
        except SystemExit as e:
            if e.code is not None:
                print(e.code)
        except BaseException as e:
            error, line = _describe_error(e, code)
        cancellation.end()  # again: a cancellation may have hit the first call before it took effect
    return {
        'output': buffer.getvalue(),
        'error': error,
        'line': line,
        'cancelled': cancelled,
        'duration': round(time.perf_counter() - start, 3),
    }


class BackgroundRun:
    """Code running in its own thread, whose output can be read while it is running."""

    def __init__(self, code: str, namespace: dict[str, Any], name: str) -> None:
        """
        Start the code

        :param code: code to execute
        :param namespace: names available to the code, see run_code()
        :param name: name of the thread
        """
        self._buffer = io.StringIO()
        self._result: dict[str, Any] | None = None
        self._cancellation = _Cancellation()
        # daemon: code that never ends must not keep SmartHomeNG from stopping
        threading.Thread(target=self._run, args=(code, namespace), name=name, daemon=True).start()

    def _run(self, code: str, namespace: dict[str, Any]) -> None:
        self._result = run_code(code, namespace, self._buffer, self._cancellation)

    def cancel(self) -> bool:
        """Cancel the code, return False if it is not being executed. Threads started by the code keep running."""
        return self._cancellation.cancel()

    @property
    def finished(self) -> bool:
        """Return whether the code has ended."""
        return self._result is not None

    def read(self, offset: int = 0) -> dict[str, Any]:
        """
        Return the output from an offset on and, once the code has ended, its result

        :param offset: number of characters already read
        :return: dict with ``output``, ``offset`` for the next call and ``finished``, at the end also ``error``,
                 ``line``, ``cancelled`` and ``duration`` as described for run_code()
        """
        result = self._result  # before the output: a finished run has written all of it
        output = self._buffer.getvalue()
        answer = {'error': '', 'line': None, 'cancelled': False, 'duration': None, **(result or {})}
        return {**answer, 'output': output[offset:], 'offset': len(output), 'finished': result is not None}
