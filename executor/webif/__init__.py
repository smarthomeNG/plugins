#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019-2022 Bernd Meiners                Bernd.Meiners@mail.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This is the executor plugin to run with SmartHomeNG version 1.9 and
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

import datetime
import json
import logging
import os
import pprint
import random
import threading
import time
import uuid
from typing import Any

import cherrypy

import lib.env
from lib.item import Items
from lib.model.smartplugin import SmartPlugin, SmartPluginWebIf
from lib.module import Modules
from lib.shtime import Shtime

from ..runner import BackgroundRun

EXAMPLES = 'examples/'  # prefix of the names of the scripts shipped with the plugin
KEPT_RUNS = 10  # finished runs whose output can still be read


class WebInterface(SmartPluginWebIf):
    """Web interface of the plugin: edit, store and execute Python code."""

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
        self.items = Items.get_instance()
        self._runs: dict[str, BackgroundRun] = {}
        self._runs_lock = threading.Lock()

        self.tplenv = self.init_template_environment()

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :return: contents of the template after beeing rendered
        """
        return self.tplenv.get_template('index.html').render(p=self.plugin)

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """
        Return data to update the webpage: nothing, the page has no values that change by themselves

        :param dataSet: Dataset for which the data should be returned (standard: None)
        :return: empty dict
        """
        return {}

    # The code can do everything SmartHomeNG can do, so the login of the http module is the only protection.

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    def eval_statement(self, eline='', path=''):
        """
        Evaluate the expression in eline and return the result

        :param eline: expression to evaluate
        :param path: path of the item relative item paths in the expression refer to (optional)
        :return: result of the evaluation
        """
        self._check_origin()
        try:
            if path:
                item = self.items.return_item(path)
                if item is None:
                    raise ValueError(f"item '{path}' not found")
                eline = item.get_stringwithabsolutepathes(eline, 'sh.', '(')
                eline = item.get_stringwithabsolutepathes(eline, 'sh.', '.property')
            return str(eval(eline, self._namespace())) if eline else 'Nothing to do'
        except Exception as e:
            return f"Error '{e}' while evaluating"

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    @cherrypy.tools.json_out()
    def exec_code(self, eline='') -> dict[str, Any]:
        """
        Start the execution of a whole python block

        :param eline: code to execute
        :return: dict with ``id``, to read the output with get_output()
        """
        self._check_origin()
        self.logger.debug(f'executing {len(eline)} characters of code')
        run_id = uuid.uuid4().hex
        with self._runs_lock:
            finished = [key for key, run in self._runs.items() if run.finished]
            for key in finished[: max(0, len(finished) - KEPT_RUNS + 1)]:
                del self._runs[key]
            self._runs[run_id] = BackgroundRun(eline, self._namespace(), f'plugins.{self.plugin.get_fullname()}.run')
        return {'id': run_id}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_output(self, run_id='', offset='0') -> dict[str, Any]:
        """
        Return the output of a started code, also while it is still running

        :param run_id: ``id`` returned by exec_code()
        :param offset: ``offset`` of the previous answer, 0 for the first call
        :return: dict with ``ok`` and the values of BackgroundRun.read() or ``message``
        """
        run = self._runs.get(run_id)
        if run is None:
            return {'ok': False, 'message': 'output is no longer available'}
        return {'ok': True, **run.read(max(0, int(offset)))}

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    @cherrypy.tools.json_out()
    def cancel_code(self, run_id='') -> dict[str, bool]:
        """
        Cancel a started code. It ends when the call it is just waiting for returns.

        :param run_id: ``id`` returned by exec_code()
        :return: dict with ``ok``, False if the code is not running
        """
        self._check_origin()
        run = self._runs.get(run_id)
        return {'ok': run is not None and run.cancel()}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_code(self, filename='') -> dict[str, Any]:
        """
        Load a script

        :param filename: name of the script as returned by get_filelist()
        :return: dict with ``ok`` and ``code`` or ``message``
        """
        try:
            with open(self._script_path(filename), encoding='utf-8') as code_file:
                return {'ok': True, 'code': code_file.read()}
        except (OSError, ValueError) as e:
            return self._failed(f'{filename} could not be read: {e}')

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    @cherrypy.tools.json_out()
    def save_code(self, filename='', code='') -> dict[str, Any]:
        """
        Save code as a script in the script directory

        :param filename: name of the script, ``.py`` is appended if missing
        :param code: content of the script
        :return: dict with ``ok`` and ``filename`` or ``message``
        """
        self._check_origin()
        if filename and not filename.endswith('.py'):
            filename += '.py'
        try:
            if filename.startswith(EXAMPLES):
                raise ValueError('examples cannot be changed')
            with open(self._script_path(filename), 'w', encoding='utf-8', newline='\n') as code_file:
                code_file.write(code.replace('\r\n', '\n'))
        except (OSError, ValueError) as e:
            return self._failed(f'{filename} could not be saved: {e}')
        return {'ok': True, 'filename': filename}

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    @cherrypy.tools.json_out()
    def delete_file(self, filename='') -> dict[str, Any]:
        """
        Delete a script from the script directory

        :param filename: name of the script
        :return: dict with ``ok`` and, if it failed, ``message``
        """
        self._check_origin()
        try:
            if filename.startswith(EXAMPLES):
                raise ValueError('examples cannot be deleted')
            os.remove(self._script_path(filename))
        except (OSError, ValueError) as e:
            return self._failed(f'{filename} could not be deleted: {e}')
        return {'ok': True}

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_filelist(self) -> dict[str, list[dict[str, Any]]]:
        """
        Return the available scripts

        :return: dict with the lists ``scripts`` (of the user) and ``examples``, each entry with ``name``
                 and ``mtime`` (time of the last change)
        """
        return {
            'scripts': self._list_scripts(self.plugin.executor_scripts),
            'examples': self._list_scripts(self._examples_dir(), EXAMPLES),
        }

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_autocomplete(self) -> dict[str, list[str]]:
        """
        Return the suggestions for the editor

        :return: dict with the lists ``items`` and ``plugins`` (functions of the plugins)
        """
        plugin_list = []
        for plugin in self.plugin.get_sh().plugins.return_plugins():
            if isinstance(plugin, SmartPlugin) and plugin.metadata is not None:
                functions = plugin.metadata.get_plugin_function_defstrings(with_type=True, with_default=True)
                plugin_list += [f'sh.{plugin.get_configname()}.{function}' for function in functions or []]
        return {'items': [f'sh.{item.property.path}()' for item in self.items.return_items()], 'plugins': plugin_list}

    def _check_origin(self) -> None:
        """
        Accept only requests sent by a script of this page. Browsers do not let other web pages set the header.

        :raises cherrypy.HTTPError: 403 without the header
        """
        if cherrypy.request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            raise cherrypy.HTTPError(403, 'only allowed from the web interface of the plugin')

    def _namespace(self) -> dict[str, Any]:
        """Return the names available to the executed code: those of a logic and some modules."""
        try:
            mqtt = Modules.get_instance().get_module('mqtt')
        except Exception:
            mqtt = None
        return {
            'sh': self.plugin.get_sh(),
            'items': self.items,
            'shtime': Shtime.get_instance(),
            'env': lib.env,
            'mqtt': mqtt,
            'trigger': {'by': 'Executor', 'source': None, 'source_details': None, 'dest': None, 'value': None},
            'time': time,
            'datetime': datetime,
            'random': random,
            'json': json,
            'pprint': pprint,
            'logging': logging,
        }

    def _failed(self, message: str) -> dict[str, Any]:
        """Log why a request failed and return the answer for the page."""
        self.logger.warning(message)
        return {'ok': False, 'message': message}

    def _examples_dir(self) -> str:
        """Return the directory of the scripts shipped with the plugin."""
        return os.path.join(self.plugin.get_plugin_dir(), 'examples')

    def _script_path(self, filename: str) -> str:
        """
        Return the path of a script

        :param filename: name of the script, with the prefix ``examples/`` for the shipped ones
        :return: path of the file, which need not exist
        :raises ValueError: if the name is not that of a script or leads out of the directory
        """
        directory = self.plugin.executor_scripts
        name = filename
        if filename.startswith(EXAMPLES):
            directory = self._examples_dir()
            name = filename[len(EXAMPLES) :]
        if directory is None:
            raise ValueError('script directory is not accessible')
        if any(char in name for char in '/\\:\0') or name.startswith('.') or not name.endswith('.py'):
            raise ValueError('invalid file name')
        return os.path.join(directory, name)

    def _list_scripts(self, directory: str | None, prefix: str = '') -> list[dict[str, Any]]:
        """Return name and time of the last change of the scripts in a directory."""
        if directory is None:
            return []
        try:
            with os.scandir(directory) as entries:
                return [
                    {'name': prefix + entry.name, 'mtime': entry.stat().st_mtime}
                    for entry in entries
                    if entry.name.endswith('.py') and not entry.name.startswith('.') and entry.is_file()
                ]
        except OSError as e:
            self.logger.warning(f'could not list {directory}: {e}')
            return []
