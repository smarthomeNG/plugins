#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-      Michael Wenzel
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This file implements the web interface for the Open-Meteo plugin.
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

import json
import time

import cherrypy

from lib.item import Items
from lib.model.smartplugin import SmartPluginWebIf


class WebInterface(SmartPluginWebIf):
    """
    Webinterface for the Open-Meteo plugin
    """

    def __init__(self, webif_dir, plugin):
        """
        Initialization of the web interface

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

    def _get_items(self):
        """
        Get all items of the plugin

        :return: list of items
        """
        item_list = []
        for item in self.plugin.get_item_list():
            if item is self.plugin._pause_item:
                continue
            item_list.append(item)
        return sorted(item_list, key=lambda k: str.lower(k['_path']))

    def _get_last_fetch(self):
        """
        Get the time of the last successful data fetch

        :return: formatted timestamp or '-'
        """
        ts = self.plugin.last_fetch_ts
        return time.strftime('%d.%m.%Y %H:%M:%S', time.localtime(ts)) if ts else '-'

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy

        :return: contents of the template after being rendered
        """
        tmpl = self.tplenv.get_template('index.html')
        pagelength = self.plugin.get_parameter_value('webif_pagelength')

        items = self._get_items()

        return tmpl.render(
            plugin_shortname=self.plugin.get_shortname(),
            plugin_version=self.plugin.get_version(),
            plugin_info=self.plugin.get_info(),
            p=self.plugin,
            items=items,
            item_count=len(items),
            last_fetch=self._get_last_fetch(),
            webif_pagelength=pagelength,
        )

    @staticmethod
    def _item_data(item):
        """Return value and times of an item for the auto-update of the web page."""
        prop = item.property
        val = prop.value
        data = {'value': json.dumps(val) if isinstance(val, (dict, list)) else val}
        for name in ('last_update', 'last_change'):
            time = getattr(prop, name)
            data[name] = time.strftime('%d.%m.%Y %H:%M:%S') if time else '-'
        return data

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """
        Return data to update the webpage via SHNG auto-refresh.

        :param dataSet: Dataset for which the data should be returned
        :return: JSON string with the data needed to update the web page.
        """
        if dataSet == 'items_info':
            data = {
                '_status': 'alive' if self.plugin.alive else 'stopped',
                '_last_fetch': self._get_last_fetch(),
                'items': {},
            }

            for item in self._get_items():
                data['items'][item.property.path] = self._item_data(item)

            try:
                return json.dumps(data)
            except Exception as e:
                self.logger.error(f'get_data_html devices_info exception: {e}')

        return {}

    @cherrypy.expose
    def force_update(self):
        """
        Trigger an immediate data refresh from the web UI.
        """
        if self.plugin.alive:
            self.plugin.force_update()
        return json.dumps({})
