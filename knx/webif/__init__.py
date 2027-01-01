#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2020-     <AUTHOR>                                   <EMAIL>
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Sample plugin for new plugins to run with SmartHomeNG version 1.5 and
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
import time
import os
import json
import secrets
import shutil

from lib.item import Items
from lib.model.smartplugin import SmartPluginWebIf
from ..globals import KNX_CACHE, KNX_DPT, KNX_INIT, KNX_LISTEN, KNX_POLL, KNX_REPLY, KNX_SEND, KNX_STATUS

KNX_ATTRIBUTES = (KNX_DPT, KNX_STATUS, KNX_SEND, KNX_REPLY, KNX_CACHE, KNX_INIT, KNX_LISTEN, KNX_POLL)


# ------------------------------------------
#    Webinterface of the plugin
# ------------------------------------------

import cherrypy
import csv
from jinja2 import Environment, FileSystemLoader


# ------------------------------------------
#    Webinterface of the plugin
# ------------------------------------------


class WebInterface(SmartPluginWebIf):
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
        self.last_upload = ''
        # only a page delivered by this web interface knows the token, forms of other sites can not send it
        self.upload_token = secrets.token_urlsafe(32)

        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))
        self.knxdaemon = ''
        if os.name != 'nt':
            if self.get_process_info('ps cax|grep eibd') != '':
                self.knxdaemon = 'eibd'
            if self.get_process_info('ps cax|grep knxd') != '':
                if self.knxdaemon != '':
                    self.knxdaemon += ' and '
                self.knxdaemon += 'knxd'
        else:
            self.knxdaemon = 'can not be determined when running on Windows'

    def get_process_info(self, command):
        """
        returns output from executing a given command via the shell.
        """
        ## get subprocess module
        import subprocess

        ## call date command ##
        p = subprocess.Popen(command, stdout=subprocess.PIPE, shell=True)

        # Talk with date command i.e. read data from stdout and stderr. Store this info in tuple ##
        # Interact with process: Send data to stdin. Read data from stdout and stderr, until end-of-file is reached.
        # Wait for process to terminate. The optional input argument should be a string to be sent to the child process, or None, if no data should be sent to the child.
        (result, err) = p.communicate()

        ## Wait for date to terminate. Get return returncode ##
        p.wait()
        return str(result, encoding='utf-8', errors='strict')

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy
        Render the template and return the html file to be delivered to the browser
        :return: contents of the template after beeing rendered
        """
        pagelength = self.plugin.get_parameter_value('webif_pagelength')
        rows = self._get_item_rows()

        # build a dict with groupaddress as key to items and the attributes using it
        # ga_usage_by_Item = { '0/1/2' : { ItemA : [attribute1, attribute2], ItemB : [attribute1] }, ...}
        ga_usage_by_Item = {}
        for item, attributes in rows:
            for attribute, values in attributes.items():
                if attribute == KNX_DPT:
                    continue
                if attribute == KNX_POLL:
                    values = values[:1]  # the second value is the interval
                for ga in values:
                    ga_usage_by_Item.setdefault(ga, {}).setdefault(item, []).append(attribute)

        tmpl = self.tplenv.get_template('index.html')
        # add values to be passed to the Jinja2 template eg: tmpl.render(p=self.plugin, interface=interface, ...)
        return tmpl.render(
            p=self.plugin,
            webif_pagelength=pagelength,
            rows=rows,
            unsatisfied_cache_read_ga=self.plugin.get_unsatisfied_cache_read_ga(),
            knxdaemon=self.knxdaemon,
            stats_ga=self.plugin.get_stats_ga(),
            stats_ga_list=sorted(
                self.plugin.get_stats_ga(),
                key=lambda k: (
                    str(int(k.split('/')[0]) + 100) + str(int(k.split('/')[1]) + 100) + str(int(k.split('/')[2]) + 1000)
                ),
            ),
            stats_pa=self.plugin.get_stats_pa(),
            stats_pa_list=sorted(
                self.plugin.get_stats_pa(),
                key=lambda k: (
                    str(int(k.split('.')[0]) + 100) + str(int(k.split('.')[1]) + 100) + str(int(k.split('.')[2]) + 1000)
                ),
            ),
            last_upload=self.last_upload,
            upload_token=self.upload_token,
            ga_usage_by_Item=ga_usage_by_Item,
        )

    def _get_item_rows(self):
        """
        Collect the items with knx attributes for this plugin instance

        :return: list of tuples (item, {attribute: list of values}), sorted by item path
        """
        rows = []
        for item in self.items.return_items():
            attributes = {}
            for attribute in KNX_ATTRIBUTES:
                if self.plugin.has_iattr(item.conf, attribute):
                    value = self.plugin.get_iattr_value(item.conf, attribute)
                    attributes[attribute] = list(value) if isinstance(value, (list, tuple)) else [value]
            if attributes:
                rows.append((item, attributes))
        return sorted(rows, key=lambda row: row[0].property.path.lower())

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    def upload(self, knxprojfile=None, password=None, token=None):
        """
        Store a password for project files and an uploaded project file, then show the main page again

        :param knxprojfile: uploaded file as provided by cherrypy
        :param password: password of the project file, an empty one keeps the stored password
        :param token: token of the upload form, it changes with every start of SmartHomeNG
        """
        if not secrets.compare_digest(str(token).encode(), self.upload_token.encode()):
            raise cherrypy.HTTPError(403, 'Invalid form token, reload the page and try again')
        if not self.plugin.use_project_file:
            raise cherrypy.HTTPError(403, 'Project files are disabled')

        if password:
            self.plugin.project_file_password = password
            self.logger.debug('Set password for knxproj file')
        else:
            self.logger.debug('Provided password is empty, will not replace the saved password')

        # ``knxprojfile.file`` is a memory file prepared by cherrypy,
        # it could however be ``None`` if no valid file was uploaded by html page
        if getattr(knxprojfile, 'file', None) is not None:
            with open(self.plugin.projectpath, 'wb') as out:
                shutil.copyfileobj(knxprojfile.file, out)
                size = out.tell()
            self.last_upload = 'File received.\nFilename: {}\nLength: {}\nMime-type: {}\n'.format(
                knxprojfile.filename, size, knxprojfile.content_type
            )
            self.logger.debug(f'Uploaded projectfile {knxprojfile.filename} with {size} bytes')
            self.plugin._parse_projectfile()
        else:
            self.logger.error(f'Could not upload projectfile {knxprojfile}')

        # relative, so that it also works behind a reverse proxy
        cherrypy.response.status = 303
        cherrypy.response.headers['Location'] = './'
        return ''

    @cherrypy.expose
    def get_data_html(self, dataSet=None):
        """
        Return data to update the webpage

        :param dataSet: ``itemtable`` for the item values, ``gatable`` or ``patable`` for the statistics
        :return: JSON object with the data, empty for any other dataSet
        """
        data = {}
        if dataSet == 'itemtable':
            data = {item.property.path: item() for item, _ in self._get_item_rows()}
        elif dataSet == 'patable':
            data = self.plugin.get_stats_pa()
        elif dataSet == 'gatable':
            data = self.plugin.get_stats_ga()
        # item values may contain markup, a browser must not take the answer for a page
        cherrypy.response.headers['Content-Type'] = 'application/json'
        cherrypy.response.headers['X-Content-Type-Options'] = 'nosniff'
        # datetime objects and other values unknown to JSON are delivered as text
        return json.dumps(data, default=str).encode()
