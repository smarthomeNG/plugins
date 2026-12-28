#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2022-         Michael Wenzel           wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  This plugin provides additional functionality to mysql database
#  connected via database plugin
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
import sqlvalidator
import datetime
import decimal
import time
import re
import queue
import threading
import pickle
import operator
from dateutil.relativedelta import relativedelta
from typing import Union, Dict
from dataclasses import dataclass, InitVar
from collections import deque

from lib.db import NO_CURSOR
from lib.model.smartplugin import SmartPlugin
from lib.item import Items
from lib.item.item import Item
from lib.shtime import Shtime
from lib.plugin import Plugins
from .webif import WebInterface
from .item_attributes_master import ITEM_ATTRIBUTES
from .retention import DbAddonFunction, native_retention_warning, raw_data_dropped, reads_dropped_raw_data
import lib.db

HOUR = 'hour'
DAY = 'day'
WEEK = 'week'
MONTH = 'month'
YEAR = 'year'

#: the operators of the ignore value lists
COMPARISONS = {'!=': operator.ne, '>=': operator.ge, '<=': operator.le, '>': operator.gt, '<': operator.lt}


class DatabaseAddOn(SmartPlugin):
    """
    Main class of the Plugin. Does all plugin specific stuff and provides the update functions for the items
    """

    PLUGIN_VERSION = '2.1.0'

    def __init__(self, sh):
        """
        Initializes the plugin.
        """

        # Call init code of parent class (SmartPlugin)
        super().__init__()

        self.logger.debug(f'Start of {self.get_fullname()} Plugin.')

        # get item and shtime instance
        self.shtime = Shtime.get_instance()
        self.items = Items.get_instance()
        self.plugins = Plugins.get_instance()

        # define cache dicts
        self.pickle_data_validity_time = 600  # seconds after which the data saved in pickle are not valid anymore
        self.current_values = {}  # Dict to hold min and max value of current day / week / month / year for items
        self.previous_values = {}  # Dict to hold value of end of last day / week / month / year for items
        self.item_cache = {}  # Dict to hold item_id, oldest_log_ts and oldest_entry for items
        self.value_list_raw_data = {}  # Dict to hold value list raw data
        self.periods = {}  # first day of the period per timeframe the cached values belong to

        # define variables for database, database connection, working queue and status
        self.item_queue = queue.Queue()  # Queue containing all to be executed items
        self.update_item_delay_deque = deque()  # Deque for delay working of updated item values
        self._db_plugin = None  # object if database plugin
        self._db = None  # object of database
        self.connection_data = None  # connection data list of database
        self.db_driver = None  # driver of the used database
        self.db_instance = None  # instance of the used database
        self.item_attribute_search_str = (
            'database'  # attribute, on which an item configured for database can be identified
        )
        self.last_connect_time = 0  # mechanism for limiting db connection requests
        self.alive = None  # Is plugin alive?
        self.suspended = False  # are calculations suspended, set by suspend()
        self._work_loop = None  # thread of work_item_queue()
        self.active_queue_item: str = '-'  # String holding item path of currently executed item
        self.onchange_delay_time = (
            30  # delay time in seconds between change of database item start of reevaluation of db_addon item
        )
        self.database_item_list = []  # list of needed database items

        # define default mysql settings
        self.default_connect_timeout = 60
        self.default_net_read_timeout = 60

        # define variables from plugin parameters
        self._pause_item_path = self.get_parameter_value('pause_item')
        self.db_configname = self.get_parameter_value('database_plugin_config')
        self.startup_run_delay = self.get_parameter_value('startup_run_delay')
        self.ignore_0 = self.get_parameter_value('ignore_0')
        self.value_filter = self.get_parameter_value('value_filter')
        self.optimize_value_filter = self.get_parameter_value('optimize_value_filter')
        self.use_oldest_entry = self.get_parameter_value('use_oldest_entry')
        self.lock_db_for_query = self.get_parameter_value('lock_db_for_query')

        # path and filename for data storage
        data_storage_file = 'db_addon_data'
        self.data_storage_path = os.path.join(
            self.get_sh().get_vardir(), 'plugin_data', self.get_fullname(), f'{data_storage_file}.pkl'
        )

        # get debug log options
        self.debug_log = DebugLogOptions(self.log_level)

        # init cache dicts; run() restores the saved data, which needs the items
        self._init_cache_dicts()
        self.periods = self._period_starts(self._timestamp_to_datetime(time.time()).date())

        # init webinterface
        self.init_webinterface(WebInterface)

    def run(self):
        """
        Run method for the plugin
        """

        self.logger.dbghigh(self.translate("Methode '{method}' aufgerufen", {'method': 'run()'}))

        # at the start the saved data is restored, the items are loaded by now. After stop() the cached values
        # miss what changed meanwhile
        if self.alive is None:
            self.init_cache_data()
        else:
            self._init_cache_dicts()

        # check existence of db-plugin, get parameters, and init connection to db
        if not self._check_db_existence():
            self.logger.error('Check of existence of database plugin incl connection check failed. Plugin not loaded')
            return self.deinit()

        if not self._open_database():
            return self.deinit()

        # check db connection settings
        if self.db_driver.lower() == 'pymysql':
            self._check_db_connection_setting()

        # add scheduler for cyclic trigger item calculation
        self.scheduler_add(
            'cyclic', self.execute_due_items, prio=3, cron='10 * * * *', cycle=None, value=None, offset=None, next=None
        )

        # add scheduler to trigger items to be calculated at startup with delay
        dt = self.shtime.now() + relativedelta(seconds=(self.startup_run_delay + 3))
        self.logger.info(
            f'Set scheduler for calculating startup-items with delay of {self.startup_run_delay + 3}s to {dt}.'
        )
        self.scheduler_add('startup', self.execute_startup_items, next=dt)

        # update database_items in item config, where path was given
        self._update_database_items()

        # create list if all relevant database items
        self._create_list_of_relevant_database_items()

        # consumption/meter reading items need raw data native retention may drop
        self._warn_about_native_retention()

        # let the plugin change the state of pause_item
        if self._pause_item:
            self._pause_item(False, self.get_fullname())

        # a suspend item may have kept its state over the restart
        if any(item() for item in self._suspend_items()):
            self.suspend(True)

        # set plugin to alive
        self.alive = True

        # the work loop gets its own thread: run() returns, also to the pause item which resumes the plugin
        self._work_loop = threading.Thread(target=self.work_item_queue, name=f'{self.get_fullname()}.work')
        self._work_loop.start()

    def stop(self):
        """
        Stop method for the plugin
        """

        self.logger.dbghigh(self.translate("Methode '{method}' aufgerufen", {'method': 'stop()'}))

        # set plugin to alive
        self.alive = False

        # wake the work loop and wait for it to finish its item, the database is closed below
        if self._work_loop and self._work_loop is not threading.current_thread():
            self.item_queue.put(None)
            self._work_loop.join(10)

        # let the plugin change the state of pause_item
        if self._pause_item:
            self._pause_item(True, self.get_fullname())

        # this stops all schedulers the plugin has started.
        # self.scheduler_remove('cyclic')
        # self.scheduler_remove('onchange_delay')
        self.scheduler_remove_all()

        # close db object
        if self._db:
            self._db.close()

        # save cache data
        self.save_cache_data()

    def parse_item(self, item: Item):
        """
        Default plugin parse_item method. Is called when the plugin is initialized.

        The plugin can, corresponding to its attribute keywords, decide what to do with the item in the future, like adding it to an internal array for future reference
        :param item:    The item to process.
        :return:        If the plugin needs to be informed of an items change you should return a call back function
                        like the function update_item down below. An example when this is needed is the knx plugin
                        where parse_item returns the update_item function when the attribute knx_send is found.
                        This means that when the items value is about to be updated, the call back function is called
                        with the item, caller, source and dest as arguments and in case of the knx plugin the value
                        can be sent to the knx with a knx write function within the knx plugin.
        """

        def get_query_parameters_from_db_addon_fct() -> Union[dict, None]:
            """derived parameters from given db_addon_fct"""

            # get parameter
            db_addon_fct_vars = db_addon_fct.split('_')
            func = timeframe = timedelta = start = end = group = group2 = data_con_func = None
            mandatory_params = None

            # handle all functions of cat 'wertehistorie'
            if db_addon_fct_cat == 'wertehistorie':
                # handle functions of sub_cat 'onchange' like 'minmax_heute_max', 'minmax_heute_min', 'minmax_woche_max', 'minmax_woche_min'
                if db_addon_fct_sub_cat == 'onchange':
                    timeframe = translate_timeframe(db_addon_fct_vars[1])
                    func = db_addon_fct_vars[2] if db_addon_fct_vars[2] in ALLOWED_MINMAX_FUNCS else None
                    start = end = 0
                    mandatory_params = {'func': func, 'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'last' like 'minmax_last' in format 'minmax_last_timedelta|timeframe_function' like 'minmax_last_24h_max'
                elif db_addon_fct_sub_cat == 'last':
                    func = db_addon_fct_vars[3]
                    start, timeframe = split_sting_letters_numbers(db_addon_fct_vars[2])
                    start = to_int(start)
                    timeframe = translate_timeframe(timeframe)
                    end = 0
                    mandatory_params = {'func': func, 'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'timeframe' like 'min/max/avg' in format 'minmax_timeframe_timedelta_func' like 'minmax_heute_minus2_max'
                elif db_addon_fct_sub_cat == 'timeframe':
                    func = db_addon_fct_vars[3]  # min, max, avg
                    timeframe = translate_timeframe(db_addon_fct_vars[1])  # day, week, month, year
                    start = end = to_int(split_sting_letters_numbers(db_addon_fct_vars[2])[1])
                    mandatory_params = {'func': func, 'timeframe': timeframe, 'start': start, 'end': end}

            # handle all functions of cat 'zaehlerstand'
            elif db_addon_fct_cat == 'zaehler':
                # handle functions of sub_cat 'timeframe' like 'zaehlerstand_timeframe_timedelta' like 'zaehlerstand_heute_minus1'
                if db_addon_fct_sub_cat == 'timeframe':
                    func = 'last'
                    timeframe = translate_timeframe(db_addon_fct_vars[1])
                    start = end = to_int(split_sting_letters_numbers(db_addon_fct_vars[2])[1])
                    mandatory_params = {'func': func, 'timeframe': timeframe, 'start': start, 'end': end}

            # handle all functions of cat 'verbrauch'
            elif db_addon_fct_cat == 'verbrauch':
                # 'start' ist das Zeitinkrement von jetzt (0) für den Zählerstand zu Beginn der Betrachtung; 'end' ist das Zeitinkrement von jetzt (0) für den Zählerstand zum Ende der Betrachtung

                # handle functions of sub_cat 'onchange' in format 'verbrauch_timeframe' like 'verbrauch_heute', 'verbrauch_woche', 'verbrauch_monat', 'verbrauch_jahr'
                if db_addon_fct_sub_cat == 'onchange':
                    timeframe = translate_timeframe(db_addon_fct_vars[1])
                    end = 0
                    start = end + 1
                    mandatory_params = {'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'last' in format 'verbrauch_last_timedelta|timeframe' like 'verbrauch_last_24h'
                elif db_addon_fct_sub_cat == 'last':
                    start, timeframe = split_sting_letters_numbers(db_addon_fct_vars[2])
                    start = to_int(start)
                    timeframe = translate_timeframe(timeframe)
                    end = 0
                    mandatory_params = {'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'timeframe' in format 'verbrauch_timeframe_timedelta' like 'verbrauch_heute_minus2'
                elif db_addon_fct_sub_cat == 'timeframe':
                    timeframe = translate_timeframe(db_addon_fct_vars[1])
                    end = to_int(split_sting_letters_numbers(db_addon_fct_vars[2])[1])
                    start = end + 1
                    mandatory_params = {'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'rolling' in format 'verbrauch_rolling_window_timeframe_timedelta' like 'verbrauch_rolling_12m_woche_minus1'
                elif db_addon_fct_sub_cat == 'rolling':
                    func = db_addon_fct_vars[1]
                    window_inc, window_dur = split_sting_letters_numbers(db_addon_fct_vars[2])
                    window_inc = to_int(window_inc)  # 12
                    window_dur = translate_timeframe(window_dur)  # day, week, month, year
                    timeframe = translate_timeframe(db_addon_fct_vars[3])  # day, week, month, year
                    end = to_int(split_sting_letters_numbers(db_addon_fct_vars[4])[1])
                    if window_dur in ALLOWED_QUERY_TIMEFRAMES and window_inc and timeframe and end:
                        start = to_int(timeframe_to_timeframe(timeframe, window_dur) * window_inc) + end
                    mandatory_params = {'func': func, 'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'jahrzeit' in format 'verbrauch_jahreszeitraum_timedelta' like 'verbrauch_jahreszeitraum_minus1'
                elif db_addon_fct_sub_cat == 'jahrzeit':
                    timeframe = translate_timeframe(db_addon_fct_vars[1])  # day, week, month, year
                    timedelta = to_int(split_sting_letters_numbers(db_addon_fct_vars[2])[1])
                    mandatory_params = {'timeframe': timeframe, 'timedelta': timedelta}

            # handle all functions of cat 'tagesmittel'
            elif db_addon_fct_cat == 'tagesmittel':
                # handle functions of sub_cat 'onchange' like 'tagesmitteltemperatur_timeframe' like 'tagesmitteltemperatur_heute', 'tagesmitteltemperatur_woche', 'tagesmitteltemperatur_monat', 'tagesmitteltemperatur_jahr'
                if db_addon_fct_sub_cat == 'onchange':
                    timeframe = translate_timeframe(db_addon_fct_vars[1])
                    start = end = 0
                    data_con_func = 'first_hour_avg_day'
                    mandatory_params = {
                        'timeframe': timeframe,
                        'start': start,
                        'end': end,
                        'data_con_func': data_con_func,
                    }

                # handle functions of sub_cat 'timeframe' like 'tagesmitteltemperatur_timeframe_timedelta' like 'tagesmitteltemperatur_heute_minus1'
                elif db_addon_fct_sub_cat == 'timeframe':
                    timeframe = translate_timeframe(db_addon_fct_vars[1])
                    start = end = to_int(split_sting_letters_numbers(db_addon_fct_vars[2])[1])
                    data_con_func = 'first_hour_avg_day'
                    mandatory_params = {
                        'timeframe': timeframe,
                        'start': start,
                        'end': end,
                        'data_con_func': data_con_func,
                    }

            # handle all functions of cat 'serie'
            elif db_addon_fct_cat == 'serie':
                # handle functions of sub_cat 'minmax' in format 'serie_minmax_timeframe_func_start|group' like 'serie_minmax_monat_min_15m'
                if db_addon_fct_sub_cat == 'minmax':
                    func = db_addon_fct_vars[3]
                    timeframe = translate_timeframe(db_addon_fct_vars[2])
                    start, group = split_sting_letters_numbers(db_addon_fct_vars[4])
                    start = to_int(start)
                    group = translate_timeframe(group)
                    end = 0
                    mandatory_params = {
                        'func': func,
                        'timeframe': timeframe,
                        'start': start,
                        'end': end,
                        'group': group,
                    }

                # handle functions of sub_cat 'zaehler' and 'verbrauch' in format 'serie_zaehlerstand_timeframe_start|group'
                # and 'serie_verbrauch_timeframe_start|group' like 'serie_zaehlerstand_tag_30d' or 'serie_verbrauch_tag_30d'
                elif db_addon_fct_sub_cat in ('zaehler', 'verbrauch'):
                    timeframe = translate_timeframe(db_addon_fct_vars[2])
                    start, group = split_sting_letters_numbers(db_addon_fct_vars[3])
                    start = to_int(start)
                    group = translate_timeframe(group)
                    mandatory_params = {'timeframe': timeframe, 'start': start, 'group': group}

                # handle functions of sub_cat 'summe' in format 'serie_xxsumme_timeframe_count|group' like serie_waermesumme_monat_24m
                elif db_addon_fct_sub_cat == 'summe':
                    func = db_addon_fct_vars[1]  # 'waermesumme' or 'kaeltesumme'
                    start, timeframe = split_sting_letters_numbers(db_addon_fct_vars[3])
                    start = to_int(start)
                    timeframe = translate_timeframe(timeframe)
                    end = 0
                    mandatory_params = {'func': func, 'timeframe': timeframe, 'start': start, 'end': end}

                # handle functions of sub_cat 'mittel_d' in format 'serie_tagesmittelwert_count|timeframe' like 'serie_tagesmittelwert_0d' => Tagesmittelwert der letzten 0 Tage (also heute)
                elif db_addon_fct_sub_cat == 'mittel_d':
                    func = 'avg'
                    start, timeframe = split_sting_letters_numbers(db_addon_fct_vars[2])
                    start = to_int(start)
                    timeframe = translate_timeframe(timeframe)
                    end = 0
                    group = 'day'
                    mandatory_params = {
                        'func': func,
                        'timeframe': timeframe,
                        'start': start,
                        'end': end,
                        'group': group,
                    }

                # handle functions of sub_cat 'mittel_h' in format 'serie_tagesmittelwert_stunde_count|timeframe' like 'serie_tagesmittelwert_stunde_0d' => Stundenmittelwerte der letzten 0 Tage (also heute)
                elif db_addon_fct_sub_cat == 'mittel_h':
                    func = 'avg'
                    start, timeframe = split_sting_letters_numbers(db_addon_fct_vars[3])
                    start = to_int(start)
                    timeframe = translate_timeframe(timeframe)
                    end = 0
                    group = 'hour'
                    mandatory_params = {
                        'func': func,
                        'timeframe': timeframe,
                        'start': start,
                        'end': end,
                        'group': group,
                    }

                # handle functions of sub_cat 'mittel_h1' in format 'serie_tagesmittelwert_stunde_start_end|group' like 'serie_tagesmittelwert_stunde_30_0d' => Stundenmittelwerte von vor 30 Tagen bis vor 0 Tagen (also heute)
                elif db_addon_fct_sub_cat == 'mittel_h1':
                    data_con_func = 'avg_hour'
                    start = to_int(db_addon_fct_vars[3])
                    end, timeframe = split_sting_letters_numbers(db_addon_fct_vars[4])
                    end = to_int(end)
                    timeframe = translate_timeframe(timeframe)
                    mandatory_params = {
                        'timeframe': timeframe,
                        'data_con_func': data_con_func,
                        'start': start,
                        'end': end,
                    }

                # handle functions of sub_cat 'mittel_d_h' in format 'serie_tagesmittelwert_tag_stunde_end|group' like 'serie_tagesmittelwert_tag_stunde_30d' => Tagesmittelwert auf Basis des Mittelwerts pro Stunden für die letzten 30 Tage
                elif db_addon_fct_sub_cat == 'mittel_d_h':
                    data_con_func = 'first_hour_avg_day'
                    end = 0
                    start, timeframe = split_sting_letters_numbers(db_addon_fct_vars[4])
                    start = to_int(start)
                    timeframe = translate_timeframe(timeframe)
                    mandatory_params = {
                        'timeframe': timeframe,
                        'data_con_func': data_con_func,
                        'start': start,
                        'end': end,
                    }

            # handle functions of cat 'generic'
            elif db_addon_fct_cat == 'gen':
                mandatory_params = {}

            if mandatory_params is None:
                self.logger.warning(
                    f"For calculating '{db_addon_fct}' at Item '{item.property.path}' no mandatory parameters given."
                )
                return None

            missing_params = [name for name, value in mandatory_params.items() if value is None]
            if missing_params:
                self.logger.warning(
                    f"Missing mandatory parameters for {db_addon_fct} at Item '{item.property.path}': {', '.join(missing_params)}"
                )
                return None

            return {
                k: v
                for k, v in locals().items()
                if k in ['func', 'timeframe', 'timedelta', 'start', 'end', 'group', 'group2', 'data_con_func']
                and v is not None
            }

        def get_query_parameters_from_db_addon_params() -> Union[dict, None]:
            """Derives parameters from item attribute db_addon_params, if parameter for db_addon_fct are not sufficient.
            Possible_params may be given if not, the default value is used. mandatory_params must be given.
            """

            # get required, optional and additional params for db_addon_func
            mandatory_params, optional_params, additional_params = item_attribute_dict['params']

            # get db_addon_params from item
            raw_db_addon_params = self.get_iattr_value(item.conf, 'db_addon_params')
            db_addon_params = params_to_dict(raw_db_addon_params)
            if raw_db_addon_params and db_addon_params is None:
                self.logger.warning(
                    f"Item '{item.property.path}' with {db_addon_fct=} ignored, since db_addon_params={raw_db_addon_params!r} could not be parsed."
                )
                return None
            db_addon_params = db_addon_params or self.get_iattr_value(item.conf, 'db_addon_params_dict') or {}

            # check if all required params are given
            if not all(param in db_addon_params for param in mandatory_params):
                self.logger.warning(
                    f"Item '{item.property.path}' with {db_addon_fct=} ignored, since not all mandatory parameters {mandatory_params=} in {db_addon_params=} are given."
                )
                return None

            # reduce db_addon_params from item to (optional_params + mandatory_params)
            new_db_addon_params = (
                {k: v for k, v in db_addon_params.items() if k in (optional_params + mandatory_params)}
                if db_addon_params
                else {}
            )

            # check if parameter values are valid
            if 'func' in new_db_addon_params:
                if (
                    db_addon_fct_cat == 'wertehistorie' and new_db_addon_params['func'] not in ALLOWED_MINMAX_FUNCS
                ) or (db_addon_fct_cat == 'complex' and new_db_addon_params['func'] not in ALLOWED_QUERY_FUNCS):
                    self.logger.warning(
                        f"Parameter 'func'={new_db_addon_params['func']} of item '{item.property.path}' not valid. Item will be ignored."
                    )
                    return None

            if 'timeframe' in new_db_addon_params and new_db_addon_params['timeframe'] not in ALLOWED_QUERY_TIMEFRAMES:
                self.logger.warning(
                    f"Parameter 'timeframe'={new_db_addon_params['timeframe']} of item '{item.property.path}' not valid. Valid parameter values: {ALLOWED_QUERY_TIMEFRAMES}. Item will be ignored."
                )
                return None

            for param in ['start', 'end', 'threshold', 'variant']:
                if param in new_db_addon_params:
                    new_value = to_int(new_db_addon_params[param])
                    if new_value is None:
                        self.logger.warning(
                            f"Parameter '{param}'={new_db_addon_params[param]} of item '{item.property.path}' not valid. Parameter value need to be integer. Item will be ignored."
                        )
                        return None
                    else:
                        new_db_addon_params[param] = new_value

            if 'year' in new_db_addon_params and not self._valid_year(new_db_addon_params['year']):
                self.logger.warning(
                    f"Parameter 'year'={new_db_addon_params['year']} of item '{item.property.path}' not valid. Item will be ignored."
                )
                return None

            if 'month' in new_db_addon_params and not self._valid_month(new_db_addon_params['month']):
                self.logger.warning(
                    f"Parameter 'month'={new_db_addon_params['month']} of item '{item.property.path}' not valid. Item will be ignored."
                )
                return None

            if 'result' in new_db_addon_params and new_db_addon_params['result'] not in ALLOWED_RESULT_TYPES:
                self.logger.warning(
                    f"Parameter 'result'={new_db_addon_params['result']} of item '{item.property.path}' not valid. Valid parameter values: {ALLOWED_RESULT_TYPES}. Item will be ignored."
                )
                return None

            # add additional params
            if additional_params:
                new_db_addon_params.update(additional_params)

            ### NEW 1.2.11 ###
            if 'start' in new_db_addon_params and 'end' not in new_db_addon_params:
                new_db_addon_params['end'] = new_db_addon_params['start']
                if self.debug_log.prepare:
                    self.logger.debug("'end' parameter has been added")

            return new_db_addon_params

        def get_database_item_path() -> tuple:
            """
            Returns item_path from shNG config which is an item with database attribut valid for current db_addon item
            """

            _lookup_item = item

            for i in range(3):
                if not isinstance(_lookup_item, Item):  # above the top level item
                    break
                if self.has_iattr(_lookup_item.conf, 'db_addon_database_item'):
                    if self.debug_log.parse:
                        self.logger.debug(
                            f"Attribut 'db_addon_database_item' for item='{item.property.path}' has been found {i} level above item at '{_lookup_item.property.path}'."
                        )
                    _database_item_path = self.get_iattr_value(_lookup_item.conf, 'db_addon_database_item')
                    if self.debug_log.parse:
                        self.logger.debug(f'{_database_item_path=}, {_lookup_item.property.path}')
                    return _database_item_path, _lookup_item
                else:
                    _lookup_item = _lookup_item.return_parent()

            return None, None

        def get_database_item() -> Item | None:
            """
            Returns item from shNG config which is an item with database attribut valid for current db_addon item
            """

            _lookup_item = item.return_parent()

            for i in range(2):
                if not isinstance(_lookup_item, Item):  # above the top level item
                    break
                if self.has_iattr(_lookup_item.conf, self.item_attribute_search_str):
                    if self.debug_log.parse:
                        self.logger.debug(
                            f"Attribut '{self.item_attribute_search_str}' for item='{item.property.path}'  has been found {i + 1} level above item at '{_lookup_item.property.path}'."
                        )
                    return _lookup_item
                else:
                    _lookup_item = _lookup_item.return_parent()

            return None

        def format_db_addon_ignore_value_list(optimize: bool = self.optimize_value_filter):
            """Check of list of comparison operators is formally valid"""

            max_values = {'!=': [], '>=': [], '<=': [], '>': [], '<': []}
            db_addon_ignore_value_list_formatted = []

            for _entry in db_addon_ignore_value_list:
                _entry = _entry.strip()
                for op in max_values.keys():
                    if op in _entry:
                        var = _entry.split(op, 1)
                        value = var[1].strip()
                        value = to_int_float(value)
                        if value is None:
                            continue
                        db_addon_ignore_value_list_formatted.append(f'{op} {value}')
                        max_values[op].append(value)

            if self.debug_log.parse:
                self.logger.debug(
                    f"Summarized 'ignore_value_list' for item {item.property.path}: {db_addon_ignore_value_list_formatted}"
                )

            if not db_addon_ignore_value_list_formatted:
                return

            if not optimize:
                return db_addon_ignore_value_list_formatted

            if self.debug_log.parse:
                self.logger.debug(f"Optimizing 'ignore_value_list' for item {item.property.path} active.")

            # the conditions are AND-ed in the query, so the strictest bound of each side is enough
            bounds = []
            # lower bound: the highest value of '>' / '>=', on a tie '>' is stricter
            lower_value_list = max_values['>'] + max_values['>=']
            if lower_value_list:
                lower_value = max(lower_value_list)
                bounds.append(('>' if lower_value in max_values['>'] else '>=', lower_value))
            # upper bound: the lowest value of '<' / '<=', on a tie '<' is stricter
            upper_value_list = max_values['<'] + max_values['<=']
            if upper_value_list:
                upper_value = min(upper_value_list)
                bounds.append(('<' if upper_value in max_values['<'] else '<=', upper_value))

            # generate comp_list
            db_addon_ignore_value_list_optimized = [f'{op} {bound}' for op, bound in bounds]
            # a '!=' is only needed for values the bounds let through
            for v in sorted(set(max_values['!='])):
                if all(COMPARISONS[op](v, bound) for op, bound in bounds):
                    db_addon_ignore_value_list_optimized.append(f'!= {v}')

            if self.debug_log.parse:
                self.logger.debug(
                    f"Optimized 'ignore_value_list' for item {item.property.path}: {db_addon_ignore_value_list_optimized}"
                )

            return db_addon_ignore_value_list_optimized

        # check for pause item
        if item.property.path == self._pause_item_path:
            self.logger.debug(f'pause item {item.property.path} registered')
            self._pause_item = item
            self.add_item(item, updating=True)
            return self.update_item

        # handle all items with db_addon_fct
        if self.has_iattr(item.conf, 'db_addon_fct'):
            if self.debug_log.parse:
                self.logger.debug(f"parse item: {item.property.path} due to 'db_addon_fct'")

            # get db_addon_fct attribute value
            db_addon_fct = self.get_iattr_value(item.conf, 'db_addon_fct').lower()

            # read item_attribute_dict aus item_attributes_master
            item_attribute_dict = ITEM_ATTRIBUTES['db_addon_fct'].get(db_addon_fct, {})
            if not item_attribute_dict:
                self.logger.warning(
                    f"Item '{item.property.path}' with {db_addon_fct=} ignored, since the plugin has no such function."
                )
                return
            db_addon_fct_cat = item_attribute_dict['cat']
            db_addon_fct_sub_cat = item_attribute_dict['sub_cat']

            # get query parameters from db_addon_fct or db_addon_params
            if item_attribute_dict['params']:
                query_params = get_query_parameters_from_db_addon_params()
            else:
                query_params = get_query_parameters_from_db_addon_fct()
            if query_params is None:
                return

            # get database item (and attribute value if item should be calculated at plugin startup) and return if not available
            database_item, database_item_definition_item = get_database_item_path()
            if database_item is None:
                database_item = get_database_item()
                database_item_definition_item = item
            db_addon_startup = self.get_iattr_value(database_item_definition_item.conf, 'db_addon_startup')
            db_addon_ignore_value_list = self.get_iattr_value(
                database_item_definition_item.conf, 'db_addon_ignore_value_list'
            )  # ['> 0', '< 35']
            db_addon_ignore_value = self.get_iattr_value(
                database_item_definition_item.conf, 'db_addon_ignore_value'
            )  # num
            if database_item is None:
                self.logger.warning(
                    f'No database item found for item={item.property.path}: Item ignored. Maybe you should check instance of database plugin.'
                )
                return
            else:
                if self.debug_log.parse:
                    self.logger.debug(
                        f'{database_item=}, {db_addon_startup=}, {db_addon_ignore_value_list=}, {db_addon_ignore_value=}'
                    )

            # create list of comparison operators and check it; a copy, since the attribute may belong to a parent shared by other items
            db_addon_ignore_value_list = list(db_addon_ignore_value_list) if db_addon_ignore_value_list else []

            if db_addon_ignore_value is not None:
                db_addon_ignore_value_list.append(f'!= {db_addon_ignore_value}')

            if any(x in str(item.property.path) for x in self.ignore_0):
                db_addon_ignore_value_list.append('!= 0')

            if self.value_filter:
                for entry in list(self.value_filter.keys()):
                    if entry in str(item.property.path):
                        db_addon_ignore_value_list.extend(self.value_filter[entry])

            if db_addon_ignore_value_list:
                db_addon_ignore_value_list_final = format_db_addon_ignore_value_list()
                if self.debug_log.parse:
                    self.logger.debug(f'{db_addon_ignore_value_list_final=}')
                query_params.update({'ignore_value_list': db_addon_ignore_value_list_final})

            # create standard items config
            item_config_data_dict = {
                'db_addon': 'function',
                'db_addon_fct': db_addon_fct,
                'database_item': database_item,
                'query_params': query_params,
                'suspended': False,
                'cat': db_addon_fct_cat,
                'sub_cat': db_addon_fct_sub_cat,
            }
            if isinstance(database_item, str):
                # an item added while the plugin runs: its path has to exist already, run() will not come to check it
                if self.alive and self.items is not None and self.items.return_item(database_item) is None:
                    self.logger.warning(
                        f"Database-Item {database_item!r} not found. Item '{item.property.path}' is ignored."
                    )
                    return
                item_config_data_dict.update({'database_item_path': True})
            else:
                database_item = database_item.property.path

            # do logging
            if self.debug_log.parse:
                self.logger.debug(
                    f'Item={item.property.path} added with db_addon_fct={db_addon_fct} and database_item={database_item}'
                )

            # add cycle for item groups
            cycle = item_attribute_dict['cycle']
            on = 'demand'
            if cycle == 'group':
                cycle = item_config_data_dict['query_params'].get('group')
                if not cycle:
                    cycle = item_config_data_dict['query_params'].get('timeframe')
                    cycle = f'{timeframe_to_updatecyle(cycle)}'
            elif cycle == 'timeframe':
                cycle = item_config_data_dict['query_params'].get('timeframe')
                cycle = f'{timeframe_to_updatecyle(cycle)}'
            elif not cycle:
                on = 'change'
            item_config_data_dict.update({'cycle': cycle, 'on': on})

            # do logging
            if self.debug_log.parse:
                if cycle:
                    self.logger.debug(f"Item '{item.property.path}' added to be run {item_config_data_dict['cycle']}.")
                else:
                    self.logger.debug(f"Item '{item.property.path}' added but will not be run cyclic.")

                if on == 'change':
                    self.logger.debug(
                        f"Item '{item.property.path}' added and will be run on-change of {database_item}."
                    )

            # create item config for item to be run on startup
            if db_addon_startup or item_attribute_dict['cat'] == 'gen':
                item_config_data_dict.update({'startup': True})
            else:
                item_config_data_dict.update({'startup': False})

            # add item to plugin item dict
            if self.debug_log.parse:
                self.logger.debug(f"Item '{item.property.path}' completely parsed: {item_config_data_dict=}.")
            self.add_item(item, config_data_dict=item_config_data_dict)

            # an item added while the plugin runs; run() does this for the others
            if self.alive:
                self._update_database_items()
                self._create_list_of_relevant_database_items()
                # an unchanged cached value would never reach the new item
                self._clean_item_cache(item)

        # handle all items with db_addon_info
        elif self.has_iattr(item.conf, 'db_addon_info'):
            if self.debug_log.parse:
                self.logger.debug(f"parse item={item.property.path} due to used item attribute 'db_addon_info'")
            self.add_item(
                item,
                config_data_dict={
                    'db_addon': 'info',
                    'db_addon_fct': f'info_{self.get_iattr_value(item.conf, "db_addon_info").lower()}',
                    'database_item': None,
                    'startup': True,
                    'cat': 'info',
                    'sub_cat': None,
                },
            )

        # handle all items with db_addon_admin
        elif self.has_iattr(item.conf, 'db_addon_admin'):
            if self.debug_log.parse:
                self.logger.debug(f"parse item={item.property.path} due to used item attribute 'db_addon_admin'")
            self.add_item(
                item,
                config_data_dict={
                    'db_addon': 'admin',
                    'db_addon_fct': f'admin_{self.get_iattr_value(item.conf, "db_addon_admin").lower()}',
                    'database_item': None,
                    'cat': 'admin',
                    'sub_cat': None,
                },
            )
            return self.update_item

        # Reference to 'update_item' for all database items to trigger calculation of on-change items
        elif self.has_iattr(item.conf, self.item_attribute_search_str):
            return self.update_item

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Handle updated item
        This method is called, if the value of an item has been updated by SmartHomeNG.
        It should write the changed value out to the device (hardware/interface) that is managed by this plugin.

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """

        if self._handle_pause_item(item, caller):
            return

        if self.alive and caller != self.get_fullname():
            # handle database items
            if item in self._database_items():
                self.logger.debug(
                    f' Updated Item {item.property.path} with value {item()} will be put to queue in approx. {self.onchange_delay_time}s resp. after startup.'
                )
                self.update_item_delay_deque.append([item, item(), int(time.time() + self.onchange_delay_time)])

            # handle admin items
            elif self.has_iattr(item.conf, 'db_addon_admin'):
                self.logger.debug(
                    f'update_item was called with item {item.property.path} from caller {caller}, source {source} and dest {dest}'
                )
                function = self.get_iattr_value(item.conf, 'db_addon_admin')
                if function == 'suspend':
                    self.suspend(bool(item()))
                # the others are triggered by True; a button sends False when it is released
                elif function == 'recalc_all' and item():
                    self.execute_items(option='all')
                    item(False, self.get_fullname())
                elif function == 'clean_cache_values' and item():
                    self._init_cache_dicts()
                    item(False, self.get_fullname())

    def _save_pickle(self, data) -> None:
        """Saves received data as pickle to given file"""

        if data and len(data) > 0:
            self.logger.debug(f"Start writing {data=} to '{self.data_storage_path}'")
            try:
                os.makedirs(os.path.dirname(self.data_storage_path), exist_ok=True)
                with open(self.data_storage_path, 'wb') as output:
                    pickle.dump(data, output, pickle.HIGHEST_PROTOCOL)
                self.logger.debug(f"Successfully wrote data to '{self.data_storage_path}'")
            except Exception as e:
                self.logger.debug(f"Unable to write data to '{self.data_storage_path}': {e}")

    def _read_pickle(self):
        """read a pickle file to gather data"""

        self.logger.debug(f"Start reading data from '{self.data_storage_path}'")

        if os.path.exists(self.data_storage_path):
            with open(self.data_storage_path, 'rb') as data:
                try:
                    data = pickle.load(data)
                    self.logger.debug(f'Successfully read data from {self.data_storage_path}')
                    return data
                except Exception as e:
                    self.logger.debug(f'Unable to read data from {self.data_storage_path}: {e}')
                    return None

        self.logger.debug(f"Unable to read data from {self.data_storage_path}: 'File/Path not existing'")
        return None

    def init_cache_data(self):
        """
        Empty the cache dicts and restore the start values of the periods, which save_cache_data() saved

        Only those hold until their period ends. A saved minimum or maximum would miss the changes made before
        run() is done, and a saved item id may belong to another item in a database which was changed meanwhile.
        """

        def create_items(d):
            n_d = {}
            for timeframe in d:
                n_d[timeframe] = {}
                for item_str in d[timeframe]:
                    item = self.items.return_item(item_str)
                    if item is not None:
                        n_d[timeframe][item] = d[timeframe][item_str]
            return n_d

        # init cache dicts
        self._init_cache_dicts()
        self.periods = self._period_starts(self._timestamp_to_datetime(time.time()).date())

        # read pickle and set data
        raw_data = self._read_pickle()

        if not isinstance(raw_data, dict):
            self.logger.info('Unable to extract db_addon data from pickle file. Start with empty cache.')
            return

        previous_values = raw_data.get('previous_values')
        stop_time = raw_data.get('stop_time')

        # onchange items of the periods which ended while stopped get a new value, even if the data are too old
        if stop_time:
            self.periods = self._period_starts(self._timestamp_to_datetime(stop_time).date())

        if not stop_time or (int(time.time()) - stop_time) > self.pickle_data_validity_time:
            self.logger.info('Data for db_addon read from pickle are expired. Start with empty cache.')
            return

        if isinstance(previous_values, dict):
            self.previous_values.update(create_items(previous_values))

    def save_cache_data(self):
        """save the data which is still valid after a restart, transform items in item_str"""

        def clean_items(d):
            n_d = {}
            for timeframe in d:
                n_d[timeframe] = {}
                for item in d[timeframe]:
                    n_d[timeframe][item.property.path] = d[timeframe][item]
            return n_d

        self._save_pickle({'previous_values': clean_items(self.previous_values), 'stop_time': int(time.time())})

    #########################################
    #           Item Handling
    #########################################

    def execute_due_items(self) -> None:
        """Execute all items, which are due"""

        self.execute_items()

    def execute_startup_items(self) -> None:
        """Execute all startup_items and set scheduler for delaying onchange items"""

        # execute item calculation
        self.execute_items(option='startup')

        # add scheduler for delayed working if onchange items
        self.scheduler_add(
            'onchange_delay',
            self.work_update_item_delay_deque,
            prio=3,
            cron=None,
            cycle=30,
            value=None,
            offset=None,
            next=None,
        )

    def execute_items(self, option: str = 'due', item: str = None):
        """Execute all items per option"""

        def _create_due_items() -> list:
            """Create list of items which are due and reset cache dicts"""

            # set für zu berechnende Items erstellen; die Caches und Items für onchange behandelt _start_new_periods
            _todo_items = set()

            # stündlich zu berechnende Items hinzufügen
            _todo_items.update(set(self._ondemand_hourly_items()))
            # cache dict leeren
            self.current_values[HOUR] = {}
            self.previous_values[HOUR] = {}

            # wenn aktuelle Stunde == 0, werden auch die täglichen Items berechnet
            if self.shtime.now().hour == 0:
                # item zur Aufgabeliste hinzufügen
                _todo_items.update(set(self._ondemand_daily_items()))

                # wenn zusätzlich der Wochentag == Montag, werden auch die wöchentlichen Items berechnet
                if self.shtime.weekday(self.shtime.today()) == 1:
                    # item zur Aufgabeliste hinzufügen
                    _todo_items.update(set(self._ondemand_weekly_items()))

                # wenn zusätzlich der erste Tage eines Monates ist, werden auch die monatlichen Items berechnet
                if self.shtime.now().day == 1:
                    # item zur Aufgabeliste hinzufügen
                    _todo_items.update(set(self._ondemand_monthly_items()))

                    # wenn zusätzlich der erste Monat ist, werden auch die jährlichen Items berechnet
                    if self.shtime.now().month == 1:
                        # item zur Aufgabeliste hinzufügen
                        _todo_items.update(set(self._ondemand_yearly_items()))

            return list(_todo_items)

        if self.debug_log.execute:
            self.logger.debug(f'execute_items called with {option=}')

        if self.suspended:
            self.logger.info(f'Plugin is suspended, nothing will be calculated for {option=}.')
            return False

        suspended_items = self._suspended_items()
        if len(suspended_items) > 0:
            self.logger.info(f'{len(suspended_items)} are suspended and will not be calculated.')

        todo_items = []
        if option == 'startup':
            todo_items = self._startup_items()
        elif option == 'static':
            todo_items = self._static_items()
        elif option == 'info':
            todo_items = self._info_items()
        elif option == 'ondemand':
            todo_items = self._ondemand_items()
        elif option == 'onchange':
            todo_items = self._onchange_items()
        elif option == 'all':
            todo_items = self._all_items()
        elif option == 'due':
            todo_items = _create_due_items()
        elif option == 'item':
            if isinstance(item, str):
                item = self.items.return_item(item)
            if isinstance(item, Item):
                todo_items = [item]
        else:
            self.logger.warning(f'Unknown {option=} for execute_items, nothing will be calculated.')
            return False

        # remove suspended items
        if option != 'item':
            todo_items = list(set(todo_items) - set(suspended_items))

        # put to queue
        self.logger.info(f'{len(todo_items)} items will be calculated for {option=}.')
        if self.debug_log.execute:
            self.logger.debug(f'Items to be calculated: {todo_items=}')
        [self.item_queue.put(i) for i in todo_items]
        return True

    def work_item_queue(self) -> None:
        """Handles item queue were all to be executed items were be placed in."""

        # an error must not end the loop, run() is not started again; a loop which outlived stop() ends here
        while self.alive and self._work_loop in (None, threading.current_thread()):
            # within 10 s of a period change, whether or not anything is queued
            try:
                self._start_new_periods()
            except Exception:
                self.logger.exception('Error while setting the onchange items of a new period.')

            # the value lists are shared by the items of one calculation run, later calls read the database again
            if self.item_queue.empty():
                self.value_list_raw_data = {}

            try:
                queue_entry = self.item_queue.get(True, 10)
                self.logger.debug(f'{queue_entry=}')
            except queue.Empty:
                self.active_queue_item = '-'
                continue

            if queue_entry is None:  # put by stop()
                continue

            try:
                if isinstance(queue_entry, tuple):
                    item, value, changed = queue_entry
                    self.logger.info(
                        f"# {self.item_queue.qsize() + 1} item(s) to do. || 'onchange' item={item.property.path} with {value=} will be processed."
                    )
                    self.active_queue_item = str(item.property.path)
                    self.handle_onchange(item, value, changed)
                else:
                    self.logger.info(
                        f"# {self.item_queue.qsize() + 1} item(s) to do. || 'on-demand' item={queue_entry.property.path} will be processed."
                    )
                    self.active_queue_item = str(queue_entry.property.path)
                    self.handle_ondemand(queue_entry)
            except Exception:
                self.logger.exception(f'Error while working on item {self.active_queue_item}, it is skipped.')

    def work_update_item_delay_deque(self):
        """check if entries in update_item_delay_deque are due, if so put it to working queue"""

        while self.update_item_delay_deque:
            update_time = self.update_item_delay_deque[0][2]
            if update_time <= int(time.time()):
                item, value, due = self.update_item_delay_deque.popleft()
                self.logger.info(
                    f"+ Updated item '{item.property.path}' with value {item()} is now due to be put to queue for processing. {self.item_queue.qsize() + 1} items to do."
                )
                self.item_queue.put((item, value, due - self.onchange_delay_time))
            else:
                self.logger.debug(f'Remaining {len(self.update_item_delay_deque)} items in deque are not due, yet.')
                break

    def handle_ondemand(self, item: Item) -> None:
        """
        Calculate value for requested item, fill cache dicts and set item value.

        :param item: Item for which value will be calculated
        """

        # get parameters
        item_config = self.get_item_config(item)

        if self.debug_log.ondemand:
            self.logger.debug(f'Item={item.property.path} with {item_config=}')

        db_addon_fct = item_config['db_addon_fct']
        db_addon_fct_cat = item_config['cat']
        db_addon_fct_sub_cat = item_config['sub_cat']
        database_item = item_config['database_item']
        query_params = item_config.get('query_params')
        if query_params:
            params = dict(query_params)
            params.update({'database_item': database_item})
        else:
            params = {}

        # set default result
        result = None

        if self.debug_log.ondemand:
            self.logger.debug(f'{db_addon_fct=} will _query_item with {params=}.')

        # handle all items of category 'verbrauch'
        if db_addon_fct_cat == 'verbrauch':
            result = self._handle_verbrauch(params)

            if result and result < 0:
                self.logger.info(
                    f'Result of item {item.property.path} with {db_addon_fct=} was negative. Something seems to be wrong.'
                )

        # handle all items of category 'zaehler'
        elif db_addon_fct_cat == 'zaehler':
            result = self._handle_zaehlerstand(params)

        # handle all items of category 'serie'
        elif db_addon_fct_cat == 'serie':
            # handle all items of sub_category 'verbrauch'
            if db_addon_fct_sub_cat == 'verbrauch':
                result = self._handle_verbrauch_serie(params)

            # handle all items of sub_category 'zaehler'
            elif db_addon_fct_sub_cat == 'zaehler':
                result = self._handle_zaehlerstand_serie(params)

            # handle items of sub_category 'summe' like 'serie_waermesumme_monat_24m'
            elif db_addon_fct_sub_cat == 'summe':
                result = self._handle_temp_sum_serie(params)

            # handle items of sub_category 'mittel_h1' and 'mittel_d_h' like 'serie_tagesmittelwert_stunde_30_0d' and 'serie_tagesmittelwert_tag_stunde_30d'
            elif db_addon_fct_sub_cat in ['mittel_h1', 'mittel_d_h']:
                result = self._value_list_series(params)

            # handle items of sub_category 'minmax', 'mittel_d' and 'mittel_h' like 'serie_minmax_monat_min_15m',
            # 'serie_tagesmittelwert_0d' and 'serie_tagesmittelwert_stunde_0d'
            elif db_addon_fct_sub_cat in ['minmax', 'mittel_d', 'mittel_h']:
                _result = self._query_item(**params)
                if _result == [[0, 0]]:  # no data in timeframe
                    result = []
                elif _result != [[None, None]]:  # not the error result
                    result = _result

        # handle all items of category 'tagesmittel'
        elif db_addon_fct_cat == 'tagesmittel':
            # handle all items of sub_category 'timeframe' like tagesmitteltemperatur_heute_minus1, and those of
            # sub_category 'onchange' like tagesmitteltemperatur_heute when they are calculated as a whole
            if db_addon_fct_sub_cat in ('timeframe', 'onchange'):
                _result = self._prepare_value_list(**params)

                if isinstance(_result, list):
                    result = _result[0][1]

            elif db_addon_fct_sub_cat == 'complex':
                result = self._value_list_series(params)

        # handle all items of category 'summe'
        elif db_addon_fct_cat == 'summe':
            new_params = {}
            for entry in ('threshold', 'variant', 'result', 'data_con_func'):
                if entry in params:
                    new_params.update({entry: params[entry]})
            result = self._handle_temp_sums(
                func=db_addon_fct,
                database_item=database_item,
                year=params.get('year'),
                month=params.get('month'),
                ignore_value_list=params.get('ignore_value_list'),
                params=new_params,
            )

        # handle info functions
        elif db_addon_fct == 'info_db_version':
            result = self._get_db_version()

        # handle general functions
        elif db_addon_fct == 'general_oldest_value':
            result = self._get_oldest_value(database_item)

        # handle oldest_log
        elif db_addon_fct == 'general_oldest_log':
            result = self._get_oldest_log(database_item)

        # handle everything else link db_request, minmax
        else:
            result = self._query_item(**params)[0][1]

        # log result
        if self.debug_log.ondemand:
            self.logger.debug(f"result is {result} for item '{item.property.path}' with '{db_addon_fct=}'")

        if result is None:
            self.logger.info('  Result was None; No item value will be set.')
            return

        # set item value and put data into plugin_item_dict
        self.logger.info(f"  Item value for '{item.property.path}' will be set to {result}")
        item_config = self.get_item_config(item)
        item_config.update({'value': result})
        item(result, self.get_fullname())

    @staticmethod
    def _period_starts(day: datetime.date) -> dict:
        """First day of the periods *day* belongs to, per timeframe."""
        return {
            DAY: day,
            WEEK: day - datetime.timedelta(days=day.weekday()),
            MONTH: day.replace(day=1),
            YEAR: day.replace(month=1, day=1),
        }

    def _start_new_periods(self) -> None:
        """
        Drop the cached values of the periods which have ended and set their onchange items to the value at
        the start of the new period: no consumption yet, and the value the database item holds for the others
        """
        periods = self._period_starts(self._timestamp_to_datetime(time.time()).date())
        ended = [timeframe for timeframe in periods if periods[timeframe] != self.periods[timeframe]]
        if not ended:
            return

        self.periods = periods
        for timeframe in ended:
            self.current_values[timeframe] = {}
            self.previous_values[timeframe] = {}
        if DAY in ended:
            # database_maxage removes log entries: read the oldest ones again, and warn again
            for cached in self.item_cache.values():
                for key in ('oldest_log', 'oldest_entry', 'oldest_aggregate', 'retention_warned'):
                    cached.pop(key, None)

        for item in self._onchange_items():
            item_config = self.get_item_config(item)
            if item_config['sub_cat'] != 'onchange' or item_config['suspended'] or self.suspended:
                continue
            timeframe = item_config['query_params']['timeframe']
            # parsed at runtime, the database item may still be the path given; nothing updates such an item
            if timeframe not in ended or not isinstance(item_config['database_item'], Item):
                continue

            if item_config['cat'] == 'verbrauch':
                value = 0
            else:
                database_item = item_config['database_item']
                if database_item.property.last_update_by.startswith('Init:'):
                    continue  # it has had no value of its own since the start
                value = database_item()
                if is_ignored(value, item_config['query_params'].get('ignore_value_list')):
                    continue  # no value of the new period yet, the first one which counts sets the item
                func = item_config['query_params'].get('func')
                # the query for the first change only sees the log entries made in the new period
                if func in ('min', 'max'):
                    key = self._extreme_cache_key(func, item_config['query_params'].get('ignore_value_list'))
                    self.current_values[timeframe].setdefault(database_item, {})[key] = value

            item_config.update({'value': value})
            item(value, self.get_fullname())

    def handle_onchange(self, updated_item: Item, value: float, changed: Union[int, None] = None) -> None:
        """
        Get item and item value for which an update has been detected, fill cache dicts and set item value.

        :param updated_item: Item which has been updated
        :param value: Value of updated item
        :param changed: timestamp of the change in seconds, None for now
        """

        def handle_minmax():
            cache_dict = self.current_values[timeframe]
            init = False

            if self.debug_log.onchange:
                self.logger.debug(
                    f"'minmax' Item={updated_item.property.path} with {func=} and {timeframe=} detected. Check for update of cache_dicts {cache_dict=} and item value."
                )

            # make sure, that database item is in cache dict
            if database_item not in cache_dict:
                cache_dict[database_item] = {}
            key = self._extreme_cache_key(func, ignore_value_list)

            # get _recent_value; if not already cached, create cache
            # a mean can't be carried on from one value to the next, it is queried at every change
            cached_value = None if func == 'avg' else cache_dict[database_item].get(key)
            if cached_value is None:
                if self.debug_log.onchange:
                    self.logger.debug(
                        f'{func} value for {timeframe=} of item={updated_item.property.path} not in cache dict. Query database.'
                    )

                query_params = {
                    'func': func,
                    'database_item': database_item,
                    'timeframe': timeframe,
                    'start': 0,
                    'end': 0,
                    'ignore_value_list': ignore_value_list,
                    'use_oldest_entry': True,
                }
                cached_value = self._query_item(**query_params)[0][1]

                if cached_value is None:
                    if self.debug_log.onchange:
                        self.logger.debug(
                            f'{func} value for {timeframe=} of item={updated_item.property.path} not available in database. Abort calculation.'
                        )
                    return

                init = True

            # if value not given
            if init:
                if self.debug_log.onchange:
                    self.logger.debug(
                        f'initial {func} value for {timeframe=} of item={item.property.path} with will be set to {cached_value}'
                    )
                cache_dict[database_item][key] = cached_value
                return cached_value

            # check value for update of cache dict min
            elif func == 'min' and value < cached_value:
                if self.debug_log.onchange:
                    self.logger.debug(
                        f'new value={value} lower then current min_value={cached_value} for {timeframe=}. cache_dict will be updated'
                    )
                cache_dict[database_item][key] = value
                return value

            # check value for update of cache dict max
            elif func == 'max' and value > cached_value:
                if self.debug_log.onchange:
                    self.logger.debug(
                        f'new value={value} higher then current max_value={cached_value} for {timeframe=}. cache_dict will be updated'
                    )
                cache_dict[database_item][key] = value
                return value

            # no impact
            if self.debug_log.onchange:
                self.logger.debug(f'new value={value} will not change max/min for period={timeframe}.')
            return None

        def handle_verbrauch():
            cache_dict = self.previous_values[timeframe]

            if self.debug_log.onchange:
                self.logger.debug(
                    f"'verbrauch' item {updated_item.property.path} with {func=} and {value=} detected. Check for update of cache_dicts {cache_dict=} and item value."
                )

            # get _cached_value for value at end of last period; if not already cached, create cache
            start_values = cache_dict.get(database_item)
            if not isinstance(start_values, dict):
                start_values = cache_dict[database_item] = {}
            key = str(ignore_value_list or '')  # the reading a query takes depends on the values it ignores
            cached_value = start_values.get(key)
            if cached_value is None:
                if self.debug_log.onchange:
                    self.logger.debug(
                        f'Most recent value for last {timeframe=} of item={updated_item.property.path} not in cache dict. Query database.'
                    )

                # try to get most recent value of last timeframe, assuming that this is the value at end of last timeframe
                query_params = {
                    'database_item': database_item,
                    'timeframe': timeframe,
                    'start': 1,
                    'end': 1,
                    'ignore_value_list': ignore_value_list,
                    'use_oldest_entry': True,
                }
                cached_value = self._handle_zaehlerstand(query_params)

                if cached_value is None:
                    self.logger.info(
                        f'Most recent value for last {timeframe} of item={updated_item.property.path} not available in database. Abort calculation.'
                    )
                    return

                start_values[key] = cached_value
                if self.debug_log.onchange:
                    self.logger.debug(
                        f'Value for Item={updated_item.property.path} at end of last {timeframe} not in cache dict. Value={cached_value} has been added.'
                    )

            # calculate value, set item value, put data into plugin_item_dict
            _new_value = value - cached_value
            return _new_value if isinstance(_new_value, int) else round(_new_value, 2)

        def handle_tagesmittel():
            # the mean of today so far, calculated as for the days which have passed
            result = self._prepare_value_list(
                database_item=database_item,
                timeframe='day',
                start=0,
                end=0,
                ignore_value_list=ignore_value_list,
                data_con_func='first_hour_avg_day',
            )

            if isinstance(result, list):
                return result[0][1]

        if self.suspended:
            return

        if self.debug_log.onchange:
            self.logger.debug(f'called with updated_item={updated_item.property.path} and value={value}.')

        self._start_new_periods()

        relevant_item_list = set(self.get_item_list('database_item', updated_item)) & set(
            self.get_item_list('on', 'change')
        )

        if self.debug_log.onchange:
            self.logger.debug(f'Following items were identified for update: {relevant_item_list}.')

        # one result per value: the first item updates the cache, the others would find nothing new there
        results = {}

        for item in relevant_item_list:
            item_config = self.get_item_config(item)
            if self.debug_log.onchange:
                self.logger.debug(f'Item={item.property.path} with {item_config=}')
            db_addon_fct_cat = item_config['cat']
            db_addon_fct_sub_cat = item_config['sub_cat']
            database_item = item_config['database_item']
            timeframe = item_config['query_params']['timeframe']
            func = item_config['query_params'].get('func')
            ignore_value_list = item_config['query_params'].get('ignore_value_list')
            new_value = None

            if item_config.get('suspended'):
                continue

            # handle all on_demand functions
            if db_addon_fct_sub_cat != 'onchange':
                if self.debug_log.onchange:
                    self.logger.debug('on demand function detected. Skip update.')
                continue

            # a change which waited across the end of a period does not belong to the running one
            if changed is not None and self._timestamp_to_datetime(changed).date() < self.periods[timeframe]:
                continue

            # the queries leave such a value out, so does the update; a daily mean is queried anew
            if db_addon_fct_cat != 'tagesmittel' and is_ignored(value, ignore_value_list):
                if self.debug_log.onchange:
                    self.logger.debug(f"{value=} is ignored for item '{item.property.path}', it keeps its value.")
                continue

            result_key = (db_addon_fct_cat, timeframe, func, str(ignore_value_list or ''))
            if result_key in results:
                new_value = results[result_key]

            # handle onchange tagesmittel items like tagesmitteltemperatur_heute
            elif db_addon_fct_cat == 'tagesmittel':
                new_value = results[result_key] = handle_tagesmittel()

            # handle all onchange wertehistorie items like minmax_heute_max, minmax_heute_min, minmax_woche_max, minmax_woche_min.....
            elif db_addon_fct_cat == 'wertehistorie':
                new_value = results[result_key] = handle_minmax()

            # handle onchange verbrauch items like verbrauch_heute
            elif db_addon_fct_cat == 'verbrauch':
                new_value = results[result_key] = handle_verbrauch()

            if new_value is None:
                if self.debug_log.onchange:
                    self.logger.debug(f"No new value for item '{item.property.path}', it keeps its value.")
                continue

            self.logger.info(f"  Item value for '{item.property.path}' with func={func} will be set to {new_value}")
            item_config = self.get_item_config(item)
            item_config.update({'value': new_value})
            item(new_value, self.get_fullname())

    def _update_database_items(self) -> None:
        """Turns given as database_item path into database_items"""
        for item in self._database_item_path_items():
            item_config = self.get_item_config(item)
            database_item_path = item_config.get('database_item')
            database_item = self.items.return_item(database_item_path)

            if database_item is None:
                self.logger.warning(
                    f"Database-Item for Item with config item path for Database-Item {database_item_path!r} not found. Item '{item.property.path}' will be removed from plugin."
                )
                self.remove_item(item)
            else:
                item_config.update({'database_item': database_item})
                db_addon_startup = bool(self.get_iattr_value(database_item.conf, 'db_addon_startup'))
                del item_config['database_item_path']
                if db_addon_startup:
                    item_config.update({'startup': True})

    def suspend(self, state: bool) -> bool:
        """
        Suspend or resume all calculations, the plugin keeps running

        :param state: True to suspend
        :return: the state
        """
        if state != self.suspended:
            self.suspended = state
            if state:
                self.logger.info('Plugin is suspended, no items will be calculated.')
                self._clear_queue()
            else:
                self.logger.info('Plugin is no longer suspended.')
                # the cached values miss what changed meanwhile
                self._init_cache_dicts()

        # the suspend items show the state, whoever has changed it
        for item in self._suspend_items():
            item(state, self.get_fullname())
        return state

    def _suspend_item_calculation(self, item: Union[str, Item], suspended: bool = False) -> Union[bool, None]:
        """suspend calculation of dedicated item"""
        if isinstance(item, str):
            item = self.items.return_item(item)

        if not isinstance(item, Item):
            return

        item_config = self.get_item_config(item)
        item_config['suspended'] = suspended
        if not suspended:
            # the cached values miss what changed meanwhile
            self._clean_item_cache(item)
        return suspended

    def _create_list_of_relevant_database_items(self):
        """creates list of all relevant database items for further reference"""
        _database_items = set()
        for item in self.get_item_list('database_item'):
            item_config = self.get_item_config(item)
            database_item = item_config.get('database_item')
            if database_item is not None:
                _database_items.add(database_item)
        self.database_item_list = list(_database_items)

    @property
    def log_level(self) -> int:
        return self.logger.getEffectiveLevel()

    def queue_backlog(self) -> int:
        return self.item_queue.qsize()

    def db_version(self) -> str:
        return self._get_db_version()

    def _startup_items(self) -> list:
        return self.get_item_list('startup', True)

    def _onchange_items(self) -> list:
        return self.get_item_list('on', 'change')

    def _ondemand_items(self) -> list:
        return self.get_item_list('on', 'demand')

    def _ondemand_hourly_items(self) -> list:
        return list(set(self._ondemand_items()) & set(self._hourly_items()))

    def _ondemand_daily_items(self) -> list:
        return list(set(self._ondemand_items()) & set(self._daily_items()))

    def _ondemand_weekly_items(self) -> list:
        return list(set(self._ondemand_items()) & set(self._weekly_items()))

    def _ondemand_monthly_items(self) -> list:
        return list(set(self._ondemand_items()) & set(self._monthly_items()))

    def _ondemand_yearly_items(self) -> list:
        return list(set(self._ondemand_items()) & set(self._yearly_items()))

    def _hourly_items(self) -> list:
        return self.get_item_list('cycle', 'hourly')

    def _daily_items(self) -> list:
        return self.get_item_list('cycle', 'daily')

    def _weekly_items(self) -> list:
        return self.get_item_list('cycle', 'weekly')

    def _monthly_items(self) -> list:
        return self.get_item_list('cycle', 'monthly')

    def _yearly_items(self) -> list:
        return self.get_item_list('cycle', 'yearly')

    def _static_items(self) -> list:
        return self.get_item_list('cycle', 'static')

    def _suspend_items(self) -> list:
        return self.get_item_list('db_addon_fct', 'admin_suspend')

    def _admin_items(self) -> list:
        return self.get_item_list('db_addon', 'admin')

    def _info_items(self) -> list:
        return self.get_item_list('db_addon', 'info')

    def _database_items(self) -> list:
        return self.database_item_list

    def _database_item_path_items(self) -> list:
        return self.get_item_list('database_item_path', True)

    def _suspended_items(self) -> list:
        return self.get_item_list('suspended', True)

    def _all_items(self) -> list:
        # return self._ondemand_items() + self._onchange_items() + self._static_items() + self._admin_items() + self._info_items()
        return self.get_item_list('db_addon', 'function')

    #########################################
    #   Public functions / Using item_path
    #########################################

    def gruenlandtemperatursumme(
        self, item_path: str, year: Union[int, str] = None, ignore_value_list: list = None, result: str = 'total'
    ) -> Union[int, None]:
        """
        Query database for gruenlandtemperatursumme for given year or year
        https://de.wikipedia.org/wiki/Gr%C3%BCnlandtemperatursumme

        Beim Grünland wird die Wärmesumme nach Ernst und Loeper benutzt, um den Vegetationsbeginn und somit den Termin von Duengemaßnahmen zu bestimmen.
        Dabei erfolgt die Aufsummierung der Tagesmitteltemperaturen über 0 °C, wobei der Januar mit 0.5 und der Februar mit 0.75 gewichtet wird.
        Bei einer Wärmesumme von 200 Grad ist eine Düngung angesagt.

        :param item_path: item object or item_id for which the query should be done
        :param year: year the gruenlandtemperatursumme should be calculated for
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :param result: total-Gesamtwert, month-Serie mit Monatswerten, day-Serie mit Tageswerten (default: total)
        :return: gruenlandtemperatursumme
        """

        item = self.items.return_item(item_path)
        if item is not None:
            return self._handle_temp_sums(
                func='gruenlandtempsumme',
                database_item=item,
                year=year,
                ignore_value_list=ignore_value_list,
                params={'result': result},
            )

    def waermesumme(
        self,
        item_path: str,
        year: Union[int, str] = None,
        month: Union[int, str] = None,
        ignore_value_list: list = None,
        threshold: int = 0,
        result: str = 'total',
    ) -> Union[int, None]:
        """
        Query database for waermesumme for given year or year/month
        https://de.wikipedia.org/wiki/W%C3%A4rmesumme

        :param item_path: item object or item_id for which the query should be done
        :param year: year the waermesumme should be calculated for
        :param month: month the waermesumme should be calculated for
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :param threshold: threshold for temperature
        :param result: total-Gesamtwert, month-Serie mit Monatswerten, day-Serie mit Tageswerten (default: total)
        :return: waermesumme
        """

        item = self.items.return_item(item_path)
        if item is not None:
            return self._handle_temp_sums(
                func='waermesumme',
                database_item=item,
                year=year,
                month=month,
                ignore_value_list=ignore_value_list,
                params={'threshold': threshold, 'result': result},
            )

    def kaeltesumme(
        self,
        item_path: str,
        year: Union[int, str] = None,
        month: Union[int, str] = None,
        ignore_value_list: list = None,
        result: str = 'total',
    ) -> Union[int, None]:
        """
        Query database for kaeltesumme for given year or year/month
        https://de.wikipedia.org/wiki/K%C3%A4ltesumme

        :param item_path: item object or item_id for which the query should be done
        :param year: year in which the winter starts (September 21st to March 22nd of the next year), with month
            the year of that month; None or 'current' for the latest winter or month
        :param month: month the kaeltesumme should be calculated for
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :param result: total-Gesamtwert, month-Serie mit Monatswerten, day-Serie mit Tageswerten (default: total)
        :return: kaeltesumme
        """

        item = self.items.return_item(item_path)
        if item is not None:
            return self._handle_temp_sums(
                func='kaeltesumme',
                database_item=item,
                year=year,
                month=month,
                ignore_value_list=ignore_value_list,
                params={'result': result},
            )

    def wachstumsgradtage(
        self,
        item_path: str,
        year: Union[int, str] = None,
        ignore_value_list: list = None,
        variant: int = 0,
        threshold: int = 10,
        result: str = 'total',
    ) -> Union[int, None]:
        """
        Query database for wachstumsgradtage
        https://de.wikipedia.org/wiki/Wachstumsgradtag

        :param item_path: item object or item_id for which the query should be done
        :param year: year the wachstumsgradtage should be calculated for
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :param variant: variant to be used
        :param threshold: Temperature in °C as threshold: Ein Tage mit einer Tagesdurchschnittstemperatur oberhalb des Schwellenwertes gilt als Wachstumsgradtag
        :param result: total-Gesamtwert, month-Serie mit Monatswerten, day-Serie mit Tageswerten (default: total)
        :return: wachstumsgradtage
        """

        item = self.items.return_item(item_path)
        if item is not None:
            return self._handle_temp_sums(
                func='wachstumsgradtage',
                database_item=item,
                year=year,
                ignore_value_list=ignore_value_list,
                params={'threshold': threshold, 'variant': variant, 'result': result},
            )

    def temperaturserie(
        self,
        item_path: str,
        year: Union[int, str] = None,
        ignore_value_list: list = None,
        data_con_func: str = 'first_hour_avg_day',
    ) -> Union[list, None]:
        """
        Query database for temperaturserie

        :param item_path: item object or item_id for which the query should be done
        :param year: year the wachstumsgradtage should be calculated for
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :param data_con_func: data concentration function
        :return: temperature series
        """

        item = self.items.return_item(item_path)
        if item is not None:
            return self._handle_temp_sums(
                func='temperaturserie',
                database_item=item,
                year=year,
                ignore_value_list=ignore_value_list,
                params={'data_con_func': data_con_func},
            )

    def query_item(
        self,
        func: str,
        item_path: str,
        timeframe: str,
        start: int = None,
        end: int = 0,
        group: str = None,
        group2: str = None,
        ignore_value_list=None,
    ) -> list:
        """
        Query database, format response and return it

        :param func: function, defined in query_item method to be used at query
        :param item_path: item str or item_id for which the query should be done
        :param timeframe: time increment für definition of start, end, count (day, week, month, year)
        :param start: start of timeframe (oldest) for query given in x time increments (default = None, meaning complete database)
        :param end: end of timeframe (newest) for query given in x time increments (default = 0, meaning today, end of last week, end of last month, end of last year)
        :param group: first grouping parameter (default = None, possible values: day, week, month, year)
        :param group2: second grouping parameter (default = None, possible values: day, week, month, year)
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query

        :return: formatted query response
        """

        item = self.items.return_item(item_path)
        if item is None:
            return []

        return self._query_item(func, item, timeframe, start, end, group, group2, ignore_value_list)

    def fetch_log(
        self,
        func: str,
        item_path: str,
        timeframe: str,
        start: int = None,
        end: int = 0,
        count: int = None,
        group: str = None,
        group2: str = None,
        ignore_value_list=None,
    ) -> list:
        """
        Query database, format response and return it

        :param func: sql function to be used at query
        :param item_path: item str or item_id for which the query should be done
        :param timeframe: time increment für definition of start, end, count (day, week, month, year)
        :param start: start of timeframe (oldest) for query given in x time increments (default = None, meaning complete database)
        :param end: end of timeframe (newest) for query given in x time increments (default = 0, meaning today, end of last week, end of last month, end of last year)
        :param count: start of timeframe defined by number of time increments starting from end to the left (into the past)
        :param group: first grouping parameter (default = None, possible values: day, week, month, year)
        :param group2: second grouping parameter (default = None, possible values: day, week, month, year)
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query

        :return: formatted query response
        """
        item = self.items.return_item(item_path)

        if count:
            start = end + count

        # start None queries from the oldest entry, end 0 up to today
        if item is not None:
            return self._query_item(
                func=func,
                database_item=item,
                timeframe=timeframe,
                start=start,
                end=end,
                group=group,
                group2=group2,
                ignore_value_list=ignore_value_list,
            )
        else:
            return []

    def fetch_raw(self, query: str, params: dict = None) -> Union[list, None]:
        """
        Fetch database with given query string and params

        :param query: database query to be executed
        :param params: query parameters

        :return: result of database query
        """

        if params is None:
            params = {}

        formatted_sql = sqlvalidator.format_sql(query)
        sql_query = sqlvalidator.parse(formatted_sql)

        if not sql_query.is_valid():
            self.logger.error(f'fetch_raw: Validation of query failed with error: {sql_query.errors}')
            return

        return self._fetchall(query, params)

    ##############################################
    #   Calculation methods / Using Item Object
    ##############################################

    def _handle_verbrauch(self, query_params: dict) -> Union[None, float]:
        """
        Ermittlung des Verbrauches innerhalb eines Zeitraumes

        Die Vorgehensweise ist:
            - Endwert / Endzählerstand: Abfrage des letzten Eintrages (Zählerstandes) bis zum Ende des Zeitraumes
                - Stammt er nicht aus dem Abfragezeitraum, wurde nichts verbraucht -> Rückgabe von 0
            - Startwert / Anfangszählerstand: Abfrage des letzten Eintrages (Zählerstandes) vor dem Abfragezeitraum
                - Ergibt diese Abfrage einen Wert, entspricht dieser dem Anfangszählerstand
                - Beginnt die Aufzeichnung erst im oder nach dem Abfragezeitraum, Anfangszählerstand = 0
                - Scheitert diese Abfrage, gibt es kein Ergebnis
        """

        # define start, end for verbrauch_jahreszeitraum_timedelta like 'verbrauch_jahreszeitraum_minus1'
        if 'timedelta' in query_params:
            timedelta = query_params.pop('timedelta')
            today = self.shtime.today(offset=0)
            start_date = self.shtime.beginning_of_year(offset=-timedelta)
            end_date = today - relativedelta(years=timedelta)
            # the consumption is counted from the reading at the end of period `start`, the day before January 1st
            start = (today - start_date).days + 1
            end = (today - end_date).days
            query_params.update({'start': start, 'end': end})

        # calculate consumption
        if self.debug_log.prepare:
            self.logger.debug(f'called with {query_params=}')

        # extract start and end out of query_params
        _start = query_params.pop('start')
        _end = query_params.pop('end')

        # get value for end and check it: the latest reading up to the end, the last period need not have one
        query_params.update({'func': 'last_before', 'start': _end, 'end': _end})
        time_end, value_end = self._query_item(**query_params)[0]

        if self.debug_log.prepare:
            self.logger.debug(f'{value_end=}')

        if value_end is None or value_end == 0:
            return value_end

        # without a reading since the start nothing was consumed; the start value may be missing then
        if time_end <= self._get_start_end_as_timestamp(query_params['timeframe'], _start, _start)[1]:
            return 0

        # get value for start and check it
        # ToDo: Check if right start and end is used
        value_start = self._handle_zaehlerstand({**query_params, 'start': _start, 'end': _start})
        if self.debug_log.prepare:
            self.logger.debug(f'{value_start=}')

        # without the start value there is no consumption to tell
        if value_start is None:
            return None

        # calculate consumption
        consumption = value_end - value_start

        if isinstance(consumption, float):
            if consumption.is_integer():
                consumption = int(consumption)
            else:
                consumption = round(consumption, 2)

        if self.debug_log.prepare:
            self.logger.debug(f'{consumption=}')

        return consumption

    def _handle_verbrauch_serie(self, query_params: dict) -> Union[list, None]:
        """Ermittlung einer Serie von Verbräuchen der letzten x abgeschlossenen Zeiträume, None bei Fehlern"""

        database_item = query_params['database_item']
        timeframe = query_params['timeframe']
        start = query_params['start']
        ignore_value_list = query_params.get('ignore_value_list')
        periods = range(start, 0, -1)

        # periods whose raw data native retention dropped come from the continuous aggregate, one by one
        if self._db_plugin and self._db_plugin._native_cagg_view(database_item) is not None:
            series = []
            for i in periods:
                value = self._handle_verbrauch(
                    {
                        'database_item': database_item,
                        'timeframe': timeframe,
                        'start': i + 1,
                        'end': i,
                        'ignore_value_list': ignore_value_list,
                    }
                )
                series.append([self._get_start_end_as_timestamp(timeframe, i + 1, i)[1], value])
            return series

        begin = {k: self._get_start_end_as_timestamp(timeframe, k, k)[0] for k in range(start + 2)}
        readings = self._query_readings(database_item, [begin[k] for k in range(start + 1)], ignore_value_list)
        if readings is None:
            return None
        oldest = self._get_oldest_data(database_item)

        series = []
        for i in periods:
            value = None
            if self._is_covered(oldest, begin[i], begin[i - 1]):
                logged, reading = readings.get(begin[i - 1], (None, None))
                # without a reading within the period nothing was consumed
                value_end = reading if reading is not None and logged >= begin[i] else 0
                value = value_end
                if value_end:
                    value_start = readings.get(begin[i], (None, None))[1] or 0
                    value = self._round_reading(value_end - value_start)
            series.append([begin[i - 1], value])

        return series

    def _handle_zaehlerstand(self, query_params: dict) -> Union[float, int, None]:
        """
        Ermittlung des Zählerstandes zu Beginn des Zeitraumes

        Die Vorgehensweise ist:
            - Abfrage des letzten Eintrages vor dem Beginn des Zeitraums
            - Beginnt die Aufzeichnung erst danach, ist der Zählerstand 0
            - Scheitert die Abfrage, ist das Ergebnis None
        """
        # change db query function
        query_params.update({'func': 'last_before'})

        # log final query_params
        if self.debug_log.prepare:
            self.logger.debug(f'called with {query_params=}')

        # a log which begins after the period has no reading for it, which is no failed query
        oldest = self._get_oldest_data(query_params['database_item'])
        ts_end = self._get_start_end_as_timestamp(
            query_params['timeframe'], query_params.get('start'), query_params.get('end', 0)
        )[1]
        if oldest is not None and ts_end is not None and ts_end < oldest:
            return 0

        # get last value of timeframe; 'last_before' has no start the log would have to reach back to
        last_value = self._query_item(**{**query_params, 'use_oldest_entry': True})[0][1]

        if self.debug_log.prepare:
            self.logger.debug(f'{last_value=}')

        if last_value is None:
            self.logger.info(f'No meter reading of item={query_params["database_item"].property.path} available.')
            return None

        if isinstance(last_value, float):
            if last_value.is_integer():
                last_value = int(last_value)
            else:
                last_value = round(last_value, 2)

        return last_value

    def _handle_zaehlerstand_serie(self, query_params: dict) -> Union[list, None]:
        """Ermittlung der Zählerstände zum Ende der letzten x abgeschlossenen Zeiträume, None bei Fehlern"""

        database_item = query_params['database_item']
        timeframe = query_params['timeframe']
        start = query_params['start']
        ignore_value_list = query_params.get('ignore_value_list')
        periods = range(start, 0, -1)

        # periods whose raw data native retention dropped come from the continuous aggregate, one by one
        if self._db_plugin and self._db_plugin._native_cagg_view(database_item) is not None:
            series = []
            for i in periods:
                value = self._handle_zaehlerstand(
                    {
                        'database_item': database_item,
                        'timeframe': timeframe,
                        'start': i,
                        'end': i,
                        'ignore_value_list': ignore_value_list,
                    }
                )
                begins = self._get_start_end_as_timestamp(timeframe, i, i)[0]
                # a period whose raw data is gone has no value, anything else is a failed query
                if value is None:
                    bounds = self._retention_bounds(database_item, self._get_itemid(database_item))
                    if bounds is None or not raw_data_dropped(begins, *bounds):
                        return None
                series.append([begins, value])
            return series

        begin = {k: self._get_start_end_as_timestamp(timeframe, k, k)[0] for k in range(start + 1)}
        readings = self._query_readings(database_item, [begin[k] for k in range(start)], ignore_value_list)
        if readings is None:
            return None

        series = []
        for i in periods:
            value = self._round_reading(readings.get(begin[i - 1], (None, None))[1] or 0)
            series.append([begin[i], value])

        return series

    def _query_readings(
        self, database_item: Item, boundaries: list, ignore_value_list: Union[list, None] = None
    ) -> Union[dict, None]:
        """
        Read the latest reading up to each of *boundaries* with a single query, data gaps have none

        :param database_item: item whose log is read
        :param boundaries: timestamps in milliseconds
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :return: {boundary: (time, value)} for the boundaries which have an entry, None on errors
        """
        item_id = self._get_itemid(database_item)
        if not item_id:
            self.logger.error(f'DB ItemId for item={database_item.property.path} not found. Query cancelled.')
            return None
        if self._db_plugin and self._db_plugin._buffer_mgr.pending_count(database_item):
            self._db_plugin._dump(items=[database_item])

        where = 'item_id = :item_id AND val_num IS NOT NULL'
        for entry in ignore_value_list or []:
            where = f'{where} AND val_num {entry.strip()}'

        # each branch is one descending seek in the index on (item_id, time); sqlite allows ORDER BY and
        # LIMIT within a UNION only inside a subquery
        branch = (
            '(SELECT {n} AS n, time, val_num FROM log WHERE {where} AND time <= :ts_{n} ORDER BY time DESC LIMIT 1)'
        )
        if str(self.db_driver).lower() == 'sqlite3':
            branch = f'SELECT * FROM {branch} AS reading_{{n}}'
        query = ' UNION ALL '.join(branch.format(n=n, where=where) for n in range(len(boundaries)))
        params = {'item_id': item_id, **{f'ts_{n}': ts for n, ts in enumerate(boundaries)}}

        rows = self._fetchall(query, params)
        if rows is None:
            return None
        readings = {}
        for n, logged, value in rows:
            if value is not None:
                value = round(float(value), 2)
            readings[boundaries[int(n)]] = (logged, value)
        return readings

    def _is_covered(self, oldest: Union[int, None], ts_start: int, ts_end: int) -> bool:
        """True if a query from *ts_start* to *ts_end* is answered for an item with data since *oldest*"""
        return oldest is not None and ts_end >= oldest and (ts_start >= oldest or self.use_oldest_entry)

    @staticmethod
    def _round_reading(value: Union[int, float]) -> Union[int, float]:
        """*value* with two decimals, as int if it is a whole number"""
        return int(value) if float(value).is_integer() else round(value, 2)

    def _handle_temp_sum_serie(self, params: dict) -> Union[list, None]:
        """
        Wärme- or Kältesumme of each month since params['start'] months ago, calculated like the single values

        :return: [timestamp in ms, sum] per month, None without data
        """
        ts_start, _ = self._get_start_end_as_timestamp(params['timeframe'], params['start'], params['end'])
        months = self._handle_temp_sums(
            func=params['func'],
            database_item=params['database_item'],
            ignore_value_list=params.get('ignore_value_list', []),
            params={'result': 'month'},
            first_day=self._timestamp_to_datetime(ts_start / 1000).date(),
        )
        return None if months is None else [[int(timestamp * 1000), value] for timestamp, value in months]

    def _value_list_series(self, params: dict) -> Union[list, None]:
        """
        _prepare_value_list as item value, with timestamps in ms like the series queried from the database

        The calculations based on _prepare_value_list use its timestamps in seconds.

        :return: [timestamp in ms, value, ...] per hour or day, None without data
        """
        values = self._prepare_value_list(**params)
        return None if values is None else [[timestamp * 1000, *rest] for timestamp, *rest in values]

    def _handle_temp_sums(
        self,
        func: str,
        database_item: Item,
        year: Union[int, str] = None,
        month: Union[int, str] = None,
        ignore_value_list: list = None,
        params: dict = None,
        first_day: Union[datetime.date, None] = None,
    ) -> Union[list, None]:
        """
        Calculates diverse temperature sums and day counts

        :param func: defines which temperature sum or count should be calculated
        :param database_item: item object or item_id for which the query should be done
        :param year: year the temperature should be calculated for
        :param month: month the temperature should be calculated for
        :param params: params to be used for executing function (see below)
        :param first_day: for a series: the days from this one up to today, instead of those of year and month
        :return: temperature sum or day count

        - kaeltesumme: Kältesumme nach https://de.wikipedia.org/wiki/K%C3%A4ltesumme
                params: result
        - waermesumme: Wärmesumme https://de.wikipedia.org/wiki/W%C3%A4rmesumme
                params: threshold, result
        - gruenlandtempsumme: Grünlandtemperatursumme: https://de.wikipedia.org/wiki/Gr%C3%BCnlandtemperatursumme
                params: result
        - wachstumsgradtage: Wachstumsgradtage https://de.wikipedia.org/wiki/Wachstumsgradtag
                params: year, threshold, variant, result
        - temperaturserie: Temperaturserie provide list of lists having timestamp and temperature(s) per day
                params: data_con_func
        - wuestentage: Wüstentage, Anzahl der Tage  mit Tmax ≥ 35 °C
        - heisse_tage: Heiße Tage, Anzahl der Tage  mit Tmax ≥ 30 °C
        - tropennaechte: Tropennächte, Anzahl der Tage  mit Tmin ≥ 20 °C
        - sommertage: Sommertage, Anzahl der Tage  mit Tmax ≥ 25 °C
        - heiztage: Heiztage, Anzahl der Tage  mit Tmed < 15 °C / 12 °C
        - vegetationstage: Vegetationstage, Anzahl der Tage  mit Tmed ≥ 5 °C
        - frosttage: Frosttage, Anzahl der Tage mit Tmin < 0 °C
        - eistage: Eistage, Anzahl der Tage  mit Tmax < 0 °C
        """

        timeframe = {1: ((0, 9, 21), (1, 3, 22)), 2: ((0, 1, 1), (0, 9, 21)), 3: ((0, 1, 1), (0, 12, 31))}

        defaults = {
            'kaeltesumme': {'start_end': timeframe[1], 'data_con_func': 'first_hour_avg_day'},
            'waermesumme': {'start_end': timeframe[2], 'data_con_func': 'first_hour_avg_day'},
            'gruenlandtempsumme': {'start_end': timeframe[2], 'data_con_func': 'first_hour_avg_day'},
            'wachstumsgradtage': {'start_end': timeframe[2], 'data_con_func': 'minmax_day'},
            'temperaturserie': {'start_end': timeframe[2], 'data_con_func': params.get('data_con_func', 'avg_hour')},
            'wuestentage': {'start_end': timeframe[3], 'data_con_func': 'minmax_day'},
            'heisse_tage': {'start_end': timeframe[3], 'data_con_func': 'minmax_day'},
            'tropennaechte': {'start_end': timeframe[3], 'data_con_func': 'minmax_day'},
            'sommertage': {'start_end': timeframe[3], 'data_con_func': 'minmax_day'},
            'heiztage': {'start_end': timeframe[3], 'data_con_func': 'first_hour_avg_day'},
            'vegetationstage': {'start_end': timeframe[3], 'data_con_func': 'first_hour_avg_day'},
            'frosttage': {'start_end': timeframe[3], 'data_con_func': 'minmax_day'},
            'eistage': {'start_end': timeframe[3], 'data_con_func': 'minmax_day'},
        }

        if not params:
            params = dict()

        def kaeltesumme() -> Union[list, float, None]:
            """Berechnung der Kältesumme durch Akkumulieren aller negativen Tagesdurchschnittstemperaturen im Abfragezeitraum

            result 'total': Rückgabe als Gesamtwert
            result 'month': Rückgabe als Liste mit kumulierten Werten pro Monat [['timestamp1', 'kumulierter Wert am Ende von Monat1'], ['timestamp2', ''kumulierter Wert am Ende von Monat2', [...], ...]
            result 'day': Rückgabe als Liste mit kumulierten Werten pro Tag [['timestamp1', 'kumulierter Wert am Ende von Tag1'], ['timestamp2', ''kumulierter Wert am Ende von Tag2', [...], ...]
            """

            # define defaults
            ks_total = 0
            ks_serie_day = []
            ks_serie_month = {}

            # get result type
            result = params.get('result', 'total')

            # akkumulieren alle Werte, kleiner 0
            for entry in raw_data:
                timestamp, value = entry

                # limit values to negtive values
                ks_day = min(0, value)

                # create total value of kaeltesumme
                ks_total -= ks_day

                # create series kaeltesumme per day
                ks_serie_day.append([timestamp, round(ks_day, 1)])

                # create series kaeltesumme per month
                _dt = datetime.datetime.fromtimestamp(timestamp)
                _dt = _dt.replace(day=1, minute=0, hour=0)
                _timestamp = self._datetime_to_timestamp(_dt)
                ks_serie_month[_timestamp] = ks_serie_month.get(_timestamp, 0) + ks_day

            # return result
            if result == 'day':
                return ks_serie_day
            elif result == 'month':
                return [[k, round(v, 1)] for k, v in ks_serie_month.items()]
            return int(round(ks_total, 0))

        def waermesumme() -> Union[list, float, None]:
            """Berechnung der Wärmesumme durch Akkumulieren aller Tagesdurchschnittstemperaturen im Abfragezeitraum, die größer/gleich dem Schwellenwert sind

            threshold: Schwellwert
            result 'total': Rückgabe als Gesamtwert
            result 'month': Rückgabe als Liste mit kumulierten Werten pro Monat [['timestamp1', 'kumulierter Wert am Ende von Monat1'], ['timestamp2', ''kumulierter Wert am Ende von Monat2', [...], ...]
            result 'day': Rückgabe als Liste mit kumulierten Werten pro Tag [['timestamp1', 'kumulierter Wert am Ende von Tag1'], ['timestamp2', ''kumulierter Wert am Ende von Tag2', [...], ...]
            """

            # get threshold and set to min 0
            threshold = max(params.get('threshold', 10), 0)

            # get result type
            result = params.get('result', 'total')

            # define defaults
            ws_total = 0
            ws_serie_day = []
            ws_serie_month = {}

            # akkumulieren alle Werte, größer/gleich Schwellenwert
            for entry in raw_data:
                timestamp, value = entry

                # limit values per threshold
                ws_day = value if value >= threshold else 0

                # create total value of waermesumme
                ws_total += ws_day

                # create series kaeltesumme per day
                ws_serie_day.append([timestamp, round(ws_day, 1)])

                # create series kaeltesumme per month
                _dt = datetime.datetime.fromtimestamp(timestamp)
                _dt = _dt.replace(day=1, minute=0, hour=0)
                _timestamp = self._datetime_to_timestamp(_dt)
                ws_serie_month[_timestamp] = ws_serie_month.get(_timestamp, 0) + ws_day

            # return result
            if result == 'day':
                return ws_serie_day
            elif result == 'month':
                return [[k, round(v, 1)] for k, v in ws_serie_month.items()]
            return int(round(ws_total, 0))

        def gruenlandtempsumme() -> Union[list, float, None]:
            """Berechnung der Grünlandtemperatursumme durch Akkumulieren alle positiven Tagesmitteltemperaturen, im Januar gewichtet mit 50%, im Februar mit 75%

            result 'total': Rückgabe als Gesamtwert
            result 'month': Rückgabe als Liste mit kumulierten Werten pro Monat [['timestamp1', 'kumulierter Wert am Ende von Monat1'], ['timestamp2', ''kumulierter Wert am Ende von Monat2', [...], ...]
            result 'day': Rückgabe als Liste mit kumulierten Werten pro Tag [['timestamp1', 'kumulierter Wert am Ende von Tag1'], ['timestamp2', ''kumulierter Wert am Ende von Tag2', [...], ...]
            """
            # define defaults
            gts_total = 0
            gts_serie_day = []
            gts_serie_month = {}

            # get result type
            result = params.get('result', 'total')

            # accumulate value
            for entry in raw_data:
                timestamp, value = entry

                # limit values to positive values
                gts_day = max(0, value)

                # degrade values for january and february
                dt = self._timestamp_to_datetime(timestamp)
                if dt.month == 1:
                    gts_day = gts_day * 0.5
                elif dt.month == 2:
                    gts_day = gts_day * 0.75

                # create total value of gruenlandtempsumme
                gts_total += gts_day

                # create series gruenlandtempsumme per day
                gts_serie_day.append([timestamp, round(gts_day, 1)])

                # create series gruenlandtempsumme per month
                _dt = datetime.datetime.fromtimestamp(timestamp)
                _dt = _dt.replace(day=1, minute=0, hour=0)
                _timestamp = self._datetime_to_timestamp(_dt)
                gts_serie_month[_timestamp] = gts_serie_month.get(_timestamp, 0) + gts_day

            # return result
            if result == 'day':
                return gts_serie_day
            elif result == 'month':
                return [[k, round(v, 1)] for k, v in gts_serie_month.items()]
            return int(round(gts_total, 0))

        def wachstumsgradtage() -> Union[list, float, None]:
            """Berechnet die Wachstumsgradtage noch 2 möglichen Varianten und gibt entweder den Gesamtwert oder eine Liste mit kumulierten Werten pro Tag zurück

            threshold: Schwellwert
            variant 0: Berechnungsmethode "Berechnung des einfachen Durchschnitts" mit Vergleich des Durchschnitts der täglichen Minimal- und Maximaltemperatur mit Schwellenwert.
                       Maximaltemperaturen werden bei 30 °C gekappt.
            variant 1: Berechnungsmethode "modifizierte Berechnung des einfachen Durchschnitts" mit Vergleich des Durchschnitts der täglichen Minimal- und Maximaltemperatur mit Schwellenwert.
                       Vor der Berechnung des Durchschnittes wird jede Temperatur, die den Schwellenwert unterschreitet, auf den Schwellenwert geändert.
                       Maximaltemperaturen werden bei 30 °C gekappt.
            result 'total': Rückgabe als Gesamtwert
            result 'month': Rückgabe als Liste mit kumulierten Werten pro Monat [['timestamp1', 'kumulierter Wert am Ende von Monat1'], ['timestamp2', ''kumulierter Wert am Ende von Monat2', [...], ...]
            result 'day': Rückgabe als Liste mit kumulierten Werten pro Tag [['timestamp1', 'kumulierter Wert am Ende von Tag1'], ['timestamp2', ''kumulierter Wert am Ende von Tag2', [...], ...]
            """

            # define defaults
            wgt_total = 0
            wgt_serie_day = []
            wgt_serie_month = {}
            upper_limit = 30

            # get threshold and set to min 0
            threshold = max(params.get('threshold', 10), 0)

            # get variant
            variant = params.get('variant', 0)

            # get result type
            result = params.get('result', 'total')

            # variant handling
            if variant == 0:
                self.logger.info(
                    f"Calculate 'Wachstumsgradtage' according to 'Berechnung des einfachen Durchschnitts' to {result=}."
                )
            elif variant == 1:
                self.logger.info(
                    f"Calculate 'Wachstumsgradtage' according to 'Modifizierte Berechnung des einfachen Durchschnitts' to {result=}."
                )
            else:
                self.logger.warning("Requested variant of 'Wachstumsgradtage' not defined. Aborting...")
                return

            # accumulate value
            for entry in raw_data:
                timestamp, min_val, max_val = entry

                # calc wachstumsgradtage per day
                if variant == 1:
                    min_val = max(threshold, min_val)
                wgt_day = ((min_val + min(upper_limit, max_val)) / 2) - threshold
                wgt_day = max(0, wgt_day)

                # create total value of wachstumsgradtage
                wgt_total += wgt_day

                # create series wachstumsgradtage per day
                wgt_serie_day.append([timestamp, round(wgt_day, 1)])

                # create series wachstumsgradtage per month
                _dt = datetime.datetime.fromtimestamp(timestamp)
                _dt = _dt.replace(day=1, minute=0, hour=0)
                _timestamp = self._datetime_to_timestamp(_dt)
                wgt_serie_month[_timestamp] = wgt_serie_month.get(_timestamp, 0) + wgt_day

            # return result
            if result == 'day':
                return wgt_serie_day
            elif result == 'month':
                return [[k, round(v, 1)] for k, v in wgt_serie_month.items()]
            return int(round(wgt_total, 0))

        def temperaturserie() -> list:
            """provide list of lists having timestamp and temperature(s) per day"""

            return raw_data

        def wuestentage() -> int:
            """provide number day counted as Wüstentag with Tmax ≥ 35°C"""
            return _count(operator.ge, 'max', 35)

        def heisse_tage() -> int:
            """provide number day counted as heißer Tag with Tmax ≥ 30°C"""
            return _count(operator.ge, 'max', 30)

        def tropennaechte() -> int:
            """provide number day counted as Tropnenacht with Tmin ≥ 20 °C"""
            return _count(operator.ge, 'min', 20)

        def sommertage() -> int:
            """provide number day counted as Sommertag with Tmax ≥ 25°C"""
            return _count(operator.ge, 'max', 25)

        def frosttage() -> int:
            """provide number day counted as Frosttag with Tmin < 0°C"""
            return _count(operator.lt, 'min', 0)

        def eistage() -> int:
            """provide number day counted as Frosttag with Tmax < 0°C"""
            return _count(operator.lt, 'max', 0)

        def heiztage() -> int:
            """provide number day counted as Frosttag with Tavg < 15°C"""
            return _count(operator.lt, 'avg', 15)

        def vegetationstage() -> int:
            """provide number day counted as Frosttag with Tavg > 5°C"""
            return _count(operator.ge, 'avg', 5)

        def _count(op, minmax: str, limit: int) -> int:
            minmax_index = 2 if minmax == 'max' else 1
            return sum(1 for entry in raw_data if op(entry[minmax_index], limit))

        self.logger.debug(f'{func=}, {database_item=}, {year=}, {month=}, {params=}')

        # check if func is defined
        if func not in defaults:
            self.logger.warning(f'_handle_temp_sums called with {func=}, which is not defined. Aborting...')
            return

        # get datetime of today
        today = self.shtime.today(offset=0)

        # define year or check validity of given year
        current = not year or year == 'current'
        if current:
            year = today.year
        elif not self._valid_year(year):
            self.logger.error(
                f'Year for item={database_item.property.path} was {year}. This is not a valid year. Aborting...'
            )
            return
        # the year of a kaeltesumme is the one its winter starts in; without a year, what lies in the future
        # means the one before: the last winter, or the latest month of that name
        latest = current and func == 'kaeltesumme'

        # define start_date, end_date
        if first_day is not None:
            start_date, end_date = first_day, today
        elif month is None:
            ((start_year, start_month, start_day), (end_year, end_month, end_day)) = defaults.get(func, {}).get(
                'start_end', timeframe[3]
            )
            if latest and datetime.date(year + start_year, start_month, start_day) > today:
                year -= 1
            start_date = datetime.date(int(year) + start_year, start_month, start_day)
            end_date = datetime.date(int(year) + end_year, end_month, end_day)
        elif self._valid_month(month):
            start_date = datetime.date(int(year), int(month), 1)
            if latest and start_date > today:
                start_date -= relativedelta(years=1)
            end_date = start_date + relativedelta(months=+1) - datetime.timedelta(days=1)
        else:
            self.logger.error(
                f'Month for item={database_item.property.path} was {month}. This is not a valid month. Aborting...'
            )
            return

        # check start_date
        if start_date > today:
            self.logger.info(f'Start time for query of item={database_item.property.path} is in future. Aborting...')
            return

        # define start / end
        start = (today - start_date).days
        end = (today - end_date).days if end_date < today else 0

        # check end
        if start < end:
            self.logger.error(
                f'End time for query of item={database_item.property.path} is before start time. Aborting...'
            )
            return

        # get raw data as list
        if self.debug_log.prepare:
            self.logger.debug('try to get raw data')
        data_con_func = defaults.get(func, {}).get('data_con_func')
        raw_data = self._prepare_value_list(
            database_item=database_item,
            timeframe='day',
            start=start,
            end=end,
            ignore_value_list=ignore_value_list,
            data_con_func=data_con_func,
            cache=True,
        )
        if self.debug_log.prepare:
            self.logger.debug(f'raw_value_list={raw_data}')

        # return None, if now raw data
        if raw_data is None or not isinstance(raw_data, list):
            return

        # calculate value and return it
        return locals()[func]()

    def _prepare_value_list(
        self,
        database_item: Item,
        timeframe: str,
        start: int,
        end: int = 0,
        ignore_value_list=None,
        data_con_func: str = 'avg_day',
        cache: bool = False,
    ) -> Union[list, None]:
        """
        returns list of lists having timestamp and values(s) per day / hour in format of regular database query

        :param database_item:       item object or item_id for which the query should be done
        :param timeframe:           timeframe for query
        :param start:               increments for timeframe from now to start
        :param end:                 increments for timeframe from now to end
        :param ignore_value_list:   list of comparison operators for val_num, which will be applied during query
        :param data_con_func:       data concentration function
                                    - avg_day: determines average value per day of values within plugin
                                    - avg_hour: determines average value per hour of values within plugin
                                    - first_day: determines first value per day of values within plugin
                                    - first_hour: determines first value per hour of values within plugin
                                    - minmax_day: determines min and max value per day of values within plugin
                                    - minmax_hour: determines min and max value per hour of values within plugin
                                    - min_day: determines min value per day of values within plugin
                                    - max_hour: determines max value per hour of values within plugin
                                    - min_day: determines min value per day of values within plugin
                                    - max_hour: determines max value per hour of values within plugin
                                    - first_hour_avg_day: 2-step concentration: 1) concentrate values within an hour by using first value 2) concentrate values by average for first value of each hour
        :return:                    list of list with [timestamp, value]
        """

        def _group_value_by_datetime_block(block: str) -> dict:
            """
            create dict of datetimes (per day or hour) and values based on database query result in format {{'datetime1': [values]}, 'datetime1': [values], ..., 'datetimex': [values]}
            :param block:   defined the increment of datetime, default is min, further possible is 'day' and 'hour'
            """

            _value_dict = {}

            for ts, value in raw_data:
                # format timestamp
                if len(str(ts)) > 10:
                    ts = ts / 1000
                # fill dict
                _value_dict.setdefault(self._block_of(ts, block), []).append(value)

            return dict(sorted(_value_dict.items()))

        def _concentrate_values(option: str) -> list:
            """
            Create list of list with [[timestamp1, value1], [timestamp2, value2], ...] based on value_dict in format of database query result
            values given in the list will be concentrated as per given option

            :param option       defines option to be used to determine the concentrated values, possible are 'first', 'avg', minmax
                                    'first' will take first entry of list per datetime to get as close to value at full hour as possible
                                    'avg' will use the calculated average of values in list per datetime
                                    'minmax' will get min and max value of list per datetime
                                    'min' will get the min value of list per datetime
                                    'max' will get the min value of list per datetime
            """

            _value_list = []
            # create nested list with timestamp, avg_value or minmax per hour/day
            for entry in value_dict:
                _timestamp = self._datetime_to_timestamp(entry)
                if option == 'first':
                    _value_list.append([_timestamp, value_dict[entry][0]])
                elif option == 'avg':
                    _value_list.append([_timestamp, round(sum(value_dict[entry]) / len(value_dict[entry]), 2)])
                elif option == 'minmax':
                    _value_list.append([_timestamp, min(value_dict[entry]), max(value_dict[entry])])
                elif option == 'max':
                    _value_list.append([_timestamp, max(value_dict[entry])])
                elif option == 'min':
                    _value_list.append([_timestamp, min(value_dict[entry])])
            return _value_list

        if self.debug_log.prepare:
            self.logger.debug(
                f'called with database_item={database_item.property.path}, {timeframe=}, {start=}, {end=}, {ignore_value_list=}, {data_con_func=}'
            )

        if data_con_func not in (
            'min',
            'max',
            'avg',
            'minmax',
            'first',
            'avg_day',
            'avg_hour',
            'minmax_day',
            'minmax_hour',
            'first_day',
            'first_hour',
            'first_hour_avg_day',
            'avg_hour_avg_day',
            'min_hour',
            'min_day',
            'max_hour',
            'max_day',
        ):
            self.logger.warning(
                f"defined {data_con_func=} for _prepare_value_list unknown. Need to be 'avg', 'minmax', 'first', 'avg_day', 'avg_hour', 'minmax_day', 'minmax_hour', 'first_day','first_hour', 'first_hour_avg_day' or 'avg_hour_avg_day'. Aborting..."
            )
            return

        # define defaults
        _data_con1 = _block1 = _data_con2 = _block2 = result = None

        # check data_con_func
        data_con_func_list = data_con_func.split('_')
        if len(data_con_func_list) == 1:
            _data_con1 = data_con_func_list[0]
            _block1 = 'hour'
        elif len(data_con_func_list) == 2:
            _data_con1, _block1 = data_con_func_list
        else:  # the known functions have 1, 2 or 4 parts
            _data_con1, _block1, _data_con2, _block2 = data_con_func_list

        # define quere params
        _query_params = {
            'func': 'entries',
            'database_item': database_item,
            'timeframe': timeframe,
            'start': start,
            'end': end,
            'ignore_value_list': ignore_value_list,
        }

        # get the log entries from database
        if not cache or str(_query_params) not in self.value_list_raw_data:
            entries = self._query_item(**_query_params)
            if entries not in ([[None, None]], [[0, 0]]):
                if cache:
                    self.logger.debug(f'entries for {_query_params=} put to cache.')
                    self.value_list_raw_data[str(_query_params)] = entries
        else:
            self.logger.debug(f'entries for {_query_params=} read from cache.')
            entries = self.value_list_raw_data[str(_query_params)]

        raw_data = []
        if entries not in ([[None, None]], [[0, 0]]):
            raw_data = self._value_rows(entries, timeframe, start, end, _block1)
        if not raw_data:
            self.logger.info(
                f'no valid data from database query for item={database_item.property.path} received during _prepare_value_list. Aborting...'
            )
            return

        if _data_con1 and _block1:
            # create nested dict with values
            value_dict = _group_value_by_datetime_block(block=_block1)
            if self.debug_log.prepare:
                self.logger.debug(f'{_block1=}, {value_dict=}')

            # return value list
            result = _concentrate_values(option=_data_con1)
            if self.debug_log.prepare:
                self.logger.debug(f'{_data_con1=}, {result=}')

            # a second concentration step works on the result of the first one
            raw_data = result

        if _data_con2 and _block2:
            # create nested dict with values
            value_dict = _group_value_by_datetime_block(block=_block2)
            if self.debug_log.prepare:
                self.logger.debug(f'{_block2=}, {value_dict=}')

            # return value list
            result = _concentrate_values(option=_data_con2)
            if self.debug_log.prepare:
                self.logger.debug(f'{_data_con2=}, {result=}')

        return result

    def _block_of(self, timestamp: float, block: str) -> datetime.datetime:
        """Start of the hour or day of *timestamp* in seconds, local time"""
        dt = self._timestamp_to_datetime(timestamp).replace(minute=0, second=0, microsecond=0, tzinfo=None)
        return dt.replace(hour=0) if block == DAY else dt

    def _value_rows(self, entries: list, timeframe: str, start: int, end: int, block: str) -> list:
        """
        The log has entries for changes only. The rows of the value list: each value logged within the timeframe,
        and for each of its hours or days the value held as it begins.

        :param entries: (time in ms, duration, value) of the log, from the one held as the timeframe begins on,
                        value None for a data gap and for an ignored value
        :return: rows (time in ms, value) by time
        """
        ts_start, ts_end = self._get_start_end_as_timestamp(timeframe, start, end)
        rows = [[changed, value] for changed, _, value in entries if changed >= ts_start and value is not None]

        latest, upcoming, done = None, 0, None
        period, last = ts_start, min(ts_end, int(time.time() * 1000))
        while period < last:
            while upcoming < len(entries) and entries[upcoming][0] < period:
                latest = entries[upcoming]
                upcoming += 1
            # a change as the period begins replaces the value held so far
            replaced = upcoming < len(entries) and entries[upcoming][0] == period
            key = self._block_of(period / 1000, block)  # an hour repeated by the clock change counts once
            if latest is not None and not replaced and key != done:
                changed, duration, value = latest
                # a data gap has no value, and an entry may have ended without a following one
                if value is not None and (duration is None or changed + duration > period):
                    rows.append([period, value])
            done = key
            period = self._next_period_start(block, period)

        return [[timestamp, round(float(value), 2)] for timestamp, value in sorted(rows, key=lambda row: row[0])]

    ####################
    #   Support stuff
    ####################

    def _open_database(self) -> bool:
        """Create the own database connection object from the database plugin's driver and
        connection data, and check that it connects (the connection is closed again; queries
        reconnect on demand).

        :return: False if the database API or the connection failed.
        """
        self._db = lib.db.Database('DatabaseAddOn', self.db_driver, self.connection_data)
        if not self._db.api_initialized:
            self.logger.error('Initialization of database API failed')
            return False
        self.logger.debug('Initialization of database API successful')

        if not self._initialize_db():
            self.logger.error('Connection to database failed')
            return False
        self._db.close()
        return True

    def _warn_about_native_retention(self) -> None:
        """Log a warning if native retention of the database plugin drops raw data that
        consumption/meter reading items of this instance need (see retention.py)."""
        functions = []
        for item in self._all_items():
            config = self.get_item_config(item)
            database_item = config.get('database_item')
            from_aggregate = (
                isinstance(database_item, Item)
                and self._db_plugin._native_cagg_view(database_item) is not None
                and not config.get('query_params', {}).get('ignore_value_list')
            )
            functions.append(DbAddonFunction(item.property.path, config['cat'], config['sub_cat'], from_aggregate))
        warning = native_retention_warning(self._native_retention_active(), functions)
        if warning:
            self.logger.warning(warning)

    def _retention_bounds(self, database_item: Item, item_id: int) -> Union[tuple, None]:
        """What raw_data_dropped() needs to know about database_item: time of its oldest raw entry, start of the
        oldest bucket of its aggregate and width of the buckets. None without an aggregate.

        _get_oldest_data() has to be called before, it reads the oldest bucket.
        """
        db_plugin = self._db_plugin
        if db_plugin is None or db_plugin._native_cagg_view(database_item) is None:
            return None
        # the raw entry is read anew, retention may have dropped entries since the cached value was read
        return (
            self._read_log_oldest(item_id),
            self.item_cache.get(database_item, {}).get('oldest_aggregate'),
            db_plugin._maxage.interval_seconds_for(database_item) * 1000,
        )

    def _check_dropped_raw_data(self, func: str, database_item: Item, item_id: int, ts_start: int, ts_end: int) -> bool:
        """Before a query of the raw data: log a warning, once a day per database item, if it needs entries which
        native retention has dropped. The result is computed from the entries left.

        :param func: query function.
        :param database_item: item whose log is queried.
        :param item_id: its database ID.
        :param ts_start: begin of the queried period in milliseconds.
        :param ts_end: end of the queried period in milliseconds.
        :return: True if the period begins in dropped data: finding nothing then means not knowing the value
        """
        bounds = self._retention_bounds(database_item, item_id)
        if bounds is None:
            return False
        cached = self.item_cache.get(database_item, {})
        if not cached.get('retention_warned') and reads_dropped_raw_data(func, ts_start, ts_end, *bounds):
            cached['retention_warned'] = True
            left = f'before {self._timestamp_to_timestring(bounds[0])}' if bounds[0] is not None else 'altogether'
            self.logger.warning(
                f'Native retention of the database plugin has dropped the raw data of '
                f'item={database_item.property.path} {left}. Periods reaching further back are computed from the '
                f'raw data left, so their values are incomplete or missing.'
            )
        return raw_data_dropped(ts_start, *bounds)

    def _native_retention_active(self) -> bool:
        """True if native retention is configured in the database plugin, or a retention
        policy is active in its database (it runs on the server, whatever the configuration)."""
        db_plugin = self._db_plugin
        if db_plugin._timescale_native_aggregation and db_plugin._timescale_native_retention:
            return True
        return bool(db_plugin.timescale_status().get('native_retention'))

    def _check_db_existence(self) -> bool:
        """
        Check existence of database plugin with given config name

        :return: Status of db existence
        """

        try:
            _db_plugin = self.plugins.return_plugin(self.db_configname)
        except Exception as e:
            self.logger.error(f'Database plugin not loaded, Error was {e}. No need for DatabaseAddOn Plugin.')
            return False
        else:
            if not _db_plugin:
                self.logger.error(
                    f'Database plugin not loaded or given ConfigName {self.db_configname} not correct. No need for DatabaseAddOn Plugin.'
                )
                return False

            self.logger.debug(f"Corresponding plugin 'database' with given config name '{self.db_configname}' found.")
            self._db_plugin = _db_plugin
            return self._get_db_parameter()

    def _get_db_parameter(self) -> bool:
        """
        Get driver of database and connection parameter

        :return: Status of db connection parameters
        """

        try:
            self.db_driver = self._db_plugin.driver
        except Exception as e:
            self.logger.error(
                f"Error {e} occurred during getting database plugin parameter 'driver'. DatabaseAddOn Plugin not loaded."
            )
            return False
        else:
            if self.db_driver.lower() == 'pymysql':
                self.logger.debug("Database is of type 'mysql' found.")
            if self.db_driver.lower() == 'sqlite3':
                self.logger.debug("Database is of type 'sqlite' found.")
            if self.db_driver.lower() in lib.db.Database._psycopg_driver_names:
                self.logger.debug("Database is of type 'postgres'/'timescaledb' found.")

        # get database plugin parameters
        try:
            db_instance = self._db_plugin.get_instance_name()
            if db_instance != '':
                self.db_instance = db_instance
                self.item_attribute_search_str = f'{self.item_attribute_search_str}@{self.db_instance}'
            self.connection_data = self._db_plugin.get_parameter_value(
                'connect'
            )  # pymsql ['host:localhost', 'user:smarthome', 'passwd:smarthome', 'db:smarthome', 'port:3306']
            self.logger.debug(
                f'Database Plugin available with instance={self.db_instance} and connection={self.connection_data}'
            )
            return True
        except Exception as e:
            self.logger.error(
                f'Error {e} occurred during getting database plugin parameters. DatabaseAddOn Plugin not loaded.'
            )
            return False

    def _check_db_connection_setting(self) -> None:
        """
        Check Setting of mysql connection for stable use.
        """
        try:
            connect_timeout = int(self._get_db_connect_timeout()[1])
            if connect_timeout < self.default_connect_timeout:
                self.logger.warning(
                    f"DB variable 'connect_timeout' should be adjusted for proper working to {self.default_connect_timeout}. Current setting is {connect_timeout}. You need to insert adequate entries into /etc/mysql/my.cnf within section [mysqld]."
                )
        except Exception:
            pass

        try:
            net_read_timeout = int(self._get_db_net_read_timeout()[1])
            if net_read_timeout < self.default_net_read_timeout:
                self.logger.warning(
                    f"DB variable 'net_read_timeout' should be adjusted for proper working to {self.default_net_read_timeout}. Current setting is {net_read_timeout}. You need to insert adequate entries into /etc/mysql/my.cnf within section [mysqld]."
                )
        except Exception:
            pass

    def _get_oldest_log(self, item: Item) -> Union[None, int]:
        """
        Get timestamp of the oldest entry of item from cache dict or get value from db and put it to cache dict

        :param item: Item, for which query should be done
        :return: timestamp of the oldest log
        """

        oldest_log = self.item_cache.get(item, {}).get('oldest_log')

        if oldest_log is None:
            item_id = self._get_itemid(item)
            oldest_log = self._read_log_oldest(item_id)

            if isinstance(oldest_log, int):
                if item not in self.item_cache:
                    self.item_cache[item] = {}
                self.item_cache[item]['oldest_log'] = oldest_log

        if self.debug_log.prepare:
            self.logger.debug(f'_get_oldest_log for item={item.property.path} = {oldest_log}')

        return oldest_log

    def _get_oldest_data(self, item: Item) -> Union[None, int]:
        """
        Get timestamp of the oldest data of item: its oldest log entry, or the oldest bucket of the
        database plugin's continuous aggregate if older (native retention may have dropped the raw
        data before it). Cached like _get_oldest_log().

        :param item: Item, for which query should be done
        :return: timestamp of the oldest data, None if there is none
        """

        oldest_aggregate = self.item_cache.get(item, {}).get('oldest_aggregate')
        if oldest_aggregate is None:
            oldest_aggregate = self._db_plugin._native_cagg_oldest(item, executor=self._fetchall)
            if isinstance(oldest_aggregate, int):
                self.item_cache.setdefault(item, {})['oldest_aggregate'] = oldest_aggregate

        candidates = [ts for ts in (self._get_oldest_log(item), oldest_aggregate) if ts is not None]
        return min(candidates) if candidates else None

    def _get_oldest_value(self, item: Item) -> Union[int, float, bool, None]:
        """
        Get value of the oldest log of item from cache dict or get value from db and put it to cache dict

        :param item: Item, for which query should be done
        :return: the oldest value, None without any log entry
        """

        _oldest_entry = self.item_cache.get(item, {}).get('oldest_entry', None)

        if _oldest_entry is not None:
            _oldest_value = _oldest_entry[0][4]
        else:
            item_id = self._get_itemid(item)
            validity = False
            i = 0
            _oldest_value = -999999999
            while validity is False:
                oldest_log = self._get_oldest_log(item)
                if oldest_log is None:
                    self.logger.info(f'No log entry of item={item.property.path}, there is no oldest value.')
                    return None
                oldest_entry = self._read_log_timestamp(item_id, oldest_log)
                i += 1
                if oldest_entry and isinstance(oldest_entry[0], tuple) and len(oldest_entry[0]) >= 4:
                    if item not in self.item_cache:
                        self.item_cache[item] = {}
                    self.item_cache[item]['oldest_entry'] = oldest_entry
                    _oldest_value = oldest_entry[0][4]
                    validity = True
                elif i == 10:
                    validity = True
                    self.logger.error(
                        f'oldest_value for item={item.property.path} could not be read; value is set to -999999999'
                    )

        if self.debug_log.prepare:
            self.logger.debug(f'_get_oldest_value for item={item.property.path} = {_oldest_value}')

        return _oldest_value

    def _get_itemid(self, item: Item) -> int:
        """
        Returns the ID of the given item from cache dict or request it from database

        :param item: Item to get the ID for
        :return: id of the item within the database
        """

        _item_id = self.item_cache.get(item, {}).get('id', None)

        if _item_id is None:
            row = self._read_item_table(item_path=str(item.property.path))
            if row and len(row) > 0:
                _item_id = int(row[0])
                if item not in self.item_cache:
                    self.item_cache[item] = {}
                self.item_cache[item]['id'] = _item_id

        return _item_id

    def _get_itemid_for_query(self, item: Union[Item, str, int]) -> Union[int, None]:
        """
        Get DB item id for query

        :param item: item, the query should be done for

        """

        if isinstance(item, Item):
            item_id = self._get_itemid(item)
        elif isinstance(item, str) and item.isdigit():
            item_id = int(item)
        elif isinstance(item, int):
            item_id = item
        else:
            item_id = None
        return item_id

    def _query_item(
        self,
        func: str,
        database_item: Item,
        timeframe: str,
        start: int = None,
        end: int = 0,
        group: str = '',
        group2: str = '',
        ignore_value_list=None,
        use_oldest_entry: bool = False,
    ) -> list:
        """
        Do diverse checks of input, and prepare query of log by getting item_id, start / end in timestamp etc.

        :param func: function to be used at query
        :param database_item: item object or item_id for which the query should be done
        :param timeframe: time increment für definition of start, end (day, week, month, year)
        :param start: start of timeframe (oldest) for query given in x time increments (default = None, meaning complete database)
        :param end: end of timeframe (newest) for query given in x time increments (default = 0, meaning end of today, end of last week, end of last month, end of last year)
        :param group: first grouping parameter (default = None, possible values: day, week, month, year)
        :param group2: second grouping parameter (default = None, possible values: day, week, month, year)
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query
        :param use_oldest_entry: if start is prior to oldest entry, oldest entry will be used

        :return: query response / list for value pairs [[None, None]] for errors, [[0,0]] for no-data in DB
        """

        if self.debug_log.prepare:
            self.logger.debug(
                f'  called with {func=}, item={database_item.property.path}, {timeframe=}, {start=}, {end=}, {group=}, {group2=}, {ignore_value_list=}, {use_oldest_entry=}'
            )

        if func == 'next':
            func = 'last_before'

        # set default result
        error_result = [[None, None]]
        nodata_result = [[0, 0]]

        # check correctness of timeframe
        if timeframe not in ALLOWED_QUERY_TIMEFRAMES:
            self.logger.error(
                f"Requested {timeframe=} for item={database_item.property.path} not defined; Need to be 'year' or 'month' or 'week' or 'day' or 'hour''. Query cancelled."
            )
            return error_result

        if group2 and func not in QUERY_FUNCS_WITH_GROUP2:
            self.logger.error(
                f'Requested {group2=} for {func=} on item={database_item.property.path} not supported; '
                f'group2 is only valid for {QUERY_FUNCS_WITH_GROUP2}. Query cancelled.'
            )
            return error_result

        # define start and end of query as timestamp in microseconds
        ts_start, ts_end = self._get_start_end_as_timestamp(timeframe, start, end)
        oldest_log = self._get_oldest_data(database_item)
        if oldest_log is None:
            return error_result

        # check correctness of ts_start / ts_end
        if ts_start is None:
            ts_start = oldest_log
        if ts_end is None or ts_start > ts_end:
            if self.debug_log.prepare:
                self.logger.debug(f'{ts_start=}, {ts_end=}')
            self.logger.warning(
                f'Requested {start=} for item={database_item.property.path} is not valid since {start=} > {end=} or end not given. Query cancelled.'
            )
            return error_result

        # define item_id
        item_id = self._get_itemid(database_item)
        if not item_id:
            self.logger.error(f'DB ItemId for item={database_item.property.path} not found. Query cancelled.')
            return error_result

        if self.debug_log.prepare:
            self.logger.debug(
                f'  Requested {timeframe=} with {start=} and {end=} resulted in start being timestamp={ts_start}/{self._timestamp_to_timestring(ts_start)} and end being timestamp={ts_end}/{self._timestamp_to_timestring(ts_end)}'
            )

        # check if values for end time and start time are in database
        if (
            ts_end < oldest_log
        ):  # (Abfrage abbrechen, wenn Endzeitpunkt in UNIX-timestamp der Abfrage kleiner (und damit jünger) ist, als der UNIX-timestamp des ältesten Eintrages)
            self.logger.info(
                f'  Requested end time timestamp={ts_end}/{self._timestamp_to_timestring(ts_end)} of query for item={database_item.property.path} is prior to oldest entry with timestamp={oldest_log}/{self._timestamp_to_timestring(oldest_log)}. Query cancelled.'
            )
            return error_result

        if ts_start < oldest_log:
            if self.use_oldest_entry or use_oldest_entry:
                self.logger.info(
                    f'  Requested start time timestamp={ts_start}/{self._timestamp_to_timestring(ts_start)} of query for item={database_item.property.path} is prior to oldest entry with timestamp={oldest_log}/{self._timestamp_to_timestring(oldest_log)}. Oldest available entry will be used.'
                )
                ts_start = oldest_log
            else:
                self.logger.info(
                    f'  Requested start time timestamp={ts_start}/{self._timestamp_to_timestring(ts_start)} of query for item={database_item.property.path} is prior to oldest entry with timestamp={oldest_log}/{self._timestamp_to_timestring(oldest_log)}. Query cancelled.'
                )
                return error_result

        # prepare and do query
        query_params = {
            'func': func,
            'item_id': item_id,
            'ts_start': ts_start,
            'ts_end': ts_end,
            'group': group,
            'group2': group2,
            'ignore_value_list': ignore_value_list,
        }
        if self._db_plugin._buffer_mgr.pending_count(database_item):
            self._db_plugin._dump(items=[database_item])

        query_result = None
        begins_dropped = False
        # the aggregates hold no rows to apply ignore_value_list to
        if not group and not group2 and not ignore_value_list:
            # the database plugin knows 'last_before' by its old name
            native_result = self._db_plugin._native_cagg_single(
                'next' if func == 'last_before' else func,
                ts_start,
                ts_end,
                database_item.property.path,
                executor=self._fetchall,
            )
            if native_result is not None:
                query_result = [(ts_end, native_result[0])]

        if query_result is None:
            begins_dropped = self._check_dropped_raw_data(func, database_item, item_id, ts_start, ts_end)
            query_result = self._query_log_timestamp(**query_params)

        if self.debug_log.prepare:
            self.logger.debug(f"  result of '_query_log_timestamp' {query_result=}")

        # post process query_result
        if query_result is None:
            self.logger.error(
                f"Error occurred during '_query_log_timestamp' of item={database_item.property.path}. Aborting..."
            )
            return error_result

        # nothing found in data which is partly gone is no value, not 0
        if begins_dropped:
            nodata_result = error_result

        if len(query_result) == 0:
            self.logger.info(
                f'  No values for item={database_item.property.path} in requested timeframe between {ts_start}/{self._timestamp_to_timestring(ts_start)} and {ts_end}/{self._timestamp_to_timestring(ts_end)} in database found.'
            )
            return nodata_result

        if func == 'entries':
            return query_result

        result = []
        for element in query_result:
            timestamp, value = element
            if timestamp is not None and value is not None:
                if isinstance(value, decimal.Decimal):  # PostgreSQL and MariaDB return DECIMAL results as Decimal
                    value = float(value)
                if isinstance(value, float):
                    value = round(value, 2)
                result.append([timestamp, value])

        if self.debug_log.prepare:
            self.logger.debug(f'  value for item={database_item.property.path} with {query_params=}: {result}')

        if not result:
            self.logger.info(
                f'  No values for item={database_item.property.path} in requested timeframe between {ts_start}/{self._timestamp_to_timestring(ts_start)} and {ts_end}/{self._timestamp_to_timestring(ts_end)} in database found.'
            )
            return nodata_result

        return result

    def _init_cache_dicts(self) -> None:
        """
        init all cache dicts
        """

        self.logger.info('All cache_dicts will be initiated.')

        self.item_cache = {}

        self.current_values = {HOUR: {}, DAY: {}, WEEK: {}, MONTH: {}, YEAR: {}}

        self.previous_values = {HOUR: {}, DAY: {}, WEEK: {}, MONTH: {}, YEAR: {}}

        self.value_list_raw_data = {}

    @staticmethod
    def _extreme_cache_key(func: str, ignore_value_list: Union[list, None]) -> str:
        """Key of a minimum or maximum in current_values: items which ignore other values have another one"""
        return f'{func} {ignore_value_list}' if ignore_value_list else func

    def _clean_item_cache(self, item: Union[str, Item]) -> bool:
        """set cached values for item to None"""

        if isinstance(item, str):
            item = self.items.return_item(item)

        if not isinstance(item, Item):
            return False

        database_item = self.get_item_config(item).get('database_item')

        if database_item is not None:
            # also the oldest entries, the log may have been cleaned up
            self.item_cache.pop(database_item, None)

            for timeframe in self.previous_values:
                for cached_item in self.previous_values[timeframe]:
                    if cached_item == database_item:
                        self.previous_values[timeframe][cached_item] = None

            for timeframe in self.current_values:
                for cached_item in self.current_values[timeframe]:
                    if cached_item == database_item:
                        self.current_values[timeframe][cached_item] = {}

            return True
        return False

    def _clear_queue(self) -> None:
        """
        Clear working queue
        """

        self.logger.info('Working queue will be cleared. Calculation run will end.')
        self.item_queue.queue.clear()

    def _get_start_end_as_timestamp(
        self, timeframe: str, start: Union[int, str, None], end: Union[int, str, None]
    ) -> tuple:
        """
        Provides start and end as timestamp in microseconds from timeframe with start and end

        :param timeframe: timeframe as week, month, year
        :param start: beginning timeframe in x timeframes from now
        :param end: end of timeframe in x timeframes from now

        :return: start time in timestamp in microseconds, end time in timestamp in microseconds

        """

        ts_start = ts_end = None

        def get_query_timestamp(_offset) -> int:
            if timeframe == 'hour':
                dt = self.shtime.now().replace(microsecond=0, second=0, minute=0) - datetime.timedelta(hours=_offset)
                return self._datetime_to_timestamp(dt) * 1000
            elif timeframe == 'week':
                _date = self.shtime.beginning_of_week(offset=-_offset)
            elif timeframe == 'month':
                _date = self.shtime.beginning_of_month(offset=-_offset)
            elif timeframe == 'year':
                _date = self.shtime.beginning_of_year(offset=-_offset)
            else:
                _date = self.shtime.today(offset=-_offset)

            return self._datetime_to_timestamp(datetime.datetime.combine(_date, datetime.datetime.min.time())) * 1000

        if isinstance(start, str) and start.isdigit():
            start = int(start)
        if isinstance(start, int):
            ts_start = get_query_timestamp(start)

        if isinstance(end, str) and end.isdigit():
            end = int(end)
        if isinstance(end, int):
            if timeframe == 'hour':
                # end=0 includes the running hour, end=k is the full hour k hours before it began
                ts_end = get_query_timestamp(end or -1)
            else:
                ts_end = get_query_timestamp(end - 1)

        return ts_start, ts_end

    def _datetime_to_timestamp(self, dt: datetime.datetime) -> int:
        """Provides timestamp from given datetime"""

        return int(dt.replace(tzinfo=self.shtime.tzinfo()).timestamp())

    def _timestamp_to_datetime(self, timestamp: float) -> datetime.datetime:
        """Parse timestamp from db query to datetime"""

        return datetime.datetime.fromtimestamp(timestamp, tz=self.shtime.tzinfo())

    def _timestamp_to_timestring(self, timestamp: int) -> str:
        """Parse timestamp from db query to string representing date and time"""

        return self._timestamp_to_datetime(timestamp / 1000).strftime('%Y-%m-%d %H:%M:%S')

    def _valid_year(self, year: Union[int, str]) -> bool:
        """Check if given year is digit and within allowed range"""

        if (
            (isinstance(year, int) or (isinstance(year, str) and year.isdigit()))
            and (1980 <= int(year) <= self.shtime.today(offset=0).year)
        ) or (isinstance(year, str) and year == 'current'):
            return True
        return False

    @staticmethod
    def _valid_month(month: Union[int, str]) -> bool:
        """Check if given month is digit and within allowed range"""

        if (isinstance(month, int) or (isinstance(month, str) and month.isdigit())) and (1 <= int(month) <= 12):
            return True
        return False

    #################################
    #   Database Query Preparation
    #################################

    def _query_log_timestamp(
        self,
        func: str,
        item_id: int,
        ts_start: int,
        ts_end: int,
        group: str = '',
        group2: str = '',
        ignore_value_list=None,
    ) -> Union[list, None]:
        """
        Assemble a mysql query str and param dict based on given parameters, get query response and return it

        :param func: function to be used at query
        :param item_id: database item_id for which the query should be done
        :param ts_start: start for query given in timestamp in microseconds
        :param ts_end: end for query given in timestamp in microseconds
        :param group: first grouping parameter (default = None, possible values: day, week, month, year)
        :param group2: second grouping parameter (default = None, possible values: day, week, month, year)
        :param ignore_value_list: list of comparison operators for val_num, which will be applied during query

        :return: query response

        """

        # do debug log
        if self.debug_log.prepare:
            self.logger.debug(
                f'Called with {func=}, {item_id=}, {ts_start=}, {ts_end=}, {group=}, {group2=}, {ignore_value_list=}'
            )

        # define query parts
        _select = {
            'avg': 'MIN(time) AS time, AVG(val_num * duration) / NULLIF(AVG(duration), 0) as value ',
            'avg1': 'MIN(time) AS time, AVG(value) as value FROM (SELECT MIN(time) AS time, ROUND(CAST(AVG(val_num) AS DECIMAL(30,10)), 1) as value ',
            'min': 'MIN(time) AS time, MIN(val_num) as value ',
            'max': 'MIN(time) AS time, MAX(val_num) as value ',
            'max1': 'MIN(time) AS time, MAX(value) as value FROM (SELECT MIN(time) AS time, ROUND(CAST(MAX(val_num) AS DECIMAL(30,10)), 1) as value ',
            'sum': 'MIN(time) AS time, SUM(val_num) as value ',
            'on': 'MIN(time) AS time, SUM(val_bool * duration) * 1.0 / NULLIF(SUM(duration), 0) as value ',
            'integrate': 'MIN(time) AS time, SUM(val_num * duration) as value ',
            'sum_max': 'MIN(time) AS time, SUM(value) as value FROM (SELECT MIN(time) AS time, ROUND(CAST(MAX(val_num) AS DECIMAL(30,10)), 1) as value ',
            'sum_avg': 'MIN(time) AS time, SUM(value) as value FROM (SELECT MIN(time) AS time, ROUND(CAST(AVG(val_num * duration) / NULLIF(AVG(duration), 0) AS DECIMAL(30,10)), 1) as value ',
            'sum_min_neg': 'MIN(time) AS time, SUM(value) as value FROM (SELECT MIN(time) AS time, CASE WHEN min(val_num) < 0 THEN ROUND(CAST(MIN(val_num) AS DECIMAL(30,10)), 1) ELSE 0 END as value ',
            'diff_max': 'time, value1 - LAG(value1) OVER (ORDER BY time) AS value FROM (SELECT MIN(time) AS time, ROUND(CAST(MAX(val_num) AS DECIMAL(30,10)), 1) as value1 ',
            'last_before': 'time, val_num as value ',
            'raw': 'time, val_num as value ',
            'first': 'time, val_num as value ',
            'last': 'time, val_num as value ',
        }

        _table_alias = {
            'avg1': ') AS table1 ',
            'max1': ') AS table1 ',
            'sum_max': ') AS table1 ',
            'sum_avg': ') AS table1 ',
            'sum_min_neg': ') AS table1 ',
            'diff_max': ') AS table1 ',
        }

        _order = {
            'sum': 'ORDER BY time ASC ',
            'integrate': 'ORDER BY time ASC ',
            'avg1': 'ORDER BY time ASC ',
            'max1': 'ORDER BY time ASC ',
            'on': 'ORDER BY time ASC ',
            'sum_max': 'ORDER BY time ASC ',
            'sum_min_neg': 'ORDER BY time ASC ',
            'diff_max': 'ORDER BY time ASC ',
            'last_before': 'ORDER BY time DESC ',
            'raw': 'ORDER BY time ASC ',
            'first': 'ORDER BY time ASC ',
            'last': 'ORDER BY time DESC ',
        }

        _limit = {'last_before': 'LIMIT 1 ', 'first': 'LIMIT 1 ', 'last': 'LIMIT 1 '}

        # minimum, maximum and mean of a period count the value held as it begins, as the database plugin does
        over_period = func in ('min', 'max', 'avg') and not group and not group2

        if func == 'last_before':
            # a data gap has no reading, the one before it still holds
            _where = 'item_id = :item_id AND time <= :ts_end AND val_num IS NOT NULL '
        elif over_period:
            _where = self._period_where()
        else:
            _where = 'item_id = :item_id AND time BETWEEN :ts_start AND :ts_end '

        _db_table = 'log '

        _group_by_sql = {
            'year': 'GROUP BY YEAR(FROM_UNIXTIME(time/1000)) ',
            'month': "GROUP BY FROM_UNIXTIME((time/1000),'%Y%m') ",
            'week': 'GROUP BY YEARWEEK(FROM_UNIXTIME(time/1000), 5) ',
            'day': 'GROUP BY DATE(FROM_UNIXTIME(time/1000)) ',
            'hour': "GROUP BY FROM_UNIXTIME((time/1000),'%Y%m%d%H') ",
        }

        _group_by_sqlite = {
            'year': "GROUP BY strftime('%Y', (time/1000),'unixepoch','localtime') ",
            'month': "GROUP BY strftime('%Y%m', (time/1000),'unixepoch','localtime') ",
            'week': "GROUP BY strftime('%Y%W', (time/1000),'unixepoch','localtime') ",
            'day': "GROUP BY date((time/1000),'unixepoch','localtime') ",
            'hour': "GROUP BY strftime('%Y%m%d%H', (time/1000),'unixepoch','localtime') ",
        }

        _group_by_postgres = {
            'year': "GROUP BY date_trunc('year', to_timestamp(time/1000)) ",
            'month': "GROUP BY date_trunc('month', to_timestamp(time/1000)) ",
            'week': "GROUP BY date_trunc('week', to_timestamp(time/1000)) ",
            'day': "GROUP BY date_trunc('day', to_timestamp(time/1000)) ",
            'hour': "GROUP BY date_trunc('hour', to_timestamp(time/1000)) ",
        }

        # select query parts depending in db driver
        if self.db_driver.lower() == 'pymysql':
            _group_by = _group_by_sql
        elif self.db_driver.lower() == 'sqlite3':
            _group_by = _group_by_sqlite
        elif self.db_driver.lower() in lib.db.Database._psycopg_driver_names:
            _group_by = _group_by_postgres
        else:
            self.logger.error('DB Driver unknown')
            return

        # every entry holding within the period; an ignored value is NULL, like that of a data gap
        if func == 'entries':
            counted = ' AND '.join(f'val_num {entry.strip()}' for entry in ignore_value_list or [])
            value = f'CASE WHEN {counted} THEN val_num END' if counted else 'val_num'
            query = f'SELECT time, duration, {value} AS value FROM log WHERE {self._period_where()}ORDER BY time ASC'
            return self._fetchall(query, {'item_id': item_id, 'ts_start': ts_start, 'ts_end': ts_end})

        # check correctness of func
        if func not in _select:
            self.logger.error(f'Requested {func=} for {item_id=} not defined. Query cancelled.')
            return

        # check correctness of group and group2
        if group and group not in _group_by:
            self.logger.error(f'Requested {group=} for item={item_id=} not defined. Query cancelled.')
            return
        if group2 and group2 not in _group_by:
            self.logger.error(f'Requested {group2=} for item={item_id=} not defined. Query cancelled.')
            return

        # a value counts in every period it holds in, which GROUP BY cannot tell
        if func in ('min', 'max', 'avg') and group and not group2:
            return self._query_periods(func, item_id, ts_start, ts_end, group, ignore_value_list)
        if func in NESTED_QUERY_FUNCS and group:
            return self._query_nested(func, item_id, ts_start, ts_end, group, group2, ignore_value_list)

        # entries without a value, like data gaps, are no readings; 0 is one, unless ignored below
        # a mean would still weigh a gap with its duration
        if func == 'on':
            _where = f'{_where}AND val_bool IS NOT NULL '  # a text has no val_num
        elif func in ['avg', 'min', 'max', 'max1', 'sum_max', 'sum_avg', 'sum_min_neg', 'diff_max']:
            _where = f'{_where}AND val_num IS NOT NULL '
        # handle ignore values
        if ignore_value_list:  # if comparison to be applied during query, extend _where statement
            for entry in ignore_value_list:
                _where = f'{_where}AND val_num {entry.strip()} '

        # set params
        params = {'item_id': item_id, 'ts_start': ts_start, 'ts_end': ts_end}
        if func == 'last_before':
            params.pop('ts_start', None)

        select = _select[func]
        if over_period:
            select = self._period_select(func)
            if func == 'avg':
                params['ts_now'] = int(time.time() * 1000)

        # assemble query
        query = f'SELECT {select}FROM {_db_table}WHERE {_where}{_group_by.get(group, "")}{_order.get(func, "")}{_limit.get(func, "")}{_table_alias.get(func, "")}{_group_by.get(group2, "")}{" ORDER BY time ASC" if group2 else ""}'.strip()

        # do debug log
        if self.debug_log.prepare:
            self.logger.debug(f'{query=}, {params=}')

        # request database and return result
        return self._fetchall(query, params)

    @staticmethod
    def _period_where(
        item_id: Union[str, int] = ':item_id', start: Union[str, int] = ':ts_start', end: Union[str, int] = ':ts_end'
    ) -> str:
        """Condition for the log entries of *item_id* which hold within the period from *start* to *end*, each a
        placeholder or a number
        """
        return (
            f'item_id = {item_id} AND time <= {end} AND time >= '
            f'(SELECT COALESCE(MAX(time), {start}) FROM log WHERE item_id = {item_id} AND time <= {start}) '
        )

    @staticmethod
    def _period_select(
        func: str,
        start: Union[str, int] = ':ts_start',
        end: Union[str, int] = ':ts_end',
        now: Union[str, int] = ':ts_now',
    ) -> str:
        """Select list for *func* over such a period; a value held since before it counts from its beginning"""
        if func == 'avg':
            # each value weighs with its time within the period, the open entry up to *now*
            until = f'time + COALESCE(duration, {now} - time)'
            within = (
                f'(CASE WHEN {until} > {start} '
                f'THEN (CASE WHEN {until} < {end} THEN {until} ELSE {end} END) '
                f'- (CASE WHEN time > {start} THEN time ELSE {start} END) ELSE 0 END)'
            )
            value = f'SUM(val_num * {within}) / NULLIF(SUM({within}), 0)'
        else:
            value = f'{func}(val_num)'
        return f'CASE WHEN MIN(time) > {start} THEN MIN(time) ELSE {start} END AS time, {value} as value '

    def _next_period_start(self, group: str, timestamp: int) -> int:
        """Timestamp in milliseconds at which the period of *group* after the one of *timestamp* begins, local time"""
        if group == HOUR:
            return (timestamp // 3_600_000 + 1) * 3_600_000
        day = self._timestamp_to_datetime(timestamp / 1000).date()
        lengths = {
            DAY: relativedelta(days=1),
            WEEK: relativedelta(weeks=1),
            MONTH: relativedelta(months=1),
            YEAR: relativedelta(years=1),
        }
        first = self._period_starts(day)[group] + lengths[group]
        return self._datetime_to_timestamp(datetime.datetime.combine(first, datetime.datetime.min.time())) * 1000

    def _query_periods(
        self,
        func: str,
        item_id: int,
        ts_start: int,
        ts_end: int,
        group: str,
        ignore_value_list: Union[list, None] = None,
    ) -> Union[list, None]:
        """
        *func* (min, max or avg) over each period of *group* between *ts_start* and *ts_end*, a query per period joined
        by UNION ALL

        :return: rows (time, value) by time, value None for periods without a value; None on errors
        """
        boundaries = [ts_start]
        while boundaries[-1] < ts_end:
            boundaries.append(min(self._next_period_start(group, boundaries[-1]), ts_end))
        periods = list(zip(boundaries, boundaries[1:]))

        conditions = 'AND val_num IS NOT NULL '
        for entry in ignore_value_list or []:
            conditions = f'{conditions}AND val_num {entry.strip()} '

        # the values are written into the query: lib.db replaces named parameters one by one in the whole
        # statement, which takes seconds with hundreds of periods
        item_id, ts_now = int(item_id), int(time.time() * 1000)
        branches = []
        for start, end in periods:
            start, end = int(start), int(end)
            select = self._period_select(func, start, end, ts_now)
            # a change as the next period begins belongs to that one
            where = self._period_where(item_id, start, end - 1)
            # the value held so far must still hold within the period, which also leaves out periods to come
            holds = f'AND (time >= {start} OR time + COALESCE(duration, {ts_now} - time) > {start}) '
            branches.append(f'SELECT {select}FROM log WHERE {where}{holds}{conditions}')

        rows = []
        # sqlite joins at most 500 queries
        for first in range(0, len(branches), 400):
            query = 'UNION ALL '.join(branches[first : first + 400]).strip()
            if self.debug_log.prepare:
                self.logger.debug(f'{query=}')
            result = self._fetchall(query)
            if result is None:
                return None
            rows.extend(result)

        return sorted(rows, key=lambda row: row[0])

    def _query_nested(
        self,
        func: str,
        item_id: int,
        ts_start: int,
        ts_end: int,
        group: str,
        group2: Union[str, None] = None,
        ignore_value_list: Union[list, None] = None,
    ) -> Union[list, None]:
        """
        Nested aggregation like 'sum_max': the inner function over each period of *group*, then combined over all
        of them, or over those in each period of *group2*. Unlike with GROUP BY, a value counts in every period it
        holds in.

        :return: rows (time, value) by time; None on errors
        """
        rows = self._query_periods(NESTED_QUERY_FUNCS[func], item_id, ts_start, ts_end, group, ignore_value_list)
        if rows is None:
            return None

        groups = {}
        for timestamp, value in rows:
            if value is None:
                continue
            value = round(float(value), 1)
            if func == 'sum_min_neg':
                value = min(value, 0)
            key = self._next_period_start(group2, int(timestamp)) if group2 else None
            groups.setdefault(key, (timestamp, []))[1].append(value)

        if func == 'max1':
            return [(timestamp, max(values)) for timestamp, values in groups.values()]
        if func == 'avg1':
            return [(timestamp, sum(values) / len(values)) for timestamp, values in groups.values()]
        return [(timestamp, sum(values)) for timestamp, values in groups.values()]

    def _read_log_oldest(self, item_id: int) -> int:
        """
        Read the oldest log record for given database ID

        :param item_id: Database ID of item to read the record for
        :return: timestamp of oldest log entry of given item_id
        """

        params = {'item_id': item_id}
        query = 'SELECT min(time) FROM log WHERE item_id = :item_id;'
        result = self._fetchall(query, params)
        return None if result is None else result[0][0]

    def _read_log_newest(self, item_id: int) -> int:
        """
        Read the oldest log record for given database ID

        :param item_id: Database ID of item to read the record for
        :return: timestamp of newest log entry of given item_id
        """

        params = {'item_id': item_id}
        query = 'SELECT max(time) FROM log WHERE item_id = :item_id;'
        result = self._fetchall(query, params)
        return None if result is None else result[0][0]

    def _read_log_timestamp(self, item_id: int, timestamp: int) -> Union[list, None]:
        """
        Read database log record for given database ID

        :param item_id: Database ID of item to read the record for
        :param timestamp: timestamp for the given value
        :return: Log record for the database ID at given timestamp
        """

        params = {'item_id': item_id, 'timestamp': timestamp}
        query = 'SELECT * FROM log WHERE item_id = :item_id AND time = :timestamp;'
        return self._fetchall(query, params)

    def _read_item_table(self, item_id: int = None, item_path: str = None) -> Union[list, None]:
        """
        Read item table

        :param item_id: unique ID for item within database
        :param item_path: item_path for Item within the database
        :return: Data for the selected item
        """

        columns_entries = ('id', 'name', 'time', 'val_str', 'val_num', 'val_bool', 'changed')
        columns = ', '.join(columns_entries)

        if item_id is None and item_path is None:
            return

        if item_id:
            query = f'SELECT {columns} FROM item WHERE id = :item_id'
            params = {'item_id': item_id}
        else:
            query = f'SELECT {columns} FROM item WHERE name = :item_path'
            params = {'item_path': item_path}

        return self._fetchone(query, params)

    def _get_db_version(self) -> str:
        """
        Query the database version and provide result
        """

        query = 'SELECT sqlite_version()' if self.db_driver.lower() == 'sqlite3' else 'SELECT VERSION()'
        return self._fetchone(query)[0]

    def _get_db_connect_timeout(self) -> list:
        """
        Query database timeout
        """

        query = "SHOW GLOBAL VARIABLES LIKE 'connect_timeout'"
        return self._fetchone(query)

    def _get_db_net_read_timeout(self) -> list:
        """
        Query database timeout net_read_timeout
        """

        query = "SHOW GLOBAL VARIABLES LIKE 'net_read_timeout'"
        return self._fetchone(query)

    ###############################
    #   Database specific stuff
    ###############################

    def _initialize_db(self) -> bool:
        """
        Initializes database connection

        :return: Status of initialization
        """

        try:
            if not self._db.connected():
                # limit connection requests to 20 seconds.
                time_since_last_connect = time.time() - self.last_connect_time
                if time_since_last_connect > 20:
                    self.last_connect_time = time.time()
                    self.logger.debug('Connect to database.')
                    self._db.connect()
                else:
                    self.logger.info('Database reconnect suppressed since last connection is less then 20sec ago.')
                    return False

        except Exception as e:
            self.logger.critical(f'Initialization of Database Connection failed: {e}')
            return False

        return True

    def _execute(self, query: str, params: dict = None, cur=NO_CURSOR) -> list:
        if params is None:
            params = {}

        return self._query(self._db.execute, query, params, cur)

    def _fetchone(self, query: str, params: dict = None, cur=NO_CURSOR) -> list:
        if params is None:
            params = {}

        return self._query(self._db.fetchone, query, params, cur)

    def _fetchall(self, query: str, params: dict = None, cur=NO_CURSOR) -> list:
        if params is None:
            params = {}

        tuples = self._query(self._db.fetchall, query, params, cur)
        return None if tuples is None else list(tuples)

    def _query(self, fetch, query: str, params: dict = None, cur=NO_CURSOR) -> Union[None, list]:
        """query using commit to get latest data from db"""

        if params is None:
            params = {}

        if self.debug_log.sql:
            self.logger.debug(f'Called with {query=}, {params=}, {cur=}')

        if not self._initialize_db():
            return None

        if cur is NO_CURSOR:
            verify_conn = self._db.verify(retry=5)
            if verify_conn == 0:
                self.logger.error('Connection to database NOT recovered.')
                return None

        locked_here = cur is NO_CURSOR and self.lock_db_for_query
        if locked_here and not self._db.lock(300):
            self.logger.error("Can't query database due to fail to acquire lock.")
            return None

        tuples = None
        query_readable = query
        try:
            if locked_here:
                # explicit cursor once locked: fetch's own cur-omitted path (it's
                # always self._db.execute/fetchone/fetchall) now locks
                # internally too - self._db.lock() is a plain non-reentrant
                # Lock, so calling fetch(...) with cur omitted here while already
                # holding it would deadlock against itself.
                cur = self._db.cursor()

            query_readable = re.sub(r':([a-z_][a-z0-9_]*)', r'{\1}', query).format(**params)

            # do commit to get latest data during fetch
            self._db.commit()

            # fetch data
            tuples = fetch(query, params, cur=cur)
        except Exception as e:
            self.logger.error(f"Error '{e}' for query={query_readable} occurred.")
        finally:
            # whatever failed, a lock left behind would block every further query
            if locked_here:
                try:
                    # there is no cursor if the connection was lost
                    if cur is not NO_CURSOR and cur is not None:
                        cur.close()
                except Exception as e:
                    self.logger.debug(f'Error on closing the cursor: {e}')
                finally:
                    self._db.release()

        if self.debug_log.sql:
            self.logger.debug(f'Result of query={query_readable}: {tuples}')

        return tuples


@dataclass
class DebugLogOptions:
    """Class to simplify use and handling of debug log options."""

    log_level: InitVar[int] = 10
    parse: bool = True  # Enable / Disable debug logging for method 'parse item'
    execute: bool = True  # Enable / Disable debug logging for method 'execute items'
    ondemand: bool = True  # Enable / Disable debug logging for method 'handle_ondemand'
    onchange: bool = True  # Enable / Disable debug logging for method 'handle_onchange'
    prepare: bool = True  # Enable / Disable debug logging for query preparation
    sql: bool = True  # Enable / Disable debug logging for sql stuff

    def __post_init__(self, log_level):
        if log_level > 10:
            self.parse = False
            self.execute = False
            self.ondemand = False
            self.onchange = False
            self.prepare = False
            self.sql = False


#######################
#   Helper functions
#######################


def params_to_dict(string: str) -> Union[Dict[str, Union[str, int]], None]:
    """Parse a string with named arguments and comma separation to dict; (e.g. string = 'year=2022, month=12')"""

    res_dict = {}
    try:
        for element in string.split(','):
            key, value = element.split('=')
            key, value = key.strip(), value.strip().strip('\'"')
            if value.isdigit():
                value = int(value)
            res_dict[key] = value
    except AttributeError:
        return None
    except ValueError:
        return None

    known_keys = {
        'func': str,
        'item': str,
        'timeframe': str,
        'start': int,
        'end': int,
        'count': int,
        'group': str,
        'group2': str,
        'year': int,
        'month': int,
    }
    for key, value in res_dict.items():
        if key == 'year' and value == 'current':
            continue
        if key in known_keys and not isinstance(value, known_keys[key]):
            return None

    return res_dict


def translate_timeframe(timeframe: str) -> str:
    """translates different expression of timeframe"""

    lookup = {
        'tag': 'day',
        'heute': 'day',
        'woche': 'week',
        'monat': 'month',
        'jahr': 'year',
        'vorjahreszeitraum': 'day',
        'jahreszeitraum': 'day',
        'h': 'hour',
        'd': 'day',
        'w': 'week',
        'm': 'month',
        'y': 'year',
    }

    return lookup.get(timeframe)


def timeframe_to_timeframe(timeframe_in: str, timeframe_out: str) -> int:
    """Convert timeframe to timeframe like month in years or years in days"""

    _h_in_d = 24
    _d_in_y = 365
    _d_in_w = 7
    _m_in_y = 12
    _w_in_y = _d_in_y / _d_in_w
    _w_in_m = _w_in_y / _m_in_y
    _d_in_m = _d_in_y / _m_in_y

    conversion_factors = {
        'hour': {
            'hour': 1,
            'day': _h_in_d,
            'week': _h_in_d * _d_in_w,
            'month': _h_in_d * _d_in_m,
            'year': _h_in_d * _d_in_y,
        },
        'day': {'hour': 1 / _h_in_d, 'day': 1, 'week': _d_in_w, 'month': _d_in_m, 'year': _d_in_y},
        'week': {'hour': 1 / (_h_in_d * _d_in_w), 'day': 1 / _d_in_w, 'week': 1, 'month': _w_in_m, 'year': _w_in_y},
        'month': {
            'hour': 1 / (_h_in_d * _d_in_m),
            'day': 1 / _d_in_m,
            'week': 1 / _w_in_m,
            'month': 1,
            'year': _m_in_y,
        },
        'year': {
            'hour': 1 / (_h_in_d * _d_in_y),
            'day': 1 / _d_in_y,
            'week': 1 / _w_in_y,
            'month': 1 / _m_in_y,
            'year': 1,
        },
    }

    return conversion_factors[timeframe_in][timeframe_out]


def to_int(arg) -> Union[int, None]:
    try:
        return int(arg)
    except (ValueError, TypeError):
        return None


def to_float(arg) -> Union[float, None]:
    try:
        return float(arg)
    except (ValueError, TypeError):
        return None


def to_int_float(arg):
    try:
        return int(arg)
    except (ValueError, TypeError):
        return to_float(arg)


def is_ignored(value, ignore_value_list: Union[list, None] = None) -> bool:
    """True if a query with *ignore_value_list*, comparisons like '!= 0' which a value has to meet, leaves *value* out"""
    for entry in ignore_value_list or []:
        op, bound = entry.split()
        if not COMPARISONS[op](value, float(bound)):
            return True
    return False


def timeframe_to_updatecyle(timeframe) -> str:

    lookup = {'day': 'daily', 'week': 'weekly', 'month': 'monthly', 'year': 'yearly'}

    return lookup.get(timeframe)


def split_sting_letters_numbers(string) -> list:
    return re.findall(r'(\d+|[A-Za-z]+)', string)


ALLOWED_QUERY_TIMEFRAMES = ['year', 'month', 'week', 'day', 'hour']
ALLOWED_MINMAX_FUNCS = ['min', 'max', 'avg']
ALLOWED_QUERY_FUNCS = [
    'avg',
    'avg1',
    'min',
    'max',
    'max1',
    'sum',
    'on',
    'integrate',
    'sum_max',
    'sum_avg',
    'sum_min_neg',
    'diff_max',
    'last_before',
    'next',  # alias of 'last_before'
    'raw',
    'first',
    'last',
]
ALLOWED_RESULT_TYPES = ['total', 'month', 'day']
QUERY_FUNCS_WITH_GROUP2 = ['avg1', 'max1', 'sum_max', 'sum_avg', 'sum_min_neg', 'diff_max']
# nested aggregations per period of group, with the function taken over each period
NESTED_QUERY_FUNCS = {'avg1': 'avg', 'max1': 'max', 'sum_max': 'max', 'sum_avg': 'avg', 'sum_min_neg': 'min'}
