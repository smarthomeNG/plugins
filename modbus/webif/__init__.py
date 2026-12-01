#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2020-     <AUTHOR>                                   <EMAIL>
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Sample plugin for new plugins to run with SmartHomeNG version 1.5 and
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

import datetime
import functools
import hmac
import secrets
import time
import os

from lib.item import Items
from lib.model.smartplugin import SmartPluginWebIf

from .. import sunspec_export


# --- Webinterface of the plugin ---

import cherrypy
import csv
from jinja2 import Environment, FileSystemLoader


class WebInterface(SmartPluginWebIf):
    _export_outcome: sunspec_export.ExportResult | str | None = None
    """Result or error text of the last export, shown on the next page."""

    def __init__(self, webif_dir, plugin):
        """
        Initialization of instance of class WebInterface

        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        :type webif_dir: str
        :type plugin: object
        """
        self.logger = plugin.logger
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.items = Items.get_instance()

        self.tplenv = self.init_template_environment()

    @cherrypy.expose
    def index(self, reload=None, sunspec_unit=None):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :param sunspec_unit: unit id to list as SunSpec device before rendering (form of the SunSpec tab)
        :return: contents of the template after beeing rendered
        """
        if sunspec_unit:
            self._scan_sunspec(sunspec_unit)
        listing = self.plugin.sunspec_listing
        exportable = listing is not None and sunspec_export.to_struct(listing.models)[1] > 0
        outcome, self._export_outcome = self._export_outcome, None
        tmpl = self.tplenv.get_template('index.html')
        return tmpl.render(
            p=self.plugin,
            items=sorted(self.items.return_items(), key=lambda k: str.lower(k['_path'])),
            item_count=0,
            csrf_token=self.csrf_token,
            struct_name=sunspec_export.default_name(listing) if exportable else None,
            export_result=outcome if isinstance(outcome, sunspec_export.ExportResult) else None,
            export_error=outcome if isinstance(outcome, str) else None,
        )

    @cherrypy.expose
    def export_sunspec(self, csrf='', name='', writable=None):
        """
        Export the listed SunSpec device as struct ``name`` and redirect to the page showing the outcome.

        :param csrf: the page's form token
        :param writable: set if writable points are to be exported as ``read_write``
        """
        self._check_post(csrf)
        try:
            self._export_outcome = self.plugin.export_sunspec(name, bool(writable))
        except Exception as e:
            self.logger.error(f'SunSpec export as {name!r} failed: {e}')
            self._export_outcome = str(e)
        raise cherrypy.HTTPRedirect('.')

    @functools.cached_property
    def csrf_token(self) -> str:
        """Token the forms of the page carry."""
        return secrets.token_urlsafe(32)

    def _check_post(self, csrf: str) -> None:
        """
        Accept only a POST that carries the page's token, so another web page cannot trigger it.

        :raises cherrypy.HTTPError: 405 for another method, 403 for a wrong token
        """
        if cherrypy.request.method != 'POST':
            raise cherrypy.HTTPError(405)
        if not hmac.compare_digest(str(csrf).encode(), self.csrf_token.encode()):
            raise cherrypy.HTTPError(403, 'invalid form token')

    def _scan_sunspec(self, unit: str) -> None:
        """List the SunSpec device ``unit`` through the plugin; failures are logged."""
        try:
            self.plugin.run_asyncio_coro(self.plugin.scan_sunspec(int(unit)), timeout=60)
        except Exception as e:
            self.logger.error(f'SunSpec scan of unit {unit} failed: {e}')

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """
        Return data to update the webpage

        For the standard update mechanism of the web interface, the dataSet to return the data for is None

        :param dataSet: Dataset for which the data should be returned (standard: None)
        :return: dict with the data needed to update the web page.
        """
        if dataSet is None:
            # get the new data
            pass

        return {}
