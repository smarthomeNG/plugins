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

import os

from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface


class Executor(SmartPlugin):
    """
    Main class of the Plugin. The code is entered and executed in the web interface, the plugin has no items.
    """

    PLUGIN_VERSION = '1.3.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh, **kwargs):
        """
        Initalizes the plugin. The parameters describe for this method are pulled from the entry in plugin.conf.

        """
        # Call init code of parent class (SmartPlugin)
        super().__init__()

        scripts = self.get_parameter_value('scripts')  # default is *executor_scripts*
        self.executor_scripts = None
        try:
            executor_scripts = os.path.join(sh.get_vardir(), scripts)
            os.makedirs(executor_scripts, exist_ok=True)
            self.executor_scripts = executor_scripts
        except Exception as e:
            self.logger.warning(
                f'Exception {e}: could not access {scripts}, executor plugin will not be able to load or save scripts'
            )

        # no start without web interface
        if not self.init_webinterface(WebInterface):
            self._init_complete = False

    def run(self):
        """
        Run method for the plugin
        """
        self.logger.debug(f"Plugin '{self.get_fullname()}': run method called")
        self.alive = True

    def stop(self):
        """
        Stop method for the plugin
        """
        self.alive = False
        self.logger.debug(f"Plugin '{self.get_fullname()}': stop method called")
