#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2020-      Martin Sinn                         m.sinn@gmx.de
#  Copyright 2021-      Michael Wenzel              wenzel_michael@web.de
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

from __future__ import annotations
import json
import re
from datetime import datetime, timedelta
from typing import Any

from lib.model.mqttplugin import MqttPlugin
from lib.item.item import Item
from lib.utils import Utils
from .webif import WebInterface

# placeholders of the parameter full_topic
PREFIX = '%prefix%'
TOPIC = '%topic%'


class Tasmota(MqttPlugin):
    """
    Main class of the Plugin. Does all plugin specific stuff and provides the update functions for the items
    """

    PLUGIN_VERSION = '2.1.0'

    LIGHT_MSG = frozenset({'HSBColor', 'Dimmer', 'Color', 'CT', 'Scheme', 'Fade', 'Speed', 'LedTable', 'White'})

    RF_MSG = frozenset({'RfSync', 'RfLow', 'RfHigh', 'RfCode'})

    ZIGBEE_BRIDGE_DEFAULT_OPTIONS = {
        'SetOption89': 'OFF',
        'SetOption101': 'OFF',
        'SetOption120': 'OFF',
        'SetOption83': 'ON',
        'SetOption112': 'OFF',
        'SetOption110': 'OFF',
        'SetOption119': 'OFF',
        'SetOption118': 'OFF',
        'SetOption125': 'ON',
    }

    ZIGBEE_BRIDGE_IDENTIFIER = ('zigbee_bridge', 'zb-gw03')  # typical friendly names of zigbee bridges

    TASMOTA_ATTR_R_W = frozenset(
        {
            'relay',
            'hsb',
            'white',
            'ct',
            'dimmer',
            'rf_send',
            'rf_key_send',
            'zb_permit_join',
            'zb_forget',
            'zb_ping',
            'rf_key',
        }
    )

    TASMOTA_ZB_ATTR_R_W = frozenset({'power', 'hue', 'sat', 'ct', 'dimmer', 'ct_k'})

    # a later type wins the items shared by all environmental sensors (temp, hum, ...)
    ENV_SENSOR = ['DS18B20', 'AM2301', 'SHT3X', 'BMP280', 'BME280', 'DHT11']

    ENERGY_SENSOR_KEYS = {
        'Voltage': 'voltage',
        'Current': 'current',
        'Power': 'power',
        'ApparentPower': 'apparent_power',
        'ReactivePower': 'reactive_power',
        'Factor': 'power_factor',
        'TotalStartTime': 'total_starttime',
        'Total': 'power_total',
        'Yesterday': 'power_yesterday',
        'Today': 'power_today',
    }

    # tasmota_attr values that are events or the online flag, not mirrored device state
    STATELESS_ATTRS = ('online', 'button', 'rf_key')

    ENV_SENSOR_KEYS = {
        'Temperature': 'temp',
        'Humidity': 'hum',
        'DewPoint': 'dewpoint',
        'Pressure': 'pressure',
        'Id': '1wid',
    }

    ANALOG_SENSOR_KEYS = {
        'Temperature': 'analog_temp',
        'Temperature1': 'analog_temp1',
        'A0': 'analog_a0',
        'Range': 'analog_range',
    }

    ESP32_SENSOR_KEYS = {'Temperature': 'esp32_temp'}

    SENSORS = frozenset((*ENV_SENSOR, 'ENERGY'))

    def __init__(self, sh):
        """
        Initializes the plugin.
        """

        # Call init code of parent class (MqttPlugin)
        super().__init__()

        # get the parameters for the plugin (as defined in metadata plugin.yaml):
        self.telemetry_period = self.get_parameter_value('telemetry_period')
        self.full_topic = self._valid_full_topic(self.get_parameter_value('full_topic'))
        self._topic_pattern = re.compile(
            re.escape(self.full_topic).replace(PREFIX, '(?P<prefix>[^/]+)').replace(TOPIC, '(?P<topic>[^/]+)')
            + '(?P<detail>[^/]+)'
        )
        self.invalidate_on_disconnect = bool(self.get_parameter_value('invalidate_on_disconnect'))
        self.invalidate_on_timeout = bool(self.get_parameter_value('invalidate_on_timeout'))
        self.invalidate_timeout_factor = float(self.get_parameter_value('invalidate_timeout_factor') or 2.0)

        # Define properties
        self.tasmota_devices = {}  # to hold tasmota device information for web interface
        self.tasmota_zb_bridge_topics = set()  # to hold all defined topics representing a zigbee bridge
        self.tasmota_zigbee_devices = {}  # to hold tasmota zigbee device information for web interface
        self.topics_of_retained_messages = []  # to hold all topics of retained messages
        self._zigbee_bridge_topic = ''  # first device with zigbee data

        self.alive = None

        # Add subscription to get device discovery
        self.add_subscription('tasmota/discovery/#', 'dict', callback=self.on_mqtt_discovery_message)
        # Add subscription to get device LWT
        self.add_tasmota_subscription(
            'tele', '+', 'LWT', 'bool', bool_values=['Offline', 'Online'], callback=self.on_mqtt_lwt_message
        )
        # Add subscription to get device status
        self.add_tasmota_subscription('stat', '+', 'STATUS0', 'dict', callback=self.on_mqtt_status0_message)
        # Add subscription to get device actions result
        self.add_tasmota_subscription('stat', '+', 'RESULT', 'dict', callback=self.on_mqtt_message)
        # Add subscriptions for regular/cyclic messages
        self._add_telemetry_subscriptions()

        # Init WebIF
        self.init_webinterface(WebInterface)

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.debug('Run method called')

        # start subscription to all defined topics
        self.start_subscriptions()

        self.logger.debug("Scheduler: 'check_online_status' created")
        dt = self.shtime.add_seconds(self.shtime.now(), self.telemetry_period - 3)
        self.scheduler_add('check_online_status', self.check_online_status, cycle=self.telemetry_period, next=dt)

        self.alive = True

    def stop(self):
        """
        Stop method for the plugin
        """
        self.alive = False
        self.logger.debug('Stop method called')
        self.scheduler_remove('check_online_status')

        # stop subscription to all topics
        self.stop_subscriptions()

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

        if self.has_iattr(item.conf, 'tasmota_topic'):
            tasmota_topic = self.get_iattr_value(item.conf, 'tasmota_topic')
            self.logger.debug(f'parsing item: {item.property.path} with tasmota_topic={tasmota_topic}')

            tasmota_attr = self.get_iattr_value(item.conf, 'tasmota_attr')
            tasmota_relay = self.get_iattr_value(item.conf, 'tasmota_relay')
            tasmota_button = self.get_iattr_value(item.conf, 'tasmota_button')
            tasmota_rf_details = self.get_iattr_value(item.conf, 'tasmota_rf_details')
            tasmota_zb_cluster = Utils.to_bool(self.get_iattr_value(item.conf, 'tasmota_zb_cluster'), default=False)
            tasmota_zb_device = self.get_iattr_value(item.conf, 'tasmota_zb_device')
            tasmota_zb_group = self.get_iattr_value(item.conf, 'tasmota_zb_group')
            tasmota_zb_attr = self.get_iattr_value(item.conf, 'tasmota_zb_attr')
            tasmota_sml_device = self.get_iattr_value(item.conf, 'tasmota_sml_device')
            tasmota_sml_attr = self.get_iattr_value(item.conf, 'tasmota_sml_attr')

            # check for being Zigbee Bridge
            if tasmota_zb_device == 'bridge':
                self.logger.debug(f'Tasmota Device with Topic {tasmota_topic} defined as Zigbee Bridge')
                self.tasmota_zb_bridge_topics.add(tasmota_topic)

            # handle tasmota
            if tasmota_attr:
                self.logger.debug(f'Item={item.property.path} identified for Tasmota with tasmota_attr={tasmota_attr}')
                tasmota_attr = tasmota_attr.lower()

                rf_key, rf_action = self._parse_rf_details(item, tasmota_rf_details)

                if tasmota_attr == 'relay':
                    item_mapping = f'{tasmota_topic}.{tasmota_attr}.{tasmota_relay or 1}'
                elif tasmota_attr == 'button':
                    if not tasmota_button:
                        tasmota_button = 1
                    item_mapping = f'{tasmota_topic}.{tasmota_attr}.{tasmota_button}'
                elif tasmota_attr == 'rf_key' and rf_key:
                    item_mapping = f'{tasmota_topic}.{tasmota_attr}.{rf_key}'
                else:
                    item_mapping = f'{tasmota_topic}.{tasmota_attr}'

                # define item_config
                item_config_data_dict = {
                    'function': 'standard',
                    'attr': tasmota_attr,
                    'relay': tasmota_relay,
                    'rf_key': rf_key,
                    'rf_action': rf_action,
                }

            # handle tasmota zigbee
            elif tasmota_zb_device and tasmota_zb_attr:
                self.logger.debug(
                    f'Item={item.property.path} identified for Tasmota Zigbee with tasmota_zb_device={tasmota_zb_device} and tasmota_zb_attr={tasmota_zb_attr}'
                )
                tasmota_zb_attr = tasmota_zb_attr.lower()

                # a short address without quotes (0x0A22) is read as a number
                try:
                    tasmota_zb_device = int(tasmota_zb_device)
                except ValueError:
                    pass
                else:
                    self.logger.warning(
                        f"Item {item.property.path}: 'tasmota_zb_device' is a number, it is used as short address 0x{tasmota_zb_device:04X}. Put the short address in quotes to avoid this warning."
                    )
                    tasmota_zb_device = f'0x{tasmota_zb_device:04X}'

                # define item_config
                item_mapping = f'{tasmota_topic}.{tasmota_zb_device}.{tasmota_zb_attr}'
                item_config_data_dict = {
                    'function': 'zigbee',
                    'device': tasmota_zb_device,
                    'attr': tasmota_zb_attr,
                    'cluster': tasmota_zb_cluster,
                }

            # handle tasmota zigbee groups
            elif tasmota_zb_group and tasmota_zb_attr:
                self.logger.debug(
                    f'Item={item.property.path} identified for Tasmota Zigbee with tasmota_zb_group={tasmota_zb_group} and tasmota_zb_attr={tasmota_zb_attr}'
                )
                tasmota_zb_attr = tasmota_zb_attr.lower()

                # define item_config
                item_mapping = f'{tasmota_topic}.{tasmota_zb_group}.{tasmota_zb_attr}'
                item_config_data_dict = {
                    'function': 'zigbee_group',
                    'group': tasmota_zb_group,
                    'attr': tasmota_zb_attr,
                    'cluster': tasmota_zb_cluster,
                }

            # handle tasmota smartmeter
            elif tasmota_sml_device and tasmota_sml_attr:
                self.logger.debug(
                    f'Item={item.property.path} identified for Tasmota SML with tasmota_sml_device={tasmota_sml_device} and tasmota_sml_attr={tasmota_sml_attr}'
                )
                tasmota_sml_attr = tasmota_sml_attr.lower()

                item_mapping = f'{tasmota_topic}.{tasmota_sml_device}.{tasmota_sml_attr}'

                # define item_config
                item_config_data_dict = {'function': 'sml', 'device': tasmota_sml_device, 'attr': tasmota_sml_attr}

            # handle everything else
            else:
                self.logger.info(
                    f'Definition of attributes for item={item.property.path} incomplete. Item will be ignored.'
                )
                return

            # setup dict for new device
            if not self.tasmota_devices.get(tasmota_topic):
                self._add_new_device_to_tasmota_devices(tasmota_topic)
                self.tasmota_devices[tasmota_topic]['status'] = 'item.conf'

            # fill tasmota_device dict
            self.tasmota_devices[tasmota_topic]['connected_to_item'] = True

            # add item to plugin item dict
            item_config_data_dict['topic'] = tasmota_topic
            if self.has_iattr(item.conf, 'tasmota_invalidate_on_timeout'):
                item_config_data_dict['invalidate_on_timeout'] = Utils.to_bool(
                    self.get_iattr_value(item.conf, 'tasmota_invalidate_on_timeout')
                )
            self.add_item(item, mapping=item_mapping, config_data_dict=item_config_data_dict)

            return self.update_item

        elif self.has_iattr(item.conf, 'tasmota_admin'):
            self.logger.debug(f'parsing item: {item.property.path} for tasmota admin attribute')

            return self.update_item

    def _parse_rf_details(self, item, rf_details: str | None) -> tuple[str | None, str | None]:
        """
        Split the attribute ``tasmota_rf_details``, e.g. ``16=toggle``.

        :param item: item of the attribute
        :param rf_details: value of the attribute
        :return: number of the rf key and the action on its reception; None for a missing part
        """
        if not rf_details:
            return None, None
        parts = rf_details.split('=')
        if len(parts) == 1:
            return rf_details, None
        if len(parts) > 2:
            self.logger.warning(f'Item {item.property.path}: tasmota_rf_details={rf_details} is not <key>=<action>')
            return None, None
        return parts[0], parts[1].lower()

    def update_item(self, item, caller: str | None = None, source: str | None = None, dest: str | None = None):
        """
        Item has been updated

        This method is called, if the value of an item has been updated by SmartHomeNG.
        It should write the changed value out to the device (hardware/interface) that
        is managed by this plugin.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """

        if self.alive and caller != self.get_shortname():
            # admin items are not registered with the plugin, they have no item config
            if self.has_iattr(item.conf, 'tasmota_admin'):
                admin = self.get_iattr_value(item.conf, 'tasmota_admin')
                if admin == 'delete_retained_messages' and bool(item()):
                    self.clear_retained_messages()
                    item(False, self.get_shortname())
                return

            config = self.get_item_config(item)
            tasmota_topic = config['topic']
            function = config['function']
            tasmota_attr = config['attr']

            # handle tasmota_attr
            if function == 'standard' and tasmota_attr in self.TASMOTA_ATTR_R_W:
                self.logger.debug(
                    f'{item.property.path}, item has been changed in SmartHomeNG outside of this plugin in {caller} with value {item()}'
                )

                value: Any = item()
                link = {
                    # 'attribute':      (detail,         data_type, bool_values,   min_value, max_value)
                    'relay': ('Power', bool, ['OFF', 'ON'], None, None),
                    'hsb': ('HsbColor', list, None, None, None),
                    'white': ('White', int, None, 0, 100),
                    'dimmer': ('Dimmer', int, None, 0, 100),
                    'ct': ('CT', int, None, 153, 500),
                    'rf_send': ('Backlog', dict, None, None, None),
                    'rf_key_send': ('RfKey', int, None, 1, 16),
                    'rf_key': ('RfKey', bool, None, None, None),
                    'zb_permit_join': ('ZbPermitJoin', bool, ['0', '1'], None, None),
                    'zb_forget': ('ZbForget', str, None, None, None),  # value: zigbee device
                    'zb_ping': ('ZbPing', str, None, None, None),  # value: zigbee device
                }

                if tasmota_attr not in link:
                    return

                (detail, data_type, bool_values, min_value, max_value) = link[tasmota_attr]

                # num items may hold a float like 300.0
                if data_type is int and isinstance(value, float):
                    value = int(round(value))

                # check data type
                if not isinstance(value, data_type):
                    self.logger.warning(
                        f"type of value {type(value)} for tasmota_attr={tasmota_attr} to be published, does not fit with expected type '{data_type}'. Abort publishing."
                    )
                    return

                # check and correct if value is in allowed range
                if min_value is not None and value < min_value:
                    self.logger.info(f'Commanded value for {tasmota_attr} below min value; set to allowed min value.')
                    value = min_value
                elif max_value is not None and value > max_value:
                    self.logger.info(f'Commanded value for {tasmota_attr} above max value; set to allowed max value.')
                    value = max_value

                # do tasmota_attr specific checks and adaptations
                if tasmota_attr == 'relay':
                    if config['relay']:
                        detail = f'{detail}{config["relay"]}'

                elif tasmota_attr == 'hsb':
                    if not len(value) == 3:
                        return
                    new_value = f'{value[0]},{value[1]},{value[2]}'
                    value = new_value

                elif tasmota_attr == 'rf_send':
                    # Input: {'RfSync': 12220, 'RfLow': 440, 'RfHigh': 1210, 'RfCode':'#F06104'}  / Output: "RfSync 12220; RfLow 440; RfHigh 1210; RfCode #F06104"
                    rf_cmd = {k.lower(): v for k, v in value.items()}
                    if all(k in rf_cmd for k in [x.lower() for x in self.RF_MSG]):
                        rf_code = str(rf_cmd['rfcode']).lstrip('#')  # given with or without '#'
                        value = f'RfSync {rf_cmd["rfsync"]}; RfLow {rf_cmd["rflow"]}; RfHigh {rf_cmd["rfhigh"]}; RfCode #{rf_code}'
                    else:
                        self.logger.debug(
                            "rf_send received but not with correct content; expected content is: {'RfSync': 12220, 'RfLow': 440, 'RfHigh': 1210, 'RfCode': '#F06104'}"
                        )
                        return

                elif tasmota_attr == 'rf_key_send':
                    # send learned RF data per defined / selected Key
                    detail = f'{detail}{value}'  # RfKey<x>;  <x> number of key in range 1:17
                    # 1 = send default RF data for RfKey<x> using RfSync, RfLow, RfHigh and RfHost parameters
                    # 2 = learn RF data for RfKey<x>
                    # 3 = unlearn RF data for RfKey<x>
                    # 4 = save RF data using RfSync, RfLow, RfHigh and last RfCode parameters
                    # 5 = show default or learned RF data
                    # 6 = send learned RF data
                    value = 6

                elif tasmota_attr == 'rf_key':
                    if not config['rf_key']:
                        self.logger.warning('tasmota_rf_details not specified, no action taken.')
                        return

                    rf_action = config['rf_action'] or 'true'
                    # only the value a received key sets sends the key, the other one resets the item
                    if rf_action != 'toggle' and value is not (rf_action != 'false'):
                        return

                    detail = f'{detail}{config["rf_key"]}'
                    value = 1

                elif tasmota_attr == 'zb_forget':
                    if value not in self.tasmota_zigbee_devices:
                        self.logger.error(f'Device {value} not known by plugin, no action taken.')
                        return

                elif tasmota_attr == 'zb_ping':
                    if value not in self.tasmota_zigbee_devices:
                        self.logger.error(f'Device {value} not known by plugin, no action taken.')
                        return

                if value is not None:
                    return self.publish_tasmota_topic(
                        'cmnd', tasmota_topic, detail, value, item, bool_values=bool_values
                    )

            # handle tasmota_zb_attr
            elif function in ('zigbee', 'zigbee_group'):
                self.logger.debug(
                    f'update_item: item={item.property.path} with tasmota_zb_attr={tasmota_attr} has been changed from {caller} with value={item()}'
                )

                if tasmota_attr not in self.TASMOTA_ZB_ATTR_R_W:
                    return

                value = int(item())
                detail = 'ZbSend'
                link = {
                    # 'attribute': (send_cmd, bool_values,   min_value, max_value, cluster,  convert)
                    'power': ('Power', ['OFF', 'ON'], None, None, '0x0006', None),
                    'dimmer': ('Dimmer', None, 0, 100, '0x0008', _100_to_254),
                    'hue': ('Hue', None, 0, 360, '0x0300', _360_to_254),
                    'sat': ('Sat', None, 0, 100, '0x0300', _100_to_254),
                    'ct': ('CT', None, 150, 500, '0x0300', None),
                    'ct_k': ('CT', None, 2000, 6700, '0x0300', _kelvin_to_mired),
                }

                if tasmota_attr not in link:
                    return

                (send_cmd, bool_values, min_value, max_value, cluster, convert) = link[tasmota_attr]

                # check and correct if value is in allowed range
                if min_value is not None and value < min_value:
                    self.logger.info(f'Commanded value for {tasmota_attr} below min value; set to allowed min value.')
                    value = min_value
                elif max_value is not None and value > max_value:
                    self.logger.info(f'Commanded value for {tasmota_attr} above max value; set to allowed max value.')
                    value = max_value

                # Konvertiere Wert
                if convert:
                    value = convert(value)

                # build payload
                if function == 'zigbee':
                    payload = {'Device': config['device']}
                else:
                    payload = {'group': config['group']}
                payload['Send'] = {send_cmd: value}
                if config['cluster']:
                    payload['Cluster'] = cluster

                self.logger.debug(f'payload={payload}')

                # publish command
                return self.publish_tasmota_topic('cmnd', tasmota_topic, detail, payload, item, bool_values=bool_values)

            else:
                self.logger.warning(
                    f'update_item: {item.property.path}, trying to change item in SmartHomeNG that is read only in tasmota device (by {caller})'
                )

    ############################################################
    #   Callbacks
    ############################################################

    def on_mqtt_discovery_message(self, topic: str, payload: dict, qos: int, retain: bool) -> None:
        """
        Callback function to handle received discovery messages

        :param topic:       MQTT topic
        :param payload:     MQTT message payload
        :param qos:         qos for this message (optional)
        :param retain:      retain flag for this message (optional)

        """

        try:
            self.logger.dbgmed(f'topic {topic} = {payload}')
            self._handle_retained_message(topic, retain)

            try:
                (tasmota, discovery, device_id, msg_type) = topic.split('/')
                self.logger.info(f'device_id={device_id}, type={msg_type}, payload={payload}')
            except ValueError:
                self.logger.error(f'received topic {topic} is not in correct format.')
                return

            if not isinstance(payload, dict):
                self.logger.debug('Payload not of type dict. Message will be discarded.')
                return

            if msg_type == 'config':
                """
                device_id = 2CF432CC2FC5

                payload =
                {
                    'ip': '192.168.2.33',                                                                                                   // IP address
                    'dn': 'NXSM200_01',                                                                                                     // Device name
                    'fn': ['NXSM200_01', None, None, None, None, None, None, None],                                                         // List of friendly names
                    'hn': 'NXSM200-01-4037',                                                                                                // Hostname
                    'mac': '2CF432CC2FC5',                                                                                                  // MAC Adresse ohne :
                    'md': 'NXSM200',                                                                                                        // Module
                    'ty': 0,                                                                                                                // Tuya
                    'if': 0,                                                                                                                // ifan
                    'ofln': 'Offline',                                                                                                      // LWT-offline
                    'onln': 'Online',                                                                                                       // LWT-online
                    'state': ['OFF', 'ON', 'TOGGLE', 'HOLD'],                                                                               // StateText[0..3]
                    'sw': '12.1.1',                                                                                                         // Firmware Version
                    't': 'NXSM200_01',                                                                                                      // Topic
                    'ft': '%prefix%/%topic%/',                                                                                              // Full Topic
                    'tp': ['cmnd', 'stat', 'tele'],                                                                                         // Topic [SUB_PREFIX, PUB_PREFIX, PUB_PREFIX2]
                    'rl': [1, 0, 0, 0, 0, 0, 0, 0],                                                                                         // Relays, 0: disabled, 1: relay, 2.. future extension (fan, shutter?)
                    'swc': [-1, -1, -1, -1, -1, -1, -1, -1],                                                                                // SwitchMode
                    'swn': [None, None, None, None, None, None, None, None],                                                                // SwitchName
                    'btn': [0, 0, 0, 0, 0, 0, 0, 0],                                                                                        // Buttons
                    'so': {'4': 0, '11': 0, '13': 0, '17': 0, '20': 0, '30': 0, '68': 0, '73': 0, '82': 0, '114': 0, '117': 0},             // SetOption needed by HA to map Tasmota devices to HA entities and triggers
                    'lk': 0,                                                                                                                // ctrgb
                    'lt_st': 0,                                                                                                             // Light subtype
                    'sho': [0, 0, 0, 0],
                    'sht': [[0, 0, 48], [0, 0, 46], [0, 0, 110], [0, 0, 108]],
                    'ver': 1                                                                                                                // Discovery protocol version
                }
                """

                tasmota_topic = payload.get('t')
                if tasmota_topic:
                    device_name = payload.get('dn')
                    self.logger.info(
                        f'Discovered Tasmota Device with topic={tasmota_topic} and device_name={device_name}'
                    )

                    # if device is unknown, add it to dict
                    if tasmota_topic not in self.tasmota_devices:
                        self.logger.info('New device based on Discovery Message found.')
                        self._add_new_device_to_tasmota_devices(tasmota_topic)

                    # process decoding message and set device to status 'discovered'
                    self.tasmota_devices[tasmota_topic]['ip'] = payload.get('ip')
                    self.tasmota_devices[tasmota_topic]['friendly_name'] = payload.get('fn', ['None'])[0]
                    self.tasmota_devices[tasmota_topic]['fw_ver'] = payload.get('sw')
                    self.tasmota_devices[tasmota_topic]['device_id'] = device_id
                    self.tasmota_devices[tasmota_topic]['module'] = payload.get('md')
                    self.tasmota_devices[tasmota_topic]['mac'] = ':'.join(device_id[i : i + 2] for i in range(0, 12, 2))
                    self.tasmota_devices[tasmota_topic]['discovery_config'] = self._rename_discovery_keys(payload)
                    self.tasmota_devices[tasmota_topic]['status'] = 'discovered'

                    # start device interview
                    self._interview_device(tasmota_topic)

                    if payload.get('ft', '').rstrip('/') != self.full_topic.rstrip('/'):
                        self.logger.warning(
                            f'Device {device_name} discovered, but FullTopic of device does not match plugin setting!'
                        )

                    # if zigbee bridge, process those
                    if (
                        any(x in (device_name or '').lower() for x in self.ZIGBEE_BRIDGE_IDENTIFIER)
                        or tasmota_topic in self.tasmota_zb_bridge_topics
                    ):
                        self.logger.info(f'Zigbee Bridge discovered as device {device_name}')
                        self.tasmota_devices[tasmota_topic]['zigbee']['status'] = 'discovered'
                        self._configure_zigbee_bridge_settings(tasmota_topic)
                        self._discover_zigbee_bridge_devices(tasmota_topic)

            elif msg_type == 'sensors':
                """
                device_id = 2CF432CC2FC5

                payload = {'sn': {'Time': '2022-11-19T13:35:59',
                                  'ENERGY': {'TotalStartTime': '2019-12-23T17:02:03', 'Total': 85.314, 'Yesterday': 0.0,
                                             'Today': 0.0, 'Power': 0, 'ApparentPower': 0, 'ReactivePower': 0, 'Factor': 0.0,
                                             'Voltage': 0, 'Current': 0.0}}, 'ver': 1}
                """

                # a retained message holds the values of the last announcement of the device, which may be long
                # ago; an online device reports the current ones in the reply to the interview
                if retain:
                    return

                # get payload with Sensor information
                sensor_payload = payload.get('sn')

                if not sensor_payload or not isinstance(sensor_payload, dict):
                    return

                if 'Time' in sensor_payload:
                    del sensor_payload['Time']

                # find matching tasmota_topic
                tasmota_topic = None
                for entry in list(self.tasmota_devices):
                    if self.tasmota_devices[entry].get('device_id') == device_id:
                        tasmota_topic = entry
                        break

                # hand over sensor information payload for parsing
                if tasmota_topic:
                    self.logger.info(f'Discovered Tasmota Device with topic={tasmota_topic} and SensorInformation')
                    self._handle_sensor(tasmota_topic, '', sensor_payload)

        except Exception as e:
            self.logger.exception(f'Exception {e.__class__.__name__}: {e}')
            return

    def on_mqtt_lwt_message(self, topic: str, payload: bool, qos: int, retain: bool) -> None:
        """
        Callback function to handle received lwt messages

        :param topic:       MQTT topic
        :param payload:     MQTT message payload
        :param qos:         qos for this message (optional)
        :param retain:      retain flag for this message (optional)

        """

        try:
            self.logger.dbgmed(f'topic {topic} = {payload}')

            parts = self._split_topic(topic, payload)
            if parts is None:
                return
            tasmota_topic, info_topic = parts
            self._handle_retained_message(topic, retain)

            self.logger.debug(f'Received LWT Message for {tasmota_topic} with value={payload} and retain={retain}')
            if payload:
                if tasmota_topic not in self.tasmota_devices:
                    self.logger.debug('New online device based on LWT Message discovered.')
                    self._handle_new_discovered_device(tasmota_topic)
                self._mark_device_seen(tasmota_topic)

            if tasmota_topic in self.tasmota_devices:
                self.tasmota_devices[tasmota_topic]['online'] = payload
                self._set_item_value(tasmota_topic, 'online', payload, info_topic)
                # a retained Offline is a replay, not a drop; without a prior message nothing was received yet
                if not payload and not retain and self.invalidate_on_disconnect:
                    if 'last_seen' in self.tasmota_devices[tasmota_topic]:
                        self._invalidate_device_items(tasmota_topic, 'lwt_offline')

        except Exception as e:
            self.logger.exception(f'Exception {e.__class__.__name__}: {e}')
            return

    def on_mqtt_status0_message(self, topic: str, payload: dict, qos: int, retain: bool) -> None:
        """
        Callback function to handle received messages

        :param topic:       MQTT topic
        :param payload:     MQTT message payload
        :param qos:         qos for this message
        :param retain:      retain flag for this message

        """

        """
        Example payload

        payload = {'Status': {'Module': 75, 'DeviceName': 'ZIGBEE_Bridge01', 'FriendlyName': ['SONOFF_ZB1'],
                              'Topic': 'SONOFF_ZB1', 'ButtonTopic': '0', 'Power': 0, 'PowerOnState': 3, 'LedState': 1,
                              'LedMask': 'FFFF', 'SaveData': 1, 'SaveState': 1, 'SwitchTopic': '0',
                              'SwitchMode': [0, 0, 0, 0, 0, 0, 0, 0], 'ButtonRetain': 0, 'SwitchRetain': 0,
                              'SensorRetain': 0, 'PowerRetain': 0, 'InfoRetain': 0, 'StateRetain': 0},
                   'StatusPRM': {'Baudrate': 115200, 'SerialConfig': '8N1', 'GroupTopic': 'tasmotas',
                                 'OtaUrl': 'http://ota.tasmota.com/tasmota/release/tasmota-zbbridge.bin.gz',
                                 'RestartReason': 'Software/System restart', 'Uptime': '0T23:18:30',
                                 'StartupUTC': '2022-11-19T12:10:15', 'Sleep': 50, 'CfgHolder': 4617, 'BootCount': 116,
                                 'BCResetTime': '2021-04-28T08:32:10', 'SaveCount': 160, 'SaveAddress': '1FB000'},
                   'StatusFWR': {'Version': '12.1.1(zbbridge)', 'BuildDateTime': '2022-08-25T11:37:17', 'Boot': 31,
                                 'Core': '2_7_4_9', 'SDK': '2.2.2-dev(38a443e)', 'CpuFrequency': 160,
                                 'Hardware': 'ESP8266EX', 'CR': '372/699'},
                   'StatusLOG': {'SerialLog': 0, 'WebLog': 2, 'MqttLog': 0, 'SysLog': 0, 'LogHost': '', 'LogPort': 514,
                                 'SSId': ['WLAN-Access', ''], 'TelePeriod': 300, 'Resolution': '558180C0',
                                 'SetOption': ['00008009', '2805C80001000600003C5A0A002800000000', '00000080',
                                               '40046002', '00004810', '00000000']},
                   'StatusMEM': {'ProgramSize': 685, 'Free': 1104, 'Heap': 25, 'ProgramFlashSize': 2048,
                                 'FlashSize': 2048, 'FlashChipId': '1540A1', 'FlashFrequency': 40, 'FlashMode': 3,
                                 'Features': ['00000809', '0F1007C6', '04400001', '00000003', '00000000', '00000000',
                                              '00020080', '00200000', '04000000', '00000000'],
                                 'Drivers': '1,2,4,7,9,10,12,20,23,38,41,50,62', 'Sensors': '1'},
                   'StatusNET': {'Hostname': 'SONOFF-ZB1-6926', 'IPAddress': '192.168.2.24', 'Gateway': '192.168.2.1',
                                 'Subnetmask': '255.255.255.0', 'DNSServer1': '192.168.2.1', 'DNSServer2': '0.0.0.0',
                                 'Mac': '84:CC:A8:AA:1B:0E', 'Webserver': 2, 'HTTP_API': 1, 'WifiConfig': 0,
                                 'WifiPower': 17.0},
                   'StatusMQT': {'MqttHost': '192.168.2.12', 'MqttPort': 1883, 'MqttClientMask': 'DVES_%06X',
                                 'MqttClient': 'DVES_AA1B0E', 'MqttUser': 'DVES_USER', 'MqttCount': 1,
                                 'MAX_PACKET_SIZE': 1200, 'KEEPALIVE': 30, 'SOCKET_TIMEOUT': 4},
                   'StatusTIM': {'UTC': '2022-11-20T11:28:45', 'Local': '2022-11-20T12:28:45',
                                 'StartDST': '2022-03-27T02:00:00', 'EndDST': '2022-10-30T03:00:00',
                                 'Timezone': '+01:00', 'Sunrise': '08:07', 'Sunset': '17:04'},
                   'StatusSNS': {'Time': '2022-11-20T12:28:45'},
                   'StatusSTS': {'Time': '2022-11-20T12:28:45', 'Uptime': '0T23:18:30', 'UptimeSec': 83910, 'Vcc': 3.41,
                                 'Heap': 24, 'SleepMode': 'Dynamic', 'Sleep': 50, 'LoadAvg': 19, 'MqttCount': 1,
                                 'Wifi': {'AP': 1, 'SSId': 'WLAN-Access', 'BSSId': '38:10:D5:15:87:69', 'Channel': 1,
                                          'Mode': '11n', 'RSSI': 50, 'Signal': -75, 'LinkCount': 1,
                                          'Downtime': '0T00:00:03'}}}

        """

        try:
            self.logger.dbgmed(f'topic {topic} = {payload}')

            parts = self._split_topic(topic, payload)
            if parts is None:
                return
            tasmota_topic, info_topic = parts
            self._handle_retained_message(topic, retain)

            if not isinstance(payload, dict):
                self.logger.debug('Payload not of type dict. Message will be discarded.')
                return

            self.logger.debug(f'Received Status0 Message for {tasmota_topic} with value={payload} and retain={retain}')

            # learn an unknown device; its data comes from this message
            if tasmota_topic not in self.tasmota_devices:
                self.logger.info(f'New device {tasmota_topic} based on Status0 Message found.')
                self._add_new_device_to_tasmota_devices(tasmota_topic)

            status = self.tasmota_devices[tasmota_topic]['status']
            self.tasmota_devices[tasmota_topic]['status'] = 'interviewed'

            # handle teleperiod
            status_log = payload.get('StatusLOG')
            if isinstance(status_log, dict):
                self._handle_teleperiod(tasmota_topic, status_log.get('TelePeriod'))

            # get status information, unless supplied by discovery or an earlier interview
            if status != 'interviewed' and 'discovery_config' not in self.tasmota_devices[tasmota_topic]:
                # friendly name
                try:
                    self.tasmota_devices[tasmota_topic]['friendly_name'] = payload['Status']['FriendlyName'][0]
                except KeyError:
                    pass

                # IP Address
                try:
                    ip = payload['StatusNET']['IPAddress']
                except KeyError:
                    ip = None

                try:
                    ip_eth = payload['StatusNET']['Ethernet']['IPAddress']
                except KeyError:
                    ip_eth = None

                if ip == '0.0.0.0' and ip_eth:
                    ip = ip_eth

                if ip:
                    self.tasmota_devices[tasmota_topic]['ip'] = ip

                # Firmware
                try:
                    self.tasmota_devices[tasmota_topic]['fw_ver'] = payload['StatusFWR']['Version'].split('(')[0]
                except (TypeError, KeyError):
                    pass

                # MAC
                try:
                    self.tasmota_devices[tasmota_topic]['mac'] = payload['StatusNET']['Mac']
                except (TypeError, KeyError):
                    pass

                # Module No
                try:
                    self.tasmota_devices[tasmota_topic]['template'] = payload['Status']['Module']
                except (TypeError, KeyError):
                    pass

            # sensor values of the interview, so that they need not wait for the next telemetry
            status_sns = payload.get('StatusSNS')
            if isinstance(status_sns, dict):
                self._handle_sensor(tasmota_topic, info_topic, status_sns)

            # get detailed status using payload['StatusSTS']
            status_sts = payload.get('StatusSTS')
            # make sure, that dict is not empty
            if not status_sts or not isinstance(status_sts, dict):
                return

            # Handling Lights and Dimmer
            if not self.LIGHT_MSG.isdisjoint(status_sts):
                self._handle_lights(tasmota_topic, info_topic, status_sts)

            # Handling of Power
            if any(item.startswith('POWER') for item in status_sts.keys()):
                self._handle_power(tasmota_topic, info_topic, status_sts)

            # Handling of RF messages
            if 'RfReceived' in status_sts:
                self._handle_rf(tasmota_topic, info_topic, status_sts['RfReceived'])

            # Handling of Wi-Fi
            if 'Wifi' in status_sts:
                self._handle_wifi(tasmota_topic, status_sts['Wifi'])

            # Handling of Uptime
            if 'Uptime' in status_sts:
                self._handle_uptime(tasmota_topic, status_sts['Uptime'])

            # Handling of UptimeSec
            if 'UptimeSec' in status_sts:
                self.logger.debug('Received Message contains UptimeSec information.')
                self._handle_uptime_sec(tasmota_topic, status_sts['UptimeSec'])

        except Exception as e:
            self.logger.exception(f'Exception {e.__class__.__name__}: {e}')
            return

    def on_mqtt_info_message(self, topic: str, payload: dict, qos: int, retain: bool) -> None:
        """
        Callback function to handle received messages

        :param topic:       MQTT topic
        :param payload:     MQTT message payload
        :param qos:         qos for this message (optional)
        :param retain:      retain flag for this message (optional)

        """

        try:
            self.logger.dbgmed(f'topic {topic} = {payload}')

            parts = self._split_topic(topic, payload)
            if parts is None:
                return
            tasmota_topic, info_topic = parts
            self._handle_retained_message(topic, retain)

            if not isinstance(payload, dict):
                self.logger.debug('Payload not of type dict. Message will be discarded.')
                return

            if info_topic == 'INFO1':
                # payload={'Info1': {'Module': 'Sonoff Basic', 'Version': '11.0.0(tasmota)', 'FallbackTopic': 'cmnd/DVES_2EB8AE_fb/', 'GroupTopic': 'cmnd/tasmotas/'}}
                self.logger.debug('Received Message decoded as INFO1 message.')
                try:
                    self.tasmota_devices[tasmota_topic]['fw_ver'] = payload['Info1']['Version'].split('(')[0]
                except KeyError:
                    pass
                try:
                    self.tasmota_devices[tasmota_topic]['module_no'] = payload['Info1']['Module']
                except KeyError:
                    pass

            elif info_topic == 'INFO2':
                # payload={'Info2': {'WebServerMode': 'Admin', 'Hostname': 'SONOFF-B1-6318', 'IPAddress': '192.168.2.25'}}
                self.logger.debug('Received Message decoded as INFO2 message.')
                try:
                    self.tasmota_devices[tasmota_topic]['ip'] = payload['Info2']['IPAddress']
                except KeyError:
                    pass

            elif info_topic == 'INFO3':
                # payload={'Info3': {'RestartReason': 'Software/System restart', 'BootCount': 1395}}
                self.logger.debug('Received Message decoded as INFO3 message.')
                try:
                    restart_reason = payload['Info3']['RestartReason']
                    self.logger.info(
                        f'Device {tasmota_topic} (IP={self.tasmota_devices[tasmota_topic]["ip"]}) just startet. Reason={restart_reason}'
                    )
                except KeyError:
                    pass

        except Exception as e:
            self.logger.exception(f'Exception {e.__class__.__name__}: {e}')
            return

    def on_mqtt_message(self, topic: str, payload: dict, qos: int, retain: bool) -> None:
        """
        Callback function to handle received messages

        :param topic:       MQTT topic
        :param payload:     MQTT message payload
        :param qos:         qos for this message (optional)
        :param retain:      retain flag for this message (optional)

        """

        try:
            self.logger.dbgmed(f'topic {topic} = {payload}')

            parts = self._split_topic(topic, payload)
            if parts is None:
                return
            tasmota_topic, info_topic = parts
            self._handle_retained_message(topic, retain)

            if not isinstance(payload, dict):
                self.logger.debug('Payload not of type dict. Message will be discarded.')
                return

            # handle unknown device
            if tasmota_topic not in self.tasmota_devices:
                self._handle_new_discovered_device(tasmota_topic)

            # handle message
            if info_topic in ['STATE', 'RESULT']:
                has_light = not self.LIGHT_MSG.isdisjoint(payload)
                has_power = any(key.startswith('POWER') for key in payload)

                # Handling of TelePeriod
                if 'TelePeriod' in payload:
                    self.logger.debug('Received Message decoded as teleperiod message.')
                    self._handle_teleperiod(tasmota_topic, payload['TelePeriod'])

                # Handling of Module
                elif 'Module' in payload:
                    self.logger.debug('Received Message decoded as Module message.')
                    self._handle_module(tasmota_topic, payload['Module'])

                # Handling of Light and Power messages; a light reports both in one message
                elif has_light or has_power:
                    if has_light:
                        self.logger.debug('Received Message decoded as light message.')
                        self._handle_lights(tasmota_topic, info_topic, payload)
                    if has_power:
                        self.logger.debug('Received Message decoded as power message.')
                        self._handle_power(tasmota_topic, info_topic, payload)

                # Handling of RF messages payload={'Time': '2022-11-21T11:22:55', 'RfReceived': {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602B8', 'RfKey': 'None'}}
                elif 'RfReceived' in payload:
                    self.logger.debug('Received Message decoded as RF message.')
                    self._handle_rf(tasmota_topic, info_topic, payload['RfReceived'])

                # Handling of the answers to RF commands
                elif any(key in ('RfCode', 'RfSend') or key.startswith('RfKey') for key in payload):
                    self.logger.debug('Received Message decoded as answer to an RF command.')
                    self._handle_rf_answer(tasmota_topic, payload)

                # Handling of Setting messages
                elif next(iter(payload), '').startswith('SetOption'):
                    # elif any(item.startswith("SetOption") for item in payload.keys()):
                    self.logger.debug('Received Message decoded as Tasmota Setting message.')
                    self._handle_setting(tasmota_topic, payload)

                # Handling of Zigbee Bridge Config messages
                elif 'ZbConfig' in payload:
                    self.logger.debug('Received Message decoded as Zigbee Config message.')
                    self._handle_zbconfig(tasmota_topic, payload['ZbConfig'])

                # Handling of Zigbee Bridge Status messages
                elif any(item.startswith('ZbStatus') for item in payload.keys()):
                    self.logger.debug('Received Message decoded as Zigbee ZbStatus message.')
                    self._handle_zbstatus(tasmota_topic, payload)

                # Handling of Wi-Fi
                if 'Wifi' in payload:
                    self.logger.debug('Received Message contains Wifi information.')
                    self._handle_wifi(tasmota_topic, payload['Wifi'])

                # Handling of Uptime
                if 'Uptime' in payload:
                    self.logger.debug('Received Message contains Uptime information.')
                    self._handle_uptime(tasmota_topic, payload['Uptime'])

                # Handling of UptimeSec
                if 'UptimeSec' in payload:
                    self.logger.debug('Received Message contains UptimeSec information.')
                    self._handle_uptime_sec(tasmota_topic, payload['UptimeSec'])

                # Handling of Button messages
                if any(self._is_button_press(key, value) for key, value in payload.items()):
                    self.logger.debug('Received Message decoded as button message.')
                    self._handle_button(tasmota_topic, info_topic, payload)

            elif info_topic == 'SENSOR':
                self.logger.debug('Received Message contains sensor information.')
                self._handle_sensor(tasmota_topic, info_topic, payload)

            else:
                self.logger.warning(f"Received Message '{payload}' not handled within plugin.")

            # a retained message is a replay of the broker and says nothing about the device being there
            if retain:
                return

            # setting new online-timeout
            self._mark_device_seen(tasmota_topic)

            # the device is online again after a timeout
            self.tasmota_devices[tasmota_topic]['online'] = True
            self._set_item_value(tasmota_topic, 'online', True, info_topic)

        except Exception as e:
            self.logger.exception(f'Exception {e.__class__.__name__}: {e}')
            return

    def on_mqtt_power_message(self, topic: str, payload: bool, qos: int, retain: bool) -> None:
        """
        Callback function to handle received power messages

        :param topic:       MQTT topic
        :param payload:     MQTT message payload
        :param qos:         qos for this message (optional)
        :param retain:      retain flag for this message (optional)

        """

        try:
            self.logger.dbgmed(f'topic {topic} = {payload}')

            parts = self._split_topic(topic, payload)
            if parts is None:
                return
            tasmota_topic, info_topic = parts
            self._handle_retained_message(topic, retain)

            device = self.tasmota_devices.get(tasmota_topic)
            if not device:
                return

            if info_topic.startswith('POWER'):
                tasmota_relay = info_topic[5:]
                if not tasmota_relay:
                    tasmota_relay = 1
                self._set_item_value(tasmota_topic, f'relay.{tasmota_relay}', payload, info_topic)
                self.tasmota_devices[tasmota_topic]['relais'][info_topic] = payload

        except Exception as e:
            self.logger.exception(f'Exception {e.__class__.__name__}: {e}')
            return

    ############################################################
    #   Parse detailed messages
    ############################################################

    def _handle_sensor(self, device: str, function: str, payload: dict) -> None:
        """

        :param device:
        :param function:
        :param payload:
        :return:
        """
        # Handling of Zigbee Device Messages
        if 'ZbReceived' in payload:
            self.logger.debug('Received Message decoded as Zigbee Sensor message.')
            self._handle_sensor_zigbee(device, function, payload['ZbReceived'])
            return

        env_sensors = []
        for sensor, data in payload.items():
            if not isinstance(data, dict):
                continue

            if sensor == 'ENERGY':
                self.logger.debug('Received Message decoded as Energy Sensor message.')
                self._handle_sensor_energy(device, function, data)
            elif sensor == 'ANALOG':
                self.logger.debug('Received Message decoded as ANALOG Sensor message.')
                self._handle_sensor_analog(device, function, data)
            elif sensor == 'ESP32':
                self.logger.debug('Received Message decoded as ESP32 Sensor message.')
                self._handle_sensor_esp32(device, function, data)
            elif self._env_sensor_type(sensor) in self.ENV_SENSOR:
                env_sensors.append(sensor)
            else:
                # e.g. all SML devices
                self.logger.debug('Received Message decoded as other Sensor message (e.g. smartmeter).')
                self._handle_sensor_other(device, sensor, function, data)

        if env_sensors:
            self._handle_sensor_env(device, function, {sensor: payload[sensor] for sensor in env_sensors})

    def _handle_sensor_zigbee(self, device: str, function: str, payload: dict) -> None:
        """
        Handles Zigbee Sensor information and set items

        :param payload: payload containing zigbee sensor infos
        :return:
        """

        """
        payload = {'Fenster_01': {'Device': '0xD4F3', 'Name': 'Fenster_01', 'Contact': 0, 'Endpoint': 1, 'LinkQuality': 92}}
        """

        # self.logger.debug(f"_handle_sensor_zigbee: {device=}, {function=}, {payload=}")

        for zigbee_device in payload:
            # the coordinator (the bridge itself) is no zigbee device
            if zigbee_device == '0x0000':
                continue

            if zigbee_device not in self.tasmota_zigbee_devices:
                self.logger.info(
                    f"New Zigbee Device '{zigbee_device}'based on {function}-Message from {device} discovered"
                )
                self.tasmota_zigbee_devices[zigbee_device] = {}

            # Make all keys of Zigbee-Device Payload Dict lowercase to match itemtype from parse_item
            zigbee_device_dict = {k.lower(): v for k, v in payload[zigbee_device].items()}

            # Korrigieren der Werte für (HSB) Dimmer (0-254 -> 0-100), Hue(0-254 -> 0-360), Saturation (0-254 -> 0-100)
            if 'dimmer' in zigbee_device_dict:
                zigbee_device_dict.update({'dimmer': _254_to_100(zigbee_device_dict['dimmer'])})
            if 'sat' in zigbee_device_dict:
                zigbee_device_dict.update({'sat': _254_to_100(zigbee_device_dict['sat'])})
            if 'hue' in zigbee_device_dict:
                zigbee_device_dict.update({'hue': _254_to_360(zigbee_device_dict['hue'])})
            if zigbee_device_dict.get('ct'):
                zigbee_device_dict['ct_k'] = _mired_to_kelvin(zigbee_device_dict['ct'])

            # Korrektur des LastSeenEpoch von Timestamp zu datetime
            now = self.shtime.now()
            zigbee_device_dict.setdefault('lastseenepoch', now.timestamp())
            for key in ('lastseenepoch', 'batterylastseenepoch'):
                if key in zigbee_device_dict:
                    zigbee_device_dict[key] = datetime.fromtimestamp(zigbee_device_dict[key], tz=now.tzinfo)

            # Udpate des Sub-Dicts
            self.tasmota_zigbee_devices[zigbee_device].update(zigbee_device_dict)

            # Iterate over payload and set corresponding items
            for element in zigbee_device_dict:
                itemtype = f'{zigbee_device}.{element.lower()}'
                value = zigbee_device_dict[element]
                self._set_item_value(device, itemtype, value, function)

    def _handle_sensor_energy(self, device: str, function: str, energy: dict):
        """
        Handle Energy Sensor Information
        :param device:
        :param energy:
        :param function:
        """

        if 'ENERGY' not in self.tasmota_devices[device]['sensors']:
            self.tasmota_devices[device]['sensors']['ENERGY'] = {}

        self.tasmota_devices[device]['sensors']['ENERGY']['period'] = energy.get('Period', None)

        for key in self.ENERGY_SENSOR_KEYS:
            if key in energy:
                self.tasmota_devices[device]['sensors']['ENERGY'][key.lower()] = energy[key]
                self._set_item_value(device, self.ENERGY_SENSOR_KEYS[key], energy[key], function, per_channel=True)

    @staticmethod
    def _env_sensor_type(sensor: str) -> str:
        """
        Type of a sensor name, which carries a suffix if a device has several of a type (e.g. ``DS18B20-2``).

        :param sensor: sensor name of the payload
        :return: the name without suffix
        """
        return sensor.replace('_', '-').split('-')[0]

    def _handle_sensor_env(self, device: str, function: str, payload: dict):
        """
        Handle Environmental Sensor Information

        Each sensor sets the items mapped to its name. The items shared by all sensors get one value: of the
        sensor type listed last in ``ENV_SENSOR``, and there of the first sensor by name.

        :param device:
        :param function:
        :param payload: environmental sensors of the message
        """

        shared_values = {}
        for sensor_type in self.ENV_SENSOR:
            values_of_type = {}
            for sensor in sorted(name for name in payload if self._env_sensor_type(name) == sensor_type):
                data = payload[sensor]
                self.logger.debug(f'Received Message decoded as {sensor} Sensor message.')
                sensor_data = self.tasmota_devices[device]['sensors'].setdefault(sensor, {})

                for key in self.ENV_SENSOR_KEYS:
                    if key in data:
                        sensor_data[key.lower()] = data[key]
                        self._set_item_value(device, f'{sensor}.{key.lower()}', data[key], function)
                        values_of_type.setdefault(self.ENV_SENSOR_KEYS[key], data[key])
            shared_values.update(values_of_type)

        for item_type, value in shared_values.items():
            self._set_item_value(device, item_type, value, function)

    def _handle_sensor_analog(self, device: str, function: str, analog: dict):
        """
        Handle Analog Sensor Information
        :param device:
        :param function:
        :param analog:
        """

        if 'ANALOG' not in self.tasmota_devices[device]['sensors']:
            self.tasmota_devices[device]['sensors']['ANALOG'] = {}

        for key in self.ANALOG_SENSOR_KEYS:
            if key in analog:
                self.tasmota_devices[device]['sensors']['ANALOG'][key.lower()] = analog[key]
                self._set_item_value(device, self.ANALOG_SENSOR_KEYS[key], analog[key], function)

    def _handle_sensor_esp32(self, device: str, function: str, esp32: dict):
        """
        Handle ESP32 Sensor Information
        :param device:
        :param function:
        :param esp32:
        """

        if 'ESP32' not in self.tasmota_devices[device]['sensors']:
            self.tasmota_devices[device]['sensors']['ESP32'] = {}

        for key in self.ESP32_SENSOR_KEYS:
            if key in esp32:
                self.tasmota_devices[device]['sensors']['ESP32'][key.lower()] = esp32[key]
                self._set_item_value(device, self.ESP32_SENSOR_KEYS[key], esp32[key], function)

    def _handle_sensor_other(self, device: str, sensor: str, function: str, payload: dict):
        """
        Handle Other Sensor Information
        :param device: Tasmota Device
        :param sensor: Sensor Device
        :param function: Messages Information will be taken from
        :param payload: dict with infos
        """

        self.logger.debug(f'Received Message decoded as {sensor} Sensor message with payload={payload}.')

        if sensor not in self.tasmota_devices[device]['sensors']:
            self.tasmota_devices[device]['sensors'][sensor] = {}

        # Make all keys of SML-Device Payload Dict lowercase to match itemtype from parse_item
        sensor_dict = {k.lower(): v for k, v in payload.items()}

        # Udpate des Sub-Dicts
        self.tasmota_devices[device]['sensors'][sensor].update(sensor_dict)

        # Iterate over payload and set corresponding items
        for element in sensor_dict:
            itemtype = f'{sensor}.{element.lower()}'
            value = sensor_dict[element]
            self._set_item_value(device, itemtype, value, function)

    def _handle_lights(self, device: str, function: str, payload: dict) -> None:
        """
        Extracts Light information out of payload and updates plugin dict

        :param device:          Device, the Light information shall be handled (equals tasmota_topic)
        :param function:        Function of Device (equals info_topic)
        :param payload:         MQTT message payload

        """
        hsb = payload.get('HSBColor')
        if hsb:
            if hsb.count(',') == 2:
                hsb = hsb.split(',')
                try:
                    hsb = [int(element) for element in hsb]
                except Exception as e:
                    self.logger.info(
                        f'Received Data for HSBColor do not contain in values for HSB. Payload was {hsb}. Error was {e}.'
                    )
            else:
                self.logger.info(f'Received Data for HSBColor do not contain values for HSB. Payload was {hsb}.')
            self.tasmota_devices[device]['lights']['hsb'] = hsb
            self._set_item_value(device, 'hsb', hsb, function)

        dimmer = payload.get('Dimmer')
        if dimmer is not None:
            self.tasmota_devices[device]['lights']['dimmer'] = dimmer
            self._set_item_value(device, 'dimmer', dimmer, function)

        color = payload.get('Color')
        if color:
            self.tasmota_devices[device]['lights']['color'] = str(color)

        ct = payload.get('CT')
        if ct is not None:
            self.tasmota_devices[device]['lights']['ct'] = ct
            self._set_item_value(device, 'ct', ct, function)

        white = payload.get('White')
        if white is not None:
            self.tasmota_devices[device]['lights']['white'] = white
            self._set_item_value(device, 'white', white, function)

        scheme = payload.get('Scheme')
        if scheme is not None:
            self.tasmota_devices[device]['lights']['scheme'] = scheme

        fade = payload.get('Fade')
        if fade is not None:
            self.tasmota_devices[device]['lights']['fade'] = Utils.to_bool(fade, default=False)

        speed = payload.get('Speed')
        if speed:
            self.tasmota_devices[device]['lights']['speed'] = speed

        ledtable = payload.get('LedTable')
        if ledtable is not None:
            self.tasmota_devices[device]['lights']['ledtable'] = Utils.to_bool(ledtable, default=False)

    def _handle_power(self, device: str, function: str, payload: dict) -> None:
        """
        Extracts Power information out of payload and updates plugin dict

        :param device:          Device, the Power information shall be handled (equals tasmota_topic)
        :param function:        Function of Device (equals info_topic)
        :param payload:         MQTT message payload

        """
        # payload = {"Time": "2022-11-21T12:56:34", "Uptime": "0T00:00:11", "UptimeSec": 11, "Heap": 27, "SleepMode": "Dynamic", "Sleep": 50, "LoadAvg": 19, "MqttCount": 0, "POWER1": "OF", "POWER2": "OF", "POWER3": "OF", "POWER4": "OF", "Wifi": {"AP": 1, "SSId": "WLAN-Access", "BSSId": "38:10:D5:15:87:69", "Channel": 1, "Mode": "11n", "RSSI": 82, "Signal": -59, "LinkCount": 1, "Downtime": "0T00:00:03"}}

        power_dict = {key: val for key, val in payload.items() if key.startswith('POWER')}
        self.tasmota_devices[device]['relais'].update(power_dict)
        for power in power_dict:
            relay_index = 1 if len(power) == 5 else str(power[5:])
            item_relay = f'relay.{relay_index}'
            self._set_item_value(device, item_relay, power_dict[power], function)

    @staticmethod
    def _is_button_press(key: str, value) -> bool:
        """Whether a part of a message reports a pressed button; settings like ``ButtonDebounce`` do not."""
        return re.fullmatch(r'Button\d*', key) is not None and isinstance(value, dict)

    def _handle_button(self, device: str, function: str, payload: dict) -> None:
        """
        Extracts Button action out of payload and updates plugin dict

        :param device:          Device, the Button information shall be handled (equals tasmota_topic)
        :param function:        Function of Device (equals info_topic)
        :param payload:         MQTT message payload

        """
        # payload = {'Button1': {'Action': 'SINGLE'}}

        button_dict = {key: val for key, val in payload.items() if self._is_button_press(key, val)}
        self.tasmota_devices[device]['button'].update(button_dict)
        for button in button_dict:
            button_index = 1 if len(button) == 6 else str(button[6:])
            item_button = f'button.{button_index}'
            self._set_item_value(device, item_button, button_dict[button].get('Action'), function)

    def _handle_module(self, device: str, payload: dict) -> None:
        """
        Extracts Module information out of payload and updates plugin dict payload = {"0":"ZB-GW03-V1.3"}}

        :param device:          Device, the Module information shall be handled
        :param payload:         MQTT message payload

        """
        template = next(iter(payload))
        module = payload[template]
        self.tasmota_devices[device]['module'] = module
        self.tasmota_devices[device]['tasmota_template'] = template

    def _handle_rf(self, device: str, function: str, payload: dict) -> None:
        """
        Extracts RF information out of payload and updates plugin dict

        :param device:          Device, the RF information shall be handled
        :param function:        Function of Device (equals info_topic)
        :param payload:         MQTT message payload

        """

        # payload = {'Sync': 10120, 'Low': 330, 'High': 980, 'Data': '3602B8', 'RfKey': 'None'}

        self.logger.debug('Received Message decoded as RF message.')
        self.tasmota_devices[device]['rf']['rf_received'] = payload
        self._set_item_value(device, 'rf_recv', payload['Data'], function)

        # only an RF bridge has keys, a plain receiver reports e.g. {'Data': '0x7028D', 'Bits': 24, 'Protocol': 1}
        if 'RfKey' not in payload:
            return
        rf_key = 0 if payload['RfKey'] == 'None' else int(payload['RfKey'])
        self._set_item_value(device, 'rf_key_recv', rf_key, function)
        self._set_item_value(device, f'rf_key.{rf_key}', True, function)

    def _handle_rf_answer(self, device: str, payload: dict) -> None:
        """
        Keeps the answer to an RF command for the web interface

        :param device:          Device which answered
        :param payload:         MQTT message payload, e.g. {'RfCode': '#F06104'} or {'RfKey1': 'Default sent'}

        """
        for key, value in payload.items():
            text = value if isinstance(value, str) else json.dumps(value)
            if key in ('RfCode', 'RfSend'):
                self.tasmota_devices[device]['rf']['rf_send_result'] = text
            elif key.startswith('RfKey'):
                self.tasmota_devices[device]['rf']['rfkey_result'] = f'{key}: {text}'

    def _handle_zbconfig(self, device: str, payload: dict) -> None:
        """
        Extracts ZigBee Config information out of payload and updates plugin dict

        :param device:          Device, the Zigbee Config information shall be handled
        :param payload:         MQTT message payload

        """
        # stat/SONOFF_ZB1/RESULT = {"ZbConfig":{"Channel":11,"PanID":"0x0C84","ExtPanID":"0xCCCCCCCCAAA8CC84","KeyL":"0xAAA8CC841B1F40A1","KeyH":"0xAAA8CC841B1F40A1","TxRadio":20}}
        # the network key is a secret, the web interface shows all device data
        self.tasmota_devices[device]['zigbee']['zbconfig'] = {
            key: value for key, value in payload.items() if key not in ('KeyL', 'KeyH')
        }

    def _handle_zbstatus(self, device: str, payload: dict) -> None:
        """
        Extracts ZigBee Status information out of payload and updates plugin dict

        :param device:          Device, the Zigbee Status information shall be handled
        :param payload:         MQTT message payload

        """

        zbstatus1 = payload.get('ZbStatus1')
        if zbstatus1:
            self.logger.debug(f'Received Message decoded as Zigbee ZbStatus1 message for device {device}.')
            self._handle_zbstatus1(device, zbstatus1)

        zbstatus23 = payload.get('ZbStatus2')
        if not zbstatus23:
            zbstatus23 = payload.get('ZbStatus3')

        if zbstatus23:
            self.logger.debug(f'Received Message decoded as Zigbee ZbStatus2 or ZbStatus3 message for device {device}.')
            self._handle_zbstatus23(device, zbstatus23)

    def _handle_zbstatus1(self, device: str, zbstatus1: list) -> None:
        """
        Extracts ZigBee Status1 information out of payload and updates plugin dict

        :param device:          Device, the Zigbee Status information shall be handled
        :param zbstatus1:       List of status information out mqtt payload

        """
        """
        zbstatus1 = [{'Device': '0x676D', 'Name': 'SNZB-02_01'},
                     {'Device': '0xD4F3', 'Name': 'Fenster_01'}
                     ]
        """

        for element in zbstatus1:
            zigbee_device = element.get('Name')
            if not zigbee_device:
                zigbee_device = element['Device']

            if zigbee_device != '0x0000' and zigbee_device not in self.tasmota_zigbee_devices:
                self.logger.info(
                    f"New Zigbee Device '{zigbee_device}'based on 'ZbStatus1'-Message from {device} discovered"
                )
                self.tasmota_zigbee_devices[zigbee_device] = {}
                # request detailed information of all discovered zigbee devices
                self._poll_zigbee_device(zigbee_device, device)

    def _handle_zbstatus23(self, device: str, zbstatus23: dict) -> None:
        """
        Extracts ZigBee Status 2 and 3 information out of payload and updates plugin dict

        :param device:          Device, the Zigbee Status information shall be handled
        :param zbstatus23:   ZbStatus2 or ZbStatus 3 part of MQTT message payload

        """

        """
        zbstatus23 = [{'Device': '0xD4F3', 'Name': 'Fenster_01', 'IEEEAddr': '0x00158D0007005B59',
                       'ModelId': 'lumi.sensor_magnet.aq2', 'Manufacturer': 'LUMI', 'Endpoints': [1],
                       'Config': ['A01'], 'ZoneStatus': 29697, 'Reachable': True, 'BatteryPercentage': 100,
                       'BatteryLastSeenEpoch': 1668953504, 'LastSeen': 238, 'LastSeenEpoch': 1668953504,
                       'LinkQuality': 81}]

        zbstatus23 =  [{'Device': '0x676D', 'Name': 'SNZB-02_01', 'IEEEAddr': '0x00124B00231E45B8',
                        'ModelId': 'TH01', 'Manufacturer': 'eWeLink', 'Endpoints': [1], 'Config': ['T01'],
                        'Temperature': 19.27, 'Humidity': 58.12, 'Reachable': True, 'BatteryPercentage': 73,
                        'BatteryLastSeenEpoch': 1668953064, 'LastSeen': 610, 'LastSeenEpoch': 1668953064, 'LinkQuality': 66}]

        zbstatus23 = [{'Device': '0x0A22', 'IEEEAddr': '0xF0D1B800001571C5', 'ModelId': 'CLA60 RGBW Z3',
                       'Manufacturer': 'LEDVANCE', 'Endpoints': [1], 'Config': ['L01', 'O01'], 'Dimmer': 100,
                       'Hue': 200, 'Sat': 254, 'X': 1, 'Y': 1, 'CT': 350, 'ColorMode': 0, 'RGB': 'B600FF',
                       'RGBb': '480064', 'Power': 1, 'Reachable': False, 'LastSeen': 30837743,
                       'LastSeenEpoch': 1638132192, 'LinkQuality': 13}]
        """

        for element in zbstatus23:
            zigbee_device = element.get('Name')
            if not zigbee_device:
                zigbee_device = element['Device']

            payload = dict()
            payload[zigbee_device] = element

            self._handle_sensor_zigbee(device, 'ZbStatus', payload)

    def _handle_wifi(self, device: str, payload: dict) -> None:
        """
        Extracts Wi-Fi information out of payload and updates plugin dict

        :param device:          Device, the Zigbee Status information shall be handled
        :param payload:         MQTT message payload

        """
        self.logger.debug(f'_handle_wifi: received payload={payload}')

        if not isinstance(payload, dict):
            return

        # the signal is negative (dBm), e.g. -75
        try:
            wifi_signal = int(payload['Signal'])
        except (KeyError, TypeError, ValueError):
            return

        if device in self.tasmota_devices:
            self.tasmota_devices[device]['wifi_signal'] = wifi_signal

    def _handle_setting(self, device: str, payload: dict) -> None:
        """
        Extracts Zigbee Bridge Setting information out of payload and updates dict
        :param device:
        :param payload:     MQTT message payload
        """

        # handle Setting listed in Zigbee Bridge Settings (wenn erster Key des Payload-Dict in Zigbee_Bridge_Default_Setting...)
        if next(iter(payload)) in self.ZIGBEE_BRIDGE_DEFAULT_OPTIONS:
            # any device may report one of these options, only a zigbee bridge has a setup to complete
            if not self.tasmota_devices[device]['zigbee'] and device not in self.tasmota_zb_bridge_topics:
                return
            if not self.tasmota_devices[device]['zigbee'].get('setting'):
                self.tasmota_devices[device]['zigbee']['setting'] = {}
            self.tasmota_devices[device]['zigbee']['setting'].update(payload)

            if self.tasmota_devices[device]['zigbee']['setting'] == self.ZIGBEE_BRIDGE_DEFAULT_OPTIONS:
                self.tasmota_devices[device]['zigbee']['status'] = 'set'
                self.logger.info('_handle_setting: Setting of Tasmota Zigbee Bridge successful.')

    def _handle_teleperiod(self, tasmota_topic: str, teleperiod: int | None) -> None:
        if teleperiod is None:
            return

        self.tasmota_devices[tasmota_topic]['teleperiod'] = teleperiod
        if teleperiod != self.telemetry_period:
            self._set_telemetry_period(tasmota_topic)

    def _handle_uptime(self, tasmota_topic: str, uptime: str) -> None:
        self.logger.debug(f'Received Message contains Uptime information. uptime={uptime}')
        self.tasmota_devices[tasmota_topic]['uptime'] = uptime

    def _handle_uptime_sec(self, tasmota_topic: str, uptime_sec: int) -> None:
        self.logger.debug(f'Received Message contains UptimeSec information. uptime={uptime_sec}')
        self.tasmota_devices[tasmota_topic]['uptime_sec'] = int(uptime_sec)

    ############################################################
    #   MQTT Settings & Config
    ############################################################

    def _valid_full_topic(self, full_topic: str) -> str:
        """
        Return ``full_topic`` with lowercase placeholders and a trailing slash

        The rest is kept as it is, MQTT topics are case-sensitive.

        :param full_topic: value of the plugin parameter
        :return:           full topic, the default if ``full_topic`` is not usable
        """
        valid = re.sub('%(prefix|topic)%', lambda placeholder: placeholder.group().lower(), full_topic, flags=re.I)
        fixed_part = valid.replace(PREFIX, '', 1).replace(TOPIC, '', 1)
        if '%' in fixed_part or PREFIX not in valid or TOPIC not in valid:
            self.logger.warning(
                f"full_topic '{full_topic}' is not usable, it needs %prefix% and %topic% once each and no other placeholder. Using '%prefix%/%topic%/'."
            )
            return f'{PREFIX}/{TOPIC}/'
        return valid if valid.endswith('/') else f'{valid}/'

    def _split_topic(self, topic: str, payload) -> tuple[str, str] | None:
        """
        Split the topic of a received message according to ``full_topic``

        :param topic:   MQTT topic
        :param payload: MQTT message payload, for the log only
        :return:        tasmota topic of the device and detail (e.g. STATE), None for a topic of something else
        """
        match = self._topic_pattern.fullmatch(topic)
        if not match:
            self.logger.debug(f"Topic {topic} does not match full_topic '{self.full_topic}', message ignored.")
            return None
        self.logger.debug(
            f'topic_type={match["prefix"]}, tasmota_topic={match["topic"]}, info_topic={match["detail"]}, payload={payload}'
        )
        return match['topic'], match['detail']

    def _add_telemetry_subscriptions(self) -> None:
        """Add the subscriptions for the messages a device sends on its own."""
        for detail in ('STATE', 'SENSOR', 'RESULT'):
            self.add_tasmota_subscription('tele', '+', detail, 'dict', callback=self.on_mqtt_message)

        for detail in ('INFO1', 'INFO2', 'INFO3'):
            self.add_tasmota_subscription('tele', '+', detail, 'dict', callback=self.on_mqtt_info_message)

        for detail in ('POWER', 'POWER1', 'POWER2', 'POWER3', 'POWER4'):
            self.add_tasmota_subscription(
                'stat', '+', detail, 'bool', bool_values=['OFF', 'ON'], callback=self.on_mqtt_power_message
            )

    def check_online_status(self):
        """
        checks all tasmota topics, if last message is with telemetry period. If not set tasmota_topic offline

        """

        self.logger.debug('check_online_status: Checking online status of connected devices')
        now = self.shtime.now().replace(tzinfo=None)
        # copies: the MQTT thread may add a device meanwhile
        for tasmota_topic in list(self.tasmota_devices):
            if self.tasmota_devices[tasmota_topic].get('online') is True and self.tasmota_devices[tasmota_topic].get(
                'online_timeout'
            ):
                if self.tasmota_devices[tasmota_topic]['online_timeout'] < now:
                    self._set_device_offline(tasmota_topic)
                else:
                    self.logger.debug(f'check_online_status: Checking online status of {tasmota_topic} successful')
        self._invalidate_stale_devices()

    def _invalidate_stale_devices(self) -> None:
        """Mark the items of devices silent for ``invalidate_timeout_factor`` telemetry periods invalid."""
        now = self.shtime.now().replace(tzinfo=None)
        max_silence = timedelta(seconds=self.invalidate_timeout_factor * self.telemetry_period)
        for tasmota_topic, device in list(self.tasmota_devices.items()):
            last_seen = device.get('last_seen')
            if last_seen is not None and now - last_seen > max_silence:
                self._invalidate_device_items(tasmota_topic, 'timeout', on_timeout=True)

    def add_tasmota_subscription(
        self,
        prefix: str,
        topic: str,
        detail: str,
        payload_type: str,
        bool_values: list | None = None,
        item: Item | None = None,
        callback=None,
    ) -> None:
        """
        build the topic in Tasmota style and add the subscription to mqtt

        :param prefix:          prefix of topic to subscribe to
        :param topic:           unique part of topic to subscribe to, '+' for all devices
        :param detail:          detail of topic to subscribe to
        :param payload_type:    payload type of the topic (for this subscription to the topic)
        :param bool_values:     bool values (for this subscription to the topic)
        :param item:            item that should receive the payload as value. Used by the standard handler (if no callback function is specified)
        :param callback:        a plugin can provide an own callback function, if special handling of the payload is needed

        """

        full_topic = self.full_topic
        if topic == '+':
            # a wildcard takes a whole level: tasmota_%topic% needs + and not tasmota_+
            full_topic = '/'.join(TOPIC if TOPIC in level else level for level in full_topic.split('/'))
        tpc = full_topic.replace(PREFIX, prefix)
        tpc = tpc.replace(TOPIC, topic)
        tpc += detail
        self.add_subscription(tpc, payload_type, bool_values=bool_values, callback=callback)

    def publish_tasmota_topic(
        self,
        prefix: str,
        topic: str,
        detail: str,
        payload=None,
        item: Item | None = None,
        qos: int | None = None,
        retain: bool = False,
        bool_values: list | None = None,
    ) -> None:
        """
        build the topic in Tasmota style and publish to mqtt

        :param prefix:          prefix of topic to publish
        :param topic:           unique part of topic to publish
        :param detail:          detail of topic to publish
        :param payload:         payload to publish
        :param item:            item (if relevant)
        :param qos:             qos for this message (optional)
        :param retain:          retain flag for this message (optional)
        :param bool_values:     bool values (for publishing this topic, optional)

        """
        tpc = self.full_topic.replace(PREFIX, prefix)
        tpc = tpc.replace(TOPIC, topic)
        tpc += detail

        self.publish_topic(tpc, payload, item, qos, retain, bool_values)

    def interview_all_devices(self):
        """
        Interview known Tasmota Devices (defined in item.yaml and self discovered)
        """

        self.logger.info('Interview of all known tasmota devices started.')

        for device in self.get_tasmota_device_list():
            self.logger.debug(f'Interview {device}.')
            self._interview_device(device)
            self.logger.debug(f'Set Telemetry period for {device}.')
            self._set_telemetry_period(device)

    def clear_retained_messages(self, retained_msg=None):
        """
        Method to clear all retained messages
        """

        if retained_msg:
            retained_msg_list = [retained_msg]
        else:
            # a copy: the message callbacks remove the cleared topics from the list meanwhile
            retained_msg_list = list(self.topics_of_retained_messages)

        for topic in retained_msg_list:
            self.logger.info(f'Clearing retained message for topic={topic}')
            self.publish_topic(topic=topic, payload='', retain=True)

    def _interview_device(self, topic: str) -> bool:
        """
        ask for status info of each known tasmota_topic

        :param topic:          tasmota Topic
        """

        self.publish_tasmota_topic('cmnd', topic, 'Status0', '')
        return True

    def _set_telemetry_period(self, topic: str):
        """
        sets telemetry period for given topic/device

        :param topic:          tasmota Topic
        """

        self.logger.info(f'run: Setting telemetry period to {self.telemetry_period} seconds')
        self.publish_tasmota_topic('cmnd', topic, 'teleperiod', self.telemetry_period)

    ############################################################
    #   Helper
    ############################################################

    def _set_item_value(
        self, tasmota_topic: str, item_type: str, value, info_topic: str = '', per_channel: bool = False
    ) -> None:
        """
        Sets item value

        :param tasmota_topic:   MQTT message payload
        :param item_type:       item_type of item to be set
        :param value:           value to be set
        :param info_topic:      MQTT info_topic
        :param per_channel:     a list holds one value per channel, of which an item takes the one named by its
                                tasmota_relay
        """

        # create source of item value
        src = f'{tasmota_topic}:{info_topic}' if info_topic != '' else f'{tasmota_topic}'

        # get item
        item_list = self.get_items_for_mapping(f'{tasmota_topic}.{item_type}')
        if not item_list:
            self.logger.debug(
                f"{tasmota_topic}: No item for item_type '{item_type}' defined to set to '{value}' provided by '{src}'."
            )
            return

        for item in item_list:
            try:
                item_value = self._value_for_item(item, value, per_channel)
            except ValueError as e:
                self.logger.warning(f"Item '{item.property.path}' not set to '{value}' provided by '{src}': {e}")
                continue

            # set item value
            self.logger.debug(
                f"Item '{item.property.path}' via item_type '{item_type}' set to value '{item_value}' provided by '{src}'."
            )
            try:
                item(item_value, self.get_shortname(), src)
            except Exception as e:
                self.logger.warning(
                    f"Could not set item '{item.property.path}' to '{item_value}': {e.__class__.__name__}: {e}"
                )

    def _value_for_item(self, item, value, per_channel: bool):
        """
        Return the value ``item`` takes from a received value

        :param item:         item to be set
        :param value:        received value
        :param per_channel:  a list holds one value per channel, of which the item takes the one named by its
                             tasmota_relay
        :return:             value for the item
        :raises ValueError:  if an attribute of the item does not fit
        """
        config = self.get_item_config(item)

        relay = config.get('relay')
        if per_channel and relay and isinstance(value, list):
            channel = int(relay) if str(relay).isdigit() else 0
            if not 1 <= channel <= len(value):
                raise ValueError(f'tasmota_relay={relay} names no channel')
            value = value[channel - 1]

        rf_action = config.get('rf_action')
        if rf_action is None:
            return value
        if rf_action == 'toggle':
            return not item()
        if rf_action not in ('true', 'false'):
            raise ValueError(f"action '{rf_action}' of tasmota_rf_details is not 'true', 'false' or 'toggle'")
        return rf_action == 'true'

    def _handle_new_discovered_device(self, tasmota_topic: str):

        self._add_new_device_to_tasmota_devices(tasmota_topic)
        self.tasmota_devices[tasmota_topic]['status'] = 'discovered'
        self._interview_device(tasmota_topic)

    def _add_new_device_to_tasmota_devices(self, tasmota_topic: str):
        self.tasmota_devices[tasmota_topic] = self._get_device_dict_1_template()
        self.tasmota_devices[tasmota_topic].update(self._get_device_dict_2_template())

    def _mark_device_seen(self, tasmota_topic: str) -> None:
        """Record that ``tasmota_topic`` just sent a message and renew its online-timeout."""
        now = self.shtime.now().replace(tzinfo=None)
        self.tasmota_devices[tasmota_topic]['last_seen'] = now
        # one telemetry message may get lost; a device leaving the broker is reported by its LWT
        self.tasmota_devices[tasmota_topic]['online_timeout'] = now + timedelta(seconds=2 * self.telemetry_period + 5)

    def _invalidate_device_items(self, tasmota_topic: str, source: str, on_timeout: bool = False) -> None:
        """
        Mark the items of ``tasmota_topic`` invalid in the database log.

        Items the database plugin does not log have no ``db_mark_invalid`` and are skipped. With
        ``on_timeout``, items whose timeout invalidation is disabled are skipped as well.
        """
        self.db_invalidate_items(
            self.get_item_list(filter_key='topic', filter_value=tasmota_topic),
            source,
            accept=lambda item: (
                not self._is_stateless_item(item) and (not on_timeout or self._invalidates_on_timeout(item))
            ),
        )

    def _invalidates_on_timeout(self, item) -> bool:
        """Whether silence of the device invalidates ``item``: its tasmota_invalidate_on_timeout, else the plugin parameter."""
        configured = self.get_item_config(item).get('invalidate_on_timeout')
        return self.invalidate_on_timeout if configured is None else bool(configured)

    def _is_stateless_item(self, item) -> bool:
        """Whether ``item`` carries no device state: the online flag itself or an event such as a button press."""
        config = self.get_item_config(item)
        return config.get('function') == 'standard' and config.get('attr') in self.STATELESS_ATTRS

    def _set_device_offline(self, tasmota_topic: str):

        self.tasmota_devices[tasmota_topic]['online'] = False
        self._set_item_value(tasmota_topic, 'online', False, 'check_online_status')
        self.logger.info(
            f'{tasmota_topic} is not online any more - online_timeout={self.tasmota_devices[tasmota_topic]["online_timeout"]}, now={self.shtime.now().replace(tzinfo=None)}'
        )

        # reset the device state; zigbee holds the bridge configuration
        for key in ('lights', 'rf', 'sensors', 'relais', 'button'):
            self.tasmota_devices[tasmota_topic][key] = {}

    @staticmethod
    def _rename_discovery_keys(payload: dict) -> dict:

        link = {
            'ip': 'IP',
            'dn': 'DeviceName',
            'fn': 'FriendlyNames',  # list
            'hn': 'HostName',
            'mac': 'MAC',
            'md': 'Module',
            'ty': 'Tuya',
            'if': 'ifan',
            'ofln': 'LWT-offline',
            'onln': 'LWT-online',
            'state': 'StateText',  # [0..3]
            'sw': 'FirmwareVersion',
            't': 'Topic',
            'ft': 'FullTopic',
            'tp': 'Prefix',
            'rl': 'Relays',  # 0: disabled, 1: relay, 2.. future extension (fan, shutter?)
            'swc': 'SwitchMode',
            'swn': 'SwitchName',
            'btn': 'Buttons',
            'so': 'SetOption',  # needed by HA to map Tasmota devices to HA entities and triggers
            'lk': 'ctrgb',
            'lt_st': 'LightSubtype',
            'sho': 'sho',
            'sht': 'sht',
            'ver': 'ProtocolVersion',
        }

        new_payload = {}
        for k_old in payload:
            k_new = link.get(k_old)
            if k_new:
                new_payload[k_new] = payload[k_old]

        return new_payload

    @staticmethod
    def _get_device_dict_1_template():
        return {
            'connected_to_item': False,
            'online': False,
            'status': None,
            # 'connected_items': {},
            'uptime': '-',
        }

    @staticmethod
    def _get_device_dict_2_template():
        return {'lights': {}, 'rf': {}, 'sensors': {}, 'relais': {}, 'button': {}, 'zigbee': {}}

    ############################################################
    #   Zigbee
    ############################################################

    def _poll_zigbee_devices(self, zb_bridge: str = '') -> bool:
        """
        Polls information of all discovered zigbee devices from dedicated Zigbee bridge

        :param zb_bridge:          Zigbee bridge, where all Zigbee Devices shall be polled (equal to tasmota_topic)

        """
        if not zb_bridge:
            zb_bridge = self.get_tasmota_device_w_zigbee()

        if not zb_bridge:
            return False

        result = True
        self.logger.info(f'Polling information of all discovered Zigbee devices for Zigbee-Bridge {zb_bridge}')
        for zb_device in list(self.tasmota_zigbee_devices):
            res = self._poll_zigbee_device(zb_device, zb_bridge)
            self.logger.info(f'poll of {zb_device}: {res}')
            if not res:
                result = False

        return result

    def _poll_zigbee_device(self, zb_device: str, zb_bridge: str = '') -> bool:
        """
        Polls information of zigbee devices from dedicated Zigbee bridge

        :param zb_bridge:          Zigbee bridge, where Zigbee Devices is linked to
        :param zb_device:          Zigbee Device to be polled

        """

        if not zb_bridge:
            zb_bridge = self.get_tasmota_device_w_zigbee()

        if not zb_bridge:
            return False

        self.logger.info(f'_poll_zigbee_device: Polling information from {zb_device} via Zigbee-Bridge {zb_bridge}')
        self.publish_tasmota_topic('cmnd', zb_bridge, 'ZbStatus3', zb_device)
        return True

    def _configure_zigbee_bridge_settings(self, device: str) -> None:
        """
        Configures Zigbee Bridge settings

        :param device:          Zigbee bridge to be set to get MQTT Messages in right format
        """

        self.logger.info(f'_configure_zigbee_bridge_settings: Do settings of ZigbeeBridge {device}')
        bridge_setting_backlog = '; '.join(
            f'{key} {value}' for key, value in self.ZIGBEE_BRIDGE_DEFAULT_OPTIONS.items()
        )
        self.publish_tasmota_topic('cmnd', device, 'Backlog', bridge_setting_backlog)

    def _discover_zigbee_bridge_devices(self, device: str) -> None:
        """
        Discovers all connected Zigbee devices

        :param device:          Zigbee bridge where connected devices shall be discovered (equal to tasmota_topic)
        """

        self.logger.info(
            f'_discover_zigbee_bridge_devices: Discover all connected Zigbee devices for ZigbeeBridge {device}'
        )
        self.publish_tasmota_topic('cmnd', device, 'ZbStatus1', '')

    def _handle_retained_message(self, topic: str, retain: bool) -> None:
        """
        check for retained message and handle it

        :param topic:
        :param retain:
        """

        if bool(retain):
            if topic not in self.topics_of_retained_messages:
                self.topics_of_retained_messages.append(topic)
        else:
            if topic in self.topics_of_retained_messages:
                self.topics_of_retained_messages.remove(topic)

    ############################################################
    #   Plugin Properties
    ############################################################

    @property
    def log_level(self):
        return self.logger.getEffectiveLevel()

    @property
    def retained_msg_count(self):
        return self._broker['retained_messages']

    def get_tasmota_device_list(self):
        return list(self.tasmota_devices.keys())

    def get_tasmota_device_w_zigbee(self) -> str:
        if not self._zigbee_bridge_topic:
            for tasmota_topic, device in list(self.tasmota_devices.items()):
                if device['zigbee']:
                    self._zigbee_bridge_topic = tasmota_topic
                    break
        return self._zigbee_bridge_topic

    def _has_capability(self, func, tasmota_topic: str = ''):
        """
        Checks if any Tasmota device has a certain capability.

        Args:
            tasmota_topic: Optional Tasmota topic to check specifically.

        Returns:
            True if any Tasmota device has Zigbee capabilities, False otherwise.
        """

        if tasmota_topic:
            return bool(self.tasmota_devices.get(tasmota_topic, {}).get(func, False))

        return any(device.get(func, False) for device in list(self.tasmota_devices.values()))

    def has_zigbee(self, tasmota_topic: str = ''):
        return self._has_capability('zigbee', tasmota_topic)

    def has_lights(self, tasmota_topic: str = ''):
        return self._has_capability('lights', tasmota_topic)

    def has_rf(self, tasmota_topic: str = ''):
        return self._has_capability('rf', tasmota_topic)

    def has_relais(self, tasmota_topic: str = ''):
        return self._has_capability('relais', tasmota_topic)

    def has_button(self, tasmota_topic: str = ''):
        return self._has_capability('button', tasmota_topic)

    def _has_sensor(self, sensor: str, tasmota_topic: str = ''):
        """
        Checks if any Tasmota device has a sensor.

        Args:
            tasmota_topic: Optional Tasmota topic to check specifically.

        Returns:
            True if any Tasmota device has a sensor, False otherwise.
        """

        if tasmota_topic:
            return sensor in self.tasmota_devices.get(tasmota_topic, {}).get('sensors', {})

        return any(sensor in device.get('sensors', {}) for device in list(self.tasmota_devices.values()))

    def has_energy_sensor(self, tasmota_topic: str = ''):
        return self._has_sensor('ENERGY', tasmota_topic)

    def has_env_sensor(self, tasmota_topic: str = ''):
        """
        Checks if any Tasmota device has an environmental sensor.

        Args:
            tasmota_topic: Optional Tasmota topic to check specifically.

        Returns:
            True if any Tasmota device has an environmental sensor, False otherwise.
        """

        if tasmota_topic:
            devices = [self.tasmota_devices.get(tasmota_topic, {})]
        else:
            devices = list(self.tasmota_devices.values())

        return any(
            self._env_sensor_type(sensor) in self.ENV_SENSOR
            for device in devices
            for sensor in device.get('sensors', [])
        )

    def has_ds18b20_sensor(self, tasmota_topic: str = ''):
        return self._has_sensor('DS18B20', tasmota_topic)

    def has_am2301_sensor(self, tasmota_topic: str = ''):
        return self._has_sensor('AM2301', tasmota_topic)

    def has_sht3x_sensor(self, tasmota_topic: str = ''):
        return self._has_sensor('SHT3X', tasmota_topic)

    def has_other_sensor(self, tasmota_topic: str = ''):
        """
        Checks if any Tasmota device has sensors other than those defined in self.SENSORS.

        Args:
            tasmota_topic: Optional Tasmota topic to check specifically.

        Returns:
            True if any device has sensors not in self.SENSORS, False otherwise.
        """

        if tasmota_topic:
            devices = [self.tasmota_devices.get(tasmota_topic, {})]
        else:
            devices = list(self.tasmota_devices.values())

        return any(
            self._env_sensor_type(sensor) not in self.SENSORS
            for device in devices
            for sensor in device.get('sensors', [])
        )


##################################################################
#    Utilities
##################################################################


def _254_to_100(value):
    return int(round(value * 100 / 254, 0))


def _254_to_360(value):
    return int(round(value * 360 / 254, 0))


def _100_to_254(value):
    return int(round(value * 254 / 100, 0))


def _360_to_254(value):
    return int(round(value * 254 / 360, 0))


def _kelvin_to_mired(value):
    """Umrechnung der Farbtemperatur von Kelvin auf "mired scale" (Reziproke Megakelvin)"""
    return int(round(1000000 / value, 0))


def _mired_to_kelvin(value):
    """Umrechnung der Farbtemperatur von "mired scale" (Reziproke Megakelvin) auf Kelvin"""
    return int(round(10000 / int(value), 0)) * 100
