#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Based on CherryPy CGI-Server Tool
#  Copyright 2013 by Gerold Penz                 see at http://halvar.at/
#  Copyright 2020 Bernd Meiners                     Bernd.Meiners@mail.de
#  Copyright 2026 Morg42
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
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
#########################################################################

"""Run PHP scripts by ``php-cgi`` (CGI/1.1, RFC 3875) for a WSGI application."""

import logging
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CHUNK_SIZE = 64 * 1024
MAX_HEADER_SIZE = 64 * 1024

# variables of the SmartHomeNG process which php-cgi gets
INHERITED_VARIABLES = ('PATH', 'HOME', 'LANG', 'LC_ALL', 'TZ', 'TMPDIR', 'TEMP', 'TMP', 'SystemRoot', 'PHPRC')

# CGI variables a WSGI server provides under the same name
REQUEST_VARIABLES = (
    'CONTENT_TYPE',
    'QUERY_STRING',
    'REMOTE_ADDR',
    'REMOTE_PORT',
    'REQUEST_METHOD',
    'REQUEST_URI',
    'SERVER_NAME',
    'SERVER_PORT',
    'SERVER_PROTOCOL',
    'SERVER_SOFTWARE',
)

# the web server decides on the framing of the response
FRAMING_HEADERS = ('connection', 'content-length', 'keep-alive', 'transfer-encoding')


class PhpError(Exception):
    """php-cgi could not be run or did not send a valid response."""


class PhpTimeout(PhpError):
    """php-cgi did not send a response in time."""


def build_environment(environ: dict[str, Any], document_root: Path, script_name: str) -> dict[str, str]:
    """
    Build the environment variables of a php-cgi process.

    Request headers are passed on with the prefix ``HTTP_`` only, so a client can't set any other variable.

    :param environ: WSGI environment of the request
    :param document_root: base directory of the served files
    :param script_name: URL path of the script, relative to ``document_root`` and starting with ``/``
    :return: environment variables
    """
    env = {name: os.environ[name] for name in INHERITED_VARIABLES if name in os.environ}
    for name, value in environ.items():
        # HTTP_PROXY would be taken as proxy setting by HTTP clients (https://httpoxy.org)
        if name in REQUEST_VARIABLES or (name.startswith('HTTP_') and name != 'HTTP_PROXY'):
            env[name] = os.fsdecode(value.encode('latin-1'))

    env['GATEWAY_INTERFACE'] = 'CGI/1.1'
    env['REDIRECT_STATUS'] = '200'  # php-cgi refuses to run without it (cgi.force_redirect)
    env['DOCUMENT_ROOT'] = str(document_root)
    env['SCRIPT_NAME'] = script_name
    env['SCRIPT_FILENAME'] = str(document_root / script_name.lstrip('/'))
    if environ.get('wsgi.url_scheme') == 'https':
        env['HTTPS'] = 'on'
    return env


class PhpResponse:
    """
    Response of a PHP script, usable as WSGI response iterable.

    The body is passed on while the script produces it. The process is killed if it sends nothing for
    ``timeout`` seconds, or if the response is closed before the script has ended.
    """

    def __init__(
        self,
        php_path: str,
        env: dict[str, str],
        body: Any,
        timeout: float,
        on_close: Callable[['PhpResponse'], None] | None = None,
    ) -> None:
        """
        Start the script. ``status`` and ``headers`` are valid after :meth:`read_headers`.

        :param php_path: path of the php-cgi executable
        :param env: environment variables, see :func:`build_environment`
        :param body: file-like object with the request body
        :param timeout: seconds to wait for output
        :param on_close: called when the response has been closed
        :raises PhpError: if php-cgi can't be started
        """
        self.status = '200 OK'
        self.headers: list[tuple[str, str]] = []
        self._script = env['SCRIPT_FILENAME']
        self._timeout = timeout
        self._on_close = on_close
        self._timed_out = False
        self._closed = False
        self._first_chunk = b''
        self._errors = tempfile.TemporaryFile()

        try:
            with tempfile.TemporaryFile() as request_body:
                shutil.copyfileobj(body, request_body)
                env = env | {'CONTENT_LENGTH': str(request_body.tell())}
                request_body.seek(0)
                self._process = subprocess.Popen(
                    [php_path],
                    stdin=request_body,
                    stdout=subprocess.PIPE,
                    stderr=self._errors,
                    env=env,
                    cwd=os.path.dirname(self._script),
                    bufsize=0,
                )
        except (OSError, ValueError) as e:
            self._errors.close()
            raise PhpError(f'{php_path} could not be started: {e}') from e

    def _expire(self) -> None:
        """Kill the process after the timeout, which ends the pending read."""
        self._timed_out = True
        self._process.kill()

    def _read(self) -> bytes:
        """
        Read the next part of the output.

        :return: output, empty at its end
        :raises PhpTimeout: if the script sends nothing in time
        """
        watchdog = threading.Timer(self._timeout, self._expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            chunk = self._process.stdout.read(CHUNK_SIZE)
        finally:
            watchdog.cancel()
        if not chunk and self._timed_out:
            raise PhpTimeout(f'{self._script} sent nothing for {self._timeout} seconds')
        return chunk

    def read_headers(self) -> None:
        """
        Read the header block and set ``status`` and ``headers``.

        :raises PhpTimeout: if the script sends no headers in time
        :raises PhpError: if the script sends no valid headers
        """
        data = b''
        while b'\r\n\r\n' not in data:
            chunk = self._read()
            if not chunk or len(data) > MAX_HEADER_SIZE:
                raise PhpError(f'{self._script} sent no valid response headers')
            data += chunk

        head, _, self._first_chunk = data.partition(b'\r\n\r\n')
        for line in head.decode('latin-1').split('\r\n'):
            name, separator, value = line.partition(':')
            name, value = name.strip(), value.strip()
            if not separator or not name:
                raise PhpError(f'{self._script} sent an invalid header line')
            if name.lower() == 'status':
                self.status = value
            elif name.lower() not in FRAMING_HEADERS:
                self.headers.append((name, value))

    def __iter__(self) -> Iterator[bytes]:
        """Yield the body."""
        chunk = self._first_chunk or self._read()
        while chunk:
            yield chunk
            chunk = self._read()

    def kill(self) -> None:
        """Kill the process, which ends a pending read. Can be called from any thread."""
        self._process.kill()

    def close(self) -> None:
        """End the process if it is still running, and log what it wrote to stderr."""
        if self._closed:
            return
        self._closed = True
        self._process.stdout.close()
        try:
            self._process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

        self._errors.seek(0)
        errors = self._errors.read(CHUNK_SIZE).decode('utf-8', 'replace').strip()
        self._errors.close()
        if errors:
            logger.warning(f'{self._script}: {errors}')
        if self._on_close:
            self._on_close(self)
