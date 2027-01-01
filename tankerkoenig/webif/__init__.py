#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2016 René Frieß                      rene.friess(a)gmail.com
#  Copyright 2022 Michael Wenzel                  wenzel_michael(a)web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Web interface of the tankerkoenig plugin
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

import cherrypy

from lib.model.smartplugin import SmartPluginWebIf

TIME_FORMAT = '%d.%m.%Y %H:%M:%S'


class WebInterface(SmartPluginWebIf):
    """Web interface of the plugin: items, petrol stations and the start of an update."""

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

        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))

    def _get_items(self) -> list[dict]:
        """
        Collect the items with data of a petrol station

        :return: one dict per item, sorted by path
        """
        rows = []
        for item in self.plugin.get_item_list():
            station_id = self.plugin.get_item_mapping(item)
            if not station_id:
                continue
            prop = item.property
            rows.append(
                {
                    'path': prop.path,
                    'station_id': station_id,
                    'attr': self.plugin.get_iattr_value(item.conf, 'tankerkoenig_attr'),
                    'value': str(prop.value),
                    'last_update': prop.last_update.strftime(TIME_FORMAT),
                    'last_change': prop.last_change.strftime(TIME_FORMAT),
                }
            )
        return sorted(rows, key=lambda row: row['path'].lower())

    def _get_stations(self) -> list[dict]:
        """
        Collect the petrol stations used by items

        :return: one dict per station; missing values are '-'
        """
        rows = []
        for station_id in self.plugin.station_ids:
            details = self.plugin.station_details.get(station_id, {})
            prices = self.plugin.station_prices.get(station_id, {})
            if details.get('wholeDay'):
                opening_times = self.translate('durchgehend')
            else:
                opening_times = '\n'.join(
                    f'{entry["text"]}: {entry["start"][:5]} - {entry["end"][:5]}'
                    for entry in details.get('openingTimes') or []
                )
            row = {
                'id': station_id,
                'name': details.get('name'),
                'brand': details.get('brand'),
                'address': details.get('address'),
                'opening_times': opening_times,
                'status': self._status_text(prices.get('status')),
            }
            row |= {fuel: prices.get(fuel) for fuel in ('e5', 'e10', 'diesel')}
            rows.append({key: value or '-' for key, value in row.items()})
        return rows

    def _status_text(self, status: str | None) -> str | None:
        """
        Translate the status of a petrol station

        :param status: status from the API
        :return: text for the web page
        """
        texts = {'open': 'geöffnet', 'closed': 'geschlossen', 'no prices': 'keine Preise'}
        return self.translate(texts[status]) if status in texts else status

    def _get_last_price_update(self) -> str:
        """
        Get the time of the last price update

        :return: formatted time or '-'
        """
        last = self.plugin.last_price_update
        return last.strftime(TIME_FORMAT) if last else '-'

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy

        :return: contents of the template after being rendered
        """
        items = self._get_items()
        stations = self._get_stations()
        return self.tplenv.get_template('index.html').render(
            p=self.plugin,
            webif_pagelength=self.plugin.get_parameter_value('webif_pagelength') or 0,
            items=items,
            item_count=len(items),
            stations=stations,
            station_count=len(stations),
            last_price_update=self._get_last_price_update(),
        )

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """
        Return data to update the webpage

        :param dataSet: Dataset for which the data should be returned (standard: None)
        :return: JSON with the data needed to update the web page
        """
        if dataSet is not None:
            return json.dumps({})
        data = {
            'items': self._get_items(),
            'stations': self._get_stations(),
            'last_price_update': self._get_last_price_update(),
        }
        return json.dumps(data)

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    def update_prices(self):
        """
        Start an update of the prices

        :return: JSON telling whether the update has been started
        """
        if self.plugin.alive:
            self.plugin.trigger_price_update()
        return json.dumps({'started': self.plugin.alive})
