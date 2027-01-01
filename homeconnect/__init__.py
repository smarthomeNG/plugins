#!/usr/bin/env python3
#
#########################################################################
#  Copyright 2017-2021 Marc René Frieß            rene.friess(a)gmail.com
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  onewire plugin to run with SmartHomeNG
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

import cherrypy
import datetime
from lib.model.smartplugin import SmartPlugin
from lib.shtime import Shtime
from .webif import WebInterface
from .api import HomeConnect
import json
import os
import threading
import time
from requests.exceptions import RequestException
from .api import HomeConnectError


class SHNGHomeConnect(SmartPlugin):
    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh):
        super().__init__()
        self.shtime = Shtime.get_instance()
        self._client_id = self.get_parameter_value('client_id')
        self._client_secret = self.get_parameter_value('client_secret')
        self._cycle = self.get_parameter_value('cycle')
        self._simulate = self.get_parameter_value('simulate')
        self._redirect_uri = self.get_parameter_value('redirect_uri')
        self._token = None
        self._poll_lock = threading.Lock()
        self._run_generation = 0

        if not self.init_webinterface(WebInterface):
            self._init_complete = False
        else:
            self._hc = HomeConnect(
                self._client_id,
                self._client_secret,
                self.get_redirect_uri(),
                simulate=self._simulate,
                token_cache=os.path.join(self.get_plugin_dir(), 'homeconnect_oauth_token.json'),
                token_listener=self.set_token,
            )
            self._token = self.get_hc().token_load()
            self.logger.debug('Token loaded: %s' % self._token)
            if self._token:
                if not self.get_hc().token_expired(self._token):
                    self._init_appliance_listeners()

    def run(self):
        self._run_generation += 1
        self.alive = True
        self.scheduler_add('poll_data', self._update_loop, cycle=self._cycle)

    def stop(self):
        self.alive = False
        self._run_generation += 1
        self.scheduler_remove('poll_data')

    def _update_loop(self):
        """
        Starts the update loop for all known items.
        """
        self.logger.debug('Starting update loop')

        if not self.alive:
            return

        self._update()

    def _update(self):
        """Poll configured appliances and update their items."""
        if not self.alive or not self._token or not self._poll_lock.acquire(blocking=False):
            return
        try:
            generation = self._run_generation
            if self.get_hc().token_expired(self._token):
                return
            items = []
            for item in self.get_item_list():
                try:
                    items.append((item, self.get_item_config(item)))
                except KeyError:
                    continue
            if not items:
                return
            try:
                appliances = self.get_hc().get_appliances()
            except (HomeConnectError, RequestException, ValueError, KeyError) as error:
                self.logger.warning('Could not retrieve Home Connect appliances: %s', error)
                return
            if not self.alive or generation != self._run_generation:
                return
            missing_ids = {config['ha_id'] for _, config in items} - {appliance.haId for appliance in appliances}
            for ha_id in missing_ids:
                self.logger.warning('No Home Connect appliance matches configured ha_id %s', ha_id)
            for appliance in appliances:
                if not self.alive or generation != self._run_generation:
                    return
                appliance_items = [(item, config) for item, config in items if config['ha_id'] == appliance.haId]
                if not appliance_items:
                    continue
                values = {'status': appliance.connected}
                if appliance.connected:
                    types = {config['data_type'] for _, config in appliance_items}
                    self._read_appliance_values(appliance, types, values, generation)
                for item, config in appliance_items:
                    if not self.alive or generation != self._run_generation:
                        return
                    data_type = config['data_type']
                    if data_type in values and item in self.get_item_list():
                        item(values[data_type], self.get_fullname())
        finally:
            self._poll_lock.release()

    def _read_appliance_values(self, appliance, types: set[str], values: dict, generation: int) -> None:
        status_types = {'statuses', 'operation_state', 'door_state'}
        if types & status_types:
            try:
                statuses = appliance.get_status()
            except (HomeConnectError, RequestException, ValueError, KeyError) as error:
                self.logger.warning('Could not retrieve appliance status: %s', error)
            else:
                if not self.alive or generation != self._run_generation:
                    return
                if statuses:
                    values['statuses'] = {
                        key: entry['value']
                        for key, entry in statuses.items()
                        if isinstance(entry, dict) and 'value' in entry
                    }
                    for data_type, key in (
                        ('operation_state', 'BSH.Common.Status.OperationState'),
                        ('door_state', 'BSH.Common.Status.DoorState'),
                    ):
                        if key in values['statuses']:
                            values[data_type] = values['statuses'][key]

        if self.alive and generation == self._run_generation and 'available_programs' in types:
            try:
                response = appliance.get('/programs/available')
                programs = response.get('programs')
                if not isinstance(programs, list) or not all(
                    isinstance(program, dict) and isinstance(program.get('key'), str) for program in programs
                ):
                    raise ValueError('Invalid available programs response')
            except (HomeConnectError, RequestException, ValueError, KeyError) as error:
                self.logger.warning('Could not retrieve available programs: %s', error)
            else:
                if self.alive and generation == self._run_generation:
                    values['available_programs'] = [program['key'] for program in programs]

        for prefix, getter in (
            ('active', appliance.get_programs_active),
            ('selected', appliance.get_programs_selected),
        ):
            program_types = {f'{prefix}_program', f'{prefix}_options'}
            if prefix == 'active':
                program_types.update({'remaining_program_time', 'program_progress'})
            if not self.alive or generation != self._run_generation:
                return
            if not types & program_types:
                continue
            try:
                program = getter()
            except HomeConnectError as error:
                details = error.args[0] if error.args else None
                if (
                    prefix == 'active'
                    and isinstance(details, dict)
                    and details.get('key') == 'SDK.Error.NoProgramActive'
                ):
                    values['active_program'] = ''
                else:
                    self.logger.warning('Could not retrieve %s program: %s', prefix, error)
                continue
            except (RequestException, ValueError, KeyError) as error:
                self.logger.warning('Could not retrieve %s program: %s', prefix, error)
                continue
            if not self.alive or generation != self._run_generation:
                return
            if not isinstance(program, dict) or not isinstance(program.get('key'), str):
                self.logger.warning('Invalid %s program response', prefix)
                continue
            values[f'{prefix}_program'] = program['key']
            if isinstance(program.get('options'), list):
                options = {
                    option['key']: option['value']
                    for option in program['options']
                    if isinstance(option, dict) and 'key' in option and 'value' in option
                }
                values[f'{prefix}_options'] = options
                if prefix == 'active':
                    for data_type, key in (
                        ('remaining_program_time', 'BSH.Common.Option.RemainingProgramTime'),
                        ('program_progress', 'BSH.Common.Option.ProgramProgress'),
                    ):
                        if key in options:
                            values[data_type] = options[key]

    def _update_listener(self):
        pass

    def _init_appliance_listeners(self):
        if self._token and not self.get_hc().token_expired(self._token):
            try:
                for appliance in self.get_hc().get_appliances():
                    appliance.listen_events(self._update_listener)
            except Exception as e:
                self.logger.error('An exception occurred in _update %s' % e)

    def parse_item(self, item):
        """
        Default plugin parse_item method. Is called when the plugin is initialized. Selects each item corresponding to
        the Nokia Health identifier and adds it to an internal array

        :param item: The item to process.
        """
        if not self.has_iattr(item.conf, 'homeconnect_data_type'):
            return
        data_type = self.get_iattr_value(item.conf, 'homeconnect_data_type')
        ancestor = item
        while ancestor is not None and hasattr(ancestor, 'conf') and not self.has_iattr(ancestor.conf, 'ha_id'):
            parent = getattr(ancestor, 'return_parent', None)
            ancestor = parent() if parent is not None else None
        if ancestor is None or not hasattr(ancestor, 'conf') or not self.get_iattr_value(ancestor.conf, 'ha_id'):
            self.logger.warning('No ha_id configured for item %s', item.property.path)
            return
        ha_id = self.get_iattr_value(ancestor.conf, 'ha_id')
        self.add_item(item, config_data_dict={'ha_id': ha_id, 'data_type': data_type})

    def get_items(self):
        return {
            f'{self.get_item_config(item)["ha_id"]}_{self.get_item_config(item)["data_type"]}': item
            for item in self.get_item_list()
        }

    def get_item(self, key):
        return self.get_items()[key]

    def get_client_id(self):
        return self._client_id

    def get_token(self):
        return self._token

    def get_programs_available(self, ha_id):
        for appliance in self.get_hc().get_appliances():
            if appliance.haId == ha_id:
                return appliance.get_programs_available()

    def get_programs_active(self, ha_id):
        for appliance in self.get_hc().get_appliances():
            if appliance.haId == ha_id:
                try:
                    return appliance.get_programs_active()
                except Exception as e:
                    self.logger.debug('An exception occurred: %s' % str(e))
                    return ''

    def get_programs_selected(self, ha_id):
        for appliance in self.get_hc().get_appliances():
            if appliance.haId == ha_id:
                return appliance.get_programs_selected()

    def get_program_options(self, ha_id, program_key):
        for appliance in self.get_hc().get_appliances():
            if appliance.haId == ha_id:
                try:
                    return appliance.get_program_options(program_key)
                except Exception as e:
                    self.logger.debug('An exception occurred: %s' % str(e))
                    return ''

    def start_program(self, ha_id, program_key, options=None):
        """Start an appliance program with optional Home Connect options.

        :param ha_id: Appliance identifier.
        :param program_key: Home Connect program key.
        :param options: Optional list of option dictionaries.
        :return: API response dictionary, empty string on request failure, or None if the appliance is unknown.
        """
        for appliance in self.get_hc().get_appliances():
            if appliance.haId == ha_id:
                try:
                    return appliance.start_program(program_key, options)
                except (HomeConnectError, RequestException, ValueError, KeyError) as error:
                    self.logger.warning('Could not start program %s on appliance %s: %s', program_key, ha_id, error)
                    return ''
        self.logger.warning('No Home Connect appliance matches ha_id %s', ha_id)

    def stop_program(self, ha_id, program_key, options=None):
        for appliance in self.get_hc().get_appliances():
            if appliance.haId == ha_id:
                try:
                    return appliance.stop_program()
                except (HomeConnectError, RequestException, ValueError, KeyError) as error:
                    self.logger.warning('Could not stop program on appliance %s: %s', ha_id, error)
                    return ''
        self.logger.warning('No Home Connect appliance matches ha_id %s', ha_id)

    def set_token(self, new_token):
        self.logger.debug('Updating token: %s' % new_token)
        self._token = new_token

    def get_client_secret(self):
        return self._client_secret

    def get_hc(self):
        return self._hc

    def get_redirect_uri(self):
        return self._redirect_uri
