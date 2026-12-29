#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2022-      Michael Wenzel              wenzel_michael@web.de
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
#
#########################################################################

import calendar
import datetime
import hashlib
import logging
import socket
import threading
import time
import functools

from abc import ABC
from enum import IntFlag
from typing import Dict
from typing import Tuple, Union
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree
import lxml.etree as ET
import requests
import urllib3

from lib.model.smartplugin import SmartPlugin
from .webif import WebInterface
from .item_attributes_master import AVM_DATA_TYPES

ERROR_COUNT_TO_BE_BLACKLISTED = 2
AIN_MAX_PARENT_LEVELS = 5  # number of parent levels searched for 'avm_ain'

# properties of all avm_data_types and the lists used by the plugin
ATTRIBUTES = {name: properties for attributes in AVM_DATA_TYPES.values() for name, properties in attributes.items()}


def _get_attributes(**properties) -> list:
    """Return the names of the attributes, which have all given properties"""
    return [
        name
        for name, attribute in ATTRIBUTES.items()
        if all(attribute.get(key) == value for key, value in properties.items())
    ]


ALL_ATTRIBUTES_WRITEONLY = _get_attributes(access='wo')
ALL_ATTRIBUTES_WRITEABLE = ALL_ATTRIBUTES_WRITEONLY + _get_attributes(access='rw')

TR064_ATTRIBUTES = _get_attributes(interface='tr064')
TR064_RW_ATTRIBUTES = _get_attributes(interface='tr064', access='rw')
CALL_MONITOR_ATTRIBUTES = _get_attributes(group='call_monitor')
CALL_MONITOR_ATTRIBUTES_TRIGGER = _get_attributes(group='call_monitor', sub_group='trigger')
CALL_MONITOR_ATTRIBUTES_GEN = _get_attributes(group='call_monitor', sub_group='generic')
CALL_MONITOR_ATTRIBUTES_IN = _get_attributes(group='call_monitor', sub_group='in')
CALL_MONITOR_ATTRIBUTES_OUT = _get_attributes(group='call_monitor', sub_group='out')
CALL_MONITOR_ATTRIBUTES_DURATION = _get_attributes(group='call_monitor', sub_group='duration')
TAM_ATTRIBUTES = _get_attributes(group='tam')
WLAN_CONFIG_ATTRIBUTES = _get_attributes(group='wlan_config')
HOST_ATTRIBUTES_CHILD = _get_attributes(group='host', sub_group='child')  # avm_mac needed
DEFLECTION_ATTRIBUTES = _get_attributes(group='deflection')

SMARTHOME_ATTRIBUTES = _get_attributes(interface='smarthome')
SMARTHOME_WO_ATTRIBUTES = _get_attributes(interface='smarthome', access='wo')
SMARTHOME_RW_ATTRIBUTES = _get_attributes(interface='smarthome', access='rw')
SMARTHOME_REST_ATTRIBUTES = [name for name in SMARTHOME_ATTRIBUTES if 'REST' in ATTRIBUTES[name]['api']]
SMARTHOME_REST_ONLY_ATTRIBUTES = _get_attributes(api=['REST'])
AHA_STATS_ATTRIBUTES = _get_attributes(interface='smarthome', sub_group='statistics')


def _log_swallowed_error(func, args, error):
    """Log an error which is intentionally not raised, args[0] is the instance the method belongs to"""
    logger = getattr(args[0], 'logger', None) if args else None
    if logger:
        logger.debug(f'{func.__qualname__}: {error!r} ignored, returning None')


def NoAttributeError(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except AttributeError as e:
            _log_swallowed_error(func, args, e)

    return wrapper


def NoKeyOrAttributeError(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (KeyError, AttributeError) as e:
            _log_swallowed_error(func, args, e)

    return wrapper


def to_int(arg) -> int:
    try:
        return int(arg)
    except (ValueError, TypeError):
        return 0


def to_float(arg) -> float:
    try:
        return float(arg)
    except (ValueError, TypeError):
        return 0


def normalize_phone_number(phone_number: Union[str, None]) -> str:
    """Remove all formatting characters; an international number starts with '+'"""
    number = ''.join(char for char in phone_number or '' if char.isdigit() or char in '+*#')
    return f'+{number[2:]}' if number.startswith('00') else number


def is_same_phone_number(number_1: str, number_2: str) -> bool:
    """Compare normalized phone numbers; a national number is equal to an international one with any country code"""
    if number_1 == number_2:
        return True
    if number_1.startswith('+') == number_2.startswith('+'):
        return False
    international, national = (number_1, number_2) if number_1.startswith('+') else (number_2, number_1)
    # '+' and a country code of one to three digits replace the leading zero
    return (
        national.startswith('0')
        and international.endswith(national[1:])
        and 2 <= len(international) - len(national[1:]) <= 4
    )


def subtract_months(timestamp: int, months: int) -> int:
    """
    Get the timestamp of the same day and time in local time the given number of calendar months earlier

    If the earlier month is shorter, its last day is used.
    """
    if not months:
        return timestamp
    date = datetime.datetime.fromtimestamp(timestamp)
    year, month = divmod(date.year * 12 + date.month - 1 - months, 12)
    day = min(date.day, calendar.monthrange(year, month + 1)[1])
    return int(date.replace(year=year, month=month + 1, day=day).timestamp())


def clamp(n, min_n, max_n):
    return max(min(max_n, n), min_n)


def walk_nodes(root, nodes: list):
    data = root
    for atype, arg in nodes:
        if atype == 'attr':
            data = getattr(data, arg)
        elif atype == 'sub':
            data = data[arg]
        elif atype == 'arg':
            if arg is None:
                data = data()
            else:
                if isinstance(arg, dict):
                    data = data(**arg)
                else:
                    data = data(arg)
    return data


class AVM(SmartPlugin):
    """
    Main class of the Plugin. Does all plugin specific stuff
    """

    PLUGIN_VERSION = '2.4.0'

    # interfaces in the order to be connected
    INTERFACES = ('tr064', 'smarthome', 'call_monitor')
    CALL_MONITOR_PORT = 1012

    # time in seconds between the tries to connect interfaces, which were not reachable at start
    CONNECT_CYCLE = 60

    def __init__(self, sh):
        """Initializes the plugin."""
        # Call init code of parent class (SmartPlugin)
        super().__init__()

        self.logger.info(f'Init AVM Plugin {self.get_fullname()}')

        # Enable / Disable debug log generation depending on log level
        self.debug_log = self.logger.isEnabledFor(logging.DEBUG)

        # Get/Define Properties
        self._call_monitor = self.get_parameter_value('call_monitor')
        self._smarthome_interfaces = self._get_smarthome_interfaces()
        self._cycle = self.get_parameter_value('cycle')
        self.alive = False
        self._read_after_write_timers = {}
        # reentrant, as setting an item can trigger the write of another item in the same thread
        self._read_after_write_lock = threading.RLock()
        # run() and stop() can be called by different threads; reentrant, as setting an item can trigger the pause item
        self._run_lock = threading.RLock()

        # the connections are established by run() and closed by stop()
        self.fritz_device = None
        self.connector = None
        self.fritz_home = None
        self.monitoring_service = None
        self._unreachable_interfaces = set()

        # init WebIF
        self.init_webinterface(WebInterface)

    def _connect(self, interfaces: tuple = INTERFACES):
        """
        Establish the connections to the device; an interface, which is not available, is None

        :param interfaces: interfaces to be connected; those not reachable are added to _unreachable_interfaces
        """
        if self.get_parameter_value('ssl') and not self.get_parameter_value('verify'):
            urllib3.disable_warnings()

        connect = {
            'tr064': self._connect_tr064,
            'smarthome': self._connect_smarthome,
            'call_monitor': self._connect_call_monitor,
        }
        for interface in interfaces:
            self._unreachable_interfaces.discard(interface)
            if not connect[interface]():
                self._unreachable_interfaces.add(interface)

    def _connect_tr064(self) -> bool:
        """Init FritzDevice; Return False, if the device is not reachable and another try is useful"""
        try:
            fritz_device = FritzDevice(
                self.get_parameter_value('host'),
                self.get_parameter_value('port'),
                self.get_parameter_value('ssl'),
                self.get_parameter_value('verify'),
                self.get_parameter_value('username'),
                self.get_parameter_value('password'),
                self.get_parameter_value('call_monitor_incoming_filter'),
                self.get_parameter_value('tr064_item_blacklist'),
                self.get_parameter_value('log_entry_count'),
                self,
            )
        except FritzAuthorizationError as e:
            self.logger.warning(
                f'{e} occurred during establishing connection to FritzDevice via TR064-Interface. Not connected.'
            )
            return True

        if not fritz_device.connected:
            self.logger.warning('FritzDevice is not reachable via TR064-Interface. Not connected.')
            fritz_device.close()
            return False

        self.fritz_device = fritz_device
        self.logger.info('Connection to FritzDevice via TR064-Interface established.')
        return True

    def _connect_smarthome(self) -> bool:
        """
        Init FritzBoxConnector and the interface using its session

        Return False, if the device is not reachable and another try is useful. A refused login is not repeated, as the
        device blocks further logins for a time increasing with each try.
        """
        if not self._smarthome_interfaces:
            return True

        connector = FritzBoxConnector(
            self.get_parameter_value('host'),
            self.get_parameter_value('ssl'),
            self.get_parameter_value('verify'),
            self.get_parameter_value('username'),
            self.get_parameter_value('password'),
            self.logger,
        )
        try:
            connector.login()
        except (FritzAuthorizationError, FritzHttpTimeoutError, FritzHttpInterfaceError) as e:
            self.logger.warning(
                f'{e} occurred during establishing connection to FritzDevice for smarthome devices. Not connected.'
            )
            connector.close()
            return isinstance(e, FritzAuthorizationError)

        self.connector = connector
        log_entry_count = self.get_parameter_value('log_entry_count')
        if 'rest' in self._smarthome_interfaces:
            self.fritz_home = FritzHomeRest(connector, log_entry_count, self, 'aha' in self._smarthome_interfaces)
        else:
            self.fritz_home = FritzHome(connector, log_entry_count, self)
        self.logger.info('Connection to FritzDevice for smarthome devices established.')
        return True

    def _connect_call_monitor(self) -> bool:
        """Init Callmonitor; Return False, if the device is not reachable and another try is useful"""
        if not self._call_monitor:
            return True

        if not self.fritz_device:
            return 'tr064' not in self._unreachable_interfaces

        try:
            self.monitoring_service = Callmonitor(
                self.get_parameter_value('host'),
                self.CALL_MONITOR_PORT,
                self.fritz_device.get_contact_name_by_phone_number,
                self.get_parameter_value('call_monitor_incoming_filter'),
                self,
            )
        except FritzAuthorizationError as e:
            self.logger.warning(
                f'{e} occurred during establishing connection to FritzDevice CallMonitor. Not connected.'
            )
            return False

        self.logger.info('Connection to FritzDevice CallMonitor established.')
        return True

    def _is_reachable(self, interface: str) -> bool:
        """Check, if the device accepts connections for the interface"""
        host = urlsplit(
            FritzBoxConnector._get_prefixed_host(self.get_parameter_value('host'), self.get_parameter_value('ssl'))
        )
        port = {
            'tr064': self.get_parameter_value('port'),
            'smarthome': host.port or (443 if host.scheme == 'https' else 80),
            'call_monitor': self.CALL_MONITOR_PORT,
        }[interface]
        try:
            socket.create_connection((host.hostname, port), timeout=3).close()
        except OSError:
            return False
        return True

    def _connect_unreachable_interfaces(self):
        """Connect the interfaces, which were not reachable at start, as soon as they are; called by scheduler"""
        # do not block stop() while waiting for the device
        interfaces = [interface for interface in self._unreachable_interfaces.copy() if self._is_reachable(interface)]
        if not interfaces:
            self.logger.debug(f'Interfaces {sorted(self._unreachable_interfaces)} are still not reachable.')
            return

        with self._run_lock:
            if not self.alive:
                return

            # keep the order, as the call monitor needs tr064
            interfaces = tuple(
                name for name in self.INTERFACES if name in interfaces and name in self._unreachable_interfaces
            )
            self._connect(interfaces)
            self._prepare_items()
            self._create_cyclic_schedulers()
            if 'call_monitor' in interfaces and self.monitoring_service:
                self.monitoring_service.set_callmonitor_item_values_initially()
            if not self._unreachable_interfaces:
                self.scheduler_remove('connect')

    def _get_smarthome_interfaces(self) -> list:
        """Return the interfaces to be used for smarthome devices: 'aha', 'rest', both or none of them"""
        smarthome = (self.get_parameter_value('avm_smarthome') or 'none').lower()
        if smarthome != 'none':
            return smarthome.split('+')
        if self.get_parameter_value('avm_home_automation'):
            self.logger.warning(
                "Plugin parameter 'avm_home_automation' is deprecated. Please use 'avm_smarthome: AHA' instead."
            )
            return ['aha']
        return []

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.debug('Run method called')
        with self._run_lock:
            if self.alive:
                return

            # clean up, if a former start has been interrupted by an error
            self._disconnect()
            self._connect()
            self._prepare_items()

            self._create_cyclic_schedulers()

            self.alive = True

            if self._unreachable_interfaces:
                self.logger.warning(
                    f'Device is not reachable for {sorted(self._unreachable_interfaces)}. Next try in {self.CONNECT_CYCLE} seconds.'
                )
                self.scheduler_add(
                    'connect',
                    self._connect_unreachable_interfaces,
                    cycle=self.CONNECT_CYCLE,
                    prio=5,
                    offset=self.CONNECT_CYCLE,
                )

            if self.monitoring_service:
                self.monitoring_service.set_callmonitor_item_values_initially()

    def _create_cyclic_schedulers(self):
        """Create the schedulers of the connected interfaces, which do not exist yet"""
        if self.fritz_device and not self.scheduler_get('poll_tr064'):
            self._create_cyclic_scheduler(
                target='tr064', items=self.get_tr064_items(), fct=self.fritz_device.cyclic_item_update, offset=2
            )

        if (
            self.fritz_home
            and self.fritz_device
            and self.fritz_device.is_fritzbox()
            and not self.scheduler_get('poll_smarthome')
        ):
            self._create_cyclic_scheduler(
                target='smarthome', items=self.get_smarthome_items(), fct=self.fritz_home.cyclic_item_update, offset=4
            )

    def _create_cyclic_scheduler(self, target: str, items: list, fct, offset: int) -> bool:
        """Create the scheduler to handle cyclic read commands and find the proper time for the cycle."""

        # find the shortest cycle
        shortestcycle = -1
        for item in items:
            item_cycle = self.get_item_config(item)['avm_data_cycle']
            if item_cycle != 0 and (shortestcycle == -1 or item_cycle < shortestcycle):
                shortestcycle = item_cycle

        # start the worker thread
        if shortestcycle != -1:
            # balance unnecessary calls and precision
            workercycle = int(shortestcycle / 2)
            # just in case it already exists...
            if self.scheduler_get(f'poll_{target}'):
                self.scheduler_remove(f'poll_{target}')
            self.scheduler_add(f'poll_{target}', fct, cycle=workercycle, prio=5, offset=offset)
            self.logger.info(
                f'{target}: Added cyclic worker thread ({workercycle} sec cycle). Shortest item update cycle found: {shortestcycle} sec'
            )
            return True

        if items:
            # all items are just read once
            self.scheduler_add(f'poll_{target}', fct, prio=5, cron=f'init+{offset}')
            self.logger.info(f'{target}: Items will be read once, as no item has an update cycle.')
            return True

        return False

    def stop(self):
        """
        Stop method for the plugin
        """

        self.logger.debug('Stop method called')

        with self._run_lock:
            self.alive = False
            self._cancel_read_after_write()
            self._disconnect()

    def _prepare_items(self):
        """Prepare the items for the new connections"""

        # errors of a former connection are outdated
        for item in self.get_tr064_items():
            self.get_item_config(item)['error_count'] = 0

        if self.fritz_device and self.fritz_device.connected and not self.fritz_device.is_fritzbox():
            for item in self.get_tr064_items():
                item_config = self.get_item_config(item)
                if item_config['avm_data_type'] in ('device_vpn', 'device_connection_location'):
                    self.logger.warning(
                        f'Item {item.property.path} uses {item_config["avm_data_type"]!r}, which is only supported by FRITZ!Box devices; Item will be ignored.'
                    )
                    item_config['error_count'] = ERROR_COUNT_TO_BE_BLACKLISTED

        if self.fritz_home:
            self.fritz_home.use_device_statistics = any(
                self.get_item_config(item)['avm_data_type'] in AHA_STATS_ATTRIBUTES
                for item in self.get_smarthome_items()
            )

    def _disconnect(self):
        """Close the connections to the device"""

        if self._unreachable_interfaces:
            self.scheduler_remove('connect')
            self._unreachable_interfaces.clear()

        if self.fritz_device:
            self.scheduler_remove('poll_tr064')
            self.fritz_device.connected = False
            self.fritz_device.close()
            self.fritz_device = None

        if self.fritz_home:
            self.scheduler_remove('poll_smarthome')
            self.fritz_home = None

        if self.connector:
            # device may be unreachable; this must not prevent the remaining cleanup
            try:
                self.connector.logout()
            except Exception as e:
                self.logger.warning(f'Error {e!r} occurred during logout from FritzDevice.')
            self.connector.close()
            self.connector = None

        if self.monitoring_service:
            self.monitoring_service.disconnect()
            self.monitoring_service = None

    def parse_item(self, item):
        """
        Default plugin parse_item method. Is called when the plugin is initialized.
        The plugin can, corresponding to its attribute keywords, decide what to do with
        the item in the future, like adding it to an internal array for future reference
        :param item:    The item to process.
        :return:        If the plugin needs to be informed of an items change you should return a call back function
                        like the function update_item down below. An example when this is needed is the knx plugin
                        where parse_item returns the update_item function when the attribute knx_send is found.
                        This means that when the items value is about to be updated, the call back function is called
                        with the item, caller, source and dest as arguments and in case of the knx plugin the value
                        can be sent to the knx with a knx write function within the knx plugin.
        """

        item_config = dict()

        def _find_attribute(attribute: str, level: int = 1):
            """
            Get attribute of the item or the closest of its parents

            :param attribute: attribute to be searched
            :param level: number of parent levels to be searched
            """
            return item.find_attribute_with_instance(attribute, None, level=level, plugin=self)

        def _get_item_ain() -> Union[str, None]:
            """
            Get AIN of device from item.conf
            """
            ain_device = _find_attribute('ain')
            if ain_device:
                # deprecated warning for attribute 'ain'
                self.logger.warning(
                    f"Item {item.property.path} uses deprecated 'ain' attribute. Please consider to switch to 'avm_ain'."
                )
            else:
                ain_device = _find_attribute('avm_ain', AIN_MAX_PARENT_LEVELS)

            if ain_device is None:
                self.logger.error(f'Device AIN for {item.property.path} is not defined or instance not given')

            return ain_device

        def _get_index(attribute: str, max_index: int) -> Union[int, None]:
            """
            Get zero based index from an attribute, which starts with 1
            """
            index = _find_attribute(attribute)
            if index is None:
                return None

            if not 1 <= int(index) <= max_index:
                self.logger.warning(
                    f'Attribute {attribute!r} for item {item.property.path} not in valid range 1-{max_index}.'
                )
                return None

            return int(index) - 1

        def get_smarthome_index() -> bool:
            index = _get_item_ain()
            if index:
                self.logger.debug(
                    f'Item {item.property.path} with avm device attribute and defined avm_ain={index} found; append to list.'
                )
                item_config.update({'interface': 'smarthome', 'index': index})
                return True
            else:
                self.logger.warning(
                    f"Item {item.property.path} with avm attribute found, but 'avm_ain' is not defined; Item will be ignored."
                )
                return False

        def get_tr064_index() -> bool:
            index = None
            # handle wlan items
            if avm_data_type in WLAN_CONFIG_ATTRIBUTES:
                index = _get_index('avm_wlan_index', 3)
                if index is not None:
                    self.logger.debug(
                        f"Item {item.property.path} with avm device attribute {avm_data_type!r} and defined 'avm_wlan_index' with {index!r} found; append to list."
                    )
                else:
                    self.logger.warning(
                        f"Item {item.property.path} with avm attribute {avm_data_type!r} found, but 'avm_wlan_index' is not defined; Item will be ignored."
                    )
                    return False

            # handle network_device / host child related items
            elif avm_data_type in HOST_ATTRIBUTES_CHILD:
                index = _find_attribute('avm_mac')
                if index is not None:
                    self.logger.debug(
                        f"Item {item.property.path} with avm device attribute {avm_data_type!r} and defined 'avm_mac' with {index!r} found; append to list."
                    )
                else:
                    self.logger.warning(
                        f"Item {item.property.path} with avm attribute {avm_data_type!r} found, but 'avm_mac' is not defined; Item will be ignored."
                    )
                    return False

            # handle tam related items
            elif avm_data_type in TAM_ATTRIBUTES:
                index = _get_index('avm_tam_index', 5)
                if index is not None:
                    self.logger.debug(
                        f"Item {item.property.path} with avm device attribute {avm_data_type!r} and defined 'avm_tam_index' with {index!r} found; append to list."
                    )
                else:
                    self.logger.warning(
                        f"Item {item.property.path} with avm attribute {avm_data_type!r} found, but 'avm_tam_index' is not defined; Item will be ignored."
                    )
                    return False

            # handle smarthome items using tr-064 interface
            elif avm_data_type in ('aha_device', 'hkr_device'):
                index = _get_item_ain()
                if not index:
                    self.logger.warning(
                        f"Item {item.property.path} with avm attribute {avm_data_type!r} found, but 'avm_ain' is not defined; Item will be ignored."
                    )
                    return False

            # handle deflection related items
            elif avm_data_type in DEFLECTION_ATTRIBUTES:
                index = _get_index('avm_deflection_index', 32)
                if index is not None:
                    self.logger.debug(
                        f"Item {item.property.path} with avm device attribute {avm_data_type!r} and defined 'avm_deflection_index' with {index!r} found; append to list."
                    )
                else:
                    self.logger.warning(
                        f"Item {item.property.path} with avm attribute {avm_data_type!r} found, but 'avm_deflection_index' is not defined; Item will be ignored."
                    )
                    return False

            item_config.update({'interface': 'tr064', 'index': index, 'error_count': 0})
            return True

        def get_monitor_index() -> bool:
            # handle CALL_MONITOR_ATTRIBUTES_IN
            if avm_data_type in CALL_MONITOR_ATTRIBUTES_IN:
                monitor_item_type = 'incoming'

            elif avm_data_type in CALL_MONITOR_ATTRIBUTES_OUT:
                monitor_item_type = 'outgoing'

            elif avm_data_type in CALL_MONITOR_ATTRIBUTES_GEN:
                monitor_item_type = 'generic'

            elif avm_data_type in CALL_MONITOR_ATTRIBUTES_TRIGGER:
                avm_incoming_allowed = self.get_iattr_value(item.conf, 'avm_incoming_allowed')
                avm_target_number = self.get_iattr_value(item.conf, 'avm_target_number')

                if not avm_incoming_allowed or not avm_target_number:
                    self.logger.error(
                        f"For Trigger-item={item.property.path} both 'avm_incoming_allowed' and 'avm_target_number' must be specified as attributes. Item will be ignored."
                    )
                    return False
                else:
                    monitor_item_type = 'trigger'
                    item_config.update(
                        {'avm_incoming_allowed': avm_incoming_allowed, 'avm_target_number': avm_target_number}
                    )

            elif avm_data_type in CALL_MONITOR_ATTRIBUTES_DURATION:
                if avm_data_type == 'call_duration_incoming':
                    monitor_item_type = 'duration_in'
                else:
                    monitor_item_type = 'duration_out'

            else:
                monitor_item_type = 'generic'

            item_config.update({'interface': 'monitor', 'monitor_item_type': monitor_item_type})
            return True

        if self.has_iattr(item.conf, 'avm_data_type'):
            self.logger.debug(f'parse item: {item.property.path}')

            # get avm_data_type and avm_data_cycle
            avm_data_type = self.get_iattr_value(item.conf, 'avm_data_type')
            avm_data_cycle = self.get_iattr_value(item.conf, 'avm_data_cycle')
            if avm_data_cycle is None:
                avm_data_cycle = self._cycle
            if 0 < avm_data_cycle < 30:
                avm_data_cycle = 30

            # define initial item_config
            item_config.update(
                {'avm_data_type': avm_data_type, 'avm_data_cycle': avm_data_cycle, 'next_update': int(time.time())}
            )

            # handle items specific to call monitor
            if avm_data_type in CALL_MONITOR_ATTRIBUTES:
                if not self._call_monitor:
                    self.logger.warning(
                        f'Items with avm attribute {avm_data_type!r} found, which needs Call-Monitoring-Service. This is not enabled for that plugin; Item will be ignored.'
                    )
                    return

                if not get_monitor_index():
                    return

            # handle smarthome items using the REST API or the AHA-HTTP-Interface
            elif avm_data_type in SMARTHOME_ATTRIBUTES:
                rest_enabled = 'rest' in self._smarthome_interfaces
                aha_enabled = 'aha' in self._smarthome_interfaces

                if not self._smarthome_interfaces:
                    self.logger.warning(
                        f"Items with avm attribute {avm_data_type!r} found, which needs the plugin parameter 'avm_smarthome'. This is not set; Item will be ignored."
                    )
                    return

                if avm_data_type in SMARTHOME_REST_ONLY_ATTRIBUTES and not rest_enabled:
                    self.logger.warning(
                        f"Item {item.property.path} uses {avm_data_type!r}, which needs the REST API. Please set plugin parameter 'avm_smarthome' to 'REST' or 'REST+AHA'; Item will be ignored."
                    )
                    return

                if avm_data_type not in SMARTHOME_REST_ATTRIBUTES and not aha_enabled:
                    self.logger.warning(
                        f"Item {item.property.path} uses {avm_data_type!r}, which is not part of the REST API. Please set plugin parameter 'avm_smarthome' to 'REST+AHA' to use it; Item will be ignored."
                    )
                    return

                if not get_smarthome_index():
                    return

                if rest_enabled and avm_data_type not in SMARTHOME_REST_ATTRIBUTES:
                    self.logger.info(
                        f'Item {item.property.path} uses {avm_data_type!r}, which is not part of the REST API; the AHA-HTTP-Interface will be used in addition.'
                    )

            # handle items updated by tr-064 interface
            elif avm_data_type in TR064_ATTRIBUTES:
                if not get_tr064_index():
                    return

            # add item
            self.add_item(item, config_data_dict=item_config)

            # items which can be changed outside the plugin context
            if avm_data_type in ALL_ATTRIBUTES_WRITEABLE:
                return self.update_item

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Item has been updated

        This method is called, if the value of an item has been updated by SmartHomeNG.
        It should write the changed value out to the device (hardware/interface) that
        is managed by this plugin.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the destination
        """
        if self.alive and caller != self.get_fullname():
            # the expected value of a pending or running read is outdated
            self._discard_read_after_write(item)

            # get avm_data_type
            avm_data_type = self.get_iattr_value(item.conf, 'avm_data_type')

            self.logger.info(
                f'Updated item: {item.property.path} with avm_data_type={avm_data_type} item has been changed outside this plugin from caller={caller}'
            )

            readafterwrite = 0
            if self.has_iattr(item.conf, 'avm_read_after_write'):
                readafterwrite = self.get_iattr_value(item.conf, 'avm_read_after_write')
                if self.debug_log:
                    self.logger.debug(
                        f'Attempting read after write for item: {item.property.path}, avm_data_type: {avm_data_type}, delay: {readafterwrite}s'
                    )

            # handle reboot; write only, triggered by True
            if avm_data_type == 'reboot':
                if not item():
                    return
                if self.fritz_device:
                    self.logger.info(f'Reboot of AVM device triggered by item {item.property.path}')
                    self.fritz_device.reboot()
                else:
                    self.logger.warning(
                        'AVM TR064 Interface not activated or not available. Reboot will not be executed.'
                    )

            # handle items updated by tr-064 interface
            elif avm_data_type in TR064_RW_ATTRIBUTES:
                if self.fritz_device:
                    if self.debug_log:
                        self.logger.debug(
                            f"Updated item={item.property.path} with avm_data_type={avm_data_type} identified as part of 'TR064_ATTRIBUTES'"
                        )
                    self.fritz_device.handle_updated_item(item, avm_data_type, readafterwrite)
                else:
                    self.logger.warning(
                        f'AVM TR064 Interface not activated or not available. Update for {avm_data_type} will not be executed.'
                    )

            # handle items updated by SMARTHOME_ATTRIBUTES
            elif avm_data_type in SMARTHOME_RW_ATTRIBUTES + SMARTHOME_WO_ATTRIBUTES:
                if self.fritz_home:
                    if self.debug_log:
                        self.logger.debug(
                            f"Updated item={item.property.path} with avm_data_type={avm_data_type} identified as part of 'SMARTHOME_ATTRIBUTES'"
                        )
                    self.fritz_home.handle_updated_item(item, avm_data_type, readafterwrite)
                else:
                    self.logger.warning(
                        f'AVM Homeautomation Interface not activated or not available. Update for {avm_data_type} will not be executed.'
                    )

    def schedule_read_after_write(self, item, avm_data_type: str, delay, to_be_set_value, read_value):
        """
        Read the value back from the device after a delay without blocking the caller

        A pending read of the same item is replaced and the result of a running one is ignored, as its expected value is
        outdated.

        :param item: item which has been written
        :param avm_data_type: avm_data_type of the item
        :param delay: delay in seconds
        :param to_be_set_value: value which has been sent to the device
        :param read_value: function without arguments returning the current value of the device
        """

        def read():
            try:
                current_value = read_value()
                if current_value is None:
                    self.logger.warning(
                        f'Value of item {item.property.path} could not be read after write, as it is not available'
                    )
                    return
                # check and set the item in one step, so an outdated value can't replace a newer one
                with self._read_after_write_lock:
                    if not self.alive or self._read_after_write_timers.get(item) is not timer:
                        return
                    item(current_value, self.get_fullname())
            except Exception as e:
                self.logger.error(f'Error {e!r} occurred during read after write of item {item.property.path}')
                return
            finally:
                with self._read_after_write_lock:
                    if self._read_after_write_timers.get(item) is timer:
                        del self._read_after_write_timers[item]

            if current_value != to_be_set_value:
                self.logger.warning(
                    f'Setting AVM Device defined in Item={item.property.path} with avm_data_type={avm_data_type} to value={to_be_set_value} FAILED!'
                )
            elif self.debug_log:
                self.logger.debug(
                    f'Setting AVM Device defined in Item={item.property.path} with avm_data_type={avm_data_type} to value={to_be_set_value} successful!'
                )

        timer = threading.Timer(float(delay), read)
        timer.name = f'{self.get_fullname()}_read_after_write'
        timer.daemon = True

        with self._read_after_write_lock:
            if not self.alive:
                return
            self._discard_read_after_write(item)
            self._read_after_write_timers[item] = timer
            timer.start()

    def _discard_read_after_write(self, item):
        """Cancel the pending read of an item and ignore the result of a running one"""
        with self._read_after_write_lock:
            timer = self._read_after_write_timers.pop(item, None)
            if timer:
                timer.cancel()

    def _cancel_read_after_write(self):
        """Cancel all pending reads"""
        with self._read_after_write_lock:
            for timer in self._read_after_write_timers.values():
                timer.cancel()
            self._read_after_write_timers.clear()

    @property
    def log_level(self):
        return self.logger.getEffectiveLevel()

    def monitoring_service_connect(self):
        if self.monitoring_service:
            self.monitoring_service.connect()

    def monitoring_service_disconnect(self):
        if self.monitoring_service:
            self.monitoring_service.disconnect()

    @NoAttributeError
    def start_call(self, phone_number):
        return self.fritz_device.start_call(phone_number) if self.fritz_device else None

    @NoAttributeError
    def cancel_call(self):
        return self.fritz_device.cancel_call() if self.fritz_device else None

    @NoAttributeError
    def get_call_origin(self):
        return self.fritz_device.get_call_origin() if self.fritz_device else None

    @NoAttributeError
    def set_call_origin(self, phone_name: str):
        return self.fritz_device.set_call_origin(phone_name) if self.fritz_device else None

    @NoAttributeError
    def get_calllist(self, filter_incoming: str = ''):
        # the filter of the plugin configuration is used by default
        filter_incoming = filter_incoming or self.get_parameter_value('call_monitor_incoming_filter') or ''
        return self.fritz_device.get_calllist(filter_incoming) if self.fritz_device else None

    @NoAttributeError
    def get_phone_name(self, index: int = 1):
        return self.fritz_device.get_phone_name(index) if self.fritz_device else None

    @NoAttributeError
    def get_phone_numbers_by_name(self, name: str = '', phonebook_id: int = 0):
        return self.fritz_device.get_phone_numbers_by_name(name, phonebook_id) if self.fritz_device else None

    @NoAttributeError
    def get_contact_name_by_phone_number(self, phone_number: str = '', phonebook_id: int = 0):
        return (
            self.fritz_device.get_contact_name_by_phone_number(phone_number, phonebook_id)
            if self.fritz_device
            else None
        )

    @NoAttributeError
    def get_device_log_from_lua(self):
        return self.fritz_home.get_device_log_from_lua() if self.fritz_home else None

    @NoAttributeError
    def get_device_log_from_lua_separated(self):
        return self.fritz_home.get_device_log_from_lua_separated() if self.fritz_home else None

    @NoAttributeError
    def get_device_log_from_tr064(self):
        return self.fritz_device.get_device_log_from_tr064() if self.fritz_device else None

    @NoAttributeError
    def get_host_details(self, index: int):
        return self.fritz_device.get_host_details(index) if self.fritz_device else None

    @NoAttributeError
    def get_hosts(self, only_active: bool = False):
        return self.fritz_device.get_hosts(only_active) if self.fritz_device else None

    @NoAttributeError
    def get_hosts_dict(self, only_active: bool = False):
        return self.fritz_device.get_hosts_dict(only_active) if self.fritz_device else None

    @NoAttributeError
    def get_host_vpn(self, mac_address: str | None = None, vpn_identifier: str | None = None):
        if not self.fritz_device:
            return None
        return self.fritz_device.get_host_vpn(mac_address=mac_address, vpn_identifier=vpn_identifier)

    @NoAttributeError
    def get_hosts_list(
        self, identifier_list: Union[list, None] = None, filter_dict: Union[dict, None] = None
    ) -> Union[list, None]:
        return self.fritz_device.get_hosts_list(identifier_list, filter_dict) if self.fritz_device else None

    @NoAttributeError
    def get_mesh_topology(self):
        return self.fritz_device.get_mesh_topology() if self.fritz_device else None

    @NoAttributeError
    def is_host_active(self, mac_address: str):
        return self.fritz_device.is_host_active(mac_address) if self.fritz_device else None

    @NoAttributeError
    def reboot(self):
        return self.fritz_device.reboot() if self.fritz_device else None

    @NoAttributeError
    def reconnect(self):
        return self.fritz_device.reconnect() if self.fritz_device else None

    @NoAttributeError
    def wol(self, mac_address: str):
        return self.fritz_device.wol(mac_address) if self.fritz_device else None

    @NoAttributeError
    def get_number_of_deflections(self):
        return self.fritz_device.get_number_of_deflections() if self.fritz_device else None

    @NoAttributeError
    def get_deflection(self, deflection_id: int = 0):
        return self.fritz_device.get_deflection(deflection_id) if self.fritz_device else None

    @NoAttributeError
    def get_deflections(self):
        return self.fritz_device.get_deflections() if self.fritz_device else None

    @NoAttributeError
    def set_deflection_enable(self, deflection_id: int = 0, new_enable: bool = False):
        return self.fritz_device.set_deflection(deflection_id, new_enable) if self.fritz_device else None

    @NoAttributeError
    def set_tam(self, tam_index: int = 0, new_enable: bool = False):
        return self.fritz_device.set_tam(tam_index, new_enable) if self.fritz_device else None

    def get_smarthome_items(self):
        return self.get_item_list(filter_key='interface', filter_value='smarthome')

    def get_tr064_items(self):
        return self.get_item_list(filter_key='interface', filter_value='tr064')

    def get_monitor_items(self):
        return self.get_item_list(filter_key='interface', filter_value='monitor')

    def reset_item_blacklist(self):
        """
        Clean/reset item blacklist
        """
        for item in self.get_item_list():
            self.get_item_config(item)['error_count'] = 0
        self.logger.info(f'Item Blacklist reset. item_blacklist={self.get_tr064_items_blacklisted()}')

    def get_tr064_items_blacklisted(self) -> list:
        """
        Return list of blacklisted items
        """
        return self.get_item_list(filter_key='error_count', filter_value=ERROR_COUNT_TO_BE_BLACKLISTED)


class FritzDevice:
    """
    This class encapsulates information related to a specific FritzDevice using TR-064
    """

    from .tr064.client import Client as Tr064_Client

    """
    Definition of TR-064 Error Codes
    """
    ERROR_CODES = {
        401: 'Unable to connect to FritzDevice. Invalid user and/or password.',
        402: 'Invalid arguments',
        500: 'Internal Server Error',
        501: 'Action failed',
        600: 'Argument invalid',
        713: 'Invalid array index',
        714: 'No such array entry in array',
        820: 'Internal Error',
        403: 'SIP_FORBIDDEN, Beschreibung steht in der Hilfe (Webinterface)',
        404: 'SIP_NOT_FOUND, Gegenstelle nicht erreichbar (local part der SIP-URL nicht erreichbar (Host schon))',
        405: 'SIP_METHOD_NOT_ALLOWED',
        406: 'SIP_NOT_ACCEPTED',
        408: 'SIP_NO_ANSWER',
        484: 'SIP_ADDRESS_INCOMPLETE, Beschreibung steht in der Hilfe (Webinterface)',
        485: 'SIP_AMBIGUOUS, Beschreibung steht in der Hilfe (Webinterface)',
        486: 'SIP_BUSY_HERE, Ziel besetzt (vermutlich auch andere Gründe bei der Gegenstelle)',
        487: 'SIP_REQUEST_TERMINATED, Anrufversuch beendet (Gegenstelle nahm nach ca. 30 Sek. nicht ab)',
        866: 'second factor authentication required',
        867: 'second factor authentication blocked',
    }

    """
    Definition of TR-064 details
    """
    # time in seconds until the next try to read an item without cycle, if the device did not answer
    RETRY_DELAY = 60

    FRITZ_TR64_DESC_FILE = 'tr64desc.xml'
    FRITZ_IGD_DESC_FILE = 'igddesc.xml'
    FRITZ_IGD2_DESC_FILE = 'igd2desc.xml'
    FRITZ_L2TPV3_FILE = 'l2tpv3.xml'
    FRITZ_FBOX_DESC_FILE = 'fboxdesc.xml'

    def __init__(
        self,
        host,
        port,
        ssl,
        verify,
        username,
        password,
        call_monitor_incoming_filter,
        use_tr064_backlist,
        log_entry_count,
        plugin_instance,
    ):
        """
        Init class FritzDevice
        """
        self._plugin_instance = plugin_instance
        self.logger = self._plugin_instance.logger
        self.debug_log = self._plugin_instance.debug_log
        self.logger.debug('Init FritzDevice')

        self.host = host
        self.port = port
        self.ssl = ssl
        self.verify = verify
        self.username = username
        self.password = password
        self.use_tr064_blacklist = use_tr064_backlist
        self.log_entry_count = log_entry_count
        self._call_monitor_incoming_filter = call_monitor_incoming_filter
        self._data_cache = {}
        self._timeout = 10
        self._session = requests.Session()
        self.connected = False
        self._reachable = True  # result of the last request
        self.default_connection_service = None
        self.client = None
        self.client_igd = None
        self.initial_read_done = False

        # get client objects
        try:
            self.client = FritzDevice.Tr064_Client(
                username=self.username,
                password=self.password,
                base_url=self._build_url(),
                description_file=self.FRITZ_TR64_DESC_FILE,
                verify=self.verify,
            )
        except Exception as e:
            self.logger.error(f'Init TR064 Client for {self.FRITZ_TR64_DESC_FILE} caused error {e!r}.')
        else:
            # check connection:
            conn_test_result = self.model_name()
            if isinstance(conn_test_result, int):
                raise FritzAuthorizationError(
                    f"Error {conn_test_result}-'{self.ERROR_CODES.get(conn_test_result, 'unknown')}'"
                )
            # an error of the connection has already been logged
            if conn_test_result is None:
                return

            self.connected = True
            if self.is_fritzbox():
                # get GetDefaultConnectionService
                self.default_connection_service = self._get_default_connection_service()

                # init client for InternetGatewayDevice
                try:
                    self.client_igd = FritzDevice.Tr064_Client(
                        username=self.username,
                        password=self.password,
                        base_url=self._build_url(),
                        description_file=self.FRITZ_IGD_DESC_FILE,
                        verify=self.verify,
                    )
                except Exception as e:
                    self.logger.error(f'Init TR064 Client for {self.FRITZ_IGD_DESC_FILE} caused error {e!r}.')
                    pass

    def handle_updated_item(self, item, avm_data_type: str, readafterwrite: int):
        """Updated Item will be processed and value communicated to AVM Device"""

        # get index
        index = self._plugin_instance.get_item_config(item)['index']

        # to be set value
        to_be_set_value = item()

        # define command per avm_data_type // all avm_data_type of TR064_RW_ATTRIBUTES must be defined here
        _dispatcher = {
            'wlanconfig': ('set_wlan', {'NewEnable': int(to_be_set_value)}, index),
            'wps_active': ('set_wps', {'NewX_AVM_DE_WPSEnable': int(to_be_set_value)}, index),
            'tam': ('set_tam', {'NewIndex': index, 'NewEnable': int(to_be_set_value)}, None),
            'deflection_enable': (
                'set_deflection',
                {'NewDeflectionId': index, 'NewEnable': int(to_be_set_value)},
                None,
            ),
            'aha_device': (
                'set_aha_device',
                {'NewAIN': index, 'NewSwitchState': 'ON' if to_be_set_value else 'OFF'},
                None,
            ),
        }

        # do logging
        if self.debug_log:
            self.logger.debug(
                f'Item {item.property.path} with avm_data_type={avm_data_type} has changed for index {index}; New value={to_be_set_value}'
            )

        # call setting method
        cmd, args, wlan_index = _dispatcher[avm_data_type]
        self._set_fritz_device(cmd, args, wlan_index)
        if avm_data_type == 'wlanconfig' and to_be_set_value:
            self.set_wlan_time_remaining(index)
        if self.debug_log:
            self.logger.debug('Setting command successfully sent.')

        # handle readafterwrite
        if readafterwrite:
            self._plugin_instance.schedule_read_after_write(
                item, avm_data_type, readafterwrite, to_be_set_value, lambda: self._read_back(avm_data_type, index)
            )

    def _read_back(self, avm_data_type: str, index):
        """Read the current value from the device; raises FritzHttpInterfaceError if there is no valid value"""
        data = self._poll_fritz_device(avm_data_type, index, enforce_read=True)
        if data is None or (isinstance(data, int) and data in self.ERROR_CODES):
            raise FritzHttpInterfaceError(
                f'No valid value for {avm_data_type}: {data} {self.ERROR_CODES.get(data, "")}'
            )
        return data

    def close(self) -> None:
        """Close the HTTP session."""
        self._session.close()

    def _build_url(self) -> str:
        """
        Builds a request url

         :return: string of the url, dependent on settings of the FritzDevice
        """
        if self.ssl:
            url_prefix = 'https'
        else:
            url_prefix = 'http'
        url = f'{url_prefix}://{self.host}:{self.port}'

        return url

    def _get_default_connection_service(self):

        _default_connection_service = self._poll_fritz_device('default_connection_service', enforce_read=True)

        if isinstance(_default_connection_service, int):
            self.logger.error(f'Unable to determine default_connection_service. Error {_default_connection_service}.')
            return
        elif isinstance(_default_connection_service, str):
            if 'PPP' in _default_connection_service:
                return 'PPP'
            elif 'IP' in _default_connection_service:
                return 'IP'

    def item_list(self):
        return self._plugin_instance.get_tr064_items()

    def manufacturer_name(self):
        return self._poll_fritz_device('manufacturer')

    def manufacturer_oui(self):
        return self._poll_fritz_device('manufacturer_oui')

    def model_name(self):
        return self._poll_fritz_device('model_name')

    def product_class(self):
        return self._poll_fritz_device('product_class')

    def description(self):
        return self._poll_fritz_device('description')

    def safe_port(self):
        return self._poll_fritz_device('security_port')

    def is_fritzbox(self):
        try:
            model_name = self.model_name()
        except AttributeError as e:
            self.logger.error(
                f"Could now find out if '{self.product_class()}' represents a Fritzbox. Error {e!r} occurred."
            )
            return False

        if not isinstance(model_name, str):
            self.logger.error(f'Could not determine if device is a Fritzbox: unexpected model name {model_name!r}.')
            return False
        return 'box' in model_name.lower()

    def is_repeater(self):
        try:
            product_class = self.product_class()
        except AttributeError as e:
            self.logger.error(
                f"Could now find out if '{self.product_class()}' represents a Repeater. Error {e!r} occurred."
            )
            return False

        if not isinstance(product_class, str):
            self.logger.error(
                f'Could not determine if device is a Repeater: unexpected product class {product_class!r}.'
            )
            return False
        return 'repeater' in product_class.lower()

    def wlan_devices_count(self):
        wlan_devices = self.get_wlan_devices()
        if wlan_devices:
            return wlan_devices.get('TotalAssociations')
        else:
            return 0

    # ----------------------------------
    # Update methods
    # ----------------------------------
    def cyclic_item_update(self, read_all: bool = False):
        """Updates Item Values"""

        if not self._plugin_instance.alive:
            return

        current_time = int(time.time())

        # values read in the meantime by other functions are outdated
        self._clear_data_cache()

        # iterate over items and get data
        item_count = 0
        for item in self.item_list():
            if not self._plugin_instance.alive:
                return

            if not self.connected:
                self.logger.warning('FritzDevice not connected. No update of item values possible.')
                return

            # get item config
            item_config = self._plugin_instance.get_item_config(item)
            avm_data_type = item_config['avm_data_type']
            index = item_config['index']
            cycle = item_config['avm_data_cycle']
            next_time = item_config['next_update']
            error_count = item_config['error_count']

            # check if item is blacklisted
            if error_count >= ERROR_COUNT_TO_BE_BLACKLISTED:
                continue

            # read items with cycle == 0 just at init
            if cycle == 0 and self.initial_read_done and not read_all:
                self.logger.debug(f'Item {item.property.path} just read at init. No further update.')
                continue

            # check if item is already due
            if next_time > current_time and not read_all:
                self.logger.debug(f'Item {item.property.path} is not due yet.')
                continue

            # check, if client_igd exists when avm_data_type startswith 'wan_current' are due
            if avm_data_type.startswith('wan_current') and self.client_igd is None:
                self.logger.debug(
                    f"Skipping item {item.property.path} with avm_data_type 'wan_current' since not client für IGD is available."
                )
                continue

            self.logger.debug(
                f'Item={item.property.path} with avm_data_type={avm_data_type} and index={index} will be updated'
            )

            # get data and set item value
            item_count += 1
            self._reachable = True
            successful = self._update_item_value(item, avm_data_type, index)

            # do not wait for the timeout of each item, if the device is not reachable
            if not self._reachable:
                # start the next run with the other items, as the device may just not answer the request of this item
                item_config['next_update'] = current_time + (cycle or self.RETRY_DELAY)
                self.logger.info('FritzDevice is not reachable. Remaining items will be updated in the next run.')
                self._clear_data_cache()
                return

            if successful:
                # just consecutive errors are counted
                item_config['error_count'] = 0
            elif self.use_tr064_blacklist:
                error_count += 1
                self.logger.debug(
                    f'{item.property.path} caused error. New error_count: {error_count}. Item will be blacklisted after {ERROR_COUNT_TO_BE_BLACKLISTED} consecutive errors.'
                )
                item_config['error_count'] = error_count
                if error_count >= ERROR_COUNT_TO_BE_BLACKLISTED:
                    self.logger.info(
                        f'Item {item.property.path} is blacklisted due to errors in the last update cycles. Item will be ignored.'
                    )

            # set next due date
            item_config['next_update'] = current_time + cycle

        # clear data cache dict after update cycle
        self._clear_data_cache()

        # set initial_read_done to True
        self.initial_read_done = True

        self.logger.debug(f'Update of {item_count} TR064-Items took {int(time.time()) - current_time}s')

    def _update_item_value(self, item, avm_data_type: str, index: str) -> bool:
        """Polls data and set item value; Return False if the item caused an error, else True"""

        try:
            vpn_identifier = None
            if avm_data_type in (
                'device_vpn',
                'device_connection_location',
                'device_connection_type',
                'network_device',
            ):
                vpn_identifier = item.find_attribute_with_instance(
                    'avm_vpn_hostname', None, level=2, plugin=self._plugin_instance
                )

            data = self._poll_fritz_device(avm_data_type, index, vpn_identifier=vpn_identifier)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            # this is no error of the item
            self._reachable = False
            self.logger.warning(f'Item {item.property.path} not updated, device is not reachable: {type(e).__name__}')
            return True
        except Exception as e:
            self.logger.error(
                f'Error {e!r} occurred during update of item={item} with avm_data_type={avm_data_type} and index={index}. Check item configuration regarding supported/activated function of AVM device. '
            )
            return False

        if isinstance(data, int) and data in self.ERROR_CODES:
            self.logger.warning(
                f"Error {data} '{self.ERROR_CODES.get(data, None)}' occurred during update of item={item} with avm_data_type={avm_data_type} and index={index}. Check item configuration regarding supported/activated function of AVM device. "
            )
            return False

        # the item keeps its value, if there is no value, e.g. if the device is not reachable
        if data is not None:
            item(data, self._plugin_instance.get_fullname())
        return True

    def _get_state(self, avm_data_type: str, index: int) -> Union[bool, None]:
        """Read a state from the device; Return None, if it is not available"""
        data = self._poll_fritz_device(avm_data_type, index, enforce_read=True)
        return data if isinstance(data, bool) else None

    def _poll_fritz_device(self, avm_data_type: str, index=None, enforce_read: bool = False, vpn_identifier=None):
        """
        Poll Fritz Device, feed dictionary and return data

        :param avm_data_type:   data item to be called
        :param index:           index or avm_data_type
        :param enforce_read:    reading of data from fritz device will be enforced (currently cached data will not be used)
        """
        link_ppp = {
            'wan_connection_status': (
                'WANConnectionDevice',
                'WANPPPConnection',
                'GetInfo',
                None,
                'NewConnectionStatus',
            ),
            'wan_connection_error': (
                'WANConnectionDevice',
                'WANPPPConnection',
                'GetInfo',
                None,
                'NewLastConnectionError',
            ),
            'wan_is_connected': ('WANConnectionDevice', 'WANPPPConnection', 'GetInfo', None, 'NewConnectionStatus'),
            'wan_uptime': ('WANConnectionDevice', 'WANPPPConnection', 'GetInfo', None, 'NewUptime'),
            'wan_ip': ('WANConnectionDevice', 'WANPPPConnection', 'GetExternalIPAddress', None, 'NewExternalIPAddress'),
            'wan_ip_v6': (
                'WANConnectionDevice',
                'WANIPConnection',
                'X_AVM_DE_GetExternalIPv6Address',
                None,
                'NewExternalIPv6Address',
            ),
        }

        link_ip = {
            'wan_connection_status': ('WANConnectionDevice', 'WANIPConnection', 'GetInfo', None, 'NewConnectionStatus'),
            'wan_connection_error': (
                'WANConnectionDevice',
                'WANIPConnection',
                'GetInfo',
                None,
                'NewLastConnectionError',
            ),
            'wan_is_connected': ('WANConnectionDevice', 'WANIPConnection', 'GetInfo', None, 'NewConnectionStatus'),
            'wan_uptime': ('WANConnectionDevice', 'WANIPConnection', 'GetInfo', None, 'NewUptime'),
            'wan_ip': ('WANConnectionDevice', 'WANIPConnection', 'GetExternalIPAddress', None, 'NewExternalIPAddress'),
            'wan_ip_v6': (
                'WANConnectionDevice',
                'WANIPConnection',
                'X_AVM_DE_GetExternalIPv6Address',
                None,
                'NewExternalIPv6Address',
            ),
        }

        link = {
            # 'avm_data_type':              ('Device',                'Service',                  'Action',                        'In_Argument',      'Out_Argument'),
            'manufacturer': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewManufacturerName'),
            'product_class': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewProductClass'),
            'manufacturer_oui': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewManufacturerOUI'),
            'model_name': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewModelName'),
            'description': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewDescription'),
            'uptime': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewUpTime'),
            'serial_number': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewSerialNumber'),
            'software_version': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewSoftwareVersion'),
            'hardware_version': ('InternetGatewayDevice', 'DeviceInfo', 'GetInfo', None, 'NewHardwareVersion'),
            'device_log': ('InternetGatewayDevice', 'DeviceInfo', 'GetDeviceLog', None, 'NewDeviceLog'),
            'security_port': ('InternetGatewayDevice', 'DeviceInfo', 'GetSecurityPort', None, 'NewSecurityPort'),
            'myfritz_status': ('InternetGatewayDevice', 'X_AVM_DE_MyFritz', 'GetInfo', None, 'NewEnabled'),
            'tam': ('InternetGatewayDevice', 'X_AVM_DE_TAM', 'GetInfo', 'NewIndex', 'NewEnable'),
            'tam_name': ('InternetGatewayDevice', 'X_AVM_DE_TAM', 'GetInfo', 'NewIndex', 'NewName'),
            'tamlist_url': ('InternetGatewayDevice', 'X_AVM_DE_TAM', 'GetMessageList', 'NewIndex', 'NewURL'),
            'aha_device': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewSwitchState',
            ),
            'hkr_device': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewHkrSetVentilStatus',
            ),
            'set_temperature': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewFirmwareVersion',
            ),
            'temperature': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewTemperatureCelsius',
            ),
            'set_temperature_reduced': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewHkrReduceTemperature',
            ),
            'set_temperature_comfort': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewHkrComfortTemperature',
            ),
            'firmware_version': (
                'InternetGatewayDevice',
                'X_AVM_DE_Homeauto',
                'GetSpecificDeviceInfos',
                'NewAIN',
                'NewFirmwareVersion',
            ),
            'number_of_deflections': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetNumberOfDeflections',
                None,
                'NewNumberOfDeflections',
            ),
            'deflection_details': ('InternetGatewayDevice', 'X_AVM_DE_OnTel', 'GetDeflection', 'NewDeflectionId', None),
            'deflections_details': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflections',
                None,
                'NewDeflectionList',
            ),
            'deflection_enable': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewEnable',
            ),
            'deflection_type': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewType',
            ),
            'deflection_number': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewNumber',
            ),
            'deflection_to_number': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewDeflectionToNumber',
            ),
            'deflection_mode': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewMode',
            ),
            'deflection_outgoing': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewOutgoing',
            ),
            'deflection_phonebook_id': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetDeflection',
                'NewDeflectionId',
                'NewPhonebookID',
            ),
            'calllist_url': ('InternetGatewayDevice', 'X_AVM_DE_OnTel', 'GetCallList', None, 'NewCallListURL'),
            'phonebook_url': (
                'InternetGatewayDevice',
                'X_AVM_DE_OnTel',
                'GetPhonebook',
                'NewPhonebookID',
                'NewPhonebookURL',
            ),
            'call_origin': ('InternetGatewayDevice', 'X_VoIP', 'X_AVM_DE_DialGetConfig', None, 'NewX_AVM_DE_PhoneName'),
            'phone_name': (
                'InternetGatewayDevice',
                'X_VoIP',
                'X_AVM_DE_GetPhonePort',
                'NewIndex',
                'NewX_AVM_DE_PhoneName',
            ),
            'default_connection_service': (
                'InternetGatewayDevice',
                'Layer3Forwarding',
                'GetDefaultConnectionService',
                None,
                'NewDefaultConnectionService',
            ),
            'wan_upstream': ('WANDevice', 'WANDSLInterfaceConfig', 'GetInfo', None, 'NewUpstreamCurrRate'),
            'wan_downstream': ('WANDevice', 'WANDSLInterfaceConfig', 'GetInfo', None, 'NewDownstreamCurrRate'),
            'wan_total_packets_sent': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetTotalPacketsSent',
                None,
                'NewTotalPacketsSent',
            ),
            'wan_total_packets_received': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetTotalPacketsReceived',
                None,
                'NewTotalPacketsReceived',
            ),
            'wan_current_packets_sent': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetAddonInfos',
                None,
                'NewPacketSendRate',
            ),
            'wan_current_packets_received': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetAddonInfos',
                None,
                'NewPacketReceiveRate',
            ),
            'wan_total_bytes_sent': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetTotalBytesSent',
                None,
                'NewTotalBytesSent',
            ),
            'wan_total_bytes_received': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetTotalBytesReceived',
                None,
                'NewTotalBytesReceived',
            ),
            'wan_current_bytes_sent': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetAddonInfos',
                None,
                'NewByteSendRate',
            ),
            'wan_current_bytes_received': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetAddonInfos',
                None,
                'NewByteReceiveRate',
            ),
            'wan_link': (
                'WANDevice',
                'WANCommonInterfaceConfig',
                'GetCommonLinkProperties',
                None,
                'NewPhysicalLinkStatus',
            ),
            'wlanconfig': ('LANDevice', 'WLANConfiguration', 'GetInfo', 'NewWLAN', 'NewEnable'),
            'wlanconfig_ssid': ('LANDevice', 'WLANConfiguration', 'GetInfo', 'NewWLAN', 'NewSSID'),
            'wlan_guest_time_remaining': (
                'LANDevice',
                'WLANConfiguration',
                'X_AVM_DE_GetWLANExtInfo',
                'NewWLAN',
                'NewX_AVM_DE_TimeRemain',
            ),
            'wlan_associates': (
                'LANDevice',
                'WLANConfiguration',
                'GetTotalAssociations',
                'NewWLAN',
                'NewTotalAssociations',
            ),
            'wps_status': ('LANDevice', 'WLANConfiguration', 'X_AVM_DE_GetWPSInfo', 'NewWLAN', 'NewX_AVM_DE_WPSStatus'),
            'wps_mode': ('LANDevice', 'WLANConfiguration', 'X_AVM_DE_GetWPSInfo', 'NewWLAN', 'NewX_AVM_DE_WPSMode'),
            'wps_active': ('LANDevice', 'WLANConfiguration', 'X_AVM_DE_GetWPSInfo', 'NewWLAN', 'NewX_AVM_DE_WPSMode'),
            'wlandevice_url': (
                'LANDevice',
                'WLANConfiguration',
                'X_AVM_DE_GetWLANDeviceListPath',
                'NewWLAN',
                'NewX_AVM_DE_WLANDeviceListPath',
            ),
            'device_ip': ('LANDevice', 'Hosts', 'GetSpecificHostEntry', 'NewMACAddress', 'NewIPAddress'),
            'device_connection_type': (
                'LANDevice',
                'Hosts',
                'GetSpecificHostEntry',
                'NewMACAddress',
                'NewInterfaceType',
            ),
            'device_hostname': ('LANDevice', 'Hosts', 'GetSpecificHostEntry', 'NewMACAddress', 'NewHostName'),
            'network_device': ('LANDevice', 'Hosts', 'GetSpecificHostEntry', 'NewMACAddress', 'NewActive'),
            'connection_status': ('LANDevice', 'Hosts', 'GetSpecificHostEntry', 'NewMACAddress', 'NewActive'),
            'is_host_active': ('LANDevice', 'Hosts', 'GetSpecificHostEntry', 'NewMACAddress', 'NewActive'),
            'number_of_hosts': ('LANDevice', 'Hosts', 'GetHostNumberOfEntries', None, 'NewHostNumberOfEntries'),
            'host_info': ('LANDevice', 'Hosts', 'GetGenericHostEntry', 'NewIndex', None),
            'hosts_url': ('LANDevice', 'Hosts', 'X_AVM_DE_GetHostListPath', None, 'NewX_AVM_DE_HostListPath'),
            'mesh_url': ('LANDevice', 'Hosts', 'X_AVM_DE_GetMeshListPath', None, 'NewX_AVM_DE_MeshListPath'),
        }

        link2 = {
            'tam_total_message_number': (
                'get_tam_message_count',
                {'count_type': 'total', 'enforce_read': enforce_read},
            ),
            'tam_new_message_number': ('get_tam_message_count', {'count_type': 'new', 'enforce_read': enforce_read}),
            'tam_old_message_number': ('get_tam_message_count', {'count_type': 'old', 'enforce_read': enforce_read}),
            'wlan_total_associates': ('wlan_devices_count', None),
            'hosts_info': ('get_hosts_dict', {'enforce_read': enforce_read}),
            'hosts_count': ('get_hosts_count', {'enforce_read': enforce_read}),
            'mesh_topology': ('get_mesh_topology', None),
            'device_vpn': ('get_host_vpn', {'enforce_read': enforce_read}),
        }

        # turn data to True if string is as listed
        str_to_bool = {
            'wan_is_connected': 'Connected',
            'wan_link': 'Up',
            'wps_active': 'active',
            'wlanconfig': '1',
            'tam': '1',
            'deflection_enable': '1',
            'myfritz_status': '1',
        }

        # Update link dict depending on connection type
        if self.default_connection_service == 'PPP':
            link.update(link_ppp)
        elif self.default_connection_service == 'IP':
            link.update(link_ip)

        # define client
        client = 'client'
        if avm_data_type.startswith('wan_current') or avm_data_type == 'wan_ip_v6':
            client = 'client_igd'

        if vpn_identifier and avm_data_type == 'device_vpn':
            return self.get_host_vpn(vpn_identifier=vpn_identifier, enforce_read=enforce_read)
        if avm_data_type == 'network_device' and vpn_identifier:
            local_active = self.is_host_active(index, enforce_read) if index is not None else False
            return bool(local_active or self.get_host_vpn(vpn_identifier=vpn_identifier, enforce_read=enforce_read))
        if avm_data_type == 'device_connection_type' and vpn_identifier:
            local_active = self.is_host_active(index, enforce_read) if index is not None else False
            if not local_active and self.get_host_vpn(vpn_identifier=vpn_identifier, enforce_read=enforce_read):
                return 'VPN'
        if avm_data_type == 'device_connection_location':
            local_active = self.is_host_active(index, enforce_read) if index is not None else False
            remote_active = self.get_host_vpn(index=index, vpn_identifier=vpn_identifier, enforce_read=enforce_read)
            if local_active:
                return 'local'
            if remote_active:
                return 'remote'
            return 'offline'

        # check if avm_data_type is linked and gather data
        if avm_data_type in link:
            device, service, action, in_arg, out_arg = link[avm_data_type]
            if in_arg is not None and index is None:
                self.logger.warning(
                    f"avm_data_type={avm_data_type} used but required index '{in_arg[3:]}' not given. Request will be aborted."
                )
                return
            data = self._poll_data(client, device, service, action, in_arg, out_arg, index, enforce_read)
        elif avm_data_type in link2:
            attr, arg = link2[avm_data_type]
            if not arg and index is not None:
                arg = {'index': index}
                data = getattr(self, attr)(**arg)
            elif arg and index is not None:
                arg.update({'index': index})
                data = getattr(self, attr)(**arg)
            elif arg and index is None:
                data = getattr(self, attr)(**arg)
            else:
                data = getattr(self, attr)()
        else:
            return

        # correct data / adapt type of data
        if avm_data_type in str_to_bool:
            # keep error codes and missing values, they must not be taken for False
            if isinstance(data, str):
                data = data == str_to_bool[avm_data_type]
        elif avm_data_type == 'aha_device':
            # keep error codes and missing values, they must not be taken for OFF
            data = {'ON': True, 'OFF': False}.get(data, data)

        # return result
        return data

    def _poll_data(
        self,
        client: str,
        device: str,
        service: str,
        action: str,
        in_argument=None,
        out_argument=None,
        in_argument_value=None,
        enforce_read: bool = False,
    ):
        """
        Get update data for cache dict; poll data if not yet cached from fritz device
        """
        # self.logger.warning(f"_get_update_data called with device={device}, service={service}, action={action}, in_argument={in_argument}, out_argument={out_argument}, in_argument_value={in_argument_value}, enforce_read={enforce_read}")

        data_args = []
        cache_dict_key = f'{device}_{service}_{action}_{in_argument}_{in_argument_value}'

        # create data_string for polling data from tr064 client
        if in_argument is None:
            data_args = [('attr', client), ('attr', device), ('attr', service), ('attr', action), ('arg', None)]
        elif in_argument_value is not None:
            if service.lower().startswith('wlan'):
                data_args = [
                    ('attr', client),
                    ('attr', device),
                    ('attr', service),
                    ('sub', in_argument_value),
                    ('attr', action),
                    ('arg', None),
                ]
            else:
                data_args = [
                    ('attr', client),
                    ('attr', device),
                    ('attr', service),
                    ('attr', action),
                    ('arg', {in_argument: in_argument_value}),
                ]

        if not data_args:
            return

        # poll data from tr064 client
        if cache_dict_key not in self._data_cache or enforce_read:
            try:
                data = walk_nodes(self, data_args)
            except Exception as e:
                if isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
                    self._reachable = False
                self.logger.warning(f"Poll data from TR064 Client caused Error '{e}'")
                return
            else:
                self._data_cache[cache_dict_key] = data
        else:
            data = self._data_cache.get(cache_dict_key)

        # return data
        if isinstance(data, int) and 99 < data < 1000:
            self.logger.info(
                f"Response was ErrorCode: {data} '{self.ERROR_CODES.get(data, 'unknown')}' for self.{client}.{device}.{service}.{action}()"
            )
            return data
        elif out_argument:
            try:
                get_value = getattr(data, 'get', None)
                if callable(get_value):
                    return get_value(out_argument)
                self.logger.warning(
                    f"Poll data from TR064 Client returned unexpected response type '{type(data).__name__}'"
                )
            except Exception as e:
                self.logger.warning(f"Poll data from TR064 Client caused Error '{e}'")
        else:
            return data

    def _set_fritz_device(self, avm_data_type: str, args=None, wlan_index=None):
        """Set AVM Device based on avm_data_type and args"""
        if self.debug_log:
            self.logger.debug(
                f'_set_fritz_device called: avm_data_type={avm_data_type}, args={args}, wlan_index{wlan_index}'
            )

        link = {
            'set_call_origin': ('InternetGatewayDevice', 'X_VoIP', 'X_AVM_DE_DialSetConfig'),
            'set_tam': ('InternetGatewayDevice', 'X_AVM_DE_TAM', 'SetEnable'),
            'set_aha_device': ('InternetGatewayDevice', 'X_AVM_DE_Homeauto', 'SetSwitch'),
            'set_deflection': ('InternetGatewayDevice', 'X_AVM_DE_OnTel', 'SetDeflectionEnable'),
            'set_wlan': ('LANDevice', 'WLANConfiguration', 'SetEnable'),
            'set_wps': ('LANDevice', 'WLANConfiguration', 'X_AVM_DE_SetWPSEnable'),
            'reboot': ('InternetGatewayDevice', 'DeviceConfig', 'Reboot'),
            'wol': ('LANDevice', 'Hosts', 'X_AVM_DE_GetAutoWakeOnLANByMACAddress'),
            'reconnect_ppp': ('WANConnectionDevice', 'WANPPPConnection', 'ForceTermination'),
            'reconnect_ipp': ('WANConnectionDevice', 'WANIPConnection', 'ForceTermination'),
            'start_call': ('InternetGatewayDevice', 'X_VoIP', 'X_AVM_DE_DialNumber'),
            'cancel_call': ('InternetGatewayDevice', 'X_VoIP', 'X_AVM_DE_DialHangup'),
        }

        if avm_data_type not in link:
            return

        device, service, action = link[avm_data_type]
        if self.debug_log:
            self.logger.debug(f'avm_data_type={avm_data_type} -> {device}.{service}.{action}')

        if service.lower().startswith('wlan'):
            if wlan_index is None:
                return
            cmd_args = [
                ('attr', 'client'),
                ('attr', device),
                ('attr', service),
                ('sub', wlan_index),
                ('attr', action),
                ('arg', args),
            ]
        elif args is None:
            cmd_args = [('attr', 'client'), ('attr', device), ('attr', service), ('attr', action), ('arg', None)]
        else:
            cmd_args = [('attr', 'client'), ('attr', device), ('attr', service), ('attr', action), ('arg', args)]

        try:
            response = walk_nodes(self, cmd_args)
        except Exception as e:
            self.logger.warning(f"Set FritzDevice with TR064 Client caused Error '{e}'")
            return

        if self.debug_log:
            self.logger.debug(f'response={response} for cmd={cmd_args}.')

        # return response
        if isinstance(response, int) and 99 < response < 1000:
            self.logger.info(
                f"Response was ErrorCode: {response} '{self.ERROR_CODES.get(response, None)}' for cmd={cmd_args}"
            )
            return
        return response

    def _clear_data_cache(self):
        """
        Clears _data_cache dict and put needed content back
        """
        self._data_cache.clear()

    def _get_list_url(self, avm_data_type: str, index: Union[int, None] = None) -> str:
        """Read the url of a list; Return an empty string, if it is not available"""
        url = self._poll_fritz_device(avm_data_type, index, enforce_read=True)
        return url if isinstance(url, str) else ''

    def _request(self, url: str, timeout: int, verify: bool):
        """
        Do get request and return response
        """
        request = requests.get(url, timeout=timeout, verify=verify)
        if request.status_code == 200:
            return request
        else:
            self.logger.error(f'Request to URL={url} failed with {request.status_code}')
            request.raise_for_status()

    # ----------------------------------
    # Fritz Device methods, reboot, wol, reconnect
    # ----------------------------------

    def reboot(self):
        """
        Reboots the FritzDevice

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/deviceconfigSCPD.pdf
        """
        # self.client.InternetGatewayDevice.DeviceConfig.Reboot()
        return self._set_fritz_device('reboot')

    def reconnect(self):
        """
        Reconnects the FritzDevice to the WAN

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/wanipconnSCPD.pdf
              http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/wanpppconnSCPD.pdf
        """
        # default_connection_service can be None, e.g. for repeaters
        try:
            if 'PPP' in self.default_connection_service:
                # self.client.WANConnectionDevice.WANPPPConnection.ForceTermination()
                return self._set_fritz_device('reconnect_ppp')
        except TypeError:
            pass

        # self.client.WANConnectionDevice.WANIPConnection.ForceTermination()
        return self._set_fritz_device('reconnect_ipp')

    def wol(self, mac_address: str):
        """
        Sends a WOL (WakeOnLAN) command to a MAC address

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/hostsSCPD.pdf

        :param mac_address: MAC address of the device to wake up
        """
        # self.client.LANDevice.Hosts.X_AVM_DE_GetAutoWakeOnLANByMACAddress(NewMACAddress=mac_address)
        args = {'NewMACAddress': mac_address}
        return self._set_fritz_device('wol', args)

    # ----------------------------------
    # caller methods
    # ----------------------------------
    def get_call_origin(self):
        """
        Gets the phone name, currently set as call_origin.

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_voipSCPD.pdf
        :return: String phone name
        """
        # phone_name = self.client.InternetGatewayDevice.X_VoIP.X_AVM_DE_DialGetConfig()['NewX_AVM_DE_PhoneName']
        phone_name = self._poll_fritz_device('call_origin', enforce_read=True)

        if not phone_name:
            self.logger.error('No call origin available.')
        return phone_name

    def get_phone_name(self, index: int = 1):
        """
        Get the phone name at a specific index. The returned value can be used as phone_name for set_call_origin.

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_voipSCPD.pdf

        :param index: Parameter is an INT, starting from 1. In case an index does not exist, an error is logged.
        :return: String phone name
        """
        # phone_name = self.client.InternetGatewayDevice.X_VoIP.X_AVM_DE_GetPhonePort()['NewX_AVM_DE_PhoneName']
        phone_name = self._poll_fritz_device('phone_name', index, enforce_read=True)

        if not phone_name:
            self.logger.error(f'No phone name available at provided index {index}')
        return phone_name

    def set_call_origin(self, phone_name: str):
        """
        Sets the call origin, e.g. before running 'start_call'

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_voipSCPD.pdf

        :param phone_name: full phone identifier, could be e.g. '**610' for an internal device
        """
        # self.client.InternetGatewayDevice.X_VoIP.X_AVM_DE_DialSetConfig(NewX_AVM_DE_PhoneName=phone_name.strip())
        args = {'NewX_AVM_DE_PhoneName': phone_name.strip()}
        return self._set_fritz_device('set_call_origin', args)

    def start_call(self, phone_number: str):
        """
        Triggers a call for a given phone number

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_voipSCPD.pdf

        :param phone_number: full phone number to call
        """
        # self.client.InternetGatewayDevice.X_VoIP.X_AVM_DE_DialNumber(NewX_AVM_DE_PhoneNumber=phone_number.strip())
        args = {'NewX_AVM_DE_PhoneNumber': phone_number.strip()}
        return self._set_fritz_device('start_call', args)

    def cancel_call(self):
        """
        Cancels an active call

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_voipSCPD.pdf
        """
        # self.client.InternetGatewayDevice.X_VoIP.X_AVM_DE_DialHangup()
        return self._set_fritz_device('cancel_call')

    def get_contact_name_by_phone_number(self, phone_number: str = '', phonebook_id: int = 0) -> str:
        """Get contact from phone book by phone number"""
        if phone_number.endswith('#'):
            phone_number = phone_number.strip('#')

        # phonebook_url = self.client.InternetGatewayDevice.X_AVM_DE_OnTel.GetPhonebook(NewPhonebookID=phonebook_id)['NewPhonebookURL']
        phonebook_url = self._get_list_url('phonebook_url', phonebook_id)
        if not phonebook_url:
            return phone_number

        phonebooks = request_response_to_xml(self._request(phonebook_url, self._timeout, self.verify))
        # the complete number has priority; a number without area code is accepted, if it is not too short
        searched_number = normalize_phone_number(phone_number)
        partial_match = None
        for contact in phonebooks.iter('contact'):
            for number in contact.findall('.//number'):
                contact_number = normalize_phone_number(number.text)
                name = contact.findtext('.//realName')
                if not searched_number or not contact_number or not name:
                    continue
                if is_same_phone_number(searched_number, contact_number):
                    return name
                if len(searched_number) >= 5 and contact_number.endswith(searched_number):
                    partial_match = partial_match or name

        return partial_match or phone_number

    def get_phone_numbers_by_name(self, name: str = '', phonebook_id: int = 0) -> dict:
        """Get phone number from phone book by contact"""
        result_numbers = {}

        # phonebook_url = self.client.InternetGatewayDevice.X_AVM_DE_OnTel.GetPhonebook(NewPhonebookID=phonebook_id)['NewPhonebookURL']
        phonebook_url = self._get_list_url('phonebook_url', phonebook_id)
        if not phonebook_url:
            return {}

        phonebooks = request_response_to_xml(self._request(phonebook_url, self._timeout, self.verify))
        if phonebooks is not None:
            for phonebook in phonebooks.iter('phonebook'):
                for contact in phonebook.iter('contact'):
                    for real_name in contact.findall('.//realName'):
                        if name.lower() in real_name.text.lower():
                            result_numbers[real_name.text] = []
                            for number in contact.findall('.//number'):
                                if number.text:
                                    result_number_dict = dict()
                                    result_number_dict['number'] = number.text.strip()
                                    # result_number_dict['type'] = tel_type[number.attrib["type"]]
                                    result_number_dict['type'] = number.attrib['type']
                                    result_numbers[real_name.text].append(result_number_dict)
            return result_numbers
        else:
            self.logger.error('Phonebook not available on the FritzDevice')
            return {}

    def get_calllist(self, filter_incoming: str = '') -> list:
        """request calllist from AVM Device"""
        calllist_url = self._get_list_url('calllist_url')

        if not calllist_url:
            return []

        calllist = request_response_to_xml(self._request(calllist_url, self._timeout, self.verify))

        if calllist is not None:
            result_entries = []
            for calllist_entry in calllist.iter('Call'):
                result_entry = {}
                progress = True
                if len(filter_incoming) > 0:
                    call_type_element = calllist_entry.find('Type')
                    call_type = call_type_element.text
                    if call_type == '1' or call_type == '2':
                        called_number = calllist_entry.find('CalledNumber').text
                        if filter_incoming not in called_number:
                            progress = False

                if progress:
                    attributes = [
                        'Id',
                        'Type',
                        'Caller',
                        'Called',
                        'CalledNumber',
                        'Name',
                        'Numbertype',
                        'Device',
                        'Port',
                        'Date',
                        'Duration',
                    ]
                    for attribute in attributes:
                        attribute_value = calllist_entry.find(attribute)
                        if attribute_value is not None:
                            if attribute != 'Date':
                                result_entry[attribute] = attribute_value.text
                            else:
                                result_entry[attribute] = datetime.datetime.strptime(
                                    attribute_value.text, '%d.%m.%y %H:%M'
                                )
                    result_entries.append(result_entry)
            return result_entries
        else:
            self.logger.error('Calllist not available on the FritzDevice')
            return []

    # ----------------------------------
    # logs methods
    # ----------------------------------
    def get_device_log_from_tr064(self) -> list[str]:
        """
        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/deviceinfoSCPD.pdf

        Gets the Device Log via TR-064; the item with avm_data_type 'device_log' contains it as continuous text
        :return: List of Device Log Entries, empty if the log is not available
        """
        # device_log = self.client.InternetGatewayDevice.DeviceInfo.GetDeviceLog()['NewDeviceLog']
        device_log = self._poll_fritz_device('device_log', enforce_read=True)
        if not isinstance(device_log, str):
            return []
        return [entry for entry in device_log.splitlines() if entry.strip()]

    def get_device_log_from_tr064_separated(self):

        data = self.get_device_log_from_tr064()

        if data:
            # cut data if needed
            if self.log_entry_count:
                data = data[: self.log_entry_count]

            # bring data to needed format
            log_list = []
            for text in data:
                l_date = text[:8]
                l_time = text[9:17]
                l_text = text[18:]
                l_cat = '-'
                l_type = '-'
                # l_ts = int(datetime.datetime.timestamp(datetime.datetime.strptime(text[:17], '%d.%m.%y %H:%M:%S')))
                # log_list.append([l_text, l_type, l_cat, l_ts, l_date, l_time])
                dt = datetime.datetime.strptime(f'{l_date} {l_time}', '%d.%m.%y %H:%M:%S').strftime('%d.%m.%Y %H:%M:%S')
                log_list.append([dt, l_text, l_type, l_cat])

            return log_list

    # ----------------------------------
    # wlan methods
    # ----------------------------------
    def set_wlan(self, wlan_index: int, new_enable: bool = False):
        """
        Set WLAN to ON/OFF

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/wlanconfigSCPD.pdf
        """
        if self.debug_log:
            self.logger.debug(f'set_wlan called: wlan_index={wlan_index}, new_enable={new_enable}')

        # self.client.LANDevice.WLANConfiguration[wlan_index].SetEnable(NewEnable=int(new_enable))
        args = {'NewEnable': int(new_enable)}
        response = self._set_fritz_device('set_wlan', args, wlan_index)

        # check if remaining time is set as item
        self.set_wlan_time_remaining(wlan_index)

        return response

    def set_wlan_time_remaining(self, wlan_index: int):
        """look for item and set time remaining"""
        for item in self.item_list():  # search for guest time remaining item.
            if (
                self._plugin_instance.get_item_config(item)['avm_data_type'] == 'wlan_guest_time_remaining'
                and self._plugin_instance.get_item_config(item)['index'] == wlan_index
            ):
                data = self._poll_fritz_device('wlan_guest_time_remaining', wlan_index, enforce_read=True)
                if data is not None:
                    item(data, self._plugin_instance.get_fullname())

    def get_wlan(self, wlan_index: int):
        """
        Get WLAN ON/OFF State

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/wlanconfigSCPD.pdf
        """
        if self.debug_log:
            self.logger.debug(f'get_wlan called: wlan_index={wlan_index}')

        return self._get_state('wlanconfig', wlan_index)

    def get_wlan_devices(self, wlan_index: int = 0):
        """Get all WLAN Devices connected to AVM-Device"""
        # wlandevice_url = self.client.LANDevice.WLANConfiguration[wlan_index].X_AVM_DE_GetWLANDeviceListPath()['NewX_AVM_DE_WLANDeviceListPath']
        wlandevice_url = self._get_list_url('wlandevice_url', wlan_index)

        if not wlandevice_url:
            return

        url = f'{self._build_url()}{wlandevice_url}'
        wlandevices_xml = request_response_to_xml(self._request(url, self._timeout, self.verify))
        if wlandevices_xml is None:
            return

        return lxml_element_to_dict(wlandevices_xml)

    def set_wps(self, wlan_index: int, wps_enable: bool = False):
        """
        Sets WPS at AVM device ON/OFF

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/wlanconfigSCPD.pdf
        """
        if self.debug_log:
            self.logger.debug(f'set_wps called: wlan_index={wlan_index}, wps_enable={wps_enable}')

        # self.client.LANDevice.WLANConfiguration[wlan_index].X_AVM_DE_SetWPSEnable(NewX_AVM_DE_WPSEnable=int(wps_enable))
        args = {'NewX_AVM_DE_WPSEnable': int(wps_enable)}
        return self._set_fritz_device('set_wps', args, wlan_index)

    def get_wps(self, wlan_index: int):
        """
        Get WPS state

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/wlanconfigSCPD.pdf
        """
        if self.debug_log:
            self.logger.debug(f'get_wps called: wlan_index={wlan_index}')

        status = self._poll_fritz_device('wps_status', wlan_index, enforce_read=True)

        return status == 'active'

    # ----------------------------------
    # tam methods
    # ----------------------------------
    def set_tam(self, tam_index: int = 0, new_enable: bool = False):
        """
        Set TAM

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_tam.pdf
        """
        # self.client.InternetGatewayDevice.X_AVM_DE_TAM.SetEnable(NewIndex=tam_index, NewEnable=int(new_enable))
        args = {'NewIndex': tam_index, 'NewEnable': int(new_enable)}
        return self._set_fritz_device('set_tam', args)

    def get_tam(self, tam_index: int = 0):
        """
        Get TAM

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_tam.pdf
        """
        # return self.client.InternetGatewayDevice.X_AVM_DE_TAM.GetInfo(NewIndex=tam_index)['NewEnable']
        return self._get_state('tam', tam_index)

    def get_tam_list(self, tam_index: int = 0):
        """
        Get TAM Message list

        uses: https://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_tam.pdf
        """
        # tamlist_url = self.client.InternetGatewayDevice.X_AVM_DE_TAM.GetMessageList(NewIndex=tam_index)['NewURL']
        tamlist_url = self._get_list_url('tamlist_url', tam_index)

        if tamlist_url:
            return request_response_to_xml(self._request(tamlist_url, self._timeout, self.verify))

    def get_tam_message_count(self, index: int = 0, count_type: str = '', enforce_read: bool = True):
        """Return count to tam messages"""
        tam_list = self._read_list(f'tam_{index}', lambda: self.get_tam_list(index), enforce_read)
        total_count = 0
        new_count = 0

        if tam_list is not None:
            for root in tam_list.iter('Root'):
                for message in root.iter('Message'):
                    for new in message.findall('.//New'):
                        if new.text:
                            total_count += 1
                            if new.text.strip() == '1':
                                new_count += 1

        if count_type == 'total':
            return total_count
        elif count_type == 'new':
            return new_count
        elif count_type == 'old':
            return total_count - new_count
        else:
            return total_count, new_count

    # ----------------------------------
    # set home automation switch
    # ----------------------------------
    def set_aha_device(self, ain: str = '', set_switch: bool = False):
        """Set AHA-Device via TR-064 protocol"""
        # SwitchState: OFF, ON, TOGGLE, UNDEFINED
        switch_state = 'OFF'
        if set_switch:
            switch_state = 'ON'

        # self.client.InternetGatewayDevice.X_AVM_DE_Homeauto.SetSwitch(NewAIN=ain, NewSwitchState=switch_state)
        args = {'NewAIN': ain, 'NewSwitchState': switch_state}
        return self._set_fritz_device('set_aha_device', args)

    # ----------------------------------
    # deflection
    # ----------------------------------
    def set_deflection(self, deflection_id: int = 0, new_enable: bool = False):
        """
        Enable or disable a deflection.
        DeflectionID is in the range of 0 .. NumberOfDeflections-1
        | Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/x_contactSCPD.pdf

        :param deflection_id: deflection id (default: 0)
        :param new_enable: new enable (default: False)
        """
        # self.client.InternetGatewayDevice.X_AVM_DE_OnTel.SetDeflectionEnable(NewDeflectionId=deflection_id, NewEnable=int(new_enable))
        args = {'NewDeflectionId': deflection_id, 'NewEnable': int(new_enable)}
        return self._set_fritz_device('set_deflection', args)

    def get_deflection(self, deflection_id: int = 0):
        """Get Deflection state of deflection_id"""
        # return self.client.InternetGatewayDevice.X_AVM_DE_OnTel.GetDeflection(NewDeflectionId=deflection_id)['NewEnable']
        return self._get_state('deflection_enable', deflection_id)

    def get_number_of_deflections(self):
        """Get number of deflections"""
        # return self.client.InternetGatewayDevice.X_AVM_DE_OnTel.GetNumberOfDeflections()['NewNumberOfDeflections']
        return self._poll_fritz_device('number_of_deflections', enforce_read=True)

    def get_deflections(self):
        """Get deflections as dict"""
        # return self.client.InternetGatewayDevice.X_AVM_DE_OnTel.GetDeflections()['NewDeflectionList']
        return self._poll_fritz_device('deflections_details', enforce_read=True)

    # ----------------------------------
    # Host
    # ----------------------------------
    def is_host_active(self, mac_address: str, enforce_read: bool = True) -> bool:
        """
        Checks if a MAC address is active on the FritzDevice, e.g. the status can be used for simple presence detection

        | Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/hostsSCPD.pdf
        | Also reference: https://blog.pregos.info/2015/11/07/anwesenheitserkennung-fuer-smarthome-mit-der-fritzbox-via-tr-064/

        :param: MAC address of the host
        :return: True or False, depending if the host is active on the FritzDevice
        """
        # is_active = self.client.LANDevice.Hosts.GetSpecificHostEntry(NewMACAddress=mac_address)['NewActive']
        return to_int(self._poll_fritz_device('is_host_active', mac_address, enforce_read)) == 1

    def get_hosts(self, only_active: bool = False) -> list:
        """
        Gets the information (host details) of all hosts as an array of dicts

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/hostsSCPD.pdf

        :param only_active: bool, if only active hosts shall be returned
        :return: Array of host dicts (see get_host_details)
        """
        # number_of_hosts = int(self.client.LANDevice.Hosts.GetHostNumberOfEntries()['NewHostNumberOfEntries'])
        number_of_hosts = to_int(self._poll_fritz_device('number_of_hosts', enforce_read=True))

        hosts = []
        for i in range(number_of_hosts):
            host = self.get_host_details(i)
            if not host:
                continue
            if not only_active or host['is_active']:
                hosts.append(host)
        return hosts

    def get_host_details(self, index: int):
        """
        Gets the information of a hosts at a specific index

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/hostsSCPD.pdf

        :param index: index of host in hosts list
        :return: Dict host data: name, interface_type, ip_address, address_source, mac_address, is_active, lease_time_remaining
        """
        # host_info = self.client.LANDevice.Hosts.GetGenericHostEntry(NewIndex=index)
        host_info = self._poll_fritz_device('host_info', index, enforce_read=True)

        if host_info is None:
            return
        elif isinstance(host_info, int):
            self.logger.info(
                f"Error {host_info} '{self.ERROR_CODES.get(host_info)}' occurred during getting details of host #{index}."
            )
            return
        elif isinstance(host_info, dict) and len(host_info) == 7:
            host = {
                'name': host_info.get('NewHostName'),
                'interface_type': host_info.get('NewInterfaceType'),
                'ip_address': host_info.get('NewIPAddress'),
                'address_source': host_info.get('NewAddressSource'),
                'mac_address': host_info.get('NewMACAddress'),
                'is_active': bool(to_int(host_info.get('NewActive'))),
                'lease_time_remaining': to_int(host_info.get('NewLeaseTimeRemaining')),
            }
            return host

    def get_hosts_dict(self, only_active: bool = False, enforce_read: bool = True) -> Union[dict, None]:
        """Get all Hosts connected to AVM device as dict

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/hostsSCPD.pdf

        :param only_active: bool, if only active hosts shall be returned
        :param enforce_read: read the list from the device, otherwise the list read in this update cycle is used, if available
        :return: dict host dicts
        """
        hosts = self._read_list('hosts', self._read_hosts, enforce_read)
        if hosts is None or not only_active:
            return hosts
        return {index: host for index, host in hosts.items() if host['Active']}

    def _read_list(self, name: str, read, enforce_read: bool):
        """Read a list from the device or use the one, which has already been read in this update cycle"""
        data = None if enforce_read else self._data_cache.get(name)
        if data is None:
            data = read()
            if not enforce_read and data is not None:
                self._data_cache[name] = data
        return data

    def _read_hosts(self) -> Union[dict, None]:
        """Read the list of all hosts from the device"""
        # hosts_url = self.client.LANDevice.Hosts.X_AVM_DE_GetHostListPath()['NewX_AVM_DE_HostListPath']
        hosts_url = self._get_list_url('hosts_url')

        if not hosts_url:
            return

        url = self._build_url() + str(hosts_url)

        hosts_xml = request_response_to_xml(self._request(url, self._timeout, self.verify))

        hosts_dict = {}
        for item in hosts_xml:
            host_dict = {}
            index = None
            for attr in item:
                if attr.tag == 'Index':
                    index = to_int(attr.text)

                key = str(attr.tag)
                if key.startswith('X_AVM-DE_'):
                    key = key[9:]

                value = str(attr.text)
                if value.isdigit():
                    value = int(value)
                elif value == 'None':
                    value = None

                if key in ['Active', 'Guest', 'Disallow', 'UpdateAvailable', 'VPN']:
                    value = str(value).lower() in ('1', 'true', 'yes', 'on', 'active')

                host_dict[key] = value

            if index:
                hosts_dict[index] = host_dict

        return hosts_dict

    def get_host_vpn(
        self,
        index: str | None = None,
        mac_address: str | None = None,
        vpn_identifier: str | None = None,
        enforce_read: bool = True,
    ) -> bool:
        """Returns whether a host identified by name or MAC is active via VPN."""
        if not self.is_fritzbox():
            return False

        hosts = self.get_hosts_dict(enforce_read=enforce_read)
        if not hosts:
            return False

        mac_address = mac_address or index
        identifier = vpn_identifier or mac_address
        if not identifier:
            return False

        identifier = str(identifier).strip()

        def normalize_mac(value):
            return str(value).lower().replace('-', '').replace(':', '').replace('.', '')

        identifier_normalized = normalize_mac(identifier)
        for host in hosts.values():
            host_mac_normalized = normalize_mac(host.get('MACAddress', ''))
            host_name = str(host.get('HostName', '')).strip()
            friendly_name = str(host.get('FriendlyName', '')).strip()
            host_ip = str(host.get('IPAddress', '')).strip()
            identifier_matches = (
                (host_mac_normalized and host_mac_normalized == identifier_normalized)
                or host_name.lower() == identifier.lower()
                or friendly_name.lower() == identifier.lower()
                or host_ip == identifier
            )
            if identifier_matches:
                return bool(host.get('Active', False) and host.get('VPN', False))
        return False

    def get_hosts_list(
        self, identifier_list: Union[list, None] = None, filter_dict: Union[dict, None] = None
    ) -> Union[list, None]:
        """
        Get information about (filtered) hosts as array / list

        Uses: http://avm.de/fileadmin/user_upload/Global/Service/Schnittstellen/hostsSCPD.pdf

        :param identifier_list: list of identifiers of host, which will be returned (valid: 'Index', 'IPAddress', 'MACAddress', 'HostName', 'FriendyName')
        :param filter_dict: dict of filters, for which hosts (identifiers) will be returned (e.g. filter={'Active': False} will return all non-active hosts)
        :return: Array of (filtered) hosts information
        """

        identifiers = ['index', 'ipaddress', 'macaddress', 'hostname', 'friendlyname']
        hosts = []

        if filter_dict is None:
            filter_dict = {}
        else:
            filter_dict = {k.lower(): v for k, v in filter_dict.items()}

        if identifier_list is None:
            identifier_list = []
        elif isinstance(identifier_list, str):
            identifier_list = [identifier_list]

        # get host dict to evaluate result from
        hosts_dict = self.get_hosts_dict()
        if not hosts_dict:
            return

        # extract filtered hosts
        for idx in hosts_dict:
            host_lower = {k.lower(): v for k, v in hosts_dict[idx].items()}
            if filter_dict.items() <= host_lower.items():
                hosts.append(hosts_dict[idx])

        # process identifier list
        identifier_list_checked = []
        for identifier in identifier_list:
            if identifier.lower() in identifiers:
                identifier_list_checked.append(identifier.lower())

        if not identifier_list_checked:
            return hosts

        # eval identifier from filtered hosts
        hosts_ids = []
        for host in hosts:
            host_lower = {k.lower(): v for k, v in host.items()}
            host_ids = {}
            for identifier in identifier_list_checked:
                host_id = host_lower.get(identifier)
                if host_id:
                    host_ids.update({identifier: host_id})
            if host_ids:
                hosts_ids.append(host_ids)
        return hosts_ids

    def get_hosts_count(self, only_active: bool = False, enforce_read: bool = True) -> int:
        """Returns count of hosts

        :param only_active: bool, if only number of active hosts shall be returned
        :return: number of hosts
        """

        try:
            hosts = self.get_hosts_dict(only_active, enforce_read)
            return len(hosts) if hosts is not None else 0
        except TypeError:
            return 0

    def get_mesh_topology(self) -> Union[dict, None]:
        """Get mesh topology information as dict"""
        # mesh_url = self.client.LANDevice.Hosts.X_AVM_DE_GetMeshListPath()['NewX_AVM_DE_MeshListPath']
        mesh_url = self._get_list_url('mesh_url')

        if not mesh_url:
            return

        url = self._build_url() + str(mesh_url)
        mesh_response = self._request(url, self._timeout, self.verify)

        if mesh_response:
            try:
                mesh = mesh_response.json()
            except ValueError:
                mesh = None

            return mesh


class FritzBoxConnector:
    """
    Login to the AVM device and management of the Session ID

    Provides the HTTP session and the Session ID (SID) for all interfaces, which need a login via login_sid.lua.
    """

    LOGIN_ROUTE = '/login_sid.lua?version=2'
    INVALID_SID = '0000000000000000'
    TIMEOUT = 10

    def __init__(self, host: str, ssl: bool, verify: bool, user: str, password: str, logger):
        """
        Init the Class FritzBoxConnector; no request is sent before calling login

        :param host: hostname or ip address with or without protocol prefix
        :param ssl: use https, if host has no protocol prefix
        :param verify: verify certificate
        :param user: username
        :param password: password
        :param logger: logger to be used
        """
        self.logger = logger
        self.prefixed_host = self._get_prefixed_host(host, ssl)
        self.verify = verify
        self.user = user
        self.password = password
        self.session = requests.Session()
        self.sid: Union[str, None] = None
        self._login_lock = threading.Lock()

    def login(self) -> str:
        """
        Login and get a new Session ID

        Raises FritzAuthorizationError if the device refuses the login.
        Raises FritzHttpTimeoutError or FritzHttpInterfaceError if the device is not reachable or the response is invalid.

        :return: Session ID
        """
        with self._login_lock:
            return self._login()

    def renew_sid(self, expired_sid: Union[str, None]) -> str:
        """
        Get a new Session ID, if this has not already been done by another thread

        :param expired_sid: Session ID, which was not accepted by the device
        :return: Session ID
        """
        with self._login_lock:
            if self.sid and self.sid != expired_sid:
                return self.sid
            return self._login()

    def logout(self) -> None:
        """Logout and invalidate the Session ID."""
        with self._login_lock:
            if not self.sid:
                return
            sid, self.sid = self.sid, None
            response = self._get({'logout': '1', 'sid': sid})

        if response.status_code == 200:
            self.logger.info('Logout successful')
        else:
            self.logger.info(f'Logout NOT successful, status code {response.status_code}')

    def close(self) -> None:
        """Close the HTTP session."""
        self.session.close()

    def _login(self) -> str:
        """Login without lock"""
        self.logger.debug('Login called')
        self.sid = None

        sid, challenge, blocktime = self._login_request()

        # device returns a valid Session ID, if no login is needed
        if sid == self.INVALID_SID:
            if not challenge:
                raise FritzAuthorizationError('Login response did not contain a challenge.')

            if blocktime > 0:
                self.logger.info(f'Login is blocked by the device. Waiting for {blocktime} seconds...')
                time.sleep(blocktime)

            sid, _, _ = self._login_request({'username': self.user, 'response': self._get_response(challenge)})

            if sid == self.INVALID_SID:
                raise FritzAuthorizationError(f"Login failed for user '{self.user}'")

        self.sid = sid
        return sid

    def _login_request(self, params: Union[dict, None] = None) -> Tuple[str, Union[str, None], int]:
        """Send a login request and return Session ID, challenge and block time in seconds"""
        response = self._get(params)
        try:
            dom = ElementTree.fromstring(response.text)
        except ElementTree.ParseError as e:
            raise FritzHttpInterfaceError(f'Login response is invalid, status code {response.status_code}: {e}')

        sid = dom.findtext('SID')
        if not sid:
            raise FritzHttpInterfaceError('Login response did not contain a Session ID.')
        return sid, dom.findtext('Challenge'), to_int(dom.findtext('BlockTime'))

    def _get(self, params: Union[dict, None] = None):
        """Send a request to the login route; errors do not contain the url, as it holds login data"""
        url = f'{self.prefixed_host}{self.LOGIN_ROUTE}'
        try:
            return self.session.get(url, params=params, verify=self.verify, timeout=self.TIMEOUT)
        except requests.exceptions.Timeout:
            raise FritzHttpTimeoutError('Login request timed out.') from None
        except requests.exceptions.RequestException as e:
            raise FritzHttpInterfaceError(f'Login request failed: {type(e).__name__}') from None

    def _get_response(self, challenge: str) -> str:
        """Return the response to the challenge of the device"""
        if challenge.startswith('2$'):
            self.logger.debug('Login: PBKDF2 supported')
            _, iterations_1, salt_1, iterations_2, salt_2 = challenge.split('$')
            static_hash = hashlib.pbkdf2_hmac(
                'sha256', self.password.encode(), bytes.fromhex(salt_1), int(iterations_1)
            )
            dynamic_hash = hashlib.pbkdf2_hmac('sha256', static_hash, bytes.fromhex(salt_2), int(iterations_2))
            return f'{salt_2}${dynamic_hash.hex()}'

        self.logger.debug('Login: Falling back to MD5')
        md5_sum = hashlib.md5(f'{challenge}-{self.password}'.encode('utf_16_le'))
        return f'{challenge}-{md5_sum.hexdigest()}'

    @staticmethod
    def _get_prefixed_host(host: str, ssl: bool) -> str:
        """Add the protocol prefix to the host, if it has none"""
        host = host.strip().rstrip('/')
        if host.startswith(('https://', 'http://')):
            return host
        return f'https://{host}' if ssl else f'http://{host}'


class FritzHome:
    """
    Fritzhome object to communicate with the device via AHA-HTTP Interface.
    """

    # Definition of AHA Routes
    LOG_ROUTE = '/query.lua?mq_log=logger:status/log'
    LOG_SEPARATE_ROUTE = '/query.lua?mq_log=logger:status/log_separate'
    HOMEAUTO_ROUTE = '/webservices/homeautoswitch.lua'
    INTERNET_STATUS_ROUTE = '/internet/inetstat_monitor.lua?sid='

    # Definition of valid value ranges
    HUE_RANGE = {'min': 0, 'max': 359}
    SATURATION_RANGE = {'min': 0, 'max': 255}
    LEVEL_RANGE = {'min': 0, 'max': 255}
    LEVEL_PERCENTAGE_RANGE = {'min': 0, 'max': 100}
    COLOR_TEMP_RANGE = {'min': 2700, 'max': 6500}
    HKR_TEMP_RANGE = {'min': 8, 'max': 28, 'discrete': {0: 253, 100: 254}}

    # Element, scale and grid in seconds (None: first statistic of the element) of the statistics by avm_data_type
    STATISTICS = {
        'statistics_temp': ('temperature', 10, None),  # raw value in 0.1°C
        'statistics_hum': ('humidity', 1, None),  # raw value in percent
        'statistics_voltage': ('voltage', 1000, None),  # raw value in 0.001V
        'statistics_power': ('power', 100, None),  # raw value in 0.01W
        'statistics_energy': ('energy', 1, None),  # raw value in 1Wh, monthly values
        'statistics_energy_daily': ('energy', 1, 86400),  # raw value in 1Wh, daily values
    }

    # Grid in seconds used by the box for monthly statistics, regardless of the length of the months
    STATISTICS_MONTHLY_GRID = 2678400

    # Use of the AHA-HTTP Interface and state of the REST API, see FritzHomeRest
    aha_enabled = True
    rest_enabled = False
    rest_active = False
    rest_error = None
    last_rest_request = None
    # templates, scenarios and triggers of the REST API by UID
    rest_templates: Dict[str, dict] = {}
    rest_triggers: Dict[str, dict] = {}

    def __init__(self, connector: 'FritzBoxConnector', log_entry_count: int, plugin_instance):
        """
        Init the Class FritzHome

        :param connector: logged in connector, which provides HTTP session and Session ID
        :param log_entry_count: number of device log entries to be returned
        :param plugin_instance: instance of the plugin
        """
        self._plugin_instance = plugin_instance
        self.logger = self._plugin_instance.logger
        self.debug_log = self._plugin_instance.debug_log
        self.logger.debug('Init Fritzhome')
        self.connector = connector

        self._devices: Dict[str, FritzHome.FritzhomeDevice] = {}
        self._templates: Dict[str, FritzHome.FritzhomeTemplate] = {}
        self._timeout = 10
        self.last_request = None
        self.log_entry_count = log_entry_count
        self.use_device_statistics = False
        self.last_device_statistics_update = 0
        self.device_statistics_min_grid = 0
        self.initial_read_done = False

    # item-related methods

    def cyclic_item_update(self, read_all: bool = False):
        """Update aha item values using information"""

        if not self._plugin_instance.alive:
            return

        start_time = int(time.time())

        # do not request the device, if there is nothing to be updated
        items = [item for item in self.item_list() if self._is_due(item, start_time, read_all)]
        if not items:
            self.logger.debug('No smarthome item is due.')
            self.initial_read_done = True
            return

        # first update aha device data
        if not self.update_devices():
            self.logger.warning('Update of smarthome devices not successful. No update of item values possible.')
            return

        update_time = int(time.time())
        self.logger.debug(f'Update of AHA-Device data took {update_time - start_time}s')

        # add device statistics to devices if activated and due
        if (
            self.use_device_statistics
            and (self.last_device_statistics_update + self.device_statistics_min_grid) <= update_time
        ):
            self.last_device_statistics_update = update_time
            self.add_device_statistics_to_devices()

        # iterate over due items and get data
        for item in items:
            if not self._plugin_instance.alive:
                return

            item_config = self._plugin_instance.get_item_config(item)
            avm_data_type = item_config['avm_data_type']
            ain = item_config['index']

            # set next due date, even if there is no value; otherwise the device would be requested in each run
            item_config['next_update'] = start_time + item_config['avm_data_cycle']

            value = self._get_item_value(ain, avm_data_type)
            if value is None:
                self.logger.debug(
                    f'Value for attribute={avm_data_type} at device with AIN={ain} to set Item={item.property.path} is not available/None.'
                )
                continue

            item(value, self._plugin_instance.get_fullname())

        # set initial_read_done to True
        self.initial_read_done = True

        self.logger.debug(f'Update of {len(items)} AHA-Items took {int(time.time()) - update_time}s')

    def _is_due(self, item, current_time: int, read_all: bool) -> bool:
        """Check, if the item has to be updated"""
        item_config = self._plugin_instance.get_item_config(item)
        # write only items have no value to be read
        if item_config['avm_data_type'] in ALL_ATTRIBUTES_WRITEONLY:
            return False
        if read_all:
            return True
        # items with cycle == 0 are just read at init
        if item_config['avm_data_cycle'] == 0 and self.initial_read_done:
            return False
        return item_config['next_update'] <= current_time

    def _get_item_value(self, ain: str, avm_data_type: str):
        """Return the last value read from the device or None, if it is not available"""
        return getattr(self.get_devices_as_dict().get(ain), avm_data_type, None)

    def update_items_of_ain(self, ain):
        """Update all items connected to an ain"""

        # get relevant items
        items = self._plugin_instance.get_item_list(filter_key='index', filter_value=ain)

        # update aha device data
        if not self.update_devices():
            self.logger.warning('Update of AHA-Devices not successful. No update of item values possible.')
            return

        # iterate over items and get data
        for item in items:
            # get item config
            item_config = self._plugin_instance.get_item_config(item)
            avm_data_type = item_config['avm_data_type']

            self.logger.debug(
                f'Item={item.property.path} with avm_data_type={avm_data_type} and ain={ain} will be updated'
            )

            # Attributes that are write-only commands with no corresponding read commands are excluded from status updates via update black list:
            if avm_data_type in ALL_ATTRIBUTES_WRITEONLY:
                self.logger.info(f"avm_data_type '{avm_data_type}' is in update blacklist. Item will not be updated")
                continue

            # Remove "set_" prefix to set corresponding r/o or r/w item to returned value:
            if avm_data_type.startswith('set_'):
                avm_data_type = avm_data_type[len('set_') :]

            # get value
            value = self._get_item_value(ain, avm_data_type)
            if value is None:
                self.logger.debug(
                    f'Value for attribute={avm_data_type} at device with AIN={ain} to set Item={item.property.path} is not available/None.'
                )
                continue

            # set item
            item(value, self._plugin_instance.get_fullname())

    def _get_commands(self, value) -> dict:
        """
        Return set method, its parameters and get method (None, if there is no value to be read) by avm_data_type

        :param value: value to be set
        """

        # define set method per avm_data_type // all avm_data_types of SMARTHOME_WO_ATTRIBUTES + SMARTHOME_RW_ATTRIBUTES must be defined here
        return {
            'window_open': (self.set_window_open, {'seconds': value}, self.get_window_open),
            'target_temperature': (self.set_target_temperature, {'temperature': value}, self.get_target_temperature),
            'hkr_boost': (self.set_boost, {'seconds': value}, self.get_boost),
            'simpleonoff': (self.set_state, {'state': value}, self.get_state),
            'level': (self.set_level, {'level': value}, self.get_level),
            'levelpercentage': (self.set_level_percentage, {'level': value}, self.get_level_percentage),
            'switch_state': (self.set_switch_state, {'state': value}, self.get_switch_state),
            'switch_toggle': (self.set_switch_state_toggle, {}, self.get_switch_state),
            'colortemperature': (self.set_color_temp, {'temperature': value}, self.get_color_temp),
            'hue': (self.set_hue, {'hue': value}, self.get_hue),
            'saturation': (self.set_saturation, {'saturation': value}, self.get_saturation),
            'unmapped_hue': (self.set_unmapped_hue, {'hue': value}, self.get_unmapped_hue),
            'unmapped_saturation': (self.set_unmapped_saturation, {'saturation': value}, self.get_unmapped_saturation),
            'color': (self.set_color, {'hs': value, 'duration': 1, 'mapped': False}, self.get_color),
            'hsv': (self.set_hsv, {'hsv': value, 'duration': 1, 'mapped': False}, self.get_hsv),
        }

    def handle_updated_item(self, item, avm_data_type: str, readafterwrite: int):
        """
        Updated Item will be processed and value communicated to AVM Device
        """

        self.logger.debug(
            f'handle_updated_item: item={item.property.path}, {avm_data_type=}, value={item()}, {readafterwrite=}'
        )

        # Remove "set_" prefix of SMARTHOME_WO_ATTRIBUTES Items:
        if avm_data_type.startswith('set_'):
            avm_data_type = avm_data_type[len('set_') :]

        to_be_set_value = item()
        setter, setter_params, getter = self._get_commands(to_be_set_value)[avm_data_type]

        # get AIN
        ain = self._plugin_instance.get_item_config(item)['index']

        # add ain to setter_params
        setter_params.update({'ain': ain})

        try:
            result = setter(**setter_params)
        except KeyError:
            self.logger.error(f'{avm_data_type} is not defined to be updated.')
            result = False

        self.logger.debug(f'handle_updated_item: result={result}')

        # Call update of all items connected to that ain
        self.update_items_of_ain(ain)

        # handle readafterwrite
        if readafterwrite and getter:
            self._plugin_instance.schedule_read_after_write(
                item, avm_data_type, readafterwrite, to_be_set_value, lambda: getter(ain)
            )

    def item_list(self):
        return self._plugin_instance.get_smarthome_items()

    def get_item_source(self, item) -> str:
        """Return the interface, which delivers the value of the item"""
        return 'AHA'

    # request-related methods

    def _request(self, url: str, params: Union[dict, None] = None):
        """
        Send a get request with parameters and return response as tuple with (content_type, response)
        Raises FritzHttpTimeoutError on timeout
        Raises a FritzHttpRequestError if the device does not support the command or arguments.
        Raises FritzHttpInterfaceError on missing rights.
        Raises a FritzAuthorizationError if server error occurred.

        :param url:          URL to be requested
        :param params:       params for request
        :return:             tuple with content_type, response (as text or json depending on content_type)
        """

        def send(sid):
            # do not add the Session ID to params, as these are logged
            return self.connector.session.get(
                url=url, params={**(params or {}), 'sid': sid}, verify=self.connector.verify, timeout=self._timeout
            )

        try:
            sid = self.connector.sid
            try:
                response = send(sid)
            except requests.exceptions.Timeout:
                raise
            except requests.exceptions.ConnectionError:
                # the device may have closed the connection of the session
                response = send(sid)
            if response.status_code == 403:
                # the Session ID is invalid or expired
                response = send(self.connector.renew_sid(sid))
        except requests.exceptions.Timeout:
            if self._timeout < 31:
                self._timeout += 5
                msg = f'HTTP request timed out. Timeout extended by 5s to {self._timeout}'
            else:
                msg = 'HTTP request timed out.'
            self.logger.info(msg)
            raise FritzHttpTimeoutError(msg) from None
        except requests.exceptions.RequestException as e:
            # the text of the error contains the url including the Session ID
            raise FritzHttpInterfaceError(f'HTTP request failed: {type(e).__name__}') from None

        if response.status_code == 200:
            content_type = response.headers.get('content-type')
            if not content_type:
                raise FritzHttpInterfaceError('HTTP response has no content-type header.')
            if 'json' in content_type:
                return content_type, response.json()
            return content_type, response.text

        if response.status_code == 403:
            msg = f"{response.status_code!r} Forbidden: 'Session-ID ungültig oder Benutzer nicht autorisiert'"
            self.logger.info(msg)
            raise FritzHttpInterfaceError(msg)

        elif response.status_code == 400:
            msg = f'{response.status_code!r} HTTP Request fehlerhaft, Parameter sind ungültig, nicht vorhanden oder Wertebereich überschritten'
            self.logger.info(f'Error {msg}, params: {params}')
            raise FritzHttpRequestError(msg)

        else:
            msg = f"Error {response.status_code!r} Internal Server Error: 'Interner Fehler'"
            self.logger.info(f'{msg}, params: {params}')
            raise FritzAuthorizationError(msg)

    def aha_request(
        self,
        cmd: str,
        ain: Union[str, None] = None,
        param: Union[dict, None] = None,
        result_type: Union[str, None] = None,
    ):
        """Send an AHA request.

        :param cmd: CMD to be sent
        :param ain: AktorIdentifikationsNummer
        :param param: Dict having needed params
        :param result_type: type the return should be transformed to; implemented 'bool', 'int', 'float', None = default resulting in str
        :return: returns transformed result if request was successful else None

        """
        url = f'{self.connector.prefixed_host}{self.HOMEAUTO_ROUTE}'

        params = {'switchcmd': cmd, 'ain': ain}
        if param:
            params.update(param)

        try:
            header, content = self._request(url=url, params=params)
        except (FritzAuthorizationError, FritzHttpTimeoutError, FritzHttpInterfaceError, FritzHttpRequestError) as e:
            self.logger.warning(f"Error '{e}' occurred during requesting AHA Interface")
            return None

        # the header may contain further parameters like charset
        content_type = header.split(';')[0].strip().lower()

        if content_type == 'text/xml':
            self.last_request = content
            return ElementTree.fromstring(content)

        elif content_type == 'text/plain':
            if content == 'inval':
                self.logger.error(f'InvalidError for params={params}')
                return None

            if result_type == 'bool':
                return bool(to_int(content))
            elif result_type == 'int':
                return to_int(content)
            elif result_type == 'float':
                return to_float(content)
            else:
                return content

    # device-related methods

    def update_devices(self):
        """
        Updating AHA Devices respective dictionary
        """

        self.logger.info('Updating Data of AHA Devices ...')
        elements = self.get_device_elements()

        if elements is None:
            return False

        for element in elements:
            if element.attrib['identifier'] in self._devices.keys():
                self.logger.debug(f"Updating already existing Device '{element.attrib['identifier']}'")
                self._devices[element.attrib['identifier']].update_from_node(element)
            else:
                self.logger.info(f"Adding new Device '{element.attrib['identifier']}'")
                device = FritzHome.FritzhomeDevice(self, node=element)
                self._devices[device.ain] = device
        return True

    def _get_listinfo_elements(self, entity_type):
        """
        Get the DOM elements for the entity list.
        """
        result = self.aha_request(f'get{entity_type}listinfos')
        if isinstance(result, ElementTree.Element):
            return result.findall(entity_type)
        if result:
            self.logger.error(f'Unexpected list response type: {type(result).__name__}.')
        return None

    def get_device_elements(self):
        """
        Get the DOM elements for the device list.
        """
        return self._get_listinfo_elements('device')

    def get_device_element(self, ain: str):
        """
        Get the DOM element for the specified device.
        """
        elements = self.get_device_elements()
        if elements is None:
            return None
        try:
            for element in elements:
                if element.attrib['identifier'] == ain:
                    return element
        except TypeError:
            pass
        return None

    def get_devices(self):
        """
        Get the list of all known devices.
        """
        return list(self.get_devices_as_dict().values())

    def get_devices_as_dict(self, enforce_update: bool = False):
        """
        Get the list of all known devices.
        """
        if enforce_update or not self._devices:
            self.update_devices()
        return self._devices

    def get_device_by_ain(self, ain: str):
        """
        Return a device specified by the AIN.
        """
        return self.get_devices_as_dict().get(ain)

    def get_device_present(self, ain: str):
        """
        Get the device presence.
        """
        return self.aha_request('getswitchpresent', ain=ain, result_type='bool')

    def get_device_name(self, ain: str):
        """
        Get the device name.
        """
        return self.aha_request('getswitchname', ain=ain)

    # statistics-related commands

    def get_device_statistics(self, ain: str) -> Union[ElementTree.Element, None]:
        """
        Get device statistics.
        """
        statistics = self.aha_request('getbasicdevicestats', ain=ain)
        if isinstance(statistics, ElementTree.Element):
            return statistics
        if statistics is not None:
            self.logger.error(f'Unexpected statistics response type: {type(statistics).__name__}.')
        return None

    def get_device_statistics_series(self, ain: str) -> Union[Dict[str, list], None]:
        """
        Get device statistics of device by avm_data_type

        Each serie is a list of lists for smartvisu like [[timestamp1, value1], [timestamp2, value2], ...]
        in ascending order of the timestamps
        """

        dom = self.get_device_statistics(ain)
        if dom is None:
            return None

        series = {}
        for avm_data_type, (name, scale, stats_grid) in self.STATISTICS.items():
            stats = dom.find(f'{name}/stats' + (f"[@grid='{stats_grid}']" if stats_grid else ''))
            if stats is None or not stats.text:
                continue

            grid = to_int(stats.attrib.get('grid'))
            datatime = to_int(stats.attrib.get('datatime'))
            if self.device_statistics_min_grid == 0 or grid < self.device_statistics_min_grid:
                self.device_statistics_min_grid = grid

            # the first value is the newest one, unknown values are represented by '-'
            monthly = grid == self.STATISTICS_MONTHLY_GRID
            serie = [
                [subtract_months(datatime, index) if monthly else datatime - index * grid, to_int(value) / scale]
                for index, value in enumerate(stats.text.split(','))
                if value.strip() != '-'
            ]
            series[avm_data_type] = serie[::-1]
        return series

    def add_device_statistics_to_devices(self):
        """Add device statistics to the devices, which are used by items for statistics"""

        item_configs = [self._plugin_instance.get_item_config(item) for item in self.item_list()]
        ains = {config['index'] for config in item_configs if config['avm_data_type'] in AHA_STATS_ATTRIBUTES}

        for device in self.get_devices():
            if device.ain in ains:
                for avm_data_type, serie in (self.get_device_statistics_series(device.ain) or {}).items():
                    setattr(device, avm_data_type, serie)

    # switch-related commands

    def get_switch_state(self, ain: str):
        """
        Get the switch state.
        """
        return self.aha_request('getswitchstate', ain=ain, result_type='bool')

    def set_switch_state_on(self, ain: str):
        """
        Set the switch to on state.
        """
        return self.aha_request('setswitchon', ain=ain, result_type='bool')

    def set_switch_state_off(self, ain: str):
        """
        Set the switch to off state.
        """
        return self.aha_request('setswitchoff', ain=ain, result_type='bool')

    def set_switch_state_toggle(self, ain: str):
        """
        Toggle the switch state.
        """
        return self.aha_request('setswitchtoggle', ain=ain, result_type='bool')

    def set_switch_state(self, ain: str, state):
        """
        Set the switch to on state.
        """
        if state:
            return self.set_switch_state_on(ain)
        else:
            return self.set_switch_state_off(ain)

    def get_switch_power(self, ain: str):
        """
        Get the switch power consumption in W.
        """
        value = self.aha_request('getswitchpower', ain=ain, result_type='int')

        if isinstance(value, int):
            return value / 1000  # value in 0.001W

    def get_switch_energy(self, ain: str):
        """
        Get the switch energy in Wh.
        """
        return self.aha_request('getswitchenergy', ain=ain, result_type='int')

    # thermostat-related methods

    def get_temperature(self, ain: str):
        """
        Get the device temperature sensor value.

        Temperatur-Wert in 0,1 °C, negative und positive Werte möglich, Bsp. „200“ bedeutet 20°C
        """
        value = self.aha_request('gettemperature', ain=ain, result_type='int')

        if isinstance(value, int):
            return value / 10

    def _get_temperature(self, ain: str, cmd: str) -> Union[float, None]:
        """
        Get temperature or None, if it is not available

        Temperatur-Wert in 0,5 °C:
            Wertebereich: 16 – 56 mit 8 bis 28°C, 16 <= 8°C, 17 = 8,5°C...... 56 >= 28°C
            254 = ON , 253 = OFF
        """
        plain = self.aha_request(cmd=cmd, ain=ain, result_type='int')
        return None if plain is None else (plain - 16) / 2 + 8

    def get_target_temperature(self, ain):
        """
        Get the thermostate target temperature.
        """
        return self._get_temperature(ain, 'gethkrtsoll')

    def set_target_temperature(self, ain: str, temperature: float):
        """
        Set the thermostate target temperature.
        """
        temp = int(16 + ((float(temperature) - 8) * 2))

        # 253 is the value for off, which is read as 126.5
        if temp < 16:
            temp = 253
        elif temp > 56 and temp != 253:
            temp = 254

        self.aha_request('sethkrtsoll', ain=ain, param={'param': temp})

    @staticmethod
    def _get_endtimestamp(seconds: Union[bool, int]) -> Union[int, None]:
        """
        Return the timestamp for the end of a timer, 0 to stop it or None for an invalid value

        :param seconds: duration in seconds; True is equal to 12 hours
        """
        if not isinstance(seconds, int):
            return None
        if seconds is True:
            seconds = 43200
        return int(time.time() + seconds) if seconds > 0 else 0

    def set_window_open(self, ain, seconds):
        """
        Set windows open.
        """
        endtimestamp = self._get_endtimestamp(seconds)
        if endtimestamp is not None:
            return self._send_window_open(ain, endtimestamp)

    def _send_window_open(self, ain: str, endtimestamp: int):
        return self.aha_request('sethkrwindowopen', ain=ain, param={'endtimestamp': endtimestamp}, result_type='int')

    @NoAttributeError
    def get_window_open(self, ain: str):
        """
        Get windows open.
        """
        return self.get_devices_as_dict()[ain].window_open

    def set_boost(self, ain: str, seconds):
        """
        Set the thermostate to boost.
        """
        endtimestamp = self._get_endtimestamp(seconds)
        if endtimestamp is not None:
            return self._send_boost(ain, endtimestamp)

    def _send_boost(self, ain: str, endtimestamp: int):
        return self.aha_request('sethkrboost', ain=ain, param={'endtimestamp': endtimestamp}, result_type='int')

    @NoKeyOrAttributeError
    def get_boost(self, ain: str):
        """
        Get boost status.
        """
        return self.get_devices_as_dict()[ain].hkr_boost

    def get_comfort_temperature(self, ain: str):
        """
        Get the thermostate comfort temperature.
        """
        return self._get_temperature(ain, 'gethkrkomfort')

    def get_eco_temperature(self, ain: str):
        """
        Get the thermostate eco temperature.
        """
        return self._get_temperature(ain, 'gethkrabsenk')

    # Switch-related commands

    def set_state_off(self, ain):
        """
        Set the switch/actuator/lightbulb to on state.
        """
        return self.aha_request('setsimpleonoff', ain=ain, param={'onoff': 0}, result_type='bool')

    def set_state_on(self, ain):
        """
        Set the switch/actuator/lightbulb to on state.
        """
        return self.aha_request('setsimpleonoff', ain=ain, param={'onoff': 1}, result_type='bool')

    def set_state_toggle(self, ain: str):
        """
        Toggle the switch/actuator/lightbulb state.
        """
        return self.aha_request('setsimpleonoff', ain=ain, param={'onoff': 2}, result_type='bool')

    def set_state(self, ain: str, state):
        """
        Set the switch/actuator/lightbulb to a state.
        """
        if state:
            return self.set_state_on(ain)
        else:
            return self.set_state_off(ain)

    @NoKeyOrAttributeError
    def get_state(self, ain: str):
        """
        Get the switch/actuator/lightbulb to a state.
        """
        return self.get_devices_as_dict()[ain].simpleonoff

    # Level/Dimmer-related methods

    def set_level(self, ain: str, level: int):
        """
        Set level/brightness/height in range 0-255
        """

        if not self.LEVEL_RANGE['min'] <= level <= self.LEVEL_RANGE['max']:
            level = clamp(level, self.LEVEL_RANGE['min'], self.LEVEL_RANGE['max'])
            self.logger.warning(
                f'set_level: level value must be between {self.LEVEL_RANGE["min"]} and {self.LEVEL_RANGE["max"]}; level will be set to {level}'
            )

        if not level and self.get_state(ain):
            self.set_state_off(ain)
        elif level and not self.get_state(ain):
            self.set_state_on(ain)

        return self.aha_request('setlevel', ain=ain, param={'level': int(level)}, result_type='int')

    @NoKeyOrAttributeError
    def get_level(self, ain: str):
        """
        get level/brightness/height in range 0-255
        """
        return self.get_devices_as_dict()[ain].level

    def set_level_percentage(self, ain: str, level: int):
        """
        Set level/brightness/height in range 0-100
        """
        if not self.LEVEL_PERCENTAGE_RANGE['min'] <= level <= self.LEVEL_PERCENTAGE_RANGE['max']:
            level = clamp(level, self.LEVEL_PERCENTAGE_RANGE['min'], self.LEVEL_PERCENTAGE_RANGE['max'])
            self.logger.warning(
                f'set_level_percentage: level value must be between {self.LEVEL_PERCENTAGE_RANGE["min"]} and {self.LEVEL_PERCENTAGE_RANGE["max"]}; levelpercentage will be set to {level}'
            )
        else:
            level = int(level)

        if not level and self.get_state(ain):
            self.set_state_off(ain)
        elif level and not self.get_state(ain):
            self.set_state_on(ain)

        return self.aha_request('setlevelpercentage', ain=ain, param={'level': level}, result_type='int')

    @NoKeyOrAttributeError
    def get_level_percentage(self, ain: str):
        """
        get level/brightness/height in range 0-100
        """
        return self.get_devices_as_dict()[ain].levelpercentage

    def _set_blind_state(self, ain: str, state: str) -> None:
        self.aha_request('setblind', ain=ain, param={'target': state})

    def set_blind_open(self, ain: str) -> None:
        """Open the blind."""
        self._set_blind_state(ain, 'open')

    def set_blind_close(self, ain: str) -> None:
        """Close the blind."""
        self._set_blind_state(ain, 'close')

    def set_blind_stop(self, ain: str) -> None:
        """Stop the blind."""
        self._set_blind_state(ain, 'stop')

    # Color-related methods

    def _get_colordefaults(self, ain: str):
        """
        Get colour defaults
        """
        return self.aha_request('getcolordefaults', ain=ain)

    @NoKeyOrAttributeError
    def get_hue(self, ain: str) -> int:
        """
        get hue value represented in hsv domain as integer value between 0-359
        """
        return self.get_devices_as_dict()[ain].hue

    def set_hue(self, ain: str, hue: int, duration: int = 1) -> bool:
        """set hue value as integer value in range 0-359"""
        self.logger.debug(f'set_hue called with value={hue}')

        if not self.HUE_RANGE['min'] <= hue <= self.HUE_RANGE['max']:
            hue = clamp(hue, self.HUE_RANGE['min'], self.HUE_RANGE['max'])
            self.logger.error(f'set_hue: hue value must be between 0 and 359. hue set to {hue}')

        saturation = getattr(self.get_devices_as_dict()[ain], 'saturation', None)
        if saturation is not None:
            self.logger.debug(f'set_hue: {hue=}, {saturation=}')
            self.set_color(ain, hs=[int(hue), saturation], duration=duration, mapped=False)
            return True

        self.logger.warning(f"set_hue: current saturation of '{ain}' is not available, hue can not be set")
        return False

    @NoKeyOrAttributeError
    def get_saturation(self, ain: str) -> int:
        """
        get saturation as integer value in range 0-255
        """
        return self.get_devices_as_dict()[ain].saturation

    def set_saturation(self, ain: str, saturation: int, duration: int = 1) -> bool:
        """
        set saturation value as integer value in range 0-255
        """
        self.logger.debug(f'set_saturation called with value={saturation}')

        if not self.SATURATION_RANGE['min'] <= saturation <= self.SATURATION_RANGE['max']:
            saturation = clamp(saturation, self.SATURATION_RANGE['min'], self.SATURATION_RANGE['max'])
            self.logger.error(
                f'set_saturation: saturation value must be between 0 and 255. saturation set to {saturation}'
            )

        hue = getattr(self.get_devices_as_dict()[ain], 'hue', None)
        if hue is not None:
            self.logger.debug(f'success: set_saturation: {saturation=}, hue {hue=}')
            self.set_color(ain, hs=[hue, int(saturation)], duration=duration, mapped=False)
            return True

        self.logger.warning(f"set_saturation: current hue of '{ain}' is not available, saturation can not be set")
        return False

    @NoKeyOrAttributeError
    def get_unmapped_hue(self, ain: str) -> int:
        """
        get unmapped hue value represented in hsv domain as integer value in range 0-359
        """
        return self.get_devices_as_dict()[ain].unmapped_hue

    def set_unmapped_hue(self, ain: str, hue: int, duration: int = 1) -> bool:
        """
        set hue value as integer value in range 0-359
        """
        self.logger.debug(f'set_unmapped_hue called with value={hue}')

        if not self.HUE_RANGE['min'] <= hue <= self.HUE_RANGE['max']:
            hue = clamp(hue, self.HUE_RANGE['min'], self.HUE_RANGE['max'])
            self.logger.error(f'set_unmapped_hue: hue value must be between 0 and 359. hue set to {hue}')

        saturation = getattr(self.get_devices_as_dict()[ain], 'unmapped_saturation', None)
        if saturation is None:
            self.logger.info(
                "set_unmapped_hue: unable to get value for 'unmapped_saturation', try to use value for 'saturation'"
            )
            saturation = getattr(self.get_devices_as_dict()[ain], 'saturation', None)

        if saturation is not None:
            self.logger.debug(f'set_unmapped_hue: hue {hue}, saturation {saturation}')
            self.set_color(ain, hs=[int(hue), saturation], duration=duration, mapped=False)
            return True

        self.logger.warning(f"set_unmapped_hue: current saturation of '{ain}' is not available, hue can not be set")
        return False

    @NoKeyOrAttributeError
    def get_unmapped_saturation(self, ain: str) -> int:
        """
        get saturation as integer value between 0-255.
        """
        return self.get_devices_as_dict()[ain].unmapped_saturation

    def set_unmapped_saturation(self, ain: str, saturation: int, duration: int = 1) -> bool:
        """
        set saturation value as integer value in range 0-255
        """

        self.logger.debug(f' set_unmapped_saturation called with value={saturation}')

        if not self.SATURATION_RANGE['min'] <= saturation <= self.SATURATION_RANGE['max']:
            saturation = clamp(saturation, self.SATURATION_RANGE['min'], self.SATURATION_RANGE['max'])
            self.logger.error(
                f'set_saturation: saturation value must be between 0 and 255. saturation set to {saturation}'
            )

        hue = getattr(self.get_devices_as_dict()[ain], 'unmapped_hue', None)
        if hue is None:
            self.logger.info(
                "set_unmapped_saturation: unable to get value for 'unmapped_hue', try to use value for 'hue'"
            )
            hue = getattr(self.get_devices_as_dict()[ain], 'hue', None)

        if hue is not None:
            self.logger.debug(f'success: set_unmapped_saturation: {saturation=}, {hue=}')
            self.set_color(ain, hs=[hue, int(saturation)], duration=duration, mapped=False)
            return True

        self.logger.warning(
            f"set_unmapped_saturation: current hue of '{ain}' is not available, saturation can not be set"
        )
        return False

    def get_colors(self, ain: str) -> dict:
        """
        Get colors (HSV-space) supported by this lightbulb.
        """
        colordefaults = self._get_colordefaults(ain)
        colors = {}
        for hs in colordefaults.iter('hs'):
            name = hs.find('name').text.strip()
            values = []
            for st in hs.iter('color'):
                values.append((st.get('hue'), st.get('sat'), st.get('val')))
            colors[name] = values
        return colors

    def set_color(self, ain: str, hs: list, duration: int = 1, mapped: bool = True) -> bool:
        """
        Set hue and saturation.
        hs: colorspace element obtained from get_colors()
        hs is an array including hue, saturation and level
                 hue must be within range 0-359
                 saturation must be within range 0-255
        duration: Speed of change in seconds, 0 = instant
        mapped = True uses the AVM setcolor function. It only supports pre-defined colors that can be obtained by the get_colors function.
        mapped = False uses the AVM setunmappedcolor function, featured by AVM firmwareversion since approximately Q2 2022. It supports every combination if hue/saturation/level
        """

        if len(hs) != 2:
            self.logger.warning(f'set_color: hsv={hs} does to much or to less entries. hue and saturation needed.')
            return False

        hue = to_int(hs[0])
        saturation = to_int(hs[1])
        duration = to_int(duration) * 10

        # Range checks:
        if not self.HUE_RANGE['min'] <= hue <= self.HUE_RANGE['max']:
            hue = clamp(hue, self.HUE_RANGE['min'], self.HUE_RANGE['max'])
            self.logger.warning(
                f'set_color: hue value must be between {self.HUE_RANGE["min"]} and {self.HUE_RANGE["max"]}; hue will be set to {hue}'
            )

        if not self.SATURATION_RANGE['min'] <= saturation <= self.SATURATION_RANGE['max']:
            saturation = clamp(saturation, self.SATURATION_RANGE['min'], self.SATURATION_RANGE['max'])
            self.logger.warning(
                f'set_color: saturation value must be between {self.SATURATION_RANGE["min"]} and {self.SATURATION_RANGE["max"]}; hue will be set to {saturation}'
            )

        self.logger.debug(f'set_color called with mapped={mapped} and hs: {hue}, {saturation}')

        # special mode for white color (hue=0, saturation=0):
        if (hue == 0) and (saturation == 0):
            self.logger.debug('set_color, warm white color selected')
            return self.set_color_temp(ain, temperature=self.COLOR_TEMP_RANGE['min'], duration=1)

        result = self._send_color(ain, hue, saturation, duration, mapped)

        self.logger.debug(f'set_color in mapped={mapped} with result={result}')
        return result

    def _send_color(self, ain: str, hue: int, saturation: int, duration: int, mapped: bool):
        param = {'hue': hue, 'saturation': saturation, 'duration': duration}
        cmd = 'setcolor' if mapped else 'setunmappedcolor'
        return self.aha_request(cmd, ain=ain, param=param, result_type='int')

    @NoKeyOrAttributeError
    def get_color(self, ain: str) -> list:
        """
        get hue, saturation value as list
        """
        return self.get_devices_as_dict()[ain].color

    def get_hsv(self, ain: str) -> list:
        """
        get hue, saturation, level value as list
        """
        return self.get_devices_as_dict()[ain].hsv

    def set_hsv(self, ain: str, hsv: list, duration: int = 1, mapped: bool = True) -> bool:
        """
        Set hue, saturation, level.
        hsv: array including hue, saturation and level
                 hue must be within range 0-359
                 saturation must be within range 0-255
                 value must be within range 0-255
        duration: Speed of change in seconds, 0 = instant
        mapped = True uses the AVM setcolor function. It only supports pre-defined colors that can be obtained by the get_colors function.
        mapped = False uses the AVM setunmappedcolor function, featured by AVM firmwareversion since approximately Q2 2022. It supports every combination if hue/saturation/level
        """

        self.logger.debug(f'set_hsv called: {ain=}, {hsv=}, {duration=}, {mapped=}')

        if len(hsv) != 3:
            self.logger.warning(
                f'set_color: hsv={hsv} does have to much or to less entries. hue, saturation and level needed.'
            )
            return False

        hue, saturation, level = hsv

        result_hs = self.set_color(ain, [hue, saturation], duration, mapped)
        result_l = self.set_level(ain, level)

        self.logger.debug(f"set_hsv: in mapped '{mapped}': result_hs={result_hs}, result_l={result_l}")
        return bool(result_hs) and bool(result_l)

    def set_color_discrete(self, ain: str, hue: int, duration: int = 0):
        """
        Set Led color to the closest discrete hue value. Currently, only those are supported for FritzDect500 RGB LED bulbs
        """
        if hue <= 20:
            # self.logger.debug(f'setcolor to red (hue={hue})')
            param = {'hue': 358, 'saturation': 180, 'duration': int(duration)}
        elif hue <= 45:
            # self.logger.debug(f'setcolor to orange (hue={hue})')
            param = {'hue': 35, 'saturation': 214, 'duration': int(duration)}
        elif hue <= 55:
            # self.logger.debug(f'setcolor to yellow (hue={hue})')
            param = {'hue': 52, 'saturation': 153, 'duration': int(duration)}
        elif hue <= 100:
            # self.logger.debug(f'setcolor to grasgreen (hue={hue})')
            param = {'hue': 92, 'saturation': 123, 'duration': int(duration)}
        elif hue <= 135:
            # self.logger.debug(f'setcolor to green (hue={hue})')
            param = {'hue': 120, 'saturation': 160, 'duration': int(duration)}
        elif hue <= 175:
            # self.logger.debug(f'setcolor to turquoise (hue={hue})')
            param = {'hue': 160, 'saturation': 145, 'duration': int(duration)}
        elif hue <= 210:
            # self.logger.debug(f'setcolor to cyan (hue={hue})')
            param = {'hue': 195, 'saturation': 179, 'duration': int(duration)}
        elif hue <= 240:
            # self.logger.debug(f'setcolor to blue (hue={hue})')
            param = {'hue': 225, 'saturation': 204, 'duration': int(duration)}
        elif hue <= 280:
            # self.logger.debug(f'setcolor to violett (hue={hue})')
            param = {'hue': 266, 'saturation': 169, 'duration': int(duration)}
        elif hue <= 310:
            # self.logger.debug(f'setcolor to magenta (hue={hue})')
            param = {'hue': 296, 'saturation': 140, 'duration': int(duration)}
        elif hue <= 350:
            # self.logger.debug(f'setcolor to pink (hue={hue})')
            param = {'hue': 335, 'saturation': 180, 'duration': int(duration)}
        elif hue <= 360:
            # self.logger.debug(f'setcolor to red (hue={hue})')
            param = {'hue': 358, 'saturation': 180, 'duration': int(duration)}
        else:
            self.logger.error(f'setcolor hue out of range (hue={hue})')
            return

        return self.aha_request('setcolor', ain=ain, param=param, result_type='int')

    def get_color_temps(self, ain: str):
        """
        Get temperatures supported by this lightbulb.
        """
        colordefaults = self._get_colordefaults(ain)
        temperatures = []
        for temp in colordefaults.iter('temp'):
            temperatures.append(temp.get('value'))
        return temperatures

    @NoKeyOrAttributeError
    def get_color_temp(self, ain: str) -> int:
        """
        Get color temperature.
        """
        return self.get_devices_as_dict()[ain].colortemperature

    def set_color_temp(self, ain: str, temperature: int, duration: int = 1):
        """
        Set color temperature.
        temperature: temperature element obtained from get_temperatures()
        duration: Speed of change in seconds, 0 = instant
        """

        if not self.COLOR_TEMP_RANGE['min'] <= temperature <= self.COLOR_TEMP_RANGE['max']:
            temperature = clamp(temperature, self.COLOR_TEMP_RANGE['min'], self.COLOR_TEMP_RANGE['max'])
            self.logger.warning(
                f'set_color_temp: temperature value must be between {self.COLOR_TEMP_RANGE["min"]} and {self.COLOR_TEMP_RANGE["max"]}; temperature will be set to {temperature}'
            )

        return self._send_color_temp(ain, int(temperature), int(duration) * 10)

    def _send_color_temp(self, ain: str, temperature: int, duration: int):
        param = {'temperature': temperature, 'duration': duration}
        return self.aha_request('setcolortemperature', ain=ain, param=param, result_type='int')

    # Template-related methods

    def update_templates(self):
        """
        Update templates
        """
        self.logger.info('Updating Templates ...')
        if self._templates is None:
            self._templates = {}

        elements = self.get_template_elements()
        if elements is None:
            return True

        try:
            for element in elements:
                if element.attrib['identifier'] in self._templates.keys():
                    self.logger.info(f'Updating already existing Template {element.attrib["identifier"]}')
                    self._templates[element.attrib['identifier']]._update_from_node(element)
                else:
                    self.logger.info(f'Adding new Template {element.attrib["identifier"]}')
                    template = FritzHome.FritzhomeTemplate(self, node=element)
                    self._templates[template.ain] = template
        except TypeError:
            pass
        return True

    def get_template_elements(self):
        """
        Get the DOM elements for the template list.
        """
        return self._get_listinfo_elements('template')

    def get_templates(self):
        """
        Get the list of all known templates.
        """
        return list(self.get_templates_as_dict().values())

    def get_templates_as_dict(self):
        """
        Get the list of all known templates.
        """
        if self._templates is None:
            self.update_templates()
        return self._templates

    @NoAttributeError
    def get_template_by_ain(self, ain: str):
        """
        Return a template specified by the AIN.
        """
        return self.get_templates_as_dict()[ain]

    def apply_template(self, ain: str):
        """
        Applies a template.
        """
        return self.aha_request('applytemplate', ain=ain)

    # Log-related methods

    def get_device_log_from_lua(self) -> Union[None, list]:
        """
        Gets the Device Log from the LUA HTTP Interface via LUA Scripts (more complete than the get_device_log TR-064 version).

        :return: Array of Device Log Entries (text, type, category, timestamp, date, time) if response, else None
        """

        url = f'{self.connector.prefixed_host}{self.LOG_ROUTE}'

        # get data
        try:
            header, content = self._request(url=url, params={})
        except (FritzAuthorizationError, FritzHttpTimeoutError, FritzHttpInterfaceError, FritzHttpRequestError) as e:
            self.logger.warning(f"Error '{e}' occurred during requesting AHA Interface")
            return None

        if isinstance(content, dict):
            data = content.get('mq_log')
            if data and isinstance(data, list):
                # cut data if needed
                if self.log_entry_count:
                    data = data[: self.log_entry_count]

                # bring data to needed format
                log_list = []
                for text, typ, cat, val in data:
                    l_date = text[:8]
                    l_time = text[9:17]
                    l_text = text[18:]
                    l_cat = int(cat)
                    l_type = int(typ)
                    l_ts = int(datetime.datetime.timestamp(datetime.datetime.strptime(text[:17], '%d.%m.%y %H:%M:%S')))
                    log_list.append([l_text, l_type, l_cat, l_ts, l_date, l_time])
                return log_list

    def get_device_log_from_lua_separated(self) -> Union[None, list]:
        """
        Gets the Device Log from the LUA HTTP Interface via LUA Scripts (more complete than the get_device_log TR-064 version).

        :return: list of device logs list (datetime, log, type, category) if response, else None
        """

        url = f'{self.connector.prefixed_host}{self.LOG_SEPARATE_ROUTE}'

        # get data
        try:
            header, content = self._request(url=url, params={})
        except (FritzAuthorizationError, FritzHttpTimeoutError, FritzHttpInterfaceError, FritzHttpRequestError) as e:
            self.logger.warning(f"Error '{e}' occurred during requesting AHA Interface")
            return None

        if isinstance(content, dict):
            data = content.get('mq_log')
            if data and isinstance(data, list):
                if self.log_entry_count:
                    data = data[: self.log_entry_count]

                # bring data to needed format
                data_formatted = []
                for entry in data:
                    dt = datetime.datetime.strptime(f'{entry[0]} {entry[1]}', '%d.%m.%y %H:%M:%S').strftime(
                        '%d.%m.%Y %H:%M:%S'
                    )
                    data_formatted.append([dt, entry[2], entry[3], entry[4]])
                return data_formatted

    # FritzhomeDevice classes

    class FritzhomeDeviceFeatures(IntFlag):
        HANFUN_DEVICE = 0x0001  # Bit 0: HAN-FUN Gerät
        LIGHT = 0x0002  # Bit 2: Licht / Lampe
        ALARM = 0x0010  # Bit 4: Alarm-Sensor
        BUTTON = 0x0020  # Bit 5: AVM-Button
        THERMOSTAT = 0x0040  # Bit 6: Heizkörperregler
        POWER_METER = 0x0080  # Bit 7: Energie Messgerät
        TEMPERATURE = 0x0100  # Bit 8: Temperatursensor
        SWITCH = 0x0200  # Bit 9: Schaltsteckdose
        DECT_REPEATER = 0x0400  # Bit 10: AVM DECT Repeater
        MICROPHONE = 0x0800  # Bit 11: Mikrofon
        HANFUN = 0x2000  # Bit 13: HAN-FUN-Unit
        SWITCHABLE = 0x8000  # Bit 15: an-/ausschaltbares Gerät/Steckdose/Lampe/Aktor
        LEVEL = 0x10000  # Bit 16: Gerät mit einstellbarem Dimm-, Höhen- bzw. Niveau-Level
        COLOR = 0x20000  # Bit 17: Lampe mit einstellbarer Farbe/Farbtemperatur
        BLIND = 0x40000  # Bit 18: Rollladen(Blind) - hoch, runter, stop und level 0% bis 100%
        HUM_SENSOR = 0x100000  # Bit 20: Luftfeuchtigkeitssensor

        # FRITZ!DECT 100    FBM: 1280       -> 10100000000              -> bit 8, 10
        # FRITZ!DECT 200    FBM: 35712      -> 1000101110000000         -> bit 7, 8, 9, 11, 15
        # FRITZ!DECT 210    FBM: 35712      -> 1000101110000000         -> bit 7, 8, 9, 11, 15
        # FRITZ!DECT 300    FBM: 320        -> 101000000                -> bit 6, 8
        # FRITZ!DECT 301    FBM: 320        -> 101000000                -> bit 6, 8
        # Comet DECT        FBM: 320        -> 101000000                -> bit 6, 8
        # FRITZ!DECT 440    FBM: 1048864    -> 100000000000100100000    -> bit 5, 8, 20
        # FRITZ!DECT 500    FBM: 237572     -> 111010000000000100       -> bit 2, 13, 15, 16, 17

    class FritzhomeEntityBase(ABC):
        """The Fritzhome Entity class."""

        def __init__(self, fritz: Union['FritzHome', None] = None, node=None):
            # init logger
            self.logger = logging.getLogger(__name__)

            self.ain = ''
            self.name = ''
            self._functionsbitmask = 0
            self.device_functions = []

            if fritz is None:
                raise RuntimeError(f'passed object fritz is type {type(fritz)}, not type FritzHome. Aborting.')
            self._fritz: 'FritzHome' = fritz
            if node is not None:
                self._update_from_node(node)
                self.logger.debug(f'node="{node}"')
            if not self.device_functions:
                self._update_device_functions()

        def __repr__(self):
            """Return a string."""
            return f'{self.ain} {self.name}'

        def _has_feature(self, feature) -> bool:
            return feature in FritzHome.FritzhomeDeviceFeatures(self._functionsbitmask)

        def _update_from_node(self, node):
            self.ain = node.attrib['identifier']
            self._functionsbitmask = int(node.attrib['functionbitmask'])
            self.name = node.findtext('name').strip()

        def _update_device_functions(self):
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.HANFUN_DEVICE):
                self.device_functions.append('hanfun_device')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.LIGHT):
                self.device_functions.append('light')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.ALARM):
                self.device_functions.append('alarm')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.BUTTON):
                self.device_functions.append('button')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.THERMOSTAT):
                self.device_functions.append('thermostat')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.POWER_METER):
                self.device_functions.append('powermeter')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.TEMPERATURE):
                self.device_functions.append('temperature_sensor')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.SWITCH):
                self.device_functions.append('switch')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.DECT_REPEATER):
                self.device_functions.append('repeater')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.MICROPHONE):
                self.device_functions.append('mic')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.HANFUN):
                self.device_functions.append('hanfun_unit')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.SWITCHABLE):
                self.device_functions.append('on_off_device')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.LEVEL):
                self.device_functions.append('dimmable_device')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.COLOR):
                self.device_functions.append('color_device')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.BLIND):
                self.device_functions.append('blind')
            if self._has_feature(FritzHome.FritzhomeDeviceFeatures.HUM_SENSOR):
                self.device_functions.append('humidity_sensor')

    class FritzhomeTemplate(FritzhomeEntityBase):
        """The Fritzhome Template class."""

        devices = None
        features = None
        apply_hkr_summer = None
        apply_hkr_temperature = None
        apply_hkr_holidays = None
        apply_hkr_time_table = None
        apply_relay_manual = None
        apply_relay_automatic = None
        apply_level = None
        apply_color = None
        apply_dialhelper = None

        def _update_from_node(self, node):
            super()._update_from_node(node)

            self.features = FritzHome.FritzhomeDeviceFeatures(self._functionsbitmask)

            applymask = node.find('applymask')
            self.apply_hkr_summer = applymask.find('hkr_summer') is not None
            self.apply_hkr_temperature = applymask.find('hkr_temperature') is not None
            self.apply_hkr_holidays = applymask.find('hkr_holidays') is not None
            self.apply_hkr_time_table = applymask.find('hkr_time_table') is not None
            self.apply_relay_manual = applymask.find('relay_manual') is not None
            self.apply_relay_automatic = applymask.find('relay_automatic') is not None
            self.apply_level = applymask.find('level') is not None
            self.apply_color = applymask.find('color') is not None
            self.apply_dialhelper = applymask.find('dialhelper') is not None

            self.devices = []
            for device in node.find('devices').findall('device'):
                self.devices.append(device.attrib['identifier'])

    class FritzhomeDeviceBase(FritzhomeEntityBase):
        """The Fritzhome Device class."""

        device_id = None
        fw_version = None
        manufacturer = None
        product_name = None
        connected = None
        device_name = None
        tx_busy = None
        battery_low = None
        battery_level = None

        def __repr__(self):
            """Return a string."""
            return f'{self.ain} {self.device_id} {self.manufacturer} {self.product_name} {self.device_name}'

        def update(self):
            """Update the device values."""
            self.logger.debug('update @ FritzhomeDeviceBase called')
            self._fritz.update_devices()

        def _update_from_node(self, node):
            super()._update_from_node(node)
            self.ain = node.attrib['identifier']
            self.device_id = node.attrib['id']
            self.fw_version = node.attrib['fwversion']
            self.manufacturer = node.attrib['manufacturer']
            self.product_name = node.attrib['productname']

            self.device_name = node.findtext('name')
            self.connected = get_node_value_as_int_as_bool(node, 'present')
            self.tx_busy = get_node_value_as_int_as_bool(node, 'txbusy')

            # not contained for devices without battery
            battery_low = get_optional_node_value_as_int(node, 'batterylow')
            self.battery_low = None if battery_low is None else bool(battery_low)
            self.battery_level = get_optional_node_value_as_int(node, 'battery')

        # General
        def get_present(self):
            """Check if the device is present."""
            return self._fritz.get_device_present(self.ain)

    class FritzhomeDeviceAlarm(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        alert_state = None
        last_alert_chgtimestamp = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_alarm():
                self._update_alarm_from_node(node)

        def has_alarm(self):
            """Check if the device has alarm function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.ALARM)

        def _update_alarm_from_node(self, node):
            alarm_element = node.find('alert')
            if alarm_element is not None:
                self.alert_state = get_node_value_as_int_as_bool(alarm_element, 'state')
                self.last_alert_chgtimestamp = get_node_value_as_int(alarm_element, 'lastalertchgtimestamp')

    class FritzhomeDeviceButton(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        battery_low = None
        battery_level = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_button():
                self._update_button_from_node(node)

        def has_button(self):
            """Check if the device has button function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.BUTTON)

        def _update_button_from_node(self, node):
            self.buttons = {}

            for element in node.findall('button'):
                button = FritzHome.FritzhomeButton(element)
                self.buttons[button.button_identifier] = button

        def get_button_by_ain(self, ain):
            return self.buttons[ain]

    class FritzhomeButton(object):
        """The Fritzhome Button Device class."""

        # {'device_id': '17', 'fw_version': '05.21', 'product_name': 'FRITZ!DECT 440', 'manufacturer': 'AVM', 'device_functions': ['button', 'temperature_sensor'], 'batterylow': False, 'battery_level': 100, 'connected': False, 'tx_busy': False, 'device_name': 'Balkonzimmer',
        # 'button_1': {'button_identifier': '09995 0882724-1', 'id': '5000', 'name': 'Balkonzimmer: Oben rechts'}, 'button_2': {'button_identifier': '09995 0882724-3', 'id': '5001', 'name': 'Balkonzimmer: Unten rechts'}, 'button_3': {'button_identifier': '09995 0882724-5', 'id': '5002', 'name': 'Balkonzimmer: Unten links'}, 'button_4': {'button_identifier': '09995 0882724-7', 'id': '5003', 'name': 'Balkonzimmer: Oben links'}}

        button_identifier = None
        button_id = None
        button_name = None
        last_pressed = None

        def __init__(self, node=None):
            # init logger
            self.logger = logging.getLogger(__name__)

            if node is not None:
                self._update_from_node(node)

        def _update_from_node(self, node):

            self.button_identifier = node.attrib['identifier']
            self.button_id = node.attrib['id']

            self.button_name = get_node_value(node, 'name')
            self.last_pressed = get_node_value(node, 'lastpressedtimestamp')

        @staticmethod
        def get_node_value(elem, node):
            return elem.findtext(node)

    class FritzhomeDeviceLightBulb(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

        def has_light(self):
            """Check if the device has LightBulb function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.LIGHT)

    class FritzhomeDevicePowermeter(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        power = None
        energy = None
        voltage = None
        current = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_powermeter():
                self._update_powermeter_from_node(node)

        def has_powermeter(self):
            """Check if the device has powermeter function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.POWER_METER)

        def _update_powermeter_from_node(self, node):
            powermeter_element = node.find('powermeter')

            if powermeter_element is not None:
                self.power = get_node_value_as_float_1000(powermeter_element, 'power')  # raw value in 0.001W
                self.voltage = get_node_value_as_float_1000(powermeter_element, 'voltage')  # raw value in 0.001V
                self.energy = get_node_value_as_int(powermeter_element, 'energy')  # raw value in 1Wh

                if self.power and self.voltage:
                    self.current = round(self.power / self.voltage, 1)  # value in A
                else:
                    self.current = 0.0

        def get_switch_power(self):
            """The switch state."""
            return self._fritz.get_switch_power(self.ain)

        def get_switch_energy(self):
            """Get the switch energy."""
            return self._fritz.get_switch_energy(self.ain)

    class FritzhomeDeviceRepeater(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

        def has_repeater(self):
            """Check if the device has repeater function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.DECT_REPEATER)

    class FritzhomeDeviceSwitch(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        switch_state = None
        switch_mode = None
        lock = None
        device_lock = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_switch():
                self._update_switch_from_node(node)

        def has_switch(self):
            """Check if the device has switch function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.SWITCH)

        def _update_switch_from_node(self, node):
            switch_element = node.find('switch')

            if switch_element is not None:
                self.switch_state = get_node_value_as_int_as_bool(switch_element, 'state')
                self.switch_mode = get_node_value(switch_element, 'mode')
                self.lock = get_node_value_as_int_as_bool(switch_element, 'lock')
                self.device_lock = get_node_value_as_int_as_bool(switch_element, 'devicelock')

        def get_switch_state(self):
            """Get the switch state."""
            return self._fritz.get_switch_state(self.ain)

        def set_switch_state_on(self):
            """Set the switch state to on."""
            return self._fritz.set_switch_state_on(self.ain)

        def set_switch_state_off(self):
            """Set the switch state to off."""
            return self._fritz.set_switch_state_off(self.ain)

        def set_switch_state_toggle(self):
            """Toggle the switch state."""
            return self._fritz.set_switch_state_toggle(self.ain)

    class FritzhomeDeviceTemperature(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        temperature_offset = None
        current_temperature = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_temperature_sensor():
                self._update_temperature_from_node(node)

        def has_temperature_sensor(self):
            """Check if the device has temperature function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.TEMPERATURE)

        def _update_temperature_from_node(self, node):
            temperature_element = node.find('temperature')
            if temperature_element is not None:
                self.temperature_offset = get_node_value_as_float_10(temperature_element, 'offset')  # value in 0.1 °C
                self.current_temperature = get_node_value_as_float_10(temperature_element, 'celsius')  # value in 0.1 °C

        def get_temperature(self):
            """Get the device temperature value."""
            return self._fritz.get_temperature(self.ain)

    class FritzhomeDeviceThermostat(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        current_temperature = None
        target_temperature = None
        temperature_reduced = None
        temperature_comfort = None
        device_lock = None
        lock = None
        errorcode = None
        battery_low = None
        battery_level = None
        window_open = None
        summer_active = None
        holiday_active = None
        nextchange_endperiod = None
        nextchange_temperature = None
        hkr_boost = None
        windowopenactiveendtime = None
        boostactiveendtime = None
        adaptiveHeatingActive = None
        adaptiveHeatingRunning = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_thermostat():
                self._update_hkr_from_node(node)

        def has_thermostat(self):
            """Check if the device has thermostat function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.THERMOSTAT)

        def _update_hkr_from_node(self, node):
            hkr_element = node.find('hkr')
            if hkr_element is not None:
                self.current_temperature = get_temp_from_node(hkr_element, 'tist')
                self.target_temperature = get_temp_from_node(hkr_element, 'tsoll')
                self.temperature_comfort = get_temp_from_node(hkr_element, 'komfort')
                self.temperature_reduced = get_temp_from_node(hkr_element, 'absenk')
                self.battery_low = get_node_value_as_int_as_bool(hkr_element, 'batterylow')
                self.battery_level = get_node_value_as_int(hkr_element, 'battery')
                self.window_open = get_node_value_as_int_as_bool(hkr_element, 'windowopenactiv')
                self.windowopenactiveendtime = get_node_value_as_int(hkr_element, 'windowopenactiveendtime')
                self.hkr_boost = get_node_value_as_int_as_bool(hkr_element, 'boostactive')
                self.boostactiveendtime = get_node_value_as_int(hkr_element, 'boostactiveendtime')
                self.adaptiveHeatingActive = get_node_value_as_int_as_bool(hkr_element, 'adaptiveHeatingActive')
                self.adaptiveHeatingRunning = get_node_value_as_int(hkr_element, 'adaptiveHeatingRunning')
                self.holiday_active = get_node_value_as_int_as_bool(hkr_element, 'holidayactive')
                self.summer_active = get_node_value_as_int_as_bool(hkr_element, 'summeractive')
                self.lock = get_node_value_as_int_as_bool(hkr_element, 'lock')
                self.device_lock = get_node_value_as_int_as_bool(hkr_element, 'devicelock')
                self.errorcode = get_node_value_as_int(hkr_element, 'errorcode')

            nextchange_element = hkr_element.find('nextchange')
            if nextchange_element:
                self.nextchange_endperiod = get_node_value_as_int(nextchange_element, 'endperiod')
                self.nextchange_temperature = get_temp_from_node(nextchange_element, 'tchange')

        def get_temperature(self):
            """Get the device temperature value."""
            return self._fritz.get_temperature(self.ain)

        def get_target_temperature(self):
            """Get the thermostate target temperature."""
            return self._fritz.get_target_temperature(self.ain)

        def set_target_temperature(self, temperature):
            """Set the thermostate target temperature."""
            return self._fritz.set_target_temperature(self.ain, temperature)

        def set_window_open(self, seconds):
            """Set the thermostate to window open."""
            return self._fritz.set_window_open(self.ain, seconds)

        def set_boost(self, seconds):
            """Set the thermostate to window open."""
            return self._fritz.set_boost(self.ain, seconds)

        def get_comfort_temperature(self):
            """Get the thermostate comfort temperature."""
            return self._fritz.get_comfort_temperature(self.ain)

        def get_eco_temperature(self):
            """Get the thermostate eco temperature."""
            return self._fritz.get_eco_temperature(self.ain)

        def get_hkr_state(self):
            """Get the thermostate state."""
            return {
                126.5: 'off',
                127.0: 'on',
                self.temperature_reduced: 'eco',
                self.temperature_comfort: 'comfort',
            }.get(self.target_temperature, 'manual')

        def set_hkr_state(self, state):
            """Set the state of the thermostat.
            Possible values for state are: 'on', 'off', 'comfort', 'eco'.
            """
            value = {'off': 0, 'on': 100, 'eco': self.temperature_reduced, 'comfort': self.temperature_comfort}.get(
                state
            )

            # check for None as value can be 0
            if value is not None:
                self.set_target_temperature(value)

    class FritzhomeDeviceBlind(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        blind_mode = None
        endpositionsset = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_blind():
                self._update_blind_from_node(node)

        def has_blind(self):
            """Check if the device has blind function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.BLIND)

        def _update_blind_from_node(self, node):

            blind_element = node.find('blind')

            if blind_element:
                self.endpositionsset = get_node_value_as_int_as_bool(blind_element, 'endpositionsset')
                self.blind_mode = get_node_value(blind_element, 'mode')

        def set_blind_open(self):
            """Open the blind."""
            self._fritz.set_blind_open(self.ain)

        def set_blind_close(self):
            """Close the blind."""
            self._fritz.set_blind_close(self.ain)

        def set_blind_stop(self):
            """Stop the blind."""
            self._fritz.set_blind_stop(self.ain)

    class FritzhomeDeviceSwitchable(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        simpleonoff = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                self.simpleonoff = False
                return

            if self.has_switchable():
                self._update_switchable_from_node(node)

        def has_switchable(self):
            """Check if the device has switch function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.SWITCHABLE)

        def _update_switchable_from_node(self, node):
            state_element = node.find('simpleonoff')

            if state_element:
                self.simpleonoff = get_node_value_as_int_as_bool(state_element, 'state')

        def set_state_off(self):
            """Switch light bulb off."""
            self.simpleonoff = False
            self._fritz.set_state_off(self.ain)

        def set_state_on(self):
            """Switch light bulb on."""
            self.simpleonoff = True
            self._fritz.set_state_on(self.ain)

        def set_state_toggle(self):
            """Toggle light bulb state."""
            self.simpleonoff = not self.simpleonoff
            self._fritz.set_state_toggle(self.ain)

    class FritzhomeDeviceDimmable(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        level = None
        levelpercentage = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if self.connected is False:
                self.level = 0
                self.levelpercentage = 0
                return

            if self.has_level():
                self._update_level_from_node(node)

        def has_level(self):
            """Check if the device has dimmer function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.LEVEL)

        def _update_level_from_node(self, node):
            levelcontrol_element = node.find('levelcontrol')

            if levelcontrol_element is not None:
                self.level = get_node_value_as_int(levelcontrol_element, 'level')
                self.levelpercentage = get_node_value_as_int(levelcontrol_element, 'levelpercentage')

            # Set Level to zero for consistency, if light is off:
            state_element = node.find('simpleonoff')
            if state_element is not None:
                simpleonoff = get_node_value_as_int_as_bool(state_element, 'state')
                if simpleonoff is False:
                    self.level = 0
                    self.levelpercentage = 0

    class FritzhomeDeviceColor(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        color_mode = None
        supported_color_mode = None
        fullcolorsupport = None
        mapped = None
        hue = None
        saturation = None
        unmapped_hue = None
        unmapped_saturation = None
        colortemperature = None
        color = None
        hsv = None

        logger = logging.getLogger(__name__)

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if self.connected is False:
                return

            if self.has_color():
                self._update_color_from_node(node)

        def has_color(self):
            """Check if the device has LightBulb function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.COLOR)

        def _update_color_from_node(self, node):
            colorcontrol_element = node.find('colorcontrol')

            if colorcontrol_element is not None:
                self.color_mode = int(colorcontrol_element.attrib.get('current_mode'))
                self.supported_color_mode = int(colorcontrol_element.attrib.get('supported_modes'))
                self.fullcolorsupport = bool(to_int(colorcontrol_element.attrib.get('fullcolorsupport')))
                self.mapped = bool(to_int(colorcontrol_element.attrib.get('mapped')))
                self.hue = get_optional_node_value_as_int(colorcontrol_element, 'hue')
                self.saturation = get_optional_node_value_as_int(colorcontrol_element, 'saturation')
                self.unmapped_hue = get_optional_node_value_as_int(colorcontrol_element, 'unmapped_hue')
                self.unmapped_saturation = get_optional_node_value_as_int(colorcontrol_element, 'unmapped_saturation')
                self.colortemperature = get_node_value_as_int(colorcontrol_element, 'temperature')

                if self.mapped:
                    color = [self.hue, self.saturation]
                else:
                    color = [self.unmapped_hue, self.unmapped_saturation]
                self.color = None if None in color else color

                self.logger.debug(f'FritzColor: created color={self.color} with mapped={self.mapped}')

                # get level
                levelcontrol_element = node.find('levelcontrol')
                if levelcontrol_element is not None:
                    level = get_node_value_as_int(levelcontrol_element, 'level')
                else:
                    level = 0

                # Set Level to zero for consistency, if light is off:
                state_element = node.find('simpleonoff')
                if state_element is not None:
                    simpleonoff = get_node_value_as_int_as_bool(state_element, 'state')
                    if simpleonoff is False:
                        level = 0

                self.hsv = None if self.color is None else [*self.color, level]

        def get_colors(self):
            """Get the supported colors."""
            if self.has_color():
                return self._fritz.get_colors(self.ain)
            else:
                return {}

        def set_color(self, hsv, duration=0):
            """Set HSV color."""
            if self.has_color():
                self._fritz.set_color(self.ain, hsv, duration, True)

        def set_unmapped_color(self, hsv, duration=0):
            """Set unmapped HSV color (Free color selection)."""
            if self.has_color():
                self._fritz.set_color(self.ain, hsv, duration, False)

        def get_color_temps(self):
            """Get the supported color temperatures energy."""
            if self.has_color():
                return self._fritz.get_color_temps(self.ain)
            else:
                return []

        def set_color_temp(self, temperature, duration=0):
            """Set white color temperature."""
            if self.has_color():
                self._fritz.set_color_temp(self.ain, temperature, duration)

    class FritzhomeDeviceHumidity(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        humidity = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_humidity_sensor():
                self._update_humidity_from_node(node)

        def has_humidity_sensor(self):
            """Check if the device has humidity function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.HUM_SENSOR)

        def _update_humidity_from_node(self, node):
            humidity_element = node.find('humidity')
            if humidity_element:
                self.humidity = get_node_value_as_int(humidity_element, 'rel_humidity')

    class FritzhomeDeviceHanFunUnit(FritzhomeDeviceBase):
        """The Fritzhome Device class."""

        etsideviceid = None
        unittype = None
        interfaces = None

        def _update_from_node(self, node):
            super()._update_from_node(node)
            if not self.connected:
                return

            if self.has_han_fun_unit():
                self._update_han_fun_unit_from_node(node)

        def has_han_fun_unit(self):
            """Check if the device has humidity function."""
            return self._has_feature(FritzHome.FritzhomeDeviceFeatures.HANFUN)

        def _update_han_fun_unit_from_node(self, node):
            hanfun_element = node.find('etsiunitinfo>')
            if hanfun_element:
                self.etsideviceid = get_node_value(hanfun_element, 'etsideviceid')
                self.unittype = get_node_value_as_int(hanfun_element, 'unittype>')
                self.interfaces = get_node_value_as_int(hanfun_element, 'interfaces>')

    class FritzhomeDevice(
        FritzhomeDeviceAlarm,
        FritzhomeDeviceButton,
        FritzhomeDevicePowermeter,
        FritzhomeDeviceRepeater,
        FritzhomeDeviceSwitch,
        FritzhomeDeviceTemperature,
        FritzhomeDeviceThermostat,
        FritzhomeDeviceLightBulb,
        FritzhomeDeviceBlind,
        FritzhomeDeviceSwitchable,
        FritzhomeDeviceDimmable,
        FritzhomeDeviceColor,
        FritzhomeDeviceHumidity,
    ):
        """The Fritzhome Device class."""

        statistics_temp: Union[list, None] = None
        statistics_hum: Union[list, None] = None
        statistics_voltage: Union[list, None] = None
        statistics_power: Union[list, None] = None
        statistics_energy: Union[list, None] = None
        statistics_energy_daily: Union[list, None] = None

        def __init__(self, fritz=None, node=None):
            super().__init__(fritz, node)

        def update_from_node(self, node):
            super()._update_from_node(node)
            # devices added by the REST API get their functions with the first update by the AHA-HTTP Interface
            if not self.device_functions:
                self._update_device_functions()


class FritzHomeRest(FritzHome):
    """
    Fritzhome object to communicate with the device via the Smart Home REST API (FRITZ!OS 8.20 or later).

    The values are written to the same device objects, which are used by the AHA-HTTP Interface. If enabled, the AHA-HTTP
    Interface is requested in addition, if an item needs a value not delivered by the REST API, and replaces the REST API, if
    that is not available.

    Definition: https://fritz.support/resources/SmarthomeRestApiFRITZOS85.yaml
    """

    OVERVIEW_ROUTE = '/api/v0/smarthome/overview'
    UNITS_ROUTE = f'{OVERVIEW_ROUTE}/units'
    TEMPLATES_ROUTE = f'{OVERVIEW_ROUTE}/templates'
    TRIGGERS_ROUTE = f'{OVERVIEW_ROUTE}/triggers'

    # waiting time in seconds before the next try, if the device refuses the request (e.g. not supported or missing rights)
    RETRY_DELAY = 600

    BLIND_ACTIONS = {'open': 'moveUp', 'close': 'moveDown', 'stop': 'stop'}

    # alerts, which do not represent an active alert
    INACTIVE_ALERTS = ('none', 'closed')

    COLOR_MODES = {'hueSaturation': 1, 'temperature': 4}
    TEMPERATURE_MODES = {'off': 126.5, 'on': 127.0}
    # error codes of the AHA-HTTP Interface by thermostatState
    THERMOSTAT_ERROR_CODES = {
        'noError': 0,
        'noAdapt': 1,
        'valveShort': 2,
        'valveMotion': 3,
        'valveInstallRun': 4,
        'valveInstall': 5,
        'valveAdapt': 6,
    }

    rest_enabled = True

    def __init__(self, connector: 'FritzBoxConnector', log_entry_count: int, plugin_instance, aha_enabled: bool = True):
        super().__init__(connector, log_entry_count, plugin_instance)
        self.aha_enabled = aha_enabled
        self._units: Dict[str, dict] = {}  # units of the last overview by ain
        self._rest_values: Dict[str, dict] = {}  # values of the last overview by ain and avm_data_type
        self._ains_requested_by_aha: set = set()
        self._next_rest_try = 0.0

    # item-related methods

    def get_item_source(self, item) -> str:
        """Return the interface, which delivers the value of the item"""
        item_config = self._plugin_instance.get_item_config(item)
        avm_data_type = self._get_value_name(item_config['avm_data_type'])
        if avm_data_type in SMARTHOME_REST_ONLY_ATTRIBUTES or not self.aha_enabled:
            return 'REST'
        return 'REST' if avm_data_type in self._rest_values.get(item_config['index'], {}) else 'AHA'

    def _get_item_value(self, ain: str, avm_data_type: str):
        # triggers are no devices and values of a former response must not be used, if the REST API is not available
        if avm_data_type in SMARTHOME_REST_ONLY_ATTRIBUTES:
            return self._rest_values.get(ain, {}).get(avm_data_type)
        return super()._get_item_value(ain, avm_data_type)

    def _get_commands(self, value) -> dict:
        return super()._get_commands(value) | {
            'blind_action': (self.set_blind_action, {'action': value}, self.get_blind_action),
            'template_apply': (self.apply_rest_template, {'apply': value}, None),
            'trigger_enabled': (self.set_trigger_enabled, {'enabled': value}, self.get_trigger_enabled),
        }

    @staticmethod
    def _get_value_name(avm_data_type: str) -> str:
        """Return the avm_data_type holding the value of a write only avm_data_type"""
        if avm_data_type == 'switch_toggle':
            return 'switch_state'
        return avm_data_type[len('set_') :] if avm_data_type.startswith('set_') else avm_data_type

    # request-related methods

    def aha_request(self, cmd: str, ain: Union[str, None] = None, *args, **kwargs):
        """Send an AHA request, if the AHA-HTTP Interface is enabled"""
        if not self.aha_enabled:
            self.logger.warning(
                f"Command {cmd!r} for '{ain}' is not possible with the REST API and the AHA-HTTP-Interface is not enabled."
            )
            return None
        return super().aha_request(cmd, ain, *args, **kwargs)

    def _rest_request(self, method: str, route: str, body: Union[dict, None] = None):
        """
        Send a request to the REST API

        Raises FritzHttpTimeoutError or FritzHttpInterfaceError if the device is not reachable or has an internal error.
        Raises FritzAuthorizationError if the Session ID is not accepted or the user has no rights.
        Raises FritzHttpRequestError if the device refuses the request.

        :param method: HTTP method
        :param route: route to be requested
        :param body: content to be sent as json
        :return: response with status code 2xx
        """

        def send(sid):
            return self.connector.session.request(
                method,
                f'{self.connector.prefixed_host}{route}',
                headers={'Authorization': f'AVM-SID {sid}'},
                json=body,
                verify=self.connector.verify,
                timeout=self._timeout,
            )

        try:
            sid = self.connector.sid
            response = send(sid)
            if response.status_code in (401, 403):
                response = send(self.connector.renew_sid(sid))
        except requests.exceptions.Timeout:
            raise FritzHttpTimeoutError('REST request timed out.') from None
        except requests.exceptions.RequestException as e:
            raise FritzHttpInterfaceError(f'REST request failed: {type(e).__name__}') from None

        status_code = response.status_code
        if 200 <= status_code < 300:
            return response
        if status_code in (401, 403):
            raise FritzAuthorizationError(f'REST request not authorized, status code {status_code}')
        if 400 <= status_code < 500:
            raise FritzHttpRequestError(
                f'REST request refused, status code {status_code}{self._get_error_codes(response)}'
            )
        raise FritzHttpInterfaceError(
            f'REST request failed, status code {status_code}{self._get_error_codes(response)}'
        )

    @staticmethod
    def _get_error_codes(response) -> str:
        """Return the error codes of the response as text"""
        try:
            return f', error codes {[error["code"] for error in response.json()["errors"]]}'
        except (ValueError, KeyError, TypeError):
            return ''

    def _get_overview(self) -> Union[dict, None]:
        """Get the overview of all smarthome entities or None, if the REST API is not available"""
        if time.time() < self._next_rest_try:
            return None

        try:
            response = self._rest_request('GET', self.OVERVIEW_ROUTE)
            try:
                overview = response.json()
            except ValueError:
                overview = None
            if not isinstance(overview, dict) or not isinstance(overview.get('units'), list):
                raise FritzHttpRequestError('REST response does not contain a list of units')
        except (FritzHttpTimeoutError, FritzHttpInterfaceError) as e:
            self._set_rest_error(str(e))
            return None
        except (FritzAuthorizationError, FritzHttpRequestError) as e:
            self._next_rest_try = time.time() + self.RETRY_DELAY
            self._set_rest_error(str(e))
            return None

        self.last_rest_request = response.text
        if not self.rest_active:
            self.logger.info('REST API is available and will be used for smarthome devices.')
        self.rest_active = True
        self.rest_error = None
        return overview

    def _set_rest_error(self, error: str):
        """Remember that the REST API is not available; the same error is logged as warning just once"""
        log = self.logger.debug if error == self.rest_error else self.logger.warning
        consequence = 'AHA-HTTP-Interface is used instead of the REST API' if self.aha_enabled else 'No data available'
        log(f'{error}. {consequence}.')
        self.rest_active = False
        self.rest_error = error
        self._units = {}
        self._rest_values = {}
        self.rest_templates = {}
        self.rest_triggers = {}

    # device-related methods

    def update_devices(self):
        """
        Updating devices respective dictionary using the REST API and, if needed, the AHA-HTTP Interface
        """
        overview = self._get_overview()
        if overview is None:
            return super().update_devices() if self.aha_enabled else False

        devices = {device['UID']: device for device in overview.get('devices') or [] if device.get('UID')}
        units = {}
        values = {}
        # some devices have an own ain in addition to their units
        for uid, device in devices.items():
            values[device.get('ain') or uid] = self._get_device_values(device)
        for unit in overview['units']:
            ain = unit.get('ain') or unit.get('UID')
            if ain:
                device = devices.get(unit.get('deviceUid') or unit.get('parentUid'), {})
                units[ain] = unit
                values[ain] = self._get_device_values(device) | self._get_unit_values(unit)

        if self._is_aha_needed(values) and super().update_devices():
            self._ains_requested_by_aha = set(values)

        for ain, unit_values in values.items():
            device = self._devices.get(ain)
            if device is None:
                self.logger.info(f"Adding new Device '{ain}'")
                device = FritzHome.FritzhomeDevice(self)
                device.ain = ain
                self._devices[ain] = device
            for name, value in unit_values.items():
                setattr(device, name, value)
            device.name = device.device_name or ''

        # these are no devices, so their values are not part of the device objects
        self.rest_templates = {entry['UID']: entry for entry in overview.get('templates') or [] if entry.get('UID')}
        self.rest_triggers = {entry['UID']: entry for entry in overview.get('triggers') or [] if entry.get('UID')}
        for uid, trigger in self.rest_triggers.items():
            if trigger.get('enabled') is not None:
                values[uid] = {'trigger_enabled': trigger['enabled']}

        self._units = units
        self._rest_values = values
        return True

    def _is_aha_needed(self, values: Dict[str, dict]) -> bool:
        """
        Check, if the AHA-HTTP Interface has to be requested in addition

        This is the case for new devices to get all of their properties and for items with a value not contained in the
        response of the REST API.
        """
        if not self.aha_enabled:
            return False

        if not self._ains_requested_by_aha.issuperset(values):
            return True

        for item in self.item_list():
            item_config = self._plugin_instance.get_item_config(item)
            avm_data_type = item_config['avm_data_type']
            if (
                avm_data_type in ALL_ATTRIBUTES_WRITEONLY
                or avm_data_type in AHA_STATS_ATTRIBUTES
                or avm_data_type in SMARTHOME_REST_ONLY_ATTRIBUTES
            ):
                continue
            if item_config['avm_data_cycle'] == 0 and self.initial_read_done:
                continue
            if avm_data_type not in values.get(item_config['index'], {}):
                return True
        return False

    @staticmethod
    def _get_device_values(device: dict) -> dict:
        """Transform a device of the REST API to values by avm_data_type"""
        values = {
            'device_name': device.get('name'),
            'manufacturer': device.get('manufacturer'),
            'product_name': device.get('productName'),
            'fw_version': device.get('firmwareVersion'),
            'connected': device.get('isConnected'),
            'battery_low': device.get('isBatteryLow'),
            'update_available': device.get('isUpdateAvailable'),
        }
        if device.get('batteryState') == 'known':
            values['battery_level'] = device.get('batteryValue')
        return {name: value for name, value in values.items() if value is not None}

    def _get_unit_values(self, unit: dict) -> dict:
        """Transform a unit of the REST API to values by avm_data_type in the units of the AHA-HTTP Interface"""

        # values of an interface can be outdated or default values, if its state is not valid
        interfaces = {
            name: interface
            for name, interface in (unit.get('interfaces') or {}).items()
            if isinstance(interface, dict) and interface.get('state') == 'valid'
        }
        on_off = interfaces.get('onOffInterface', {})
        thermostat = interfaces.get('thermostatInterface', {})
        multimeter = interfaces.get('multimeterInterface', {})
        window_open = thermostat.get('windowOpenMode') or {}
        boost = thermostat.get('boost') or {}
        next_change = thermostat.get('nextChange') or {}
        alert = interfaces.get('alertInterface', {})
        blind = interfaces.get('blindInterface', {})
        connected = unit.get('isConnected')
        active = on_off.get('active')

        values = {
            'device_name': unit.get('name'),
            'connected': connected,
            'simpleonoff': active,
            'switch_state': active,
            'lock': on_off.get('isLockedDeviceApi', thermostat.get('isLockedDeviceApi')),
            'device_lock': on_off.get('isLockedDeviceLocal', thermostat.get('isLockedDeviceLocal')),
            'current_temperature': interfaces.get('temperatureInterface', {}).get('celsius'),
            'humidity': interfaces.get('humidityInterface', {}).get('relativeHumidity'),
            'energy': multimeter.get('energy'),
            'target_temperature': self._get_mode_temperature(thermostat.get('setPointTemperature')),
            'temperature_comfort': self._get_mode_temperature(thermostat.get('comfortTemperature')),
            'temperature_reduced': self._get_mode_temperature(thermostat.get('reducedTemperature')),
            'window_open': window_open.get('enabled'),
            'windowopenactiveendtime': window_open.get('endTime'),
            'hkr_boost': boost.get('enabled'),
            'boostactiveendtime': boost.get('endTime'),
            'holiday_active': thermostat.get('isHolidayActive'),
            'summer_active': thermostat.get('isSummertimeActive'),
            'thermostat_state': thermostat.get('thermostatState'),
            'adaptive_heating_active': thermostat.get('isAdaptiveActive', thermostat.get('isAdaptiveRunning')),
            'next_change_time': next_change.get('changeTime'),
            'next_change_temperature': self._get_mode_temperature(next_change.get('temperatureChange')),
            'illuminance': interfaces.get('illuminanceInterface', {}).get('lux'),
            'last_alert_time': alert.get('lastAlertTime'),
            'last_button_time': interfaces.get('buttonInterface', {}).get('lastEventTime'),
            'blind_action': {action: name for name, action in self.BLIND_ACTIONS.items()}.get(blind.get('blindAction')),
            'unit_type': unit.get('unitType'),
            'errorcode': self.THERMOSTAT_ERROR_CODES.get(thermostat.get('thermostatState')),
        }

        # raw values in 0.001W, 0.001V and 0.001A
        for name in ('power', 'voltage', 'current'):
            if multimeter.get(name) is not None:
                values[name] = multimeter[name] / 1000

        # an error is reported by these interfaces, so their state may be not valid
        all_interfaces = unit.get('interfaces') or {}
        values['outlet_state'] = (all_interfaces.get('onOffInterface') or {}).get('outletState')
        smartmeter_state = (all_interfaces.get('smartmeterInterface') or {}).get('smartmeterState')
        if smartmeter_state is not None:
            values['smartmeter_state'] = ', '.join(smartmeter_state)

        alerts = [entry for entry in alert.get('alerts', alert.get('alert')) or [] if entry != 'unknown']
        if alerts:
            values['alert_type'] = ', '.join(alerts)
            values['alert_state'] = any(entry not in self.INACTIVE_ALERTS for entry in alerts)

        blind_state = blind.get('blindState')
        if blind_state in ('endPositionConfigured', 'endPositionNotConfigured'):
            values['endpositionsset'] = blind_state == 'endPositionConfigured'

        percentage = interfaces.get('levelControlInterface', {}).get('level')
        if percentage is not None:
            # Set Level to zero for consistency, if light is off
            values['levelpercentage'] = 0 if active is False else percentage
            values['level'] = round(values['levelpercentage'] * self.LEVEL_RANGE['max'] / 100)

        values.update(self._get_color_values(interfaces.get('colorControlInterface', {}), values.get('level', 0)))

        # same behaviour as AHA-HTTP Interface for devices not connected
        if connected is False:
            if 'onOffInterface' in all_interfaces:
                values['simpleonoff'] = False
            if 'levelControlInterface' in all_interfaces:
                values['level'] = values['levelpercentage'] = 0

        return {name: value for name, value in values.items() if value is not None}

    def _get_color_values(self, color_control: dict, level: int) -> dict:
        """Transform the interface for colors to values by avm_data_type"""
        if not color_control:
            return {}

        values = {
            'color_mode': self.COLOR_MODES.get(color_control.get('currentColorMode')),
            'colortemperature': color_control.get('colorTemperature'),
        }

        supported_modes = color_control.get('supportedColorModes')
        if supported_modes:
            values['supported_color_mode'] = sum(self.COLOR_MODES.get(mode, 0) for mode in set(supported_modes))

        hs_color = color_control.get('hsColor') or {}
        hue, saturation = hs_color.get('hue'), hs_color.get('saturation')
        if hue is not None and saturation is not None:
            # hue and saturation are the values of the color palette, if the color is part of it
            preset = color_control.get('activeHsColorPreset') or {}
            values['mapped'] = 'hueFromPalette' in preset
            values['unmapped_hue'], values['unmapped_saturation'] = hue, saturation
            values['hue'] = preset.get('hueFromPalette', hue)
            values['saturation'] = preset.get('saturationFromPalette', saturation)
            values['color'] = [values['hue'], values['saturation']]
            values['hsv'] = [*values['color'], level]
        return values

    def _get_mode_temperature(self, temperature: Union[dict, None]) -> Union[float, None]:
        """Return the temperature; on and off are represented by the values of the AHA-HTTP Interface"""
        if not temperature:
            return None
        if temperature.get('mode') == 'temperature':
            celsius = temperature.get('celsius')
            return None if celsius is None else float(celsius)
        return self.TEMPERATURE_MODES.get(temperature.get('mode'))

    # methods to change units

    def _has_rest_interface(self, ain: str, interface: str) -> bool:
        """Check, if the interface of the unit can be controlled by the REST API"""
        return interface in ((self._units.get(ain) or {}).get('interfaces') or {})

    def _put_unit(self, ain: str, interfaces: Dict[str, dict]) -> bool:
        """
        Change interfaces of a unit

        :param ain: ain of the unit
        :param interfaces: values to be set by name of the interface
        :return: True, if the device accepted the values
        """
        body = {'interfaces': {name: {'state': 'valid', **values} for name, values in interfaces.items()}}
        return self._send_command('PUT', self.UNITS_ROUTE, self._units[ain].get('UID') or ain, body)

    def _send_command(self, method: str, route: str, uid: str, body: dict) -> bool:
        """Send a command to an unit, template or trigger and return, if the device accepted it"""
        try:
            self._rest_request(method, f'{route}/{quote(uid, safe="")}', body)
        except (FritzAuthorizationError, FritzHttpTimeoutError, FritzHttpInterfaceError, FritzHttpRequestError) as e:
            self.logger.warning(f"Error '{e}' occurred during sending {body} to '{uid}'")
            return False
        return True

    def _read_rest_value(self, ain: str, avm_data_type: str):
        """Return the current value of the device or None, if it is not delivered by the REST API"""
        self.update_devices()
        return self._rest_values.get(ain, {}).get(avm_data_type)

    # switch-related commands

    def get_switch_state(self, ain: str):
        value = self._read_rest_value(ain, 'switch_state')
        return super().get_switch_state(ain) if value is None else value

    def set_switch_state_on(self, ain: str):
        if not self._has_rest_interface(ain, 'onOffInterface'):
            return super().set_switch_state_on(ain)
        return self._put_unit(ain, {'onOffInterface': {'active': True}})

    def set_switch_state_off(self, ain: str):
        if not self._has_rest_interface(ain, 'onOffInterface'):
            return super().set_switch_state_off(ain)
        return self._put_unit(ain, {'onOffInterface': {'active': False}})

    def set_switch_state_toggle(self, ain: str):
        # the REST API has no toggle command, so the current state is needed
        value = self._read_rest_value(ain, 'switch_state')
        if value is None:
            return super().set_switch_state_toggle(ain)
        return self._put_unit(ain, {'onOffInterface': {'active': not value}})

    def set_state_on(self, ain):
        if not self._has_rest_interface(ain, 'onOffInterface'):
            return super().set_state_on(ain)
        return self._put_unit(ain, {'onOffInterface': {'active': True}})

    def set_state_off(self, ain):
        if not self._has_rest_interface(ain, 'onOffInterface'):
            return super().set_state_off(ain)
        return self._put_unit(ain, {'onOffInterface': {'active': False}})

    def set_state_toggle(self, ain: str):
        value = self._read_rest_value(ain, 'simpleonoff')
        if value is None:
            return super().set_state_toggle(ain)
        return self._put_unit(ain, {'onOffInterface': {'active': not value}})

    # thermostat-related methods

    def get_target_temperature(self, ain):
        value = self._read_rest_value(ain, 'target_temperature')
        return super().get_target_temperature(ain) if value is None else value

    def set_target_temperature(self, ain: str, temperature: float):
        """
        Set the thermostate target temperature in steps of 0.5 °C; lower values and 126.5 switch it off, higher values switch it on
        """
        if not self._has_rest_interface(ain, 'thermostatInterface'):
            return super().set_target_temperature(ain, temperature)

        celsius = int(float(temperature) * 2) / 2
        if celsius < self.HKR_TEMP_RANGE['min'] or celsius == self.TEMPERATURE_MODES['off']:
            set_point = {'mode': 'off'}
        elif celsius > self.HKR_TEMP_RANGE['max']:
            set_point = {'mode': 'on'}
        else:
            set_point = {'mode': 'temperature', 'celsius': celsius}
        return self._put_unit(ain, {'thermostatInterface': {'setPointTemperature': set_point}})

    def _send_window_open(self, ain: str, endtimestamp: int):
        if not self._has_rest_interface(ain, 'thermostatInterface'):
            return super()._send_window_open(ain, endtimestamp)
        return self._put_unit(ain, {'thermostatInterface': {'windowOpenMode': self._get_timer(endtimestamp)}})

    def _send_boost(self, ain: str, endtimestamp: int):
        if not self._has_rest_interface(ain, 'thermostatInterface'):
            return super()._send_boost(ain, endtimestamp)
        return self._put_unit(ain, {'thermostatInterface': {'boost': self._get_timer(endtimestamp)}})

    @staticmethod
    def _get_timer(endtimestamp: int) -> dict:
        return {'enabled': True, 'endTime': endtimestamp} if endtimestamp else {'enabled': False}

    # Level/Dimmer-related methods

    def set_level(self, ain: str, level: int):
        """
        Set level/brightness/height in range 0-255; the REST API just knows percentages
        """
        if not self._has_rest_interface(ain, 'levelControlInterface'):
            return super().set_level(ain, level)

        percentage = round(level * 100 / self.LEVEL_RANGE['max'])
        if level > 0:
            # do not switch off due to rounding
            percentage = max(percentage, 1)
        return self.set_level_percentage(ain, percentage)

    def set_level_percentage(self, ain: str, level: int):
        """
        Set level/brightness/height in range 0-100
        """
        if not self._has_rest_interface(ain, 'levelControlInterface'):
            return super().set_level_percentage(ain, level)

        percentage = int(clamp(level, self.LEVEL_PERCENTAGE_RANGE['min'], self.LEVEL_PERCENTAGE_RANGE['max']))
        if percentage != int(level):
            self.logger.warning(f'set_level_percentage: value {level} is out of range; it will be set to {percentage}')

        interfaces = {'levelControlInterface': {'level': percentage}}
        # the device does not switch on or off automatically
        if self._has_rest_interface(ain, 'onOffInterface') and bool(percentage) != bool(self.get_state(ain)):
            interfaces['onOffInterface'] = {'active': bool(percentage)}
        return self._put_unit(ain, interfaces)

    def _set_blind_state(self, ain: str, state: str) -> None:
        if not self._has_rest_interface(ain, 'blindInterface'):
            return super()._set_blind_state(ain, state)
        self._put_unit(ain, {'blindInterface': {'blindAction': self.BLIND_ACTIONS[state]}})

    def set_blind_action(self, ain: str, action: str) -> bool:
        """Open, close or stop the blind"""
        action = str(action).strip().lower()
        if action not in self.BLIND_ACTIONS:
            self.logger.warning(f'set_blind_action: {action!r} is not valid, use one of {list(self.BLIND_ACTIONS)}')
            return False
        self._set_blind_state(ain, action)
        return True

    def get_blind_action(self, ain: str) -> Union[str, None]:
        return self._read_rest_value(ain, 'blind_action')

    # Color-related methods

    def _send_color(self, ain: str, hue: int, saturation: int, duration: int, mapped: bool):
        # the REST API does not support a duration
        if not self._has_rest_interface(ain, 'colorControlInterface'):
            return super()._send_color(ain, hue, saturation, duration, mapped)
        return self._put_unit(ain, {'colorControlInterface': {'hsColor': {'hue': hue, 'saturation': saturation}}})

    def _send_color_temp(self, ain: str, temperature: int, duration: int):
        if not self._has_rest_interface(ain, 'colorControlInterface'):
            return super()._send_color_temp(ain, temperature, duration)
        return self._put_unit(ain, {'colorControlInterface': {'colorTemperature': temperature}})

    # methods for templates and triggers

    def apply_rest_template(self, ain: str, apply: bool = True) -> bool:
        """
        Apply a template or scenario

        :param ain: UID of the template or scenario
        :param apply: nothing is sent, if False
        :return: True, if the device accepted the command
        """
        if not apply:
            return False
        if ain not in self.rest_templates:
            self.logger.warning(f"Template '{ain}' is not known by the REST API and can not be applied.")
            return False
        return self._send_command('POST', self.TEMPLATES_ROUTE, ain, {'triggerEvent': True})

    def set_trigger_enabled(self, ain: str, enabled: bool) -> bool:
        """
        Activate or deactivate a trigger

        :param ain: UID of the trigger
        :return: True, if the device accepted the command
        """
        if ain not in self.rest_triggers:
            self.logger.warning(f"Trigger '{ain}' is not known by the REST API and can not be changed.")
            return False
        return self._send_command('PUT', self.TRIGGERS_ROUTE, ain, {'enabled': bool(enabled)})

    def get_trigger_enabled(self, ain: str) -> Union[bool, None]:
        return self._read_rest_value(ain, 'trigger_enabled')


class Callmonitor:
    def __init__(self, host, port, callback, call_monitor_incoming_filter, plugin_instance):
        """
        Init the Callmonitor class
        """
        self._plugin_instance = plugin_instance
        self.logger = self._plugin_instance.logger
        self.debug_log = self._plugin_instance.debug_log

        self.logger.debug('Init Callmonitor')

        self.host = host
        self.port = port

        self._call_monitor_incoming_filter = call_monitor_incoming_filter
        self._callback = callback
        self._call_active = dict()
        self._listen_active = False
        self._call_active['incoming'] = False
        self._call_active['outgoing'] = False
        self._call_connect_timestamp: Dict[str, float] = {'incoming': 0.0, 'outgoing': 0.0}
        self._duration_counter_thread_incoming = None
        self._duration_counter_thread_outgoing = None
        self._call_incoming_cid = dict()
        self._call_outgoing_cid = dict()
        self.conn = None
        self._listen_thread = None

        # connect
        self.connect()
        if not self.conn:
            raise FritzAuthorizationError('Callmonitor Connection Error')

    def connect(self):
        """
        Connects to the call monitor of the AVM device
        """
        if self._listen_active:
            if self.debug_log:
                self.logger.debug('MonitoringService: Connect called while listen active')
            return

        self.conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.conn.connect((self.host, self.port))
            _name = f'plugins.{self._plugin_instance.get_fullname()}.Monitoring_Service'
            self._listen_thread = threading.Thread(target=self._listen, name=_name).start()
        except Exception as e:
            self.conn = None
            self.logger.error(
                f'MonitoringService: Cannot connect to {self.host} on port: {self.port}, CallMonitor activated by #96*5*? - Error: {e}'
            )
        else:
            if self.debug_log:
                self.logger.debug('MonitoringService: connection established')

    def disconnect(self):
        """
        Disconnects from the call monitor of the AVM device
        """
        self.logger.debug('MonitoringService: disconnecting')
        self._listen_active = False
        self._stop_counter('incoming')
        self._stop_counter('outgoing')

        if self._listen_thread and self._listen_thread.is_alive():
            try:
                self._listen_thread.join(1)
            except Exception as e:  # AttributeError
                self.logger.debug(f'Error {e!r} occurred during disconnecting of Callmonitor.')
                pass

        if self.conn:
            try:
                self.conn.shutdown(2)
            except Exception as e:
                self.logger.debug(f'Error {e!r} occurred during shutdown of Callmonitor.')
                pass

    def reconnect(self):
        """
        Reconnects to the call monitor of the AVM device
        """
        self.disconnect()
        self.connect()

    def set_callmonitor_item_values_initially(self):
        """
        Set callmonitor related item values after startup
        """
        _calllist = self._plugin_instance.get_calllist()

        if not _calllist:
            return

        for item in self.item_list():
            # get item config
            item_config = self._plugin_instance.get_item_config(item)
            avm_data_type = item_config['avm_data_type']

            if avm_data_type == 'last_caller_incoming':
                for element in _calllist:
                    if element['Type'] in ['1', '2']:
                        if 'Name' in element:
                            item(element['Name'], self._plugin_instance.get_fullname())
                        else:
                            item(element['Caller'], self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'last_number_incoming':
                for element in _calllist:
                    if element['Type'] in ['1', '2']:
                        if 'Caller' in element:
                            item(element['Caller'], self._plugin_instance.get_fullname())
                        else:
                            item('', self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'last_called_number_incoming':
                for element in _calllist:
                    if element['Type'] in ['1', '2']:
                        item(element['CalledNumber'], self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'last_call_date_incoming':
                for element in _calllist:
                    if element['Type'] in ['1', '2']:
                        date = str(element['Date'])
                        date_str = f'{date[8:10]}.{date[5:7]}.{date[2:4]} {date[11:19]}'
                        item(date_str, self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'call_event_incoming':
                item('disconnect', self._plugin_instance.get_fullname())

            elif avm_data_type == 'is_call_incoming':
                item(False, self._plugin_instance.get_fullname())

            elif avm_data_type == 'last_caller_outgoing':
                for element in _calllist:
                    if element['Type'] in ['3', '4']:
                        if 'Name' in element:
                            item(element['Name'], self._plugin_instance.get_fullname())
                        else:
                            item(element['Called'], self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'last_number_outgoing':
                for element in _calllist:
                    if element['Type'] in ['3', '4']:
                        if 'Caller' in element:
                            item(
                                ''.join(filter(lambda x: x.isdigit(), element['Caller'])),
                                self._plugin_instance.get_fullname(),
                            )
                        else:
                            item('', self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'last_called_number_outgoing':
                for element in _calllist:
                    if element['Type'] in ['3', '4']:
                        item(element['Called'], self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'last_call_date_outgoing':
                for element in _calllist:
                    if element['Type'] in ['3', '4']:
                        date = str(element['Date'])
                        date_str = f'{date[8:10]}.{date[5:7]}.{date[2:4]} {date[11:19]}'
                        item(date_str, self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'call_event_outgoing':
                item('disconnect', self._plugin_instance.get_fullname())

            elif avm_data_type == 'is_call_outgoing':
                item(False, self._plugin_instance.get_fullname())

            elif avm_data_type == 'call_event':
                item('disconnect', self._plugin_instance.get_fullname())

            elif avm_data_type == 'call_direction':
                for element in _calllist:
                    if element['Type'] in ['1', '2']:
                        item('incoming', self._plugin_instance.get_fullname())
                        break
                    if element['Type'] in ['3', '4']:
                        item('outgoing', self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'call_duration_incoming':
                for element in _calllist:
                    if element['Type'] in ['1', '2']:
                        duration = element['Duration']
                        duration = int(duration[0:1]) * 3600 + int(duration[2:4]) * 60
                        item(duration, self._plugin_instance.get_fullname())
                        break

            elif avm_data_type == 'call_duration_outgoing':
                for element in _calllist:
                    if element['Type'] in ['3', '4']:
                        duration = element['Duration']
                        duration = int(duration[0:1]) * 3600 + int(duration[2:4]) * 60
                        item(duration, self._plugin_instance.get_fullname())
                        break

    def item_list(self):
        """Returns duration item list of all monitor items"""
        return self._plugin_instance.get_monitor_items()

    def item_list_gen(self) -> list:
        """Returns duration item list of items for generic use"""
        return self._plugin_instance.get_item_list(filter_key='monitor_item_type', filter_value='generic')

    def item_list_incoming(self) -> list:
        """Returns duration item list of items for incoming direction"""
        return self._plugin_instance.get_item_list(filter_key='monitor_item_type', filter_value='incoming')

    def item_list_outgoing(self) -> list:
        """Returns duration item list of items for outgoing direction"""
        return self._plugin_instance.get_item_list(filter_key='monitor_item_type', filter_value='outgoing')

    def item_list_trigger(self) -> list:
        """Returns duration item list of trigger items"""
        return self._plugin_instance.get_item_list(filter_key='monitor_item_type', filter_value='trigger')

    def duration_item_in(self):
        """Returns duration item for in-direction"""
        item_list = self._plugin_instance.get_item_list(filter_key='monitor_item_type', filter_value='duration_in')
        if item_list:
            return item_list[0]

    def duration_item_out(self):
        """Returns duration item for out-direction"""
        item_list = self._plugin_instance.get_item_list(filter_key='monitor_item_type', filter_value='duration_out')
        if item_list:
            return item_list[0]

    def item_count_total(self):
        """Returns number of monitor items (all items of MonitoringService service)"""
        return len(self.item_list())

    def _listen(self, recv_buffer: int = 4096):
        """
        Function which listens to the established connection.
        """
        self._listen_active = True
        buffer = ''
        while self._listen_active:
            data = self.conn.recv(recv_buffer)
            if data.decode('utf-8') == '' and self._listen_active:
                self.logger.warning('CallMonitor connection not open anymore. Try to reconnect')
                self.reconnect()
            else:
                if self.debug_log:
                    self.logger.debug(f"Data Received from CallMonitor: '{data.decode('utf-8')}'")
            buffer += data.decode('utf-8')
            while buffer.find('\n') != -1:
                line, buffer = buffer.split('\n', 1)
                if line:
                    self._parse_line(line)

    def _start_counter(self, direction: str):
        """
        Start counter to measure duration of a call
        """
        self._call_connect_timestamp[direction] = time.monotonic()
        self._call_active[direction] = True

        if direction == 'incoming':
            self._duration_counter_thread_incoming = threading.Thread(
                target=self._count_duration_incoming,
                name=f'MonitoringService_Duration_Incoming_{self._plugin_instance.get_instance_name()}',
            )
            self._duration_counter_thread_incoming.start()
            self.logger.debug('Counter incoming - STARTED')
        elif direction == 'outgoing':
            self._duration_counter_thread_outgoing = threading.Thread(
                target=self._count_duration_outgoing,
                name=f'MonitoringService_Duration_Outgoing_{self._plugin_instance.get_instance_name()}',
            )
            self._duration_counter_thread_outgoing.start()
            self.logger.debug('Counter outgoing - STARTED')

    def _stop_counter(self, direction: str):
        """
        Stop counter to measure duration of a call, but only stop if thread is active
        """
        if self._call_active[direction]:
            self._call_active[direction] = False
            if self.debug_log:
                self.logger.debug(f'STOPPING {direction}')

            if (
                direction == 'incoming'
                and self._duration_counter_thread_incoming
                and self._duration_counter_thread_incoming.is_alive()
            ):
                try:
                    self._duration_counter_thread_incoming.join(1)
                except Exception as e:
                    self.logger.warning(f'Error {e!r} occurred during stopping incoming counter of Callmonitor')
                    pass

            elif (
                direction == 'outgoing'
                and self._duration_counter_thread_outgoing
                and self._duration_counter_thread_outgoing.is_alive()
            ):
                try:
                    self._duration_counter_thread_outgoing.join(1)
                except Exception as e:
                    self.logger.warning(f'Error {e!r} occurred during stopping outgoing counter of Callmonitor')
                    pass

    def _count_duration_incoming(self):
        """
        Count duration of incoming call and set item value
        """
        while self._call_active['incoming']:
            duration_item = self.duration_item_in()
            if duration_item is not None:
                duration = time.monotonic() - self._call_connect_timestamp['incoming']
                self.logger.debug(f'Incoming call duration: {duration} seconds')
                duration_item(int(duration), self._plugin_instance.get_fullname())
            time.sleep(1)

    def _count_duration_outgoing(self):
        """
        Count duration of outgoing call and set item value
        """
        while self._call_active['outgoing']:
            duration_item = self.duration_item_out()
            if duration_item is not None:
                duration = time.monotonic() - self._call_connect_timestamp['outgoing']
                self.logger.debug(f'Outgoing call duration: {duration} seconds')
                duration_item(int(duration), self._plugin_instance.get_fullname())
            time.sleep(1)

    def _parse_line(self, line: str):
        """
        Parses a data set in the form of a line.

        Data Format:
        Ausgehende Anrufe: datum;CALL;ConnectionID;Nebenstelle;GenutzteNummer;AngerufeneNummer;SIP+Nummer
        Eingehende Anrufe: datum;RING;ConnectionID;Anrufer-Nr;Angerufene-Nummer;SIP+Nummer
        Zustandegekommene Verbindung: datum;CONNECT;ConnectionID;Nebenstelle;Nummer;
        Ende der Verbindung: datum;DISCONNECT;ConnectionID;dauerInSekunden;

        :param line: data line which is parsed
        """
        lines = line.split(';')
        if self.debug_log:
            self.logger.debug(f'_parse_line: line={line} to be parsed')

        try:
            if lines[1] == 'RING':
                self._trigger(lines[3], lines[4], lines[0], lines[2], lines[1], '')
            elif lines[1] == 'CALL':
                self._trigger(lines[4], lines[5], lines[0], lines[2], lines[1], lines[3])
            elif lines[1] == 'CONNECT':
                self._trigger('', '', lines[0], lines[2], lines[1], lines[3])
            elif lines[1] == 'DISCONNECT':
                self._trigger('', '', '', lines[2], lines[1], '')
        except Exception as e:
            self.logger.error(f'MonitoringService: {type(e).__name__} while handling Callmonitor response: {e}')
            self.logger.error(f'Callmonitor response: {lines}')

    def _trigger(self, call_from: str, call_to: str, dt: str, callid: str, event: str, branch: str):
        """
        Triggers the event: sets item values and looks up numbers in the phone book.
        """
        if self.debug_log:
            self.logger.debug(
                f'_trigger: Event={event}, Call from={call_from}, Call to={call_to}, Time={dt}, CallID={callid}, Branch={branch}'
            )

        # set generic item value
        for item in self.item_list_gen():
            item_config = self._plugin_instance.get_item_config(item)
            avm_data_type = item_config['avm_data_type']

            if avm_data_type == 'call_event':
                item(event.lower(), self._plugin_instance.get_fullname())
            if avm_data_type == 'call_direction':
                if event == 'RING':
                    item('incoming', self._plugin_instance.get_fullname())
                else:
                    item('outgoing', self._plugin_instance.get_fullname())

        # handle incoming call
        if event == 'RING':
            # process "trigger items"
            for trigger_item in self.item_list_trigger():
                item_config = self._plugin_instance.get_item_config(trigger_item)
                avm_data_type = item_config['avm_data_type']
                avm_incoming_allowed = item_config['avm_incoming_allowed']
                avm_target_number = item_config['avm_target_number']

                trigger_item(0, self._plugin_instance.get_fullname())
                if self.debug_log:
                    self.logger.debug(f'{avm_data_type} {call_from} {call_to}')
                if avm_incoming_allowed == call_from and avm_target_number == call_to:
                    trigger_item(1, self._plugin_instance.get_fullname())

            # process incoming call, if caller not in _call_monitor_incoming_filter
            if self._call_monitor_incoming_filter in call_to:
                # set call id for incoming call
                self._call_incoming_cid = callid

                # reset duration for incoming calls
                duration_item = self.duration_item_in()
                if duration_item is not None:
                    duration_item(0, self._plugin_instance.get_fullname())

                # process items specific to incoming calls
                for item in self.item_list_incoming():
                    item_config = self._plugin_instance.get_item_config(item)
                    avm_data_type = item_config['avm_data_type']

                    if avm_data_type == 'is_call_incoming':
                        if self.debug_log:
                            self.logger.debug('Setting is_call_incoming: True')
                        item(True, self._plugin_instance.get_fullname())
                    elif avm_data_type == 'last_caller_incoming':
                        if call_from:
                            name = self._callback(call_from)
                            if name:
                                item(name, self._plugin_instance.get_fullname())
                            else:
                                item(call_from, self._plugin_instance.get_fullname())
                        else:
                            item('Unbekannt', self._plugin_instance.get_fullname())
                    elif avm_data_type == 'last_call_date_incoming':
                        if self.debug_log:
                            self.logger.debug(f'Setting last_call_date_incoming: {time}')
                        item(str(dt), self._plugin_instance.get_fullname())
                    elif avm_data_type == 'call_event_incoming':
                        if self.debug_log:
                            self.logger.debug(f'Setting call_event_incoming: {event.lower()}')
                        item(event.lower(), self._plugin_instance.get_fullname())
                    elif avm_data_type == 'last_number_incoming':
                        if self.debug_log:
                            self.logger.debug(f'Setting last_number_incoming: {call_from}')
                        item(call_from, self._plugin_instance.get_fullname())
                    elif avm_data_type == 'last_called_number_incoming':
                        if self.debug_log:
                            self.logger.debug(f'Setting last_called_number_incoming: {call_to}')
                        item(call_to, self._plugin_instance.get_fullname())

        # handle outgoing call
        elif event == 'CALL':
            # set call id for outgoing call
            self._call_outgoing_cid = callid

            # reset duration for outgoing calls
            duration_item = self.duration_item_out()
            if duration_item is not None:
                duration_item(0, self._plugin_instance.get_fullname())

            # process items specific to outgoing calls
            for item in self.item_list_outgoing():
                item_config = self._plugin_instance.get_item_config(item)
                avm_data_type = item_config['avm_data_type']

                if avm_data_type == 'is_call_outgoing':
                    item(True, self._plugin_instance.get_fullname())
                elif avm_data_type == 'last_caller_outgoing':
                    name = self._callback(call_to)
                    if name:
                        item(name, self._plugin_instance.get_fullname())
                    else:
                        item(call_to, self._plugin_instance.get_fullname())
                elif avm_data_type == 'last_call_date_outgoing':
                    item(str(dt), self._plugin_instance.get_fullname())
                elif avm_data_type == 'call_event_outgoing':
                    item(event.lower(), self._plugin_instance.get_fullname())
                elif avm_data_type == 'last_number_outgoing':
                    item(call_from, self._plugin_instance.get_fullname())
                elif avm_data_type == 'last_called_number_outgoing':
                    item(call_to, self._plugin_instance.get_fullname())

        # handle established connection
        elif event == 'CONNECT':
            # handle OUTGOING calls
            if callid == self._call_outgoing_cid:
                if (
                    self.duration_item_out() is not None
                ):  # start counter thread only if duration item set and call is outgoing
                    self._stop_counter('outgoing')  # stop potential running counter for parallel (older) outgoing call
                    self._start_counter('outgoing')
                for item in self.item_list_outgoing():
                    item_config = self._plugin_instance.get_item_config(item)
                    avm_data_type = item_config['avm_data_type']

                    if avm_data_type == 'call_event_outgoing':
                        item(event.lower(), self._plugin_instance.get_fullname())
                        break

            # handle INCOMING calls
            elif callid == self._call_incoming_cid:
                if (
                    self.duration_item_in() is not None
                ):  # start counter thread only if duration item set and call is incoming
                    self._stop_counter('incoming')  # stop potential running counter for parallel (older) incoming call
                    if self.debug_log:
                        self.logger.debug('Starting Counter for Call Time')
                    self._start_counter('incoming')
                for item in self.item_list_incoming():
                    item_config = self._plugin_instance.get_item_config(item)
                    avm_data_type = item_config['avm_data_type']

                    if avm_data_type == 'call_event_incoming':
                        if self.debug_log:
                            self.logger.debug(f'Setting call_event_incoming: {event.lower()}')
                        item(event.lower(), self._plugin_instance.get_fullname())

        # handle ended connection
        elif event == 'DISCONNECT':
            # handle OUTGOING calls
            if callid == self._call_outgoing_cid:
                for item in self.item_list_outgoing():
                    item_config = self._plugin_instance.get_item_config(item)
                    avm_data_type = item_config['avm_data_type']

                    if avm_data_type == 'call_event_outgoing':
                        item(event.lower(), self._plugin_instance.get_fullname())
                    elif avm_data_type == 'is_call_outgoing':
                        item(False, self._plugin_instance.get_fullname())
                if self.duration_item_out() is not None:  # stop counter threads
                    self._stop_counter('outgoing')
                self._call_outgoing_cid = None

            # handle INCOMING calls
            elif callid == self._call_incoming_cid:
                for item in self.item_list_incoming():
                    item_config = self._plugin_instance.get_item_config(item)
                    avm_data_type = item_config['avm_data_type']

                    if avm_data_type == 'call_event_incoming':
                        if self.debug_log:
                            self.logger.debug(f'Setting call_event_incoming: {event.lower()}')
                        item(event.lower(), self._plugin_instance.get_fullname())
                    elif avm_data_type == 'is_call_incoming':
                        if self.debug_log:
                            self.logger.debug('Setting is_call_incoming: False')
                        item(False, self._plugin_instance.get_fullname())
                if self.duration_item_in() is not None:  # stop counter threads
                    if self.debug_log:
                        self.logger.debug('Stopping Counter for Call Time')
                    self._stop_counter('incoming')
                self._call_incoming_cid = None


class FritzHttpInterfaceError(Exception):
    """
    Exception raised on calling the aha-interface and getting a response with a status-code other than 200.
    """


class FritzHttpRequestError(Exception):
    """
    Exception raised on calling the aha-interface with non-valid parameters
    """


class FritzHttpTimeoutError(Exception):
    """
    Exception raised on calling the aha-interface and getting a timeout
    """


class FritzAuthorizationError(Exception):
    """
    Authentication error. Not allowed to access the box at all.
    """


#
# static XML helpers
#


def get_node_value(elem, node):
    return elem.findtext(node)


def get_node_value_as_int(elem, node) -> int:
    value = get_node_value(elem, node)
    try:
        return int(value)
    except TypeError:
        return 0
    except ValueError:
        return 0


def get_optional_node_value_as_int(elem, node) -> Union[int, None]:
    """Return the value or None, if it is not contained or empty"""
    return get_node_value_as_int(elem, node) if get_node_value(elem, node) else None


def get_node_value_as_int_as_bool(elem, node) -> bool:
    value = get_node_value_as_int(elem, node)
    return bool(value)


def get_temp_from_node(elem, node) -> float:
    value = get_node_value_as_int(elem, node)
    return float(value) / 2


def get_node_value_as_float_1000(elem, node) -> float:
    value = get_node_value_as_int(elem, node)
    return float(value) / 1000


def get_node_value_as_float_10(elem, node) -> float:
    value = get_node_value_as_int(elem, node)
    return float(value) / 10


def lxml_element_to_dict(node):
    """Parse lxml Element to dictionary"""
    result = {}

    for element in node.iterchildren():
        # Remove namespace prefix
        key = element.tag.split('}')[1] if '}' in element.tag else element.tag

        # Process element as tree element if the inner XML contains non-whitespace content
        if element.text and element.text.strip():
            value = element.text
        else:
            value = lxml_element_to_dict(element)
        if key in result:
            if type(result[key]) is list:
                result[key].append(value)
            else:
                tempvalue = result[key].copy()
                result[key] = [tempvalue, value]
        else:
            result[key] = value
    return result


def request_response_to_xml(request):
    """
    Parse request response to element object
    """
    # added parser with resolve_entities option in response to CVE-2026-41066
    xmlparser = ET.XMLParser(resolve_entities='internal')
    return ET.fromstring(request.content, parser=xmlparser)
