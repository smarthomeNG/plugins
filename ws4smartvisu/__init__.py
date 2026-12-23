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

import shutil
from pathlib import Path

from lib.model.smartplugin import SmartPlugin

from .webserver import INDEX_FILE, SmartVisuApp, SmartVisuServer


class WS4SmartVISU(SmartPlugin):
    """Serves smartVISU, including its PHP scripts, by a web server of its own."""

    PLUGIN_VERSION = '1.0.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh, **kwargs) -> None:
        """
        Read the configuration and check the paths of smartVISU and php-cgi.

        :param sh: SmartHomeNG main object
        """
        super().__init__()

        self._ip = self.get_parameter_value('ip') or '0.0.0.0'
        self._port = self.get_parameter_value('port')
        self._use_tls = self.get_parameter_value('use_tls')
        self._tls_port = self.get_parameter_value('tls_port')
        self._tls_cert = Path(sh._etc_dir, self.get_parameter_value('tls_cert'))
        self._tls_key = Path(sh._etc_dir, self.get_parameter_value('tls_key'))
        self._smartvisu_path = Path(self.get_parameter_value('smartvisu_path')).expanduser()
        self._server: SmartVisuServer | None = None

        if not (self._smartvisu_path / INDEX_FILE).is_file():
            self.logger.error(f'smartvisu_path: no {INDEX_FILE} found in {self._smartvisu_path}, plugin not loaded')
            self._init_complete = False
            return

        php_path = self.get_parameter_value('php_path')
        self._php_path = shutil.which(php_path)
        if self._php_path is None:
            self.logger.error(f'php_path: {php_path} not found or not executable, plugin not loaded')
            self._init_complete = False

    def run(self) -> None:
        """Start the web server."""
        if self.alive:
            return

        try:
            server = self._create_server()
            server.start()
        except OSError as e:
            self.logger.error(f'web server for smartVISU could not be started: {e}')
            return

        self._server = server
        self.alive = True
        scheme = 'https' if server.ssl_adapter else 'http'
        self.logger.info(f'serving {self._smartvisu_path} on {scheme}://{self._ip}:{server.bind_addr[1]}/')

    def stop(self) -> None:
        """Stop the web server and end running PHP scripts."""
        self.alive = False
        if self._server:
            self._server.stop()
            self._server = None

    def _create_server(self) -> SmartVisuServer:
        """
        Create the web server for the configured port, or for the TLS port if TLS is enabled and usable.

        :return: server, not started
        """
        app = SmartVisuApp(self._smartvisu_path, self._php_path)
        if self._use_tls:
            try:
                return SmartVisuServer(app, self._ip, self._tls_port, self._tls_cert, self._tls_key)
            except OSError as e:
                self.logger.error(f'TLS not activated, {self._tls_cert} and {self._tls_key} can not be used: {e}')
        return SmartVisuServer(app, self._ip, self._port)
