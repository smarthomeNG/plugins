#!/usr/bin/env python3
# -*- coding: utf8 -*-
#########################################################################
# Copyright 2017        René Frieß                  rene.friess@gmail.com
#########################################################################
#  REST plugin for SmartHomeNG
#
#  This plugin is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This plugin is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this plugin. If not, see <http://www.gnu.org/licenses/>.
#########################################################################

import logging
import datetime
from collections import OrderedDict
import collections
import json
import html
import cherrypy

from lib.model.smartplugin import SmartPlugin
from lib.item import Items
from lib.module import Modules
from .webif import WebInterface


class WebServices(SmartPlugin):
    PLUGIN_VERSION = '2.1.0'
    ALLOW_MULTIINSTANCE = False
    ALLOWED_FOO_PATHS = ['env.location.moonrise', 'env.location.moonset', 'env.location.sunrise', 'env.location.sunset']

    def __init__(self, sh, *args, **kwargs):
        self.logger.debug("Plugin '%s': '__init__'", self.get_fullname())

        # Call init code of parent class (SmartPlugin or MqttPlugin)
        super().__init__()

        self._use_service_auth = self.get_parameter_value('use_service_auth')
        self._mode = self.get_parameter_value('mode')
        self._readonly = self.get_parameter_value('readonly')
        items = Items.get_instance()
        if items is None:
            self.logger.error(
                "Plugin '%s': Cannot initialize webservices: item manager is not available", self.get_fullname()
            )
            self._init_complete = False
            return
        self.items = items

        if not self.init_webinterfaces():
            self._init_complete = False

    def get_mode(self):
        return self._mode

    def is_readonly(self):
        """Return whether the interfaces refuse to change item values."""
        return self._readonly

    def _get_item_sets(self):
        """Return the items belonging to each configured webservice set."""
        item_sets = {}
        for item in self.items.return_items():
            if not self.has_iattr(item.conf, 'webservices_set'):
                continue
            names = self.get_iattr_value(item.conf, 'webservices_set')
            for name in names if isinstance(names, list) else [names]:
                if isinstance(name, str) and name:
                    item_sets.setdefault(name, []).append(item)
                else:
                    self.logger.warning(
                        "Plugin '%s': Ignoring invalid webservices_set value %r on %s", self.get_fullname(), name, item
                    )
        return item_sets

    def init_webinterfaces(self):
        modules = Modules.get_instance()
        self.mod_http = modules.get_module('http') if modules is not None else None
        if self.mod_http is None:
            self.logger.error("Plugin '%s': Not initializing the web interface", self.get_fullname())
            return False

        webif_dir = self.path_join(self.get_plugin_dir(), 'webif')
        config = {
            '/': {'tools.staticdir.root': webif_dir},
            '/static': {'tools.staticdir.on': True, 'tools.staticdir.dir': 'static'},
        }
        config_callback_rest = {'/': {}}
        config_callback_ws = {'/': {}}

        # Register the REST interface as a cherrypy app
        self.mod_http.register_service(
            RESTWebServicesInterface(webif_dir, self),
            self.get_shortname(),
            config_callback_rest,
            self.get_classname(),
            self.get_instance_name(),
            description='WebService Plugin für SmartHomeNG (REST)',
            servicename='rest',
            use_global_basic_auth=self._use_service_auth,
        )

        # Register the simple WebService interface as a cherrypy app
        self.mod_http.register_service(
            SimpleWebServiceInterface(webif_dir, self),
            self.get_shortname(),
            config_callback_ws,
            self.get_classname(),
            self.get_instance_name(),
            description='Webservice-Plugin für SmartHomeNG (simple)',
            servicename='ws',
            use_global_basic_auth=self._use_service_auth,
        )

        # Register the web overview of the webservices interfaces as a cherrypy app
        self.mod_http.register_webif(
            WebInterface(webif_dir, self),
            self.get_shortname(),
            config,
            self.get_classname(),
            self.get_instance_name(),
            description='Webservice-Plugin für SmartHomeNG (Frontend)',
        )

        return True

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.debug("Plugin '%s': run method called", self.get_fullname())
        self.alive = True

    def stop(self):
        """
        Stop method for the plugin
        """
        self.logger.debug("Plugin '%s': stop method called", self.get_fullname())
        self.alive = False


class WebServiceInterface:
    def __init__(self, webif_dir, plugin):
        self.webif_dir = webif_dir
        self.logger = logging.getLogger(__name__)
        self.plugin = plugin

    def check_set(self, set_id, item_sets):
        if isinstance(item_sets, list):
            if set_id in item_sets:
                return True
            else:
                return False
        else:
            if set_id == item_sets:
                return True
            else:
                return False

    def item_url(self, service, item):
        """
        Return the url under which a service delivers an item

        :param service: name of the service, 'rest' or 'ws'
        :param item: item to build the url for
        :return: url on the port of the webservices
        """
        ip = self.plugin.mod_http.get_local_ip_address()
        port = self.plugin.mod_http.get_local_servicesport()
        return f'http://{ip}:{port}/{service}/items/{item._path}'

    def write_item(self, item, value):
        """
        Write a value to an item, with the plugin as caller and the address of the client as source

        :param item: item to write to
        :param value: new value
        """
        item(value, self.plugin.get_fullname(), source=cherrypy.request.remote.ip)

    def refuse_write(self, item_path):
        """
        Set the http status for a write access in readonly mode and return the error object

        :param item_path: path of the item that should have been written
        :return: error object for the client
        """
        cherrypy.response.status = 403
        return {'Error': f'Item with item path {item_path} not changed, the Webservice plugin is configured readonly.'}

    def assemble_itemset(self, service, set_id, mode=None):
        """
        Collect the data of all items of a set

        :param service: name of the service, 'rest' or 'ws', used for the urls of the items
        :param set_id: name of the set
        :param mode: 'val' for values only, 'flat' for values only with underscores instead of dots in the keys,
            'full' for all data, None to follow the item attribute webservices_data
        :return: dict with the item data, sorted by item path
        """
        items = {}
        for item in sorted(self.plugin.items.return_items(), key=lambda k: str.lower(k['_path'])):
            if not self.plugin.has_iattr(item.conf, 'webservices_set'):
                continue
            if not self.check_set(set_id, self.plugin.get_iattr_value(item.conf, 'webservices_set')):
                continue
            only_value = mode in ('val', 'flat') or (
                mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
            )
            item_data = self.assemble_item_data(item, 'val' if only_value else 'full')
            if item_data is None:
                continue
            key = item._path.replace('.', '_') if mode == 'flat' else item._path
            if key in items:
                self.logger.warning(
                    f"Plugin '{self.plugin.get_fullname()}': Item {item._path} left out of set {set_id}, "
                    f'another item already uses the key {key}'
                )
                continue
            if only_value:
                items[key] = item_data['value']
            else:
                item_data['url'] = self.item_url(service, item)
                items[key] = item_data
        return items

    def assemble_item_data(self, item, webservices_data='full'):
        if item is not None:
            if item.type() in ['str', 'bool', 'num'] or (
                item.type() in ['foo'] and item._path in self.plugin.ALLOWED_FOO_PATHS
            ):
                value = item._value
                if item.type() in ['foo'] and item._path in self.plugin.ALLOWED_FOO_PATHS:
                    if isinstance(value, datetime.datetime):
                        value = str(value)
                if webservices_data == 'full':
                    prev_value = item.prev_value()

                    if isinstance(prev_value, datetime.datetime):
                        prev_value = str(prev_value)

                    cycle = ''
                    crontab = ''
                    for entry in self.plugin.get_sh().scheduler._scheduler:
                        if entry == item._path:
                            if self.plugin.get_sh().scheduler._scheduler[entry]['cycle']:
                                cycle = self.plugin.get_sh().scheduler._scheduler[entry]['cycle']
                            if self.plugin.get_sh().scheduler._scheduler[entry]['cron']:
                                crontab = str(self.plugin.get_sh().scheduler._scheduler[entry]['cron'])
                            break

                    changed_by = item.changed_by()
                    if changed_by[-5:] == ':None':
                        changed_by = changed_by[:-5]

                    item_conf_sorted = collections.OrderedDict(sorted(item.conf.items(), key=lambda t: str.lower(t[0])))

                    if item.prev_age() < 0:
                        prev_age = ''
                    else:
                        prev_age = item.prev_age()

                    logics = []
                    for trigger in item.get_logic_triggers():
                        logics.append(format(trigger))
                    triggers = []
                    for trigger in item.get_method_triggers():
                        trig = format(trigger)
                        trig = trig[1 : len(trig) - 27]
                        triggers.append(format(trig.replace('<', '')))

                    data_dict = {
                        'path': item._path,
                        'name': item._name,
                        'type': item.type(),
                        'value': value,
                        'age': item.property.last_change_age,
                        'last_update': str(item.last_update()),
                        'last_change': str(item.last_change()),
                        'changed_by': changed_by,
                        'previous_value': prev_value,
                        'previous_age': prev_age,
                        'previous_change': str(item.prev_change()),
                        'enforce_updates': str(item._enforce_updates),
                        'cache': str(item._cache),
                        'eval': str(item._eval),
                        'eval_trigger': str(item._eval_trigger),
                        'cycle': str(cycle),
                        'crontab': str(crontab),
                        'autotimer_value': str(item._autotimer_value),
                        'autotimer_time': str(item._autotimer_time),
                        'threshold': str(item._threshold),
                        'config': item_conf_sorted,
                        'logics': logics,
                        'triggers': triggers,
                    }
                    return data_dict
                elif webservices_data == 'val':
                    return {'path': item._path, 'value': value}
            else:
                return None


class SimpleWebServiceInterface(WebServiceInterface):
    @cherrypy.expose
    @cherrypy.tools.json_in()
    @cherrypy.tools.json_out()
    def itemset(self, set_id=None, mode=None):
        """
        REST function for items
        """
        if set_id is not None:
            self.logger.debug("Plugin '%s': %s", self.plugin.get_fullname(), cherrypy.request.method)
            if cherrypy.request.method not in 'GET':
                return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

            elif cherrypy.request.method == 'GET':
                return self.assemble_itemset('ws', set_id, mode)
        else:
            return {'Error': 'No set-ID for item set is given.'}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def items(self, item_path=None, value=None, mode=None):
        """
        Simple WS functions for item
        """
        if item_path is None:
            self.logger.debug("Plugin '%s': %s", self.plugin.get_fullname(), cherrypy.request.method)
            if cherrypy.request.method not in 'GET':
                return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

            elif cherrypy.request.method == 'GET':
                items_sorted = sorted(
                    self.plugin.items.return_items(), key=lambda k: str.lower(k['_path']), reverse=False
                )
                items = {}
                for item in items_sorted:
                    if self.plugin.get_mode() == 'all' or self.plugin.has_iattr(item.conf, 'webservices_set'):
                        final_mode = 'full'
                        if (
                            mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
                        ) or mode == 'val':
                            final_mode = 'val'
                        item_data = self.assemble_item_data(item, final_mode)
                        if item_data is not None:
                            if final_mode != 'val':
                                item_data['url'] = self.item_url('ws', item)
                            items[item_data['path']] = item_data
                return items
        else:
            item = self.plugin.items.return_item(item_path)
            if item is None:
                return {'Error': 'No item with item path %s found.' % item_path}

            if self.plugin.get_mode() == 'all' or self.plugin.has_iattr(item.conf, 'webservices_set'):
                if item.type() in ['str', 'bool', 'num'] or (
                    item.type() in ['foo'] and item._path in self.plugin.ALLOWED_FOO_PATHS
                ):
                    if value is not None and self.plugin.is_readonly():
                        return self.refuse_write(item_path)
                    elif value is not None and item.type() in ['str', 'bool', 'num']:
                        self.write_item(item, value)
                        return {'Success': 'Item with item path %s set to %s.' % (item_path, value)}
                    else:
                        final_mode = 'full'
                        if (
                            mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
                        ) or mode == 'val':
                            final_mode = 'val'
                        item_data = self.assemble_item_data(item, final_mode)
                        if item_data is not None:
                            return item_data
                else:
                    return {
                        'Error': 'Item with path %s is type %s, only str, num, bool and foo item types (of special system items) are supported.'
                        % (item_path, item.type())
                    }
            else:
                return {'Error': 'Item with path %s not allowed for access via Webservice plugin.' % item_path}


class RESTWebServicesInterface(WebServiceInterface):
    @cherrypy.expose
    @cherrypy.tools.json_out()
    def itemsets(self):
        """Return the names of configured webservice item sets."""
        if cherrypy.request.method != 'GET':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}
        return sorted(self.plugin._get_item_sets(), key=str.casefold)

    @cherrypy.expose
    @cherrypy.tools.json_in()
    @cherrypy.tools.json_out()
    def itemset(self, set_id=None, mode=None):
        """
        REST function for items
        """
        if set_id is not None:
            self.logger.debug("Plugin '%s': %s", self.plugin.get_fullname(), cherrypy.request.method)
            if cherrypy.request.method not in 'GET':
                return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

            elif cherrypy.request.method == 'GET':
                return self.assemble_itemset('rest', set_id, mode)
        else:
            return {'Error': 'No set-ID for item set is given.'}

    @cherrypy.expose
    @cherrypy.tools.json_in()
    @cherrypy.tools.json_out()
    def items(self, item_path=None, mode=None):
        """
        REST function for items
        """
        if item_path is None:
            self.logger.debug("Plugin '%s': %s", self.plugin.get_fullname(), cherrypy.request.method)
            if cherrypy.request.method not in 'GET':
                return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

            elif cherrypy.request.method == 'GET':
                items_sorted = sorted(
                    self.plugin.items.return_items(), key=lambda k: str.lower(k['_path']), reverse=False
                )
                items = {}
                for item in items_sorted:
                    if self.plugin.get_mode() == 'all' or self.plugin.has_iattr(item.conf, 'webservices_set'):
                        final_mode = 'full'
                        if (
                            mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
                        ) or mode == 'val':
                            final_mode = 'val'
                        item_data = self.assemble_item_data(item, final_mode)
                        if item_data is not None:
                            if final_mode != 'val':
                                item_data['url'] = self.item_url('rest', item)
                            items[item_data['path']] = item_data
                return items
        else:
            item = self.plugin.items.return_item(item_path)

            if item is None:
                return {'Error': 'No item with item path %s found.' % item_path}

            if self.plugin.get_mode() == 'all' or self.plugin.has_iattr(item.conf, 'webservices_set'):
                if cherrypy.request.method == 'PUT' or cherrypy.request.method == 'POST':
                    if self.plugin.is_readonly():
                        return self.refuse_write(item_path)
                    data = cherrypy.request.json
                    self.logger.debug("Plugin '%s': %s", self.plugin.get_fullname(), data)
                    if 'num' in item.type():
                        if self.plugin.is_int(data) or self.plugin.is_float(data):
                            self.write_item(item, data)
                            self.logger.debug(
                                "Plugin '%s': Item with item path %s set to %s.",
                                self.plugin.get_fullname(),
                                item_path,
                                data,
                            )
                        else:
                            return {'Error': 'Item with item path %s is type num, value is %s.' % (item_path, data)}
                    elif 'bool' in item.type():
                        if self.plugin.is_int(data):
                            if data == 0 or data == 1:
                                self.write_item(item, data)
                                self.logger.debug(
                                    "Plugin '%s': Item with item path %s set to %s.",
                                    self.plugin.get_fullname(),
                                    item_path,
                                    data,
                                )
                            else:
                                return {
                                    'Error': 'Item with item path %s is type bool, only 0 and 1 are accepted as integers, '
                                    'value is %s.' % (item_path, data)
                                }
                        else:
                            try:
                                data = self.plugin.to_bool(data)
                                self.write_item(item, data)
                                self.logger.debug(
                                    "Plugin '%s': Item with item path %s set to %s.",
                                    self.plugin.get_fullname(),
                                    item_path,
                                    data,
                                )
                            except Exception:
                                return {
                                    'Error': 'Item with item path %s is type bool, value is %s.' % (item_path, data)
                                }
                    elif 'str' in item.type():
                        self.write_item(item, data)
                        self.logger.debug(
                            "Plugin '%s': Item with item path %s set to %s.",
                            self.plugin.get_fullname(),
                            item_path,
                            data,
                        )
                    else:
                        return {
                            'Error': 'Only str, num and bool items are supported by the REST PUT interface. Item with item path %s is %s'
                            % (item_path, item.type())
                        }

                elif cherrypy.request.method == 'GET':
                    final_mode = 'full'
                    if (
                        mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
                    ) or mode == 'val':
                        final_mode = 'val'
                    item_data = self.assemble_item_data(item, final_mode)
                    if item_data is not None:
                        if final_mode != 'val':
                            item_data['url'] = self.item_url('rest', item)
                        return item_data
                    else:
                        return {
                            'Error': 'Item with path %s is type %s, only str, num, bool and foo item types (of special system items) are supported.'
                            % (item_path, item.type())
                        }
            else:
                return {'Error': 'Item with path %s not allowed for access via Webservice plugin.' % item_path}
