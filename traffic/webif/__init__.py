#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-      Michael Wenzel              wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.    https://github.com/smarthomeNG//
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#########################################################################
"""Web interface of the traffic plugin: routes with their last result and a test query of any route."""

import json
from typing import Any

import cherrypy

from lib.model.smartplugin import SmartPluginWebIf


class WebInterface(SmartPluginWebIf):
    """Thin cherrypy layer over Traffic.status(), Traffic.request_update() and Traffic.query()."""

    def __init__(self, webif_dir: str, plugin: Any) -> None:
        """
        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        """
        self.logger = plugin.logger
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))

    @cherrypy.expose
    def index(self, reload: str | None = None) -> str:
        """Render index.html."""
        return self.tplenv.get_template('index.html').render(p=self.plugin)

    @cherrypy.expose
    def get_data_html(self, dataSet: str | None = None) -> str:
        """Return the routes with their last result as JSON."""
        return json.dumps(self.plugin.status(), default=str)

    @cherrypy.expose
    def update(self, route: str = '') -> bytes:
        """Query the route defined at the item *route* in the background."""
        cherrypy.response.headers['Content-Type'] = 'application/json'
        return json.dumps({'queued': self.plugin.request_update(route)}).encode()

    @cherrypy.expose
    def query(self, origin: str = '', destination: str = '', mode: str = 'drive') -> bytes:
        """Query any route and return the result as JSON."""
        cherrypy.response.headers['Content-Type'] = 'application/json'
        answer: dict[str, Any] = self.plugin.query(origin, destination, mode)
        return json.dumps(answer, default=str).encode()
