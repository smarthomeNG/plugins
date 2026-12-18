#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019 Marc René Frieß                   rene.friess@gmail.com
#########################################################################
#  This file is part of SmartHomeNG.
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
import logging
from dataclasses import dataclass
from typing import Any

import pytz
import requests
from lib.shtime import Shtime
from lib.model.smartplugin import Modules, SmartPlugin, SmartPluginWebIf


_PROVINCE_NAMES = {
    'BW': 'Baden-Württemberg',
    'BY': 'Bayern',
    'BE': 'Berlin',
    'BB': 'Brandenburg',
    'HB': 'Bremen',
    'HH': 'Hamburg',
    'HE': 'Hessen',
    'MV': 'Mecklenburg-Vorpommern',
    'NI': 'Niedersachsen',
    'NW': 'Nordrhein-Westfalen',
    'RP': 'Rheinland-Pfalz',
    'SL': 'Saarland',
    'SN': 'Sachsen',
    'ST': 'Sachsen-Anhalt',
    'SH': 'Schleswig-Holstein',
    'TH': 'Thüringen',
}


@dataclass
class Vacation:
    """A vacation with inclusive start and end datetimes.

    :param start: First day at midnight in the Europe/Berlin timezone.
    :param end: Last day at 23:59:59 in the Europe/Berlin timezone.
    :param year: Year the vacation starts.
    :param province_code: Two-letter German province code.
    :param name: Vacation name.
    :param slug: Vacation identifier.
    """

    start: datetime.datetime
    end: datetime.datetime
    year: int
    province_code: str
    name: str
    slug: str

    @property
    def short_name(self) -> str:
        """Return the vacation name without province or year."""
        return self.name

    @property
    def full_name(self) -> str:
        """Return the vacation name with its German province and year."""
        name = self.short_name
        return f'{name[:1].upper()}{name[1:]} {_PROVINCE_NAMES[self.province_code]} {self.year}'


class Vacations(SmartPlugin):
    """
    Retrieves the German school vacations.
    """

    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = False
    ALLOWED_PROVINCES = list(_PROVINCE_NAMES)

    def __init__(self, sh, *args, **kwargs):
        # Call init code of parent class (SmartPlugin or MqttPlugin)
        super().__init__()

        self._cycle = self.get_parameter_value('cycle')
        shtime = Shtime.get_instance()
        if shtime is None:
            self.logger.error('Cannot initialize vacations plugin: SmartHomeNG time service is unavailable')
            self._init_complete = False
            return
        self.shtime: Shtime = shtime
        self._province_codes = self.ALLOWED_PROVINCES
        self._vacation_list = {}
        self._update_vacations()
        self.init_webinterface()

    def run(self):
        self.alive = True
        self.scheduler_add(__name__, self._update_vacations, prio=5, cycle=self._cycle, offset=2)

    def stop(self):
        """
        Stop method for the plugin
        """
        self.alive = False

    def parse_item(self, item):
        pass

    def parse_logic(self, logic):
        pass

    def update_item(self, item, caller=None, source=None, dest=None):
        pass

    def _update_vacations(self):
        try:
            new_vacations = self._fetch_api_vacations()
        except (requests.RequestException, ValueError, TypeError, KeyError) as e:
            self.logger.error('Failed to retrieve school vacations: %s', str(e).strip() or type(e).__name__)
            return

        vacation_list = {province_code: [] for province_code in self._province_codes}
        for vacation in new_vacations:
            if vacation.province_code not in vacation_list:
                self.logger.error('Unexpected province code "%s" in vacation data', vacation.province_code)
                return
            vacation_list[vacation.province_code].append(vacation)
        self._vacation_list.clear()
        self._vacation_list.update(vacation_list)

    def _fetch_api_vacations(self) -> list[Vacation]:
        """Fetch all available years from Deutsche Schulferien API."""
        base_url = 'https://schulferien-api.de'
        response = requests.get(f'{base_url}/status', timeout=5)
        response.raise_for_status()
        years = response.json()['data']['availableYears']
        if not isinstance(years, list) or not years or any(type(year) is not int for year in years):
            raise ValueError('API returned an invalid list of available years')

        vacations = []
        for year in years:
            response = requests.get(f'{base_url}/api/v2/{year}', timeout=5)
            response.raise_for_status()
            entries = response.json()
            if not isinstance(entries, list):
                raise ValueError(f'Expected a JSON list of vacations for year {year}')
            vacations.extend(self._parse_api_vacation(entry) for entry in entries)
        return vacations

    def _parse_api_vacation(self, entry: dict[str, Any]) -> Vacation:
        """Convert an API vacation entry to the attributes used by this plugin."""
        start = datetime.datetime.fromisoformat(entry['start'].replace('Z', '+00:00')).date()
        end = datetime.datetime.fromisoformat(entry['end'].replace('Z', '+00:00')).date()
        if end < start:
            raise ValueError('Vacation end date is before its start date')
        timezone = pytz.timezone('Europe/Berlin')
        return Vacation(
            start=timezone.localize(datetime.datetime.combine(start, datetime.time.min)),
            end=timezone.localize(datetime.datetime.combine(end, datetime.time(23, 59, 59))),
            year=int(entry['year']),
            province_code=str(entry['stateCode']),
            name=str(entry.get('name', 'none')),
            slug=str(entry.get('slug', 'none')),
        )

    def get_vacation_list(self):
        return self._vacation_list

    def get_province_codes(self):
        return self._province_codes

    def get_vacation(self, date_str=None, province=None):
        if province is None:
            config = self.shtime.config
            location = config.get('location') if isinstance(config, dict) else None
            if not isinstance(location, dict):
                self.logger.error('No location configured in etc/holidays.yaml')
                return
            country = location.get('country')
            if not isinstance(country, str) or country.lower() not in ['de', 'germany']:
                self.logger.error('The SmartHomeNG country "%s" not supported by vacations plugin', country)
                return
            province = location.get('province')
            if province is None:
                self.logger.error(
                    'No province configured in etc/holidays.yaml. Please set country to DE and province value to one of '
                    'those supported by this plugin: BW, BY, BE, BB, HB, HH, HE, MV, NI, NW, RP, SL, SN, ST, SH, TH '
                )
                return
            elif province not in self._province_codes:
                self.logger.error(
                    'Province %s is not available in this plugin. Please ensure you are using one of the following provinces: '
                    'BW, BY, BE, BB, HB, HH, HE, MV, NI, NW, RP, SL, SN, ST, SH, TH. Not specifying the parameter will use '
                    'the province configuration of your SmartHomeNG instance in etc/holidays.yaml.',
                    province,
                )
                return

        if date_str is not None:
            date = self.shtime.datetime_transform(date_str)
        else:
            date = self.shtime.now()

        vacation_list = self.get_vacation_list()
        if vacation_list is None:
            self._update_vacations()
            vacation_list = self.get_vacation_list()

        if vacation_list is not None:
            if province in vacation_list:
                for v in vacation_list[province]:
                    if v.start <= date <= v.end:
                        return v
        return None

    def is_vacation(self, date_str=None, province=None):
        v = self.get_vacation(date_str, province)
        if v is not None:
            return True
        else:
            return False

    def get_vacation_name(self, date_str=None, province=None):
        v = self.get_vacation(date_str, province)
        if v is not None:
            return v.short_name.capitalize()
        else:
            return ''

    def init_webinterface(self):
        """
        Initialize the web interface for this plugin

        This method is only needed if the plugin is implementing a web interface
        """
        modules = Modules.get_instance()
        self.mod_http = modules.get_module('http') if modules is not None else None
        if self.mod_http is None:
            self.logger.error("Plugin '{}': Not initializing the web interface".format(self.get_shortname()))
            return False

        # set application configuration for cherrypy
        webif_dir = self.path_join(self.get_plugin_dir(), 'webif')
        config = {
            '/': {'tools.staticdir.root': webif_dir},
            '/static': {'tools.staticdir.on': True, 'tools.staticdir.dir': 'static'},
        }

        # Register the web interface as a cherrypy app
        self.mod_http.register_webif(
            WebInterface(webif_dir, self),
            self.get_shortname(),
            config,
            self.get_classname(),
            self.get_instance_name(),
            description='',
        )

        return True


# ------------------------------------------
#    Webinterface of the plugin
# ------------------------------------------

import cherrypy
import json
from jinja2 import Environment, FileSystemLoader


class WebInterface(SmartPluginWebIf):
    def __init__(self, webif_dir, plugin):
        """
        Initialization of instance of class WebInterface

        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        :type webif_dir: str
        :type plugin: object
        """
        self.logger = logging.getLogger(__name__)
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment()

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :return: contents of the template after beeing rendered
        """
        tmpl = self.tplenv.get_template('index.html')
        return tmpl.render(
            plugin_shortname=self.plugin.get_shortname(),
            plugin_version=self.plugin.get_version(),
            interface=None,
            plugin_info=self.plugin.get_info(),
            tabcount=2,
            p=self.plugin,
        )
