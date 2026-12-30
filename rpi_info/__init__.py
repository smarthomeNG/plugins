#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2020-      <AUTHOR>                                  <EMAIL>
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Sample plugin for new plugins to run with SmartHomeNG version 1.8 and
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

import subprocess
import threading
from datetime import timedelta

import lib.cpuinfo
from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface

ATTR_FUNC = 'rpiinfo_func'
ATTR_SYS = 'rpiinfo_sys'
COMMAND_TIMEOUT = 10  # seconds


class RPi_Info(SmartPlugin):
    """
    Reads information about the Raspberry Pi SmartHomeNG is running on.
    """

    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh=None, **kwargs):
        """Read the parameters and check that this is a Raspberry Pi."""
        super().__init__()

        self._flags_value = None
        self._cpu_info = None
        self._rpi_model = None
        self._poll_lock = threading.Lock()
        self._failed = set()  # functions whose last call failed
        self.suspended = False

        # check if shNG is running on Raspberry Pi
        if not self._is_rpi():
            self.logger.error(f"Plugin '{self.get_shortname()}': Plugin just works with Raspberry Pi or equivalent.")
            self._init_complete = False
            return

        self.webif_pagelength = self.get_parameter_value('webif_pagelength')
        self.poll_cycle = self.get_parameter_value('poll_cycle')

        self.init_webinterface(WebInterface)

    def run(self):
        """Start the plugin."""
        self.logger.debug('Run method called')
        self._failed.clear()
        self.alive = True
        self.scheduler_add('poll_device', self.poll_device, cycle=self.poll_cycle)

    def stop(self):
        """Stop the plugin."""
        self.logger.debug('Stop method called')
        self.alive = False
        self.scheduler_remove_all()

    def parse_item(self, item):
        """
        Register the items having ``rpiinfo_func`` or ``rpiinfo_sys``.

        :param item: The item to process.
        :return: update_item for the item triggering an update, otherwise None
        """
        if self.has_iattr(item.conf, ATTR_FUNC):
            self.add_item(item, config_data_dict={'func': self.get_iattr_value(item.conf, ATTR_FUNC)})
        elif self.has_iattr(item.conf, ATTR_SYS):
            self.add_item(item, updating=True)
            return self.update_item
        return None

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Read all values if the item with ``rpiinfo_sys: update`` is set to True.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """
        if self.alive and caller != self.get_fullname() and item():
            self.logger.info(f'Update of all items requested by {item.property.path}')
            self.poll_device()
            item(False, self.get_fullname())

    def poll_device(self):
        """Read the values of all items. Called by the scheduler, see run()."""
        if self.suspended:
            self.logger.info('Plugin is suspended, no values are read')
            return
        if not self._poll_lock.acquire(blocking=False):
            self.logger.info('The previous query is still running, skipping this one')
            return
        try:
            self._flags_value = None
            values = {}
            for item in self.item_list:
                func = self.get_item_config(item)['func']
                if func not in values:
                    values[func] = self._read(func)
                if not self.alive:
                    return
                if values[func] is not None:
                    item(values[func], self.get_fullname())
        finally:
            self._poll_lock.release()

    def _read(self, func):
        """
        Call one of the functions available for ``rpiinfo_func``; a failure is logged only once.

        :param func: name of the function
        :return: value, None if it could not be read
        """
        try:
            value = getattr(self, func)()
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            if func not in self._failed:
                self.logger.warning(f'{func} can not be read, the items keep their values: {e}')
                self._failed.add(func)
            return None
        self._failed.discard(func)
        return value

    @staticmethod
    def _call(cmd, arg):
        """Return the output of a command."""
        result = subprocess.run([cmd, arg], capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=True)
        return result.stdout.strip()

    def _flags(self):
        """Return the flags about voltage, frequency and temperature, read once per query of the items."""
        if self._flags_value is None:
            self._flags_value = int(self._call('vcgencmd', 'get_throttled').partition('=')[2], 16)
        return self._flags_value

    @staticmethod
    def uptime():
        with open('/proc/uptime', 'r') as f:
            return int(float(f.readline().split()[0]))

    def uptime_string(self):
        time_str = str(timedelta(seconds=self.uptime()))
        return time_str

    @staticmethod
    def cpu_temperature():
        with open('/sys/class/thermal/thermal_zone0/temp', 'r') as f:
            tmp = int(float(f.read().strip()) / 100) / 10
        return tmp

    def frequency(self):
        return int(self._call('vcgencmd', 'measure_clock arm').partition('=')[2]) // 1000000

    def under_voltage(self):
        return bool(self._flags() >> 0 & 1)

    def frequency_capped(self):
        return bool(self._flags() >> 1 & 1)

    def throttled(self):
        return bool(self._flags() >> 2 & 1)

    def temperature_limit(self):
        return bool(self._flags() >> 3 & 1)

    def under_voltage_last_reboot(self):
        return bool(self._flags() >> 16 & 1)

    def throttled_last_reboot(self):
        return bool(self._flags() >> 17 & 1)

    def frequency_capped_last_reboot(self):
        return bool(self._flags() >> 18 & 1)

    def temperature_limit_last_reboot(self):
        return bool(self._flags() >> 19 & 1)

    def _get_cpuinfo(self):
        if not self._cpu_info:
            self._cpu_info = lib.cpuinfo._get_cpu_info_internal()
        return self._cpu_info

    def _get_rpi_model_by_revision_raw(self):
        try:
            revision_raw = self._get_cpuinfo().get('revision_raw', None)
        except Exception:
            pass
        else:
            model_info = rev_info.get(revision_raw, None)
            if not model_info:
                return f'Raspberry Pi (Rev. {revision_raw})'
            else:
                return model_info.get('model', None)

    def _get_rpi_ram(self):
        try:
            revision_raw = self._get_cpuinfo().get('revision_raw', None)
        except Exception:
            pass
        else:
            model_info = rev_info.get(revision_raw, None)
            if model_info:
                return model_info.get('ram', None)

    def _get_rpi_sn(self):
        try:
            with open('/sys/firmware/devicetree/base/serial-number', 'r') as m:
                _rpi_sn = m.read().strip('\0 \n')
        except Exception:
            pass
        else:
            return _rpi_sn

    def _get_rpi_model(self):
        try:
            with open('/sys/firmware/devicetree/base/model', 'r') as m:
                _rpi_model = m.read().strip('\0 \n')
        except Exception:
            self._rpi_model = False
            pass
        else:
            if 'raspberry pi' in _rpi_model.lower():
                self._rpi_model = _rpi_model
            else:
                self._rpi_model = False

    def _is_rpi(self):
        if self._rpi_model is None:
            self._get_rpi_model()

        return True if self._rpi_model else False

    @property
    def item_list(self):
        """Items having ``rpiinfo_func``"""
        return [item for item in self.get_item_list() if 'func' in self.get_item_config(item)]

    def suspend(self, state: bool = False):
        """
        Will pause value evaluation of plugin
        """

        if state:
            self.logger.info('Plugins suspended. No information about RPi will be gathered.')
            self.suspended = True
        else:
            self.logger.info('Plugin suspension cancelled. Gathering of information about RPi will be resumed.')
            self.suspended = False

    @property
    def rpi_model_by_revision_raw(self):
        return self._get_rpi_model_by_revision_raw()

    @property
    def rpi_model(self):
        return self._rpi_model

    @property
    def rpi_ram(self):
        return self._get_rpi_ram()

    @property
    def rpi_sn(self):
        return self._get_rpi_sn()

    @property
    def log_level(self):
        return self.logger.getEffectiveLevel()


throttled = {
    0: 'Under-voltage!',
    1: 'ARM frequency capped!',
    2: 'Currently throttled!',
    3: 'Soft temperature limit active',
    16: 'Under-voltage has occurred since last reboot.',
    17: 'Throttling has occurred since last reboot.',
    18: 'ARM frequency capped has occurred since last reboot.',
    19: 'Soft temperature limit has occurred',
}

rev_info = {
    '0002': {'model': 'Raspberry Model B Rev 1', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0003': {'model': 'Raspberry Model B Rev 1 - ECN0001', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0004': {'model': 'Raspberry Model B Rev 2', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0005': {'model': 'Raspberry Model B Rev 2', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0006': {'model': 'Raspberry Model B Rev 2', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0007': {'model': 'Raspberry Model A', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0008': {'model': 'Raspberry Model A', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0009': {'model': 'Raspberry Model A', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '000d': {'model': 'Raspberry Model B Rev 2', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '000e': {'model': 'Raspberry Model B Rev 2', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '000f': {'model': 'Raspberry Model B Rev 2', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '0010': {'model': 'Raspberry Model B+', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '0013': {'model': 'Raspberry Model B+', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '900032': {'model': 'Raspberry Model B+', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '0011': {'model': 'Raspberry Compute Modul', 'ram': '512MB', 'revision': '', 'manufacturer': ''},
    '0014': {'model': 'Raspberry Compute Modul', 'ram': '512MB', 'revision': '', 'manufacturer': 'Embest, China'},
    '0012': {'model': 'Raspberry Model A+', 'ram': '256MB', 'revision': '', 'manufacturer': ''},
    '0015': {'model': 'Raspberry Model A+', 'ram': '256MB', 'revision': '', 'manufacturer': 'Embest, China'},
    'a01041': {'model': 'Raspberry Pi 2 Model B', 'ram': '1GB', 'revision': '1.1', 'manufacturer': 'Sony, UK'},
    'a21041': {'model': 'Raspberry Pi 2 Model B', 'ram': '1GB', 'revision': '1.1', 'manufacturer': 'Embest, China'},
    'a22042': {'model': 'Raspberry Pi 2 Model B', 'ram': '1GB', 'revision': '1.2', 'manufacturer': ''},
    '900092': {'model': 'Raspberry Pi Zero v1.2', 'ram': '512MB', 'revision': '1.2', 'manufacturer': ''},
    '900093': {'model': 'Raspberry Pi Zero v1.3', 'ram': '512MB', 'revision': '1.3', 'manufacturer': ''},
    '9000C1': {'model': 'Raspberry Pi Zero W', 'ram': '512MB', 'revision': '1.1', 'manufacturer': ''},
    'a02082': {'model': 'Raspberry Pi 3 Model B', 'ram': '1GB', 'revision': '1.2', 'manufacturer': 'Sony, UK'},
    'a22082': {'model': 'Raspberry Pi 3 Model B', 'ram': '1GB', 'revision': '1.2', 'manufacturer': 'Embest, China'},
    'a020d3': {'model': 'Raspberry Pi 3 Model B+', 'ram': '1GB', 'revision': '1.3', 'manufacturer': 'Sony, UK'},
    'a03111': {'model': 'Raspberry Pi 4', 'ram': '1GB', 'revision': '1.1', 'manufacturer': 'Sony, UK'},
    'b03111': {'model': 'Raspberry Pi 4', 'ram': '2GB', 'revision': '1.1', 'manufacturer': 'Sony, UK'},
    'b03112': {'model': 'Raspberry Pi 4', 'ram': '2GB', 'revision': '1.2', 'manufacturer': 'Sony, UK'},
    'c03111': {'model': 'Raspberry Pi 4', 'ram': '4GB', 'revision': '1.1', 'manufacturer': 'Sony, UK'},
    'c03112': {'model': 'Raspberry Pi 4', 'ram': '4GB', 'revision': '1.2', 'manufacturer': 'Sony, UK'},
    'c03114': {'model': 'Raspberry Pi 4', 'ram': '8GB', 'revision': '1.4', 'manufacturer': 'Sony, UK'},
}
