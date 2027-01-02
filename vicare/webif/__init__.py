#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2023-     Alexander Schwithal
#  Copyright 2026-     Michael Wenzel               wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This file implements the web interface for the ViCare plugin.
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

from ..auth import ViCareError
from ..features import Device, is_usable

TIME_FORMAT = '%d.%m.%Y %H:%M:%S'
# longer texts would push the columns out of the table
MAX_LENGTH = 100


def _as_text(value) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _shorten(text: str) -> str:
    return text if len(text) <= MAX_LENGTH else f'{text[:MAX_LENGTH]}…'


def _get_property(path: list | None) -> str:
    """Return a path in the notation of vicare_property."""
    if not path:
        return ''
    if len(path) > 1 and str(path[1]).lower() == 'value':
        return '.'.join(str(part) for part in [path[0], *path[2:]])
    return _as_text(path)


def _get_command(path: list | None) -> str:
    """Return the name of a command and its parameter in the notation of vicare_command."""
    return '.'.join(str(part) for part in path or [] if str(part).lower() != 'params')


def _describe(spec: dict) -> str:
    """Return type and limits of a parameter."""
    parts = [str(spec.get('type', ''))]
    parts += [f'{key}: {_as_text(value)}' for key, value in (spec.get('constraints') or {}).items()]
    return ', '.join(parts)


class WebInterface(SmartPluginWebIf):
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
        self.login_error = ''
        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))

    @cherrypy.expose
    def index(self, reload=None, action=None, code=None, **kwargs):
        """
        Build index.html for cherrypy

        If this page is the redirect url of the login, it gets the code directly.

        :param action: 'start' starts a login
        :param code: result of the login
        :return: contents of the template after being rendered
        """
        if action == 'start' or code is not None:
            self.login_error = ''
            if code is None:
                self.plugin.auth.create_auth_url()
            else:
                self._login(code)
            # a reload of the page must not repeat the action
            raise cherrypy.HTTPRedirect(cherrypy.url(qs=''))

        items = self.get_items()
        return self.tplenv.get_template('index.html').render(
            p=self.plugin,
            webif_pagelength=self.plugin.get_parameter_value('webif_pagelength'),
            items=items,
            item_count=len(items),
            values=self.get_values(),
            commands=self.get_commands(),
            devices=self.get_devices(),
            login_error=self.login_error,
        )

    def _login(self, code: str) -> None:
        try:
            self.plugin.login(code)
        except ViCareError as e:
            self.login_error = str(e)
            self.logger.warning(f'Login failed: {e}')

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """
        Return data to update the webpage

        :param dataSet: Dataset for which the data should be returned (standard: None)
        :return: JSON with the texts of the cells by table and id
        """
        cells = {'maintable': {}, 'valuetable': {}}
        for item in self.get_items():
            for column in ('value', 'last_update', 'last_change'):
                cells['maintable'][f'{item["path"]}_{column}'] = item[column]
        for row in self.get_values():
            cells['valuetable'][row['id']] = row['value']
        return json.dumps(
            {'online': _as_text(self.plugin.online), 'requests': str(self.plugin.api.request_count), 'cells': cells}
        )

    def get_items(self) -> list[dict]:
        """Return the rows of the item table."""
        rows = []
        for item in self.plugin.get_item_list():
            config = self.plugin.get_item_config(item)
            if not config:  # pause item
                continue
            prop = item.property
            rows.append(
                {
                    'path': prop.path,
                    'type': prop.type,
                    # version 1 allows different features for reading and sending
                    'key': ' / '.join(dict.fromkeys(config[name] for name in ('key', 'tx_key') if name in config)),
                    'property': _get_property(config.get('path')),
                    'command': _get_command(config.get('tx_path')),
                    'device': config['device_id'] or '',
                    'value': _as_text(prop.value),
                    'last_update': prop.last_update.strftime(TIME_FORMAT),
                    'last_change': prop.last_change.strftime(TIME_FORMAT),
                }
            )
        return rows

    def _get_features(self) -> list[tuple[Device, dict]]:
        return [
            (device, feature)
            for device in self.plugin.devices
            for _, feature in sorted(device.features.items())
            if is_usable(feature)
        ]

    def get_values(self) -> list[dict]:
        """Return the values of all features with the attributes to read them."""
        rows = []
        for device, feature in self._get_features():
            for name, prop in (feature.get('properties') or {}).items():
                rows.append(
                    {
                        'id': f'value_{device.gateway}_{device.id}_{feature["feature"]}_{name}',
                        'device': device.id,
                        'key': feature['feature'],
                        'property': name,
                        'value': _shorten(_as_text(prop.get('value'))),
                        'unit': prop.get('unit', ''),
                    }
                )
        return rows

    def get_commands(self) -> list[dict]:
        """Return all commands with the attributes to send them."""
        rows = []
        for device, feature in self._get_features():
            for name, command in (feature.get('commands') or {}).items():
                rows.extend(self._command_rows(device.id, feature['feature'], name, command))
        return rows

    @staticmethod
    def _command_rows(device_id: str, key: str, name: str, command: dict) -> list[dict]:
        """Return one row for each parameter of a command."""
        params = command.get('params') or {}
        return [
            {
                'device': device_id,
                'key': key,
                # the only parameter does not have to be named
                'command': f'{name}.{param}' if len(params) > 1 else name,
                'allowed': _shorten(_describe(spec)) if param else '',
                'executable': _as_text(command.get('isExecutable', True)),
            }
            for param, spec in params.items() or [(None, {})]
        ]

    def get_devices(self) -> list[dict]:
        """Return the devices with their information."""
        return [
            {
                'gateway': device.gateway,
                'id': device.id,
                'type': device.type,
                'model': device.info.get('modelId', ''),
                'status': device.info.get('status', ''),
                'count': len(device.features),
            }
            for device in self.plugin.devices
            if device.id
        ]
