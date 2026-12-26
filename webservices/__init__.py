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
import os
from collections import OrderedDict
import collections
import json
import html
from typing import NotRequired, TypedDict
import cherrypy

from bin.shngversion import get_shng_version
from lib.logic import Logics
from lib.model.smartplugin import SmartPlugin
from lib.item import Items
from lib.module import Modules
from lib.plugin import Plugins
from lib.scheduler import Scheduler
from .webif import WebInterface


_ROTATED_LOG_FORMATS = (
    '%Y',
    '%Y-%m',
    '%Y-%m-%d',
    '%Y-%m-%d-%H',
    '%Y-%m-%d-%H.%M',
    '%Y-%m-%d-%H.%M.%S',
    '%Y-%m-%d_%H',
    '%Y-%m-%d_%H-%M',
    '%Y-%m-%d_%H-%M-%S',
)


class _SchedulerChangeArguments(TypedDict):
    active: bool
    cycle: NotRequired[dict[object, object]]
    cron: NotRequired[dict[object, object]]


def _is_rotated_log_name(name):
    """Return whether a filename has a SmartHomeNG date-based rotation suffix."""
    if not name.endswith('.log'):
        return False

    stem, _extension = os.path.splitext(name)
    if '.' not in stem:
        return False
    for split_at in range(stem.rfind('.'), 0, -1):
        log_name, timestamp = stem[:split_at], stem[split_at + 1 :]
        if not log_name:
            continue
        for date_format in _ROTATED_LOG_FORMATS:
            try:
                datetime.datetime.strptime(timestamp, date_format)
                return True
            except ValueError:
                continue
    return False


def _get_active_log_paths():
    """Return the resolved paths of log files currently open by logging handlers."""
    loggers: list[logging.Logger] = [logging.root]
    loggers.extend(logger for logger in logging.root.manager.loggerDict.values() if isinstance(logger, logging.Logger))
    return {
        os.path.normcase(os.path.realpath(path))
        for logger in loggers
        for handler in logger.handlers
        if isinstance(path := getattr(handler, 'baseFilename', None), str)
    }


def _delete_rotated_log_files(log_dir, active_log_paths):
    """Delete only dated log files in ``log_dir`` that are not currently active."""
    resolved_dir = os.path.realpath(log_dir)
    active_paths = {os.path.normcase(os.path.realpath(path)) for path in active_log_paths}
    deleted = []

    with os.scandir(resolved_dir) as entries:
        for entry in entries:
            if not _is_rotated_log_name(entry.name) or not entry.is_file(follow_symlinks=False):
                continue

            path = os.path.realpath(entry.path)
            if (
                os.path.normcase(os.path.dirname(path)) != os.path.normcase(resolved_dir)
                or os.path.normcase(path) in active_paths
            ):
                continue

            os.remove(path)
            deleted.append(entry.name)

    return sorted(deleted)


class WebServices(SmartPlugin):
    PLUGIN_VERSION = '1.7.0'
    ALLOW_MULTIINSTANCE = False
    ALLOWED_FOO_PATHS = ['env.location.moonrise', 'env.location.moonset', 'env.location.sunrise', 'env.location.sunset']

    def __init__(self, sh, *args, **kwargs):
        self.logger.debug("Plugin '{}': '__init__'".format(self.get_fullname()))

        # Call init code of parent class (SmartPlugin or MqttPlugin)
        super().__init__()

        self._use_service_auth = self.get_parameter_value('use_service_auth')
        self._mode = self.get_parameter_value('mode')
        items = Items.get_instance()
        if items is None:
            self.logger.error('Cannot initialize webservices: item manager is not available')
            self._init_complete = False
            return
        self.items = items

        if not self.init_webinterfaces():
            self._init_complete = False

    def get_mode(self):
        return self._mode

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
                    self.logger.warning('Ignoring invalid webservices_set value %r on %s', name, item)
        return item_sets

    def init_webinterfaces(self):
        modules = Modules.get_instance()
        self.mod_http = modules.get_module('http') if modules is not None else None
        if self.mod_http is None:
            self.logger.error("Plugin '{}': Not initializing the web interface".format(self.get_fullname()))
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
        self.logger.debug("Plugin '{}': run method called".format(self.get_fullname()))
        self.alive = True

    def stop(self):
        """
        Stop method for the plugin
        """
        self.logger.debug("Plugin '{}': stop method called".format(self.get_fullname()))
        self.alive = False


class WebServiceInterface:
    exposed = True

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
            self.logger.debug(cherrypy.request.method)
            if cherrypy.request.method not in 'GET':
                return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

            elif cherrypy.request.method == 'GET':
                items_sorted = sorted(
                    self.plugin.items.return_items(), key=lambda k: str.lower(k['_path']), reverse=False
                )
                items = {}
                for item in items_sorted:
                    if self.plugin.has_iattr(item.conf, 'webservices_set'):
                        if self.check_set(set_id, self.plugin.get_iattr_value(item.conf, 'webservices_set')):
                            if (
                                mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
                            ) or mode == 'val':
                                item_data = self.assemble_item_data(item, 'val')
                                if item_data is not None:
                                    items[item_data['path']] = item_data['value']
                            else:
                                item_data = self.assemble_item_data(item, 'full')
                                if item_data is not None:
                                    item_data['url'] = 'http://%s:%s/ws/items/%s' % (
                                        self.plugin.mod_http.get_local_ip_address(),
                                        self.plugin.mod_http.get_local_port(),
                                        item._path,
                                    )
                                    items[item._path] = item_data
                return items
        else:
            return {'Error': 'No set-ID for item set is given.'}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def items(self, item_path=None, value=None, mode=None):
        """
        Simple WS functions for item
        """
        if item_path is None:
            self.logger.debug(cherrypy.request.method)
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
                                item_data['url'] = 'http://%s:%s/ws/items/%s' % (
                                    self.plugin.mod_http.get_local_ip_address(),
                                    self.plugin.mod_http.get_local_servicesport(),
                                    item._path,
                                )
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
                    if value is not None and item.type() in ['str', 'bool', 'num']:
                        item(value)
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
    @cherrypy.tools.json_out()
    def status(self):
        """Return the SmartHomeNG runtime state, version, and uptime."""
        if cherrypy.request.method != 'GET':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

        sh = self.plugin.get_sh()
        return {'status': dict(sh.shng_status), 'version': get_shng_version(), 'uptime': sh.shtime.runtime_as_dict()}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def logics(self):
        """Return the loaded logics and their current schedule status."""
        if cherrypy.request.method != 'GET':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

        logics = Logics.get_instance()
        if logics is None:
            cherrypy.response.status = 503
            return {'Error': 'Logic manager is not available.'}

        fields = ('name', 'enabled', 'next_exec', 'cycle', 'crontab')
        return [
            {key: info[key] for key in fields if key in info}
            for name in logics.get_loaded_logics()
            for info in (logics.get_logic_info(name),)
        ]

    @staticmethod
    def _plugin_status(plugin):
        return {
            'config_name': plugin.get_configname(),
            'plugin_name': plugin.get_shortname(),
            'instance_name': plugin.get_instance_name(),
            'name': plugin.get_fullname(),
            'class_name': plugin.get_classname(),
            'version': plugin.get_version(extended=True),
            'status': 'running' if plugin.alive else 'stopped',
            'alive': bool(plugin.alive),
        }

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def plugins(self, config_name=None):
        """Return loaded plugin instances and their status."""
        if cherrypy.request.method != 'GET':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

        plugins = Plugins.get_instance()
        if plugins is None:
            cherrypy.response.status = 503
            return {'Error': 'Plugin manager is not available.'}

        plugin_list = sorted(plugins.return_plugins(), key=lambda plugin: plugin.get_configname())
        if config_name is None:
            return [self._plugin_status(plugin) for plugin in plugin_list]

        for plugin in plugin_list:
            if plugin.get_configname() == config_name:
                return self._plugin_status(plugin)

        cherrypy.response.status = 404
        return {'Error': 'No loaded plugin with configuration name %s found.' % config_name}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def logic(self, logic_name=None, action=None):
        """Trigger an enabled, loaded logic."""
        if cherrypy.request.method != 'POST':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}
        if action != 'trigger' or logic_name is None:
            cherrypy.response.status = 404
            return {'Error': 'Use /logic/{name}/trigger to trigger a logic.'}

        logics = Logics.get_instance()
        if logics is None:
            cherrypy.response.status = 503
            return {'Error': 'Logic manager is not available.'}
        if not logics.is_logic_loaded(logic_name):
            cherrypy.response.status = 404
            return {'Error': 'No loaded logic with name %s found.' % logic_name}
        if not logics.is_logic_enabled(logic_name):
            cherrypy.response.status = 409
            return {'Error': 'Logic %s is disabled.' % logic_name}

        logics.trigger_logic(logic_name, by='webservices REST API')
        cherrypy.response.status = 202
        return {'result': 'triggered', 'name': logic_name}

    @cherrypy.expose
    @cherrypy.tools.json_in()
    @cherrypy.tools.json_out()
    def scheduler(self, entry_name=None):
        """Return scheduler entries or update an entry's active state."""
        if cherrypy.request.method not in ('GET', 'PUT'):
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

        scheduler = Scheduler.get_instance()
        if scheduler is None:
            cherrypy.response.status = 503
            return {'Error': 'Scheduler is not available.'}

        entries = {
            entry.name: {
                'name': entry.name,
                'priority': entry.prio,
                'active': entry.active,
                'next': entry.next.isoformat() if entry.next is not None else None,
                'cycle': list(entry.cycle) if entry.cycle else [],
                'crontab': list(entry.cron) if entry.cron else [],
            }
            for entry in scheduler.get_entries()
        }

        if cherrypy.request.method == 'GET':
            if entry_name is None:
                return list(entries.values())
            if entry_name in entries:
                return entries[entry_name]
            cherrypy.response.status = 404
            return {'Error': 'No scheduler entry with name %s found.' % entry_name}

        if cherrypy.request.method != 'PUT':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}
        if entry_name is None:
            cherrypy.response.status = 400
            return {'Error': 'A scheduler entry name is required.'}
        data = cherrypy.request.json
        if not isinstance(data, dict) or set(data) != {'active'} or not isinstance(data['active'], bool):
            cherrypy.response.status = 400
            return {'Error': 'The request body must contain only a boolean "active" value.'}
        if entry_name not in entries:
            cherrypy.response.status = 404
            return {'Error': 'No scheduler entry with name %s found.' % entry_name}
        if entries[entry_name]['active'] is data['active']:
            return {'result': 'ok', 'name': entry_name, 'active': data['active']}

        entry = next((entry for entry in scheduler.get_entries() if entry.name == entry_name), None)
        if entry is None:
            cherrypy.response.status = 404
            return {'Error': 'No scheduler entry with name %s found.' % entry_name}

        change_kwargs: _SchedulerChangeArguments = {'active': data['active']}
        if data['active']:
            if entry.cycle is not None:
                change_kwargs['cycle'] = entry.cycle
            if entry.cron is not None:
                change_kwargs['cron'] = entry.cron
        scheduler.change(entry_name, **change_kwargs)
        updated = {entry.name: entry.active for entry in scheduler.get_entries()}
        if updated.get(entry_name) is not data['active']:
            cherrypy.response.status = 500
            return {'Error': 'Could not update scheduler entry %s.' % entry_name}
        return {'result': 'ok', 'name': entry_name, 'active': data['active']}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def restart(self):
        """Request a graceful SmartHomeNG restart."""
        if cherrypy.request.method != 'POST':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

        sh = self.plugin.get_sh()
        if sh.shng_status.get('code') != 20:
            cherrypy.response.status = 409
            return {'Error': "SmartHomeNG is not in state 'running'."}

        cherrypy.response.status = 202
        sh.restart('webservices REST API')
        return {'result': 'ok'}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def logs(self, log_type=None):
        """Delete dated rotated log files; active log files are preserved."""
        if cherrypy.request.method != 'DELETE':
            cherrypy.response.status = 405
            return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}
        if log_type != 'rotated':
            cherrypy.response.status = 404
            return {'Error': 'Only rotated log files can be deleted.'}

        log_dir = os.path.join(self.plugin.get_sh().get_vardir(), 'log')
        deleted = _delete_rotated_log_files(log_dir, _get_active_log_paths())
        return {'deleted': deleted, 'count': len(deleted)}

    @cherrypy.expose
    @cherrypy.tools.json_in()
    @cherrypy.tools.json_out()
    def itemset(self, set_id=None, mode=None):
        """
        REST function for items
        """
        if set_id is not None:
            self.logger.debug(cherrypy.request.method)
            if cherrypy.request.method not in 'GET':
                return {'Error': '%s requests not allowed for this URL' % cherrypy.request.method}

            elif cherrypy.request.method == 'GET':
                items_sorted = sorted(
                    self.plugin.items.return_items(), key=lambda k: str.lower(k['_path']), reverse=False
                )
                items = {}
                for item in items_sorted:
                    if self.plugin.has_iattr(item.conf, 'webservices_set'):
                        if self.check_set(set_id, self.plugin.get_iattr_value(item.conf, 'webservices_set')):
                            if (
                                mode is None and self.plugin.get_iattr_value(item.conf, 'webservices_data') == 'val'
                            ) or mode == 'val':
                                item_data = self.assemble_item_data(item, 'val')
                                if item_data is not None:
                                    items[item_data['path']] = item_data['value']
                            else:
                                item_data = self.assemble_item_data(item, 'full')
                                if item_data is not None:
                                    item_data['url'] = 'http://%s:%s/rest/items/%s' % (
                                        self.plugin.mod_http.get_local_ip_address(),
                                        self.plugin.mod_http.get_local_port(),
                                        item._path,
                                    )
                                    items[item_data['path']] = item_data
                return items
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
            self.logger.debug(cherrypy.request.method)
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
                                item_data['url'] = 'http://%s:%s/rest/items/%s' % (
                                    self.plugin.mod_http.get_local_ip_address(),
                                    self.plugin.mod_http.get_local_port(),
                                    item._path,
                                )
                            items[item_data['path']] = item_data
                return items
        else:
            item = self.plugin.items.return_item(item_path)

            if item is None:
                return {'Error': 'No item with item path %s found.' % item_path}

            if self.plugin.get_mode() == 'all' or self.plugin.has_iattr(item.conf, 'webservices_set'):
                if cherrypy.request.method == 'PUT' or cherrypy.request.method == 'POST':
                    data = cherrypy.request.json
                    self.logger.debug(data)
                    if 'num' in item.type():
                        if self.plugin.is_int(data) or self.plugin.is_float(data):
                            item(data)
                            self.logger.debug('Item with item path %s set to %s.' % (item_path, data))
                        else:
                            return {'Error': 'Item with item path %s is type num, value is %s.' % (item_path, data)}
                    elif 'bool' in item.type():
                        if self.plugin.is_int(data):
                            if data == 0 or data == 1:
                                item(data)
                                self.logger.debug('Item with item path %s set to %s.' % (item_path, data))
                            else:
                                return {
                                    'Error': 'Item with item path %s is type bool, only 0 and 1 are accepted as integers, '
                                    'value is %s.' % (item_path, data)
                                }
                        else:
                            try:
                                data = self.plugin.to_bool(data)
                                item(data)
                                self.logger.debug('Item with item path %s set to %s.' % (item_path, data))
                            except Exception:
                                return {
                                    'Error': 'Item with item path %s is type bool, value is %s.' % (item_path, data)
                                }
                    elif 'str' in item.type():
                        item(data)
                        self.logger.debug('Item with item path %s set to %s.' % (item_path, data))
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
                            item_data['url'] = 'http://%s:%s/rest/items/%s' % (
                                self.plugin.mod_http.get_local_ip_address(),
                                self.plugin.mod_http.get_local_servicesport(),
                                item._path,
                            )
                        return item_data
                    else:
                        return {
                            'Error': 'Item with path %s is type %s, only str, num, bool and foo item types (of special system items) are supported.'
                            % (item_path, item.type())
                        }
            else:
                return {'Error': 'Item with path %s not allowed for access via Webservice plugin.' % item_path}
