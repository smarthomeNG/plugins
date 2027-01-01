#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2015 R.Rauer                              software@rrauer.de
#  Copyright 2020 Bernd Meiners                     Bernd.Meiners@mail.de
#  Copyright 2021- Michael Wenzel                   wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
#
#  Sample plugin for new plugins to run with SmartHomeNG version 1.4 and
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

import os
import threading

from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface

ATTR_ID = 'rpi1wire_id'
ATTR_SYS = 'rpi1wire_sys'
SENSOR_FAMILIES = ('10', '22', '28')


class Rpi1Wire(SmartPlugin):
    """
    Reads temperature sensors connected to the 1-Wire bus of a Raspberry Pi.
    """

    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh=None, **kwargs):
        """Read the parameters and check that this is a Raspberry Pi."""
        super().__init__()

        # check if shNG is running on Raspberry Pi
        if not self._is_raspberrypi():
            self.logger.error(f"Plugin '{self.get_shortname()}': Plugin just works with Raspberry Pi or equivalent.")
            self._init_complete = False
            return

        self.dirname = self.get_parameter_value('dirname')
        self.cycle = self.get_parameter_value('cycle')

        self._sensordata = {}  # sensors found on the bus, 'value' is None if the last reading failed
        self._directory_found = True
        self._missing = set()  # configured sensors without a value at the last reading
        self._read_lock = threading.Lock()

        self.init_webinterface(WebInterface)

    def run(self):
        """Start the plugin; the sensors are read by the scheduler, as each of them takes up to a second."""
        self.logger.debug('Run method called')
        self._directory_found = True
        self._missing.clear()
        self.alive = True
        self.scheduler_add('rpi1wire', self.update_sensors, prio=3, cycle=self.cycle, offset=0)

    def stop(self):
        """Stop the plugin."""
        self.logger.debug('Stop method called')
        self.alive = False
        self.scheduler_remove_all()

    def parse_item(self, item):
        """
        Register the items having ``rpi1wire_id`` or ``rpi1wire_sys``.

        :param item: The item to process.
        :return: update_item for the item triggering an update, otherwise None
        """
        if self.has_iattr(item.conf, ATTR_SYS):
            function = self.get_iattr_value(item.conf, ATTR_SYS)
            self.add_item(item, config_data_dict={'sys': function}, mapping=f'sys:{function}')
            if function == 'update':
                return self.update_item
        elif self.has_iattr(item.conf, ATTR_ID):
            sensor = self.get_iattr_value(item.conf, ATTR_ID)
            self.add_item(item, config_data_dict={'sensor': sensor}, mapping=f'id:{sensor}')
        return None

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Read all sensors if the item with ``rpi1wire_sys: update`` is set to True.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """
        if self.alive and caller != self.get_fullname() and item():
            self.logger.info(f'Reading the sensors requested by {item.property.path}')
            self.request_update()

    def request_update(self):
        """Read all sensors in the background."""
        if self.alive:
            self.scheduler_trigger('rpi1wire', by=self.get_fullname())

    @property
    def sensor_items(self):
        """Items having ``rpi1wire_id``"""
        return [item for item in self.get_item_list() if 'sensor' in self.get_item_config(item)]

    def update_sensors(self):
        """Read all sensors and set the items. Called by the scheduler, see run()."""
        if not self._read_lock.acquire(blocking=False):
            self.logger.info('The sensors are still being read, skipping this query')
            return
        try:
            self.get_sensors()
            self.update_item_values()
            self.update_system()
        finally:
            self._read_lock.release()

    def get_sensors(self):
        """Read all sensors found on the bus into self._sensordata."""
        names = self.folder_objects(self.dirname)
        if names is None:
            if self._directory_found:
                self.logger.warning(f'Directory {self.dirname} not found or not readable, is 1-Wire activated?')
            self._directory_found = False
            self._sensordata = {}
            return

        self._directory_found = True
        data = {}
        for name in names:
            if name.split('-', 1)[0] not in SENSOR_FAMILIES:
                continue
            if not self.alive:
                return
            data[name] = {'sensortype': 'temp', 'value': self.get_value(name)}
        self._sensordata = data
        self.logger.debug(f'{len(data)} sensors found')

    def update_item_values(self):
        """Set the items of the sensors; without a new value an item stays unchanged."""
        for item in self.sensor_items:
            if not self.alive:
                return
            sensor = self.get_item_config(item)['sensor']
            value = self._sensordata.get(sensor, {}).get('value')
            if value is not None:
                self._missing.discard(sensor)
                item(value, self.get_fullname())
            elif sensor not in self._missing:
                self._missing.add(sensor)
                self.logger.warning(f'No value of sensor {sensor}, item {item.property.path} stays unchanged')

    def update_system(self):
        """Set the items for the number and the list of the sensors and reset the item triggering an update."""
        values = {'count': len(self._sensordata), 'list': ', '.join(self._sensordata), 'update': False}
        for function, value in values.items():
            for item in self.get_items_for_mapping(f'sys:{function}'):
                if not self.alive:
                    return
                item(value, self.get_fullname())

    @staticmethod
    def folder_objects(dirname):
        """
        Return the sorted names of the entries of a directory.

        :param dirname: path of the directory
        :return: list of names, None if the directory can not be read
        """
        try:
            return sorted(os.listdir(dirname))
        except OSError:
            return None

    def get_value(self, sensor):
        """
        Read a single sensor.

        The first line of the file ends with YES if the checksum is correct, the second one with the temperature
        in thousandths of a degree: ``t=21562``.

        :param sensor: address of the sensor
        :return: temperature in °C, None if there is no valid value
        """
        try:
            with open(os.path.join(self.dirname, sensor, 'w1_slave')) as f:
                checksum, data = f.read().splitlines()[:2]
            if not checksum.endswith('YES'):
                self.logger.debug(f'Checksum of sensor {sensor} is wrong')
                return None
            return round(int(data.rsplit('t=', 1)[1]) / 1000, 1)
        except (OSError, ValueError, IndexError) as e:
            self.logger.debug(f'Sensor {sensor} can not be read: {e}')
            return None

    def _is_raspberrypi(self):
        try:
            with open('/sys/firmware/devicetree/base/model', 'r') as m:
                if 'raspberry pi' in m.read().lower():
                    return True
        except Exception:
            pass
        return False
