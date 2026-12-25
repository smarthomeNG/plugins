#!/usr/bin/env python3
#
#########################################################################
#  Copyright 2017                                          pfischi@gmx.de
#  Erweiterungen: Copyright 2020                    rene.friess@gmail.com
#########################################################################
#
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

import urllib.parse
import json
import requests
import cherrypy
import time
from lib.model.mqttplugin import MqttPlugin, threading
from .webif import NukiWebServiceInterface, WebInterface
from lib.item import Items
from lib.utils import Utils
from lib.module import Modules

nuki_action_items = {}
nuki_event_items = {}
nuki_door_items = {}
nuki_battery_items = {}
paired_nukis = []


class Nuki(MqttPlugin):
    PLUGIN_VERSION = '1.7.2'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh, *args, **kwargs):
        super().__init__()

        global paired_nukis
        global nuki_event_items
        global nuki_action_items
        global nuki_door_items
        global nuki_battery_items

        self._mode = self.get_parameter_value('mode')
        self._base_url = (
            self.get_parameter_value('protocol')
            + '://'
            + self.get_parameter_value('bridge_ip')
            + ':'
            + str(self.get_parameter_value('bridge_port'))
            + '/'
        )
        self._token = self.get_parameter_value('bridge_api_token')
        self._action = ''
        self._noWait = self.get_parameter_value('no_wait')
        self.items = Items.get_instance()

        if not self.init_webinterfaces() or self.mod_http is None:
            self._init_complete = False
            return

        if self._mode != 1:
            self._nuki_lock = threading.Lock()
            self._callback_ip = self.mod_http.get_local_ip_address()  # get_parameter_value('bridge_callback_ip')
            self._callback_port = self.mod_http.get_local_servicesport()  # get_parameter_value('bridge_callback_port')

            if self._callback_ip is None or self._callback_ip in [
                '0.0.0.0',
                '',
            ]:  # 0.0.0.0 or empty means "all network interfaces" or self._callback_ip in ['0.0.0.0', '']:
                self._callback_ip = Utils.get_local_ipv4_address()

                if not self._callback_ip:
                    self.logger.critical(
                        "Plugin '{}': Could not fetch internal ip address. Set it manually!".format(
                            self.get_shortname()
                        )
                    )
                    self.alive = False
                    return
                self.logger.info(
                    "Plugin '{pluginname}': using local ip address {ip}".format(
                        pluginname=self.get_shortname(), ip=self._callback_ip
                    )
                )
            else:
                self.logger.info(
                    "Plugin '{pluginname}': using given ip address {ip}".format(
                        pluginname=self.get_shortname(), ip=self._callback_ip
                    )
                )
            self._callback_url = 'http://{ip}:{port}/nuki_callback/'.format(
                ip=self._callback_ip, port=self._callback_port
            )

        self._lockActions = [
            1,  # unlock
            2,  # lock
            3,  # unlatch
            4,  # lockAndGo
            5,  # lockAndGoWithUnlatch
        ]

        self.init_webinterface()

    def run(self):
        self._clear_callbacks()
        if self._mode != 1:
            self.scheduler_add(
                __name__, self._scheduler_job, prio=3, cron=None, cycle=300, value=None, offset=None, next=None
            )
            self._register_callback()
        if self._mode != 2:
            self.start_subscriptions()
        self.alive = True

    def _scheduler_job(self):
        # will also be executed at start
        if self._mode != 1:
            self._get_paired_nukis()
            self._get_nuki_status_via_list()

    def stop(self):
        self.alive = False
        if self._mode != 2:
            self.stop_subscriptions()

    def parse_item(self, item):
        if self.has_iattr(item.conf, 'nuki_id'):
            self.logger.debug("Plugin '{0}': parse item: {1}".format(self.get_shortname(), item.property.path))
            nuki_id = self.get_iattr_value(item.conf, 'nuki_id')

            if self.has_iattr(item.conf, 'nuki_trigger'):
                nuki_trigger = self.get_iattr_value(item.conf, 'nuki_trigger')
                if nuki_trigger.lower() not in [
                    'state',
                    'mqtt_state',
                    'mqtt_mode',
                    'doorstate',
                    'action',
                    'battery',
                    'mqtt_battery_charge_state',
                    'mqtt_battery_critical',
                    'mqtt_action',
                ]:
                    self.logger.warning(
                        "Plugin '{pluginname}': Item {item} defines an invalid Nuki trigger {trigger}! "
                        "It has to be 'state', 'doorstate', 'battery', 'action', 'mqtt_state', 'mqtt_mode', 'mqtt_battery_charge_state', 'mqtt_battery_critical', or 'mqtt_action'.".format(
                            pluginname=self.get_shortname(), item=item, trigger=nuki_trigger
                        )
                    )
                    return
                if nuki_trigger.lower() in ['state', 'mqtt_state']:
                    nuki_event_items[item] = str(nuki_id)
                elif nuki_trigger.lower() in ['doorstate', 'mqtt_mode']:
                    nuki_door_items[item] = str(nuki_id)
                elif nuki_trigger.lower() in ['action', 'mqtt_action']:
                    nuki_action_items[item] = str(nuki_id)
                else:
                    nuki_battery_items[item] = str(nuki_id)

                if 'mqtt' in nuki_trigger.lower() and 'action' not in nuki_trigger.lower() and self._mode != 2:
                    bool_values = None
                    payload_type = item.property.type
                    callback = self.on_change
                    subscription_suffix = ''
                    if nuki_trigger.lower() == 'mqtt_state':
                        subscription_suffix = 'state'
                    elif nuki_trigger.lower() == 'mqtt_mode':
                        subscription_suffix = 'mode'
                    elif nuki_trigger.lower() == 'mqtt_battery_charge_state':
                        subscription_suffix = 'batteryChargeState'
                    elif nuki_trigger.lower() == 'mqtt_battery_critical':
                        subscription_suffix = 'batteryCritical'
                    self.logger.debug(
                        "Plugin '%s': Adding subscription %s"
                        % (self.get_shortname(), 'nuki/%s/%s' % (nuki_id, subscription_suffix))
                    )
                    self.add_subscription(
                        'nuki/%s/%s' % (nuki_id, subscription_suffix),
                        payload_type,
                        item=item,
                        bool_values=bool_values,
                        callback=callback,
                    )
                if hasattr(self, 'add_item'):
                    self.add_item(item)
            else:
                self.logger.warning(
                    "Plugin '{pluginname}': Item {item} defines a Nuki ID but no Nuki trigger! "
                    'This item has no effect.'.format(pluginname=self.get_shortname(), item=item.property.path)
                )
                return
            return self.update_item

    def unparse_item(self, item):
        """Remove Nuki bookkeeping for an unregistered item."""
        for items in (nuki_event_items, nuki_door_items, nuki_battery_items, nuki_action_items):
            items.pop(item, None)
        with self._subscribed_topics_lock:
            for topic, subscriptions in list(self._subscribed_topics.items()):
                subscription = subscriptions.pop(item.property.path, None)
                if subscription is None:
                    continue
                if self._subscriptions_started:
                    if self.mod_mqtt is None:
                        self.logger.error(
                            "Plugin '%s': Cannot unsubscribe from MQTT topic '%s': MQTT module is unavailable",
                            self.get_shortname(),
                            topic,
                        )
                    else:
                        self.mod_mqtt.unsubscribe_topic(
                            self.get_shortname() + '-' + str(subscription['current']), topic
                        )
                if not subscriptions:
                    del self._subscribed_topics[topic]
        super().unparse_item(item)

    def parse_logic(self, logic):
        pass

    def update_item(self, item, caller=None, source=None, dest=None):
        if caller != 'plugin':
            if item in nuki_action_items:
                if 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower() and self._mode != 1:
                    action = item()
                    if action not in self._lockActions:
                        self.logger.warning(
                            "Plugin '{pluginname}': action {action} not in list of possible actions.".format(
                                pluginname=self.get_shortname(), action=action
                            )
                        )
                        return
                    self.logger.debug(
                        "Plugin '{pluginname}': _api_call from update_item.".format(pluginname=self.get_shortname())
                    )
                    response = self._api_call(
                        self._base_url,
                        nuki_id=nuki_action_items[item],
                        endpoint='lockAction',
                        action=action,
                        token=self._token,
                        no_wait=self._noWait,
                    )
                    if response is not None:
                        if response['success']:
                            # self._get_nuki_status()
                            self.logger.debug(
                                "Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path)
                            )
                            # immediately update lock state via list, to e.g. the status information that lock is locking
                        self._get_nuki_status_via_list()
                    else:
                        self.logger.error("Plugin '{}': no response.".format(self.get_shortname()))
                if self._mode != 2:
                    action = item()
                    suffix = 'lockAction'
                    self.publish_topic('nuki/%s/%s' % (nuki_action_items[item], suffix), action)

    def on_change(self, topic, payload, qos=None, retain=None):
        """
        Custom callback method for MQTT changes in items

        :param topic: MQTT topic taken from item, e.g. 'mower/status'
        :param payload: Payload received via MQTT
        """
        self.logger.debug(
            'Plugin \'%s\': on_change: called with topic "%s" and payload "%s"', self.get_shortname(), topic, payload
        )
        if payload is not None:
            for item, nuki_id in self.get_door_items().items():
                if self.get_iattr_value(item.conf, 'nuki_trigger') == 'mqtt_mode' and topic == 'nuki/%s/mode' % nuki_id:
                    item(payload)
            for item, nuki_id in self.get_event_items().items():
                if (
                    self.get_iattr_value(item.conf, 'nuki_trigger') == 'mqtt_state'
                    and topic == 'nuki/%s/state' % nuki_id
                ):
                    item(payload)
            for item, nuki_id in self.get_battery_items().items():
                if (
                    self.get_iattr_value(item.conf, 'nuki_trigger') == 'mqtt_battery_critical'
                    and topic == 'nuki/%s/batteryCritical' % nuki_id
                ):
                    self.logger.debug(
                        "Plugin '%s': Setting battery critical via mqtt %s", self.get_shortname(), payload
                    )
                    item(payload)
                elif (
                    self.get_iattr_value(item.conf, 'nuki_trigger') == 'mqtt_battery_charge_state'
                    and topic == 'nuki/%s/batteryChargeState' % nuki_id
                ):
                    self.logger.debug(
                        "Plugin '%s': Setting battery charge state via mqtt %s", self.get_shortname(), payload
                    )
                    item(payload)

    def update_lock_state_via_list(self, nuki_id, nuki_data):
        if self._mode != 1:
            if 'lastKnownState' not in nuki_data:
                self.logger.warning("Plugin '%s': No lastKnownState for Nuki ID %s", self.get_shortname(), nuki_id)
                return

            nuki_battery = None
            nuki_state = None
            nuki_doorstate = None

            lock_state = nuki_data['lastKnownState']

            if 'state' in lock_state:
                nuki_state = lock_state['state']
            if 'doorsensorState' in lock_state:
                nuki_doorstate = lock_state['doorsensorState']
            if 'batteryCritical' in lock_state:
                nuki_battery = 0 if not lock_state['batteryCritical'] else 1

            for item, key in nuki_event_items.items():
                if key == str(nuki_id) and 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower():
                    self.logger.debug("Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path))
                    item(nuki_state, 'NUKI')
            for item, key in nuki_door_items.items():
                if key == str(nuki_id) and 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower():
                    self.logger.debug("Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path))
                    item(nuki_doorstate, 'NUKI')
            for item, key in nuki_battery_items.items():
                if key == str(nuki_id) and 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower():
                    self.logger.debug("Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path))
                    item(nuki_battery, 'NUKI')

    def update_lock_state(self, nuki_id, lock_state):
        if self._mode != 1:
            nuki_battery = None
            nuki_state = None
            nuki_doorstate = None

            if 'state' in lock_state:
                nuki_state = lock_state['state']
            if 'doorsensorState' in lock_state:
                nuki_doorstate = lock_state['doorsensorState']
            if 'batteryCritical' in lock_state:
                nuki_battery = 0 if not lock_state['batteryCritical'] else 1

            for item, key in nuki_event_items.items():
                if str(key) == str(nuki_id) and 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower():
                    self.logger.debug("Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path))
                    item(nuki_state, 'NUKI')
            for item, key in nuki_door_items.items():
                if str(key) == str(nuki_id) and 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower():
                    self.logger.debug("Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path))
                    item(nuki_doorstate, 'NUKI')
            for item, key in nuki_battery_items.items():
                if str(key) == str(nuki_id) and 'mqtt' not in self.get_iattr_value(item.conf, 'nuki_trigger').lower():
                    self.logger.debug("Plugin '{0}': update item: {1}".format(self.get_shortname(), item.property.path))
                    item(nuki_battery, 'NUKI')

    def get_paired_nukis(self):
        return paired_nukis

    def _get_paired_nukis(self):
        # reset list of nukis
        del paired_nukis[:]
        response = self._api_call(self._base_url, endpoint='list', token=self._token)
        if response is None:
            return
        for nuki in response:
            paired_nukis.append(nuki['nukiId'])
            self.logger.debug(
                "Plugin '{pluginname}': Paired Nuki Lock found: {name} - {id}".format(
                    pluginname=self.get_shortname(), name=nuki['name'], id=nuki['nukiId']
                )
            )
            self.logger.debug("Plugin '%s': %s", self.get_shortname(), paired_nukis)

    def _clear_callbacks(self):
        callbacks = self._api_call(self._base_url, endpoint='callback/list', token=self._token)
        if callbacks is not None:
            for c in callbacks['callbacks']:
                response = self._api_call(self._base_url, endpoint='callback/remove', token=self._token, id=c['id'])
                if response is None:
                    self.logger.warning(
                        "Plugin '%s': No response while removing callback %s", self.get_shortname(), c['id']
                    )
                    return
                if response['success']:
                    self.logger.debug(
                        "Plugin '{pluginname}': Callback with id {id} removed.".format(
                            pluginname=self.get_shortname(), id=c['id']
                        )
                    )
                    return
                self.logger.debug(
                    "Plugin '{pluginname}': Could not remove callback with id {id}: {message}".format(
                        pluginname=self.get_shortname(), id=c['id'], message=c['message']
                    )
                )

    def _register_callback(self):
        if self._mode != 1:
            found = False
            # Setting up the callback URL
            if self._callback_ip != '':
                callbacks = self._api_call(self._base_url, endpoint='callback/list', token=self._token)
                if callbacks is not None:
                    for c in callbacks['callbacks']:
                        if c['url'] == self._callback_url:
                            found = True
                    if not found:
                        response = self._api_call(
                            self._base_url, endpoint='callback/add', token=self._token, callback_url=self._callback_url
                        )
                        if response is None:
                            self.logger.warning(
                                "Plugin '%s': No response while registering callback; "
                                'automatic status updates may be unavailable.',
                                self.get_shortname(),
                            )
                            return
                        if not response['success']:
                            self.logger.warning(
                                "Plugin '{pluginname}': Error establishing the callback url: {message}".format(
                                    pluginname=self.get_shortname(), message=response['message']
                                )
                            )
                        else:
                            self.logger.info("Plugin '{}': Callback URL registered.".format(self.get_shortname()))
                    else:
                        self.logger.info("Plugin '{}': Callback URL already registered".format(self.get_shortname()))
            else:
                self.logger.warning(
                    "Plugin '{}': No callback ip set. Automatic Nuki lock status updates not available.".format(
                        self.get_shortname()
                    )
                )

    def _get_nuki_status_via_list(self):
        self.logger.info("Plugin '{}': Getting Nuki status ...".format(self.get_shortname()))
        if self._mode != 1:
            response = self._api_call(self._base_url, endpoint='list', token=self._token, no_wait=self._noWait)

            if response is None:
                self.logger.info("Plugin '{}': Getting Nuki status ... Response is None.".format(self.get_shortname()))
                return
            for nuki_id in paired_nukis:
                for nuki_data in response:
                    if str(nuki_data['nukiId']) == str(nuki_id):
                        self.update_lock_state_via_list(nuki_id, nuki_data)

    def _get_nuki_status(self):
        if self._mode != 1:
            self.logger.info("Plugin '{}': Getting Nuki status ...".format(self.get_shortname()))
            for nuki_id in paired_nukis:
                response = self._api_call(
                    self._base_url, endpoint='lockState', nuki_id=nuki_id, token=self._token, no_wait=self._noWait
                )
                if response is None:
                    self.logger.info(
                        "Plugin '{}': Getting Nuki status ... Response is None.".format(self.get_shortname())
                    )
                    return
                self.update_lock_state(nuki_id, response)

    def _api_call(
        self, base_url, endpoint=None, nuki_id=None, token=None, action=None, no_wait=None, callback_url=None, id=None
    ):
        if self._mode != 1:
            while self._nuki_lock.locked():
                time.sleep(0.1)
                self.logger.debug("Plugin '{}': Waiting for lock to release...".format(self.get_shortname()))
            self._nuki_lock.acquire()
            self.logger.debug("Plugin '{}': Lock set.".format(self.get_shortname()))
            try:
                payload = {}
                if nuki_id is not None:
                    payload['nukiID'] = nuki_id
                if token is not None:
                    payload['token'] = token
                if action is not None:
                    payload['action'] = action
                if no_wait is not None:
                    payload['noWait'] = int(no_wait)
                    self.logger.debug("Plugin '{}': noWait is {}".format(self.get_shortname(), int(no_wait)))
                if callback_url is not None:
                    payload['url'] = callback_url
                if id is not None:
                    payload['id'] = id
                url = urllib.parse.urljoin(base_url, endpoint)
                self.logger.debug(
                    "Plugin '{}': starting API Call to Nuki Bridge at {} with payload {}.".format(
                        self.get_shortname(), url, payload
                    )
                )
                response = requests.get(url=urllib.parse.urljoin(base_url, endpoint), params=payload, timeout=120)
                self.logger.debug(
                    "Plugin '{}': finishing API Call to Nuki Bridge at {}.".format(self.get_shortname(), url)
                )
                self.logger.debug(
                    "Plugin '{}': response.raise_for_status: {}".format(
                        self.get_shortname(), response.raise_for_status()
                    )
                )
                return json.loads(response.text)
            except Exception as ex:
                self.logger.error("Plugin '%s': %s", self.get_shortname(), ex)
            finally:
                self._nuki_lock.release()
                self.logger.debug("Plugin '{}': Lock removed.".format(self.get_shortname()))

    def get_event_items(self):
        return nuki_event_items

    def get_door_items(self):
        return nuki_door_items

    def get_battery_items(self):
        return nuki_battery_items

    def get_action_items(self):
        return nuki_action_items

    def get_callback_ip(self):
        return self._callback_ip

    def get_callback_port(self):
        return self._callback_port

    def get_callback_url(self):
        return self._callback_url

    def init_webinterfaces(self):
        """ "
        Initialize the web interface for this plugin

        This method is only needed if the plugin is implementing a web interface
        """
        modules = Modules.get_instance()
        self.mod_http = modules.get_module('http') if modules is not None else None
        if self.mod_http is None:
            self.logger.error(
                "Plugin '{}': Not initializing the web interface. If not already done so, please configure "
                'http module in etc/module.yaml.'.format(self.get_fullname())
            )
            return False

        webif_dir = self.path_join(self.get_plugin_dir(), 'webif')
        config = {
            '/': {'tools.staticdir.root': webif_dir},
            '/static': {'tools.staticdir.on': True, 'tools.staticdir.dir': 'static'},
        }

        config_callback_ws = {'/': {}}

        # Register the web interface as a cherrypy app
        self.mod_http.register_webif(
            WebInterface(webif_dir, self),
            self.get_shortname(),
            config,
            self.get_classname(),
            self.get_instance_name(),
            description='Nuki Web Interface',
        )
        if self._mode != 1:
            # Register the callback interface as a cherrypy app
            self.mod_http.register_service(
                NukiWebServiceInterface(webif_dir, self),
                self.get_shortname(),
                config_callback_ws,
                self.get_classname(),
                self.get_instance_name(),
                description='',
                servicename='nuki_callback',
                use_global_basic_auth=False,
            )

        return True
