#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019 Marc René Frieß                   rene.friess@gmail.com
#  The Plugin uses parts of the source code of the garminconnect pypi
#  package, without directly using the package. Thanks therefore go to
#  Ron Klinkien, the developer!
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

import threading
from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from lib.model.smartplugin import Modules, Shtime, SmartPlugin

from .webif import WebInterface


class GarminConnect(SmartPlugin):
    """
    Retrieves Garmin Connect Stats and Heart Rates.
    """

    PLUGIN_VERSION = '1.3.0'
    ALLOW_MULTIINSTANCE = False

    DAILY_FIELDS = {
        'total_kilocalories': ('totalKilocalories',),
        'active_kilocalories': ('activeKilocalories',),
        'total_steps': ('totalSteps',),
        'total_distance_meters': ('totalDistanceMeters',),
        'highly_active_seconds': ('highlyActiveSeconds',),
        'active_seconds': ('activeSeconds',),
        'moderately_active_seconds': ('moderatelyActiveSeconds',),
        'sedentary_seconds': ('sedentarySeconds',),
        'sleeping_seconds': ('sleepingSeconds',),
        'average_stress_level': ('averageStressLevel',),
        'resting_heart_rate': ('restingHeartRate', 'allDayRestingHeartRate'),
        'min_heart_rate': ('minHeartRate',),
        'max_heart_rate': ('maxHeartRate',),
    }

    def __init__(self, sh, *args, **kwargs):
        # Call init code of parent class (SmartPlugin or MqttPlugin)
        super().__init__()

        self._shtime = Shtime.get_instance()
        self._username = self.get_parameter_value('email')
        self._password = self.get_parameter_value('password')
        self._is_cn = self.get_parameter_value('is_cn')
        self._cycle = self.get_parameter_value('cycle')
        self._database_plugin = self.get_parameter_value('database_plugin')
        self._api_lock = threading.RLock()
        self._api = None
        self._items = {}

        self.init_webinterface()

    def run(self):
        self.alive = True
        self.scheduler_add('garmin_daily', self._update_daily_items, cycle=self._cycle, prio=5)
        self.scheduler_add('garmin_activities', self._update_activity_items, cycle=self._cycle, prio=5)
        self._update_daily_items()
        self._update_activity_items()

    def stop(self):
        """
        Stop method for the plugin
        """
        self.scheduler_remove('garmin_daily')
        self.scheduler_remove('garmin_activities')
        self.alive = False

    def parse_item(self, item):
        """Register current-day items and separate historical snapshot mappings."""
        if self.has_iattr(item.conf, 'garmin_history'):
            field = self.get_iattr_value(item.conf, 'garmin_history')
            if field not in self.DAILY_FIELDS or item.property.type != 'num' or self.has_iattr(item.conf, 'garmin'):
                self.logger.error('Invalid Garmin history mapping for item %s', item)
                return None
            self.add_item(item, mapping=field)
            return None
        if self.has_iattr(item.conf, 'garmin'):
            field = self.get_iattr_value(item.conf, 'garmin')
            if field == 'activities':
                self.add_item(item, mapping=field)
                self._items.setdefault(field, []).append(item)
                return self.update_item
            if field not in self.DAILY_FIELDS:
                self.logger.error('Invalid Garmin item field "%s" for item %s', field, item)
                return None
            self.add_item(item, mapping=field)
            self._items.setdefault(field, []).append(item)
            return self.update_item
        return None

    def parse_logic(self, logic):
        pass

    def update_item(self, item, caller=None, source=None, dest=None):
        if not self.alive or caller == self.get_fullname():
            return

        if self.has_iattr(item.conf, 'garmin'):
            self._update_daily_items()

    def _update_daily_items(self):
        if not self.alive or not self._items:
            return

        today = self._get_date(None).strftime('%Y-%m-%d')
        stats = self.get_stats(today)
        if not isinstance(stats, dict):
            self.logger.error('Cannot update daily Garmin items: statistics are unavailable')
            return

        for field, items in self._items.items():
            if field == 'activities':
                continue
            if field == 'moderately_active_seconds':
                value = self._moderately_active_seconds(stats)
            else:
                value = next((stats[key] for key in self.DAILY_FIELDS[field] if stats.get(key) is not None), None)
            if value is None:
                value = 0

            for item in items:
                item(value, self.get_fullname())

    @staticmethod
    def _moderately_active_seconds(stats: dict) -> int | float | None:
        seconds = stats.get('moderatelyActiveSeconds')
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
            return seconds
        minutes = stats.get('moderateIntensityMinutes')
        if isinstance(minutes, (int, float)) and not isinstance(minutes, bool):
            return minutes * 60
        return None

    def _update_activity_items(self):
        if not self.alive:
            return

        activity_items = self._items.get('activities', [])
        if not activity_items:
            return

        stats = self.get_activities()
        if not isinstance(stats, dict):
            self.logger.error('Cannot update Garmin activity items: activities are unavailable')
            return

        for item in activity_items:
            item(stats, self.get_fullname())

    def login(self):
        """Return an authenticated Garmin client, or None if authentication fails."""
        with self._api_lock:
            if self._api is not None:
                return self._api
            try:
                api = Garmin(self._username, self._password, is_cn=self._is_cn)
                api.login()
                self.logger.info(api.get_full_name())
                self.logger.info(api.get_unit_system())
                self._api = api
                return api
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                self.logger.error('Error occurred during Garmin Connect communication: %s', err)
                return None

    def get_stats(self, date_str=None):
        date = self._get_date(date_str)
        with self._api_lock:
            api = self.login()
            if api is None:
                return None
            try:
                return api.get_stats(date.strftime('%Y-%m-%d'))
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                if isinstance(err, GarminConnectAuthenticationError):
                    self._api = None
                self.logger.error('Error retrieving Garmin daily statistics: %s', err)
                return None

    def get_heart_rates(self, date_str=None):
        date = self._get_date(date_str)
        with self._api_lock:
            api = self.login()
            if api is None:
                return None
            try:
                return api.get_heart_rates(date.strftime('%Y-%m-%d'))
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                if isinstance(err, GarminConnectAuthenticationError):
                    self._api = None
                self.logger.error('Error retrieving Garmin heart rates: %s', err)
                return None

    def get_activities(self, date_str=None):
        """
        Get all activities for a day and their summed totals.

        :param date_str: Date in a format accepted by SmartHomeNG, defaults to today.
        :return: Dictionary with date, activities, and summed totals.
        """
        with self._api_lock:
            return self._get_activities(date_str)

    def _get_activities(self, date_str):
        try:
            api = self.login()
            if api is None:
                return None

            today = self._get_date(date_str).strftime('%Y-%m-%d')
            today_activities = []
            page = 0
            page_size = 100

            while page < 10:
                try:
                    activities = api.get_activities(page * page_size, page_size)
                except (
                    GarminConnectAuthenticationError,
                    GarminConnectConnectionError,
                    GarminConnectTooManyRequestsError,
                ) as err:
                    if isinstance(err, GarminConnectAuthenticationError):
                        self._api = None
                    self.logger.error('Error retrieving activities: %s', err)
                    return None

                if not isinstance(activities, list) or not activities:
                    break

                matching, found_older_activity = self._filter_activities(activities, today)
                today_activities.extend(matching)
                if found_older_activity or len(activities) < page_size:
                    break
                page += 1

            return {'date': today, 'activities': today_activities, 'totals': self._activity_totals(today_activities)}
        except Exception as err:
            self.logger.error('Error retrieving activities: %s', err)
            return None

    @staticmethod
    def _filter_activities(activities: list[object], date: str) -> tuple[list[dict], bool]:
        matching = []
        found_older = False
        for activity in activities:
            if not isinstance(activity, dict):
                continue
            start_time = activity.get('startTimeLocal')
            if isinstance(start_time, str):
                if start_time.startswith(date):
                    matching.append(activity)
                elif start_time[:10] < date:
                    found_older = True
        return matching, found_older

    @staticmethod
    def _activity_totals(activities: list[dict]) -> dict[str, int | float]:
        totals: dict[str, int | float] = {
            'count': len(activities),
            'distance': 0,
            'calories': 0,
            'duration': 0,
            'steps': 0,
        }
        for activity in activities:
            for key in ('distance', 'calories', 'duration', 'steps'):
                value = activity.get(key)
                if isinstance(value, (int, float)):
                    totals[key] += value
        return totals

    def _get_date(self, date_str):
        if date_str is not None:
            if self._shtime is not None:
                date = self._shtime.datetime_transform(date_str)
            else:
                # Fallback if shtime is not available
                import datetime

                date = datetime.datetime.strptime(date_str, '%Y-%m-%d')
        else:
            if self._shtime is not None:
                date = self._shtime.now()
            else:
                # Fallback if shtime is not available
                import datetime

                date = datetime.datetime.now()
        return date

    def init_webinterface(self):
        """
        Initialize the web interface for this plugin

        This method is only needed if the plugin is implementing a web interface
        """
        try:
            modules_instance = Modules.get_instance()
            if modules_instance is not None:
                self.mod_http = modules_instance.get_module('http')  # try/except to handle disabled http module
            else:
                self.mod_http = None
        except Exception:
            self.mod_http = None
        if self.mod_http is None:
            self.logger.error("Plugin '{}': Not initializing the web interface".format(self.get_shortname()))
            return False

        # set application configuration for cherrypy
        webif_dir = self.path_join(self.get_plugin_dir(), 'webif')
        config = {
            '/': {'tools.staticdir.root': webif_dir},
            '/static': {'tools.staticdir.on': True, 'tools.staticdir.dir': 'static'},
        }

        # Register the web interface as a cherrypy app
        self.mod_http.register_webif(
            WebInterface(webif_dir, self),
            self.get_shortname(),
            config,
            self.get_classname(),
            self.get_instance_name(),
            description='',
        )

        return True
