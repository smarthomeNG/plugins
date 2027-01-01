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
#  Plugin to connect to the Viessmann ViCare backend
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
import difflib
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests

from lib.model.smartplugin import SmartPlugin

from .api import DAY, REQUESTS_PER_DAY, NotFound, ViCareApi
from .auth import LoginRequired, ViCareAuth, ViCareError
from .features import (
    CommandError,
    Device,
    build_command,
    build_devices,
    find_value,
    get_default_path,
    get_property_path,
    is_usable,
)
from .webif import WebInterface

FEATURE = 'feature'
DEVICE = 'device'
ONLINE = 'online'
SERIAL = 'serial'

# values of vicare_rx_key which are no features
SPECIAL_KEYS = {'onlinestatus': ONLINE, 'apionlinestatus': ONLINE, 'boilerserial': SERIAL}
# is replaced by vicare_number in vicare_feature
NUMBER = '{n}'
# shortest time in seconds the backend gets to take over a command before it is read
MIN_READ_DELAY = 2
# value of vicare_property for items which only send
NO_PROPERTY = 'none'
# attributes which are not used together with vicare_feature, most of them are the notation of version 1
OTHER_ATTRIBUTES = ('vicare_rx_key', 'vicare_path', 'vicare_tx_key', 'vicare_tx_path', 'vicare_device_data')
# features with the serial number for devices without boilerSerial
SERIAL_FEATURES = ('heating.boiler.serial', 'device.serial')

# more items without a value are reported in one message, e.g. if a struct contains features of other devices
MAX_WARNINGS = 5

# short failures of the backend are normal, only report longer ones
FAILURES_BEFORE_WARNING = 3


class Vicare(SmartPlugin):
    """
    Reads Viessmann devices from the ViCare backend and sends commands to them.
    """

    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh, **kwargs):
        """
        Initializes the plugin.
        """
        super().__init__()

        self.cycle = self.get_parameter_value('cycle')
        self.online = False
        self.devices: list[Device] = []

        # installation id and additional information about the devices by serial number of the gateway
        self._gateways: dict[str, tuple[str, dict[str, dict[str, Any]]]] = {}
        self._poll_lock = threading.Lock()
        self._failures = 0
        self._login_reported = False
        # last reported problem by path of the item
        self._problems: dict[str, str] = {}
        # time of the read after the last command, only used by the thread which sends
        self._read_at: datetime.datetime | None = None
        # sends the commands one after the other, exists while the plugin is running
        self._sender: ThreadPoolExecutor | None = None

        self._session = requests.Session()
        self.auth = ViCareAuth(
            self._session,
            self.get_parameter_value('clientID'),
            self.get_parameter_value('redirectUrl'),
            Path(self.get_sh().get_vardir()) / 'plugin_data' / self.get_fullname() / 'tokens.json',
            self.logger,
            self.get_parameter_value('refreshToken') or '',
        )
        self.api = ViCareApi(self._session, self.auth)

        self.init_webinterface(WebInterface)

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.dbghigh(self.translate("Methode '{method}' aufgerufen", {'method': 'run()'}))
        self._sender = ThreadPoolExecutor(1, thread_name_prefix=f'plugins.{self.get_fullname()}.commands')
        self.alive = True
        # the backend may be slow or missing, so do not wait for it here
        self.scheduler_add('poll', self.poll, cycle=self.cycle, offset=0)

    def stop(self):
        """
        Stop method for the plugin
        """
        self.logger.dbghigh(self.translate("Methode '{method}' aufgerufen", {'method': 'stop()'}))
        self.alive = False
        self.scheduler_remove_all()
        if self._sender is not None:
            # waits for a command being sent, commands still waiting are reported and dropped
            self._sender.shutdown()
            self._sender = None
        self._session.close()
        self._set_online(False)

    # ------------------------------------------
    #    Items
    # ------------------------------------------

    def parse_item(self, item):
        """
        Register an item which has one of the attributes of the plugin.

        :param item: The item to process.
        :return: update_item for items which send commands
        """
        if self._get_attribute(item, 'vicare_feature'):
            config = self._parse_feature(item)
        else:
            is_info = self._get_attribute(item, 'vicare_device_data')
            config = self._parse_device_data(item) if is_info else self._parse_old_source(item)
            config.update(self._parse_old_command(item))
        if not config:
            return None
        config['device_id'] = self._get_attribute(item, 'vicare_device_id') or None
        is_command = 'tx_key' in config
        config['read_after_write'] = self._get_attribute(item, 'vicare_read_after_write') or 0
        self.add_item(item, config_data_dict=config, mapping=config.get('source'), updating=is_command)
        return self.update_item if is_command else None

    def unparse_item(self, item) -> None:
        """
        Forget the reported problem of a removed item.

        :param item: The item which is removed.
        """
        self._problems.pop(item.property.path, None)

    def rename_item(self, item, old_path, new_path) -> bool:
        """
        Keep the reported problem of a renamed item.

        :param item: The renamed item.
        :param old_path: The path before renaming.
        :param new_path: The path after renaming.
        :return: True
        """
        if old_path in self._problems:
            self._problems[new_path] = self._problems.pop(old_path)
        return super().rename_item(item, old_path, new_path)

    def _get_attribute(self, item, name: str) -> Any:
        return self.get_iattr_value(item.conf, name) if self.has_iattr(item.conf, name) else None

    def _parse_device_data(self, item) -> dict[str, Any]:
        """Return the configuration of an item with information about a device."""
        if not self._get_attribute(item, 'vicare_device_id'):
            self.logger.warning(f'{item.property.path}: vicare_device_data needs vicare_device_id')
            return {}
        return {'source': DEVICE, 'key': self._get_attribute(item, 'vicare_device_data')}

    def _parse_feature(self, item) -> dict[str, Any]:
        """Return the configuration of an item with vicare_feature."""
        path = item.property.path
        ignored = [name for name in OTHER_ATTRIBUTES if self._get_attribute(item, name)]
        if ignored:
            self.logger.warning(f'{path}: vicare_feature is used, {", ".join(ignored)} ignored')

        key = self._get_attribute(item, 'vicare_feature')
        if NUMBER in key:
            number = self._get_attribute(item, 'vicare_number')
            if number is None:
                self.logger.warning(f'{path}: {NUMBER} in vicare_feature needs vicare_number')
                return {}
            key = key.replace(NUMBER, str(number))
        if key.lower() in SPECIAL_KEYS:
            return {'source': SPECIAL_KEYS[key.lower()], 'key': key}

        config = {}
        name = self._get_attribute(item, 'vicare_property')
        if name != NO_PROPERTY:
            # without a name the property is chosen when the feature is known
            config = {'source': FEATURE, 'key': key, 'path': get_property_path(name) if name else None}
        command = self._get_attribute(item, 'vicare_command')
        if command:
            config.update({'tx_key': key, 'tx_path': command.split('.')})
        if not config:
            self.logger.warning(f'{path}: vicare_property {NO_PROPERTY} needs vicare_command')
        return config

    def _parse_old_source(self, item) -> dict[str, Any]:
        """Return the configuration of an item which gets values, in the notation of version 1."""
        path = item.property.path
        key = self._get_attribute(item, 'vicare_rx_key')
        if not key:
            return {}
        if key.lower() in SPECIAL_KEYS:
            return {'source': SPECIAL_KEYS[key.lower()], 'key': key}
        value_path = self._get_attribute(item, 'vicare_path')
        if not value_path:
            self.logger.warning(f'{path}: vicare_rx_key needs vicare_path')
            return {}
        return {'source': FEATURE, 'key': key, 'path': value_path}

    def _parse_old_command(self, item) -> dict[str, Any]:
        """Return the configuration of an item which sends commands, in the notation of version 1."""
        key = self._get_attribute(item, 'vicare_tx_key')
        if not key:
            return {}
        command_path = self._get_attribute(item, 'vicare_tx_path')
        if not command_path:
            self.logger.warning(f'{item.property.path}: vicare_tx_key needs vicare_tx_path')
            return {}
        return {'tx_key': key, 'tx_path': command_path}

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Send the command of an item which was changed outside of the plugin.

        The backend may need several seconds, so the caller does not wait for it.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """
        sender = self._sender
        if not self.alive or sender is None or caller == self.get_fullname():
            return
        path = item.property.path
        try:
            sender.submit(self._send_command, item, self.get_item_config(item), item())
        except RuntimeError:
            self.logger.warning(f'{path}: command not sent, the plugin is being stopped')

    def _send_command(self, item, config: dict[str, Any], value: Any) -> None:
        path = item.property.path
        if not self.alive:
            self.logger.warning(f'{path}: command not sent, the plugin is being stopped')
            return
        try:
            _, feature = self.find_feature(config['tx_key'], config['device_id'], unique=True)
            command = build_command(feature, config['tx_path'], value)
            if command is None:
                return
            url, params = command
            self.logger.debug(f'{path}: send {params} to {url}')
            self.api.request('POST', url, json=params)
        except (LookupError, CommandError) as e:
            self.logger.warning(f'{path}: command not sent: {e.args[0]}')
            if config['read_after_write']:
                self._restore_value(item, config, value)
            return
        except ViCareError as e:
            self.logger.warning(f'{path}: command refused: {e.args[0]}')
            if config['read_after_write']:
                self._schedule_read(MIN_READ_DELAY)
            return
        except Exception:
            # nobody waits for the result, so it would get lost
            self.logger.exception(f'{path}: command not sent')
            return
        self.logger.info(f'{path}: {config["tx_path"][0]} of {config["tx_key"]} sent')
        if config['read_after_write']:
            self._schedule_read(config['read_after_write'])

    def _restore_value(self, item, config: dict[str, Any], refused: Any) -> None:
        """Set an item to the last value of the device, no request is needed if nothing was sent."""
        if 'source' not in config or item() != refused:
            return
        try:
            item(self._get_value(config), self.get_fullname())
        except LookupError:
            # reported by the next poll
            pass

    def _schedule_read(self, delay: float) -> None:
        """Read once after a command, several commands in a row are followed by one read."""
        read_at = self.shtime.now() + datetime.timedelta(seconds=max(delay, MIN_READ_DELAY))
        if self._read_at is not None and self._read_at > read_at:
            read_at = self._read_at
        self._read_at = read_at
        self.scheduler_add('read_after_write', self._read_after_write, next=read_at)

    def _read_after_write(self) -> None:
        self.logger.debug('Read after a command')
        self.poll(wait=True)

    def find_feature(self, name: str, device_id: str | None, unique: bool = False) -> tuple[Device, dict[str, Any]]:
        """
        Return a feature and its device.

        :param name: name of the feature in any case
        :param device_id: id of the device, without it a heating device is preferred
        :param unique: do not choose between several devices of the same kind
        :return: device and feature, a LookupError with a description is raised if there is none
        """
        devices = [device for device in self.devices if device.matches(device_id)]
        if not devices:
            known = ', '.join(sorted(device.id for device in self.devices if device.id)) or 'none'
            raise LookupError(f'device {device_id} not found, known devices: {known}')

        found = [(device, device.features[name.lower()]) for device in devices if name.lower() in device.features]
        if not found:
            similar = difflib.get_close_matches(name.lower(), {key for device in devices for key in device.features})
            hint = f', similar: {", ".join(similar)}' if similar else ''
            raise LookupError(f'no feature {name}{hint}')

        found = [entry for entry in found if is_usable(entry[1])]
        if not found:
            raise LookupError(f'feature {name} is not enabled or not ready')
        if len(found) > 1:
            found = [entry for entry in found if entry[0].type == 'heating'] or found
        if len(found) > 1 and unique:
            names = ', '.join(f'{device.gateway}/{device.id}' for device, _ in found)
            raise LookupError(f'several devices have the feature {name}, set vicare_device_id to one of {names}')
        return found[0]

    # ------------------------------------------
    #    Backend
    # ------------------------------------------

    def login(self, code: str) -> None:
        """
        Finish the login and read the devices, a ViCareError is raised if the login fails.

        :param code: the code or the whole address to which the browser was redirected
        """
        self.auth.login(code)
        self._login_reported = False
        self.logger.info('Login successful')
        self.poll()

    def poll(self, wait: bool = False) -> None:
        """
        Read all features and update the items.

        :param wait: wait for a running poll and read again, otherwise nothing is done then
        """
        if not self.alive or not self._poll_lock.acquire(blocking=wait):
            return
        try:
            self._read_devices()
        except LoginRequired as e:
            self._set_online(False)
            if not self._login_reported:
                self.logger.warning(f'No access to the ViCare backend, please log in with the web interface: {e}')
                self._login_reported = True
        except ViCareError as e:
            self._set_online(False)
            self._failures += 1
            self.logger.info(f'Reading failed: {e}')
            if self._failures == FAILURES_BEFORE_WARNING:
                self.logger.warning(f'ViCare backend does not deliver values, still trying: {e}')
        else:
            if self._failures >= FAILURES_BEFORE_WARNING:
                self.logger.notice('ViCare backend delivers values again')
            self._failures = 0
            self._update_items()
        finally:
            self._poll_lock.release()

    def _read_devices(self) -> None:
        if not self._gateways:
            self._read_gateways()
        devices = []
        try:
            for serial, (installation_id, known) in self._gateways.items():
                devices += build_devices(serial, self.api.get_features(installation_id, serial), known)
        except NotFound:
            # e.g. a replaced gateway, search again next time
            self._gateways = {}
            raise
        if not any(device.features for device in devices):
            raise ViCareError('no features received')
        self.devices = devices

    def _read_gateways(self) -> None:
        gateways = {}
        for installation in self.api.get_installations():
            for gateway in installation.get('gateways') or []:
                known = {str(device['id']): device for device in gateway.get('devices') or []}
                gateways[str(gateway['serial'])] = (str(installation['id']), known)
        if not gateways:
            raise ViCareError('no gateway found for this account')
        self._gateways = gateways
        self.logger.info(f'{len(gateways)} gateway(s) found')

        requests_per_day = len(gateways) * DAY / self.cycle
        if requests_per_day > REQUESTS_PER_DAY:
            self.logger.warning(
                f'{len(gateways)} gateways every {self.cycle} s are {requests_per_day:.0f} requests per day, '
                f'Viessmann allows {REQUESTS_PER_DAY}. Please increase cycle.'
            )

    def _set_online(self, online: bool) -> None:
        self.online = online
        for item in self.get_items_for_mapping(ONLINE):
            item(online, self.get_fullname())

    def _update_items(self) -> None:
        if not self.alive:
            return
        self._set_online(True)
        problems = []
        for source in (FEATURE, DEVICE, SERIAL):
            for item in self.get_items_for_mapping(source):
                problem = self._update_value(item)
                if problem:
                    problems.append(f'{item.property.path} gets no value: {problem}')

        report = self.logger.warning if len(problems) <= MAX_WARNINGS else self.logger.info
        for problem in problems:
            report(problem)
        if len(problems) > MAX_WARNINGS:
            self.logger.warning(
                f'{len(problems)} items get no value, the devices do not deliver their features. '
                f'The log level INFO shows all of them, the first is: {problems[0]}'
            )

    def _update_value(self, item) -> str | None:
        """Update an item, return a description if it gets no value and this was not reported yet."""
        path = item.property.path
        try:
            value = self._get_value(self.get_item_config(item))
        except LookupError as e:
            problem = str(e.args[0])
            if self._problems.get(path) == problem:
                return None
            self._problems[path] = problem
            return problem
        self._problems.pop(path, None)
        item(value, self.get_fullname())
        return None

    def _get_value(self, config: dict[str, Any]) -> Any:
        """Return the value for an item, a LookupError with a description is raised if there is none."""
        if config['source'] == SERIAL:
            return self._get_serial(config['device_id'])

        if config['source'] == DEVICE:
            device = next((device for device in self.devices if device.matches(config['device_id'])), None)
            if device is None:
                raise LookupError(f'device {config["device_id"]} not found')
            if config['key'].lower() == 'online':
                return device.online
            data, path = device.info, [config['key']]
        else:
            data = self.find_feature(config['key'], config['device_id'])[1].get('properties') or {}
            try:
                path = config['path'] or get_default_path(data)
            except LookupError as e:
                raise LookupError(f'{config["key"]}: {e.args[0]}') from None

        try:
            value = find_value(data, path)
        except LookupError:
            value = None
        if value is None:
            raise LookupError(f'{config["key"]} has no value at {path}')
        return value

    def _get_serial(self, device_id: str | None) -> str:
        for device in self.devices:
            if device.matches(device_id) and device.info.get('boilerSerial'):
                return device.info['boilerSerial']
        for name in SERIAL_FEATURES:
            try:
                return find_value(self.find_feature(name, device_id)[1], ['properties', 'value', 'value'])
            except LookupError:
                continue
        raise LookupError('no serial number found')
