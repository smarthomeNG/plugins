#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019-2021 Bernd Meiners                Bernd.Meiners@mail.de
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

"""Web server for a smartVISU directory: PHP scripts by php-cgi, known file types as static files."""

import logging
import threading
from collections.abc import Callable, Iterable
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import quote

import cherrypy
from cheroot import wsgi
from cheroot.ssl.builtin import BuiltinSSLAdapter
from cherrypy.lib.static import serve_file

from .php_cgi import PhpError, PhpResponse, PhpTimeout, build_environment

logger = logging.getLogger(__name__)

INDEX_FILE = 'index.php'
PHP_TIMEOUT = 60
WORKER_THREADS = 10
MAX_REQUEST_BODY_SIZE = 100 * 1024 * 1024

# anything else is reported as not found, as e.g. config.ini can contain passwords
STATIC_FILE_TYPES = frozenset(
    '.avif .bmp .gif .ico .jpeg .jpg .png .svg .webp '
    '.css .htm .html .js .json .map .mjs .webmanifest '
    '.eot .otf .ttf .woff .woff2 '
    '.mp3 .mp4 .ogg .wav .webm .csv .pdf'.split()
)

StartResponse = Callable[[str, list[tuple[str, str]]], Any]


class _StaticFiles:
    """CherryPy handler for the file which :class:`SmartVisuApp` has selected."""

    FILE = 'ws4smartvisu.file'

    @cherrypy.expose
    def default(self, *args: str) -> Any:
        """Return the file, with support for conditional and range requests."""
        return serve_file(cherrypy.serving.request.wsgi_environ[self.FILE])


class SmartVisuApp:
    """WSGI application which serves a smartVISU directory."""

    def __init__(self, smartvisu_path: Path, php_path: str, php_timeout: float = PHP_TIMEOUT) -> None:
        """
        :param smartvisu_path: base directory of smartVISU
        :param php_path: path of the php-cgi executable
        :param php_timeout: seconds a PHP script may run without sending anything
        """
        self._root = smartvisu_path.resolve()
        self._php_path = php_path
        self._php_timeout = php_timeout
        self._static_files = cherrypy.Application(_StaticFiles(), '')
        self._static_files.log.access_log.setLevel(logging.WARNING)
        self._running: set[PhpResponse] = set()
        self._lock = threading.Lock()
        self._closed = False

    def __call__(self, environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        """Handle a request, see :pep:`3333`."""
        path = self._decode_path(environ.get('PATH_INFO', ''))
        parts = self._split_path(path) if path is not None else None
        if parts is None:
            return self._send_error(start_response, HTTPStatus.NOT_FOUND)

        file = self._root.joinpath(*parts)
        if file.is_dir():
            if parts and not path.endswith('/'):
                return self._redirect(environ, start_response, '/' + '/'.join(parts) + '/')
            parts.append(INDEX_FILE)
            file = file / INDEX_FILE
        elif path.endswith('/'):
            return self._send_error(start_response, HTTPStatus.NOT_FOUND)

        if not file.is_file():
            return self._send_error(start_response, HTTPStatus.NOT_FOUND)
        if file.suffix == '.php':
            return self._run_php(environ, start_response, '/' + '/'.join(parts))
        if file.suffix.lower() in STATIC_FILE_TYPES:
            return self._send_file(environ, start_response, file)
        return self._send_error(start_response, HTTPStatus.NOT_FOUND)

    def close(self) -> None:
        """End all running PHP scripts and accept no new ones."""
        with self._lock:
            self._closed = True
            for response in self._running:
                response.kill()

    @staticmethod
    def _decode_path(path: str) -> str | None:
        """Return the path of a WSGI environment as unicode string, None if it is no valid UTF-8."""
        try:
            return path.encode('latin-1').decode('utf-8')
        except UnicodeDecodeError:
            return None

    @staticmethod
    def _split_path(path: str) -> list[str] | None:
        """
        Split a URL path into the names of directories and file.

        :param path: decoded URL path
        :return: names, or None if one of them is hidden or could lead out of the base directory
        """
        parts = [part for part in path.split('/') if part]
        if any(part.startswith('.') or any(char in part for char in '\\:\0') for part in parts):
            return None
        return parts

    @staticmethod
    def _send_error(start_response: StartResponse, status: HTTPStatus) -> list[bytes]:
        """Send an error as plain text."""
        body = f'{status.value} {status.phrase}'.encode()
        headers = [('Content-Type', 'text/plain; charset=utf-8'), ('Content-Length', str(len(body)))]
        if status is HTTPStatus.METHOD_NOT_ALLOWED:
            headers.append(('Allow', 'GET, HEAD'))
        start_response(f'{status.value} {status.phrase}', headers)
        return [body]

    @staticmethod
    def _redirect(environ: dict[str, Any], start_response: StartResponse, path: str) -> list[bytes]:
        """Redirect to another path of this server."""
        query = environ.get('QUERY_STRING', '')
        location = quote(path) + (f'?{query}' if query else '')
        start_response('301 Moved Permanently', [('Location', location), ('Content-Length', '0')])
        return []

    def _send_file(self, environ: dict[str, Any], start_response: StartResponse, file: Path) -> Iterable[bytes]:
        """Send a static file."""
        if environ['REQUEST_METHOD'] not in ('GET', 'HEAD'):
            return self._send_error(start_response, HTTPStatus.METHOD_NOT_ALLOWED)
        # CherryPy would match the query with the arguments of the handler
        environ = environ | {'PATH_INFO': '/', 'QUERY_STRING': '', _StaticFiles.FILE: str(file)}
        return self._static_files(environ, start_response)

    def _run_php(self, environ: dict[str, Any], start_response: StartResponse, script_name: str) -> Iterable[bytes]:
        """Run a PHP script and send its response."""
        response = None
        try:
            response = PhpResponse(
                self._php_path,
                build_environment(environ, self._root, script_name),
                environ['wsgi.input'],
                self._php_timeout,
                self._forget,
            )
            self._remember(response)
            response.read_headers()
        except PhpError as e:
            logger.error(e)
            if response:
                response.close()
            timed_out = isinstance(e, PhpTimeout)
            return self._send_error(start_response, HTTPStatus.GATEWAY_TIMEOUT if timed_out else HTTPStatus.BAD_GATEWAY)
        start_response(response.status, response.headers)
        return response

    def _remember(self, response: PhpResponse) -> None:
        """Register a running script to be ended by :meth:`close`."""
        with self._lock:
            self._running.add(response)
            if self._closed:
                response.kill()

    def _forget(self, response: PhpResponse) -> None:
        """Remove a script which has ended."""
        with self._lock:
            self._running.discard(response)


class SmartVisuServer(wsgi.Server):
    """HTTP(S) server for a :class:`SmartVisuApp`, independent of the servers of the http module."""

    max_request_body_size = MAX_REQUEST_BODY_SIZE

    def __init__(
        self, app: SmartVisuApp, ip: str, port: int, certificate: Path | None = None, private_key: Path | None = None
    ) -> None:
        """
        :param app: application to serve
        :param ip: address to listen on
        :param port: port to listen on
        :param certificate: certificate file, enables TLS together with ``private_key``
        :param private_key: private key file
        :raises OSError: if certificate and private key can't be used
        """
        super().__init__((ip, port), app, numthreads=WORKER_THREADS)
        if certificate and private_key:
            self.ssl_adapter = BuiltinSSLAdapter(str(certificate), str(private_key))
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """
        Listen on the port and serve requests in a thread.

        :raises OSError: if the port can't be used
        """
        self.prepare()
        self._thread = threading.Thread(target=self.serve, name='ws4smartvisu', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End running PHP scripts and stop the server."""
        self.wsgi_app.close()
        super().stop()
        if self._thread:
            self._thread.join()
            self._thread = None

    def error_log(self, msg: str = '', level: int = logging.INFO, traceback: bool = False) -> None:
        """Send messages of the server to the log of the plugin."""
        logger.log(level, msg, exc_info=traceback)
