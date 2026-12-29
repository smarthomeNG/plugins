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

import math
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

    PLUGIN_VERSION = '2.0.0'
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
    LIFETIME_FIELDS = {
        'lifetime_distance_meters': 'totalDistance',
        'lifetime_kilocalories': 'totalCalories',
        'lifetime_steps': 'totalSteps',
        'lifetime_active_days': 'totalActiveDays',
    }
    ACTIVITY_METRICS = {
        'distance': 100,
        'duration': 1000,
        'calories': 1,
        'elevationGain': 100,
        'movingDuration': 1000,
        'avgHr': 1,
    }
    ACTIVITY_FIELDS = {
        f'lifetime_activity_{metric}_{operation}': (metric, operation)
        for metric in ACTIVITY_METRICS
        for operation in (('avg',) if metric == 'avgHr' else ('sum', 'avg'))
    }
    ACTIVITY_COUNT_FIELDS = {
        f'lifetime_activity_{activity}_count': activity
        for activity in ('cycling', 'running', 'hiking', 'walking', 'swimming', 'water_sports')
    }

    def __init__(self, sh, *args, **kwargs):
        # Call init code of parent class (SmartPlugin or MqttPlugin)
        super().__init__()

        self._shtime = Shtime.get_instance()
        self._username = self.get_parameter_value('email')
        self._password = self.get_parameter_value('password')
        self._is_cn = self.get_parameter_value('is_cn')
        self._cycle = self.get_parameter_value('cycle')
        self._api_lock = threading.RLock()
        self._api = None
        self._items = {}

        self.init_webinterface()

    def run(self):
        self.alive = True
        self.scheduler_add('garmin_daily', self._update_daily_items, cycle=self._cycle, prio=5)
        self.scheduler_add('garmin_activities', self._update_activity_items, cycle=self._cycle, prio=5)
        self.scheduler_add('garmin_lifetime', self._update_lifetime_items, cycle=self._cycle, prio=5)
        self.scheduler_add(
            'garmin_lifetime_activities', self._update_lifetime_activity_items, cycle=self._cycle, prio=5
        )
        self._update_daily_items()
        self._update_activity_items()
        self._update_lifetime_items()
        self._update_lifetime_activity_items()

    def stop(self):
        """
        Stop method for the plugin
        """
        self.scheduler_remove('garmin_daily')
        self.scheduler_remove('garmin_activities')
        self.scheduler_remove('garmin_lifetime')
        self.scheduler_remove('garmin_lifetime_activities')
        self.alive = False

    def parse_item(self, item):
        """Register current-day and lifetime item mappings."""
        if self.has_iattr(item.conf, 'garmin'):
            field = self.get_iattr_value(item.conf, 'garmin')
            if field == 'activities':
                self.add_item(item, mapping=field)
                self._items.setdefault(field, []).append(item)
                return self.update_item
            if (
                field not in self.DAILY_FIELDS
                and field not in self.LIFETIME_FIELDS
                and field not in self.ACTIVITY_FIELDS
                and field not in self.ACTIVITY_COUNT_FIELDS
            ):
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
            if self.get_iattr_value(item.conf, 'garmin') in self.LIFETIME_FIELDS:
                self._update_lifetime_items()
            elif (
                self.get_iattr_value(item.conf, 'garmin') in self.ACTIVITY_FIELDS
                or self.get_iattr_value(item.conf, 'garmin') in self.ACTIVITY_COUNT_FIELDS
            ):
                self._update_lifetime_activity_items()
            elif self.get_iattr_value(item.conf, 'garmin') == 'activities':
                self._update_activity_items()
            else:
                self._update_daily_items()

    def _update_daily_items(self):
        if not self.alive or not any(field in self.DAILY_FIELDS for field in self._items):
            return

        today = self._get_date(None).strftime('%Y-%m-%d')
        stats = self.get_stats(today)
        if not isinstance(stats, dict):
            self.logger.error('Cannot update daily Garmin items: statistics are unavailable')
            return

        for field, items in self._items.items():
            if field not in self.DAILY_FIELDS:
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

    def _update_lifetime_items(self):
        if not self.alive or not any(field in self.LIFETIME_FIELDS for field in self._items):
            return

        totals = self._get_lifetime_totals()
        if totals is None:
            return
        for field, key in self.LIFETIME_FIELDS.items():
            if key in totals:
                for item in self._items.get(field, []):
                    item(totals[key], self.get_fullname())

    def _update_lifetime_activity_items(self):
        if not self.alive or not any(
            field in self.ACTIVITY_FIELDS or field in self.ACTIVITY_COUNT_FIELDS for field in self._items
        ):
            return
        stats = self._get_lifetime_activity_stats(grouped=False)
        self._update_lifetime_activity_totals(stats)
        if any(field in self.ACTIVITY_COUNT_FIELDS for field in self._items):
            self._update_lifetime_activity_counts(stats)

    def _update_lifetime_activity_totals(self, stats: dict | None) -> None:
        if stats is None:
            return
        if 'all' not in stats:
            self.logger.warning('No Garmin lifetime activity statistics available for overall items')
            return
        overall = stats['all']
        for field, (metric, operation) in self.ACTIVITY_FIELDS.items():
            value = overall.get(metric, {}).get(operation)
            if value is not None:
                for item in self._items.get(field, []):
                    item(value, self.get_fullname())

    def _update_lifetime_activity_counts(self, stats: dict | None) -> None:
        grouped = self._get_lifetime_activity_stats(grouped=True)
        if grouped is None:
            return
        total = (stats or {}).get('all', {}).get('duration', {}).get('count')
        counts = [metrics.get('duration', {}).get('count') for metrics in grouped.values()]
        complete = total is not None and all(count is not None for count in counts)
        if complete:
            complete = sum(count for count in counts if count is not None) == total
        for field, activity in self.ACTIVITY_COUNT_FIELDS.items():
            if field not in self._items:
                continue
            count = grouped.get(activity, {}).get('duration', {}).get('count')
            if count is None and activity not in grouped and complete:
                count = 0
            if count is None:
                self.logger.warning('Missing Garmin lifetime activity count: %s', activity)
                continue
            for item in self._items[field]:
                item(count, self.get_fullname())

    def _get_lifetime_activity_stats(self, grouped: bool) -> dict | None:
        """Return available activity aggregates, grouped by activity type when requested."""
        with self._api_lock:
            api = self.login()
            if api is None:
                return None
            try:
                response = api.connectapi(
                    '/fitnessstats-service/activity',
                    params={
                        'startDate': '1970-01-01',
                        'endDate': self._get_date(None).strftime('%Y-%m-%d'),
                        'aggregation': 'lifetime',
                        'groupByParentActivityType': str(grouped).lower(),
                        'metric': list(self.ACTIVITY_METRICS),
                    },
                )
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                if isinstance(err, GarminConnectAuthenticationError):
                    self._api = None
                self.logger.error('Error retrieving Garmin lifetime activity statistics: %s', err)
                return None
        if not isinstance(response, list) or len(response) > 1:
            self.logger.error('Invalid Garmin lifetime activity statistics response')
            return None
        if not response:
            return {}
        entry = response[0]
        if not isinstance(entry, dict) or not isinstance(entry.get('stats'), dict):
            self.logger.error('Invalid Garmin lifetime activity statistics response')
            return None
        return self._parse_lifetime_activity_groups(entry['stats'], grouped)

    def _parse_lifetime_activity_groups(self, groups: dict, grouped: bool) -> dict | None:
        result = {}
        for group, metrics in groups.items():
            if not isinstance(group, str) or not isinstance(metrics, dict):
                self.logger.warning('Invalid Garmin lifetime activity statistics group')
                if grouped:
                    return None
                continue
            result[group] = self._parse_lifetime_activity_metrics(metrics, group)
        return result

    def _parse_lifetime_activity_metrics(self, metrics: dict, group: str) -> dict:
        values = {}
        for metric, scale in self.ACTIVITY_METRICS.items():
            aggregate = metrics.get(metric)
            if not isinstance(aggregate, dict):
                if aggregate is not None:
                    self.logger.warning('Invalid Garmin activity aggregate: %s (%s)', metric, group)
                continue
            valid = self._parse_lifetime_activity_aggregate(aggregate, metric, group, scale)
            if valid:
                values[metric] = valid
        return values

    def _parse_lifetime_activity_aggregate(self, aggregate: dict, metric: str, group: str, scale: int) -> dict:
        valid = {}
        for operation in ('sum', 'avg'):
            value = aggregate.get(operation)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                valid[operation] = value / scale
            elif value is not None:
                self.logger.warning('Invalid Garmin activity value: %s.%s (%s)', metric, operation, group)
        count = aggregate.get('count')
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            valid['count'] = count
        elif count is not None:
            self.logger.warning('Invalid Garmin activity value: %s.count (%s)', metric, group)
        return valid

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

    def _get_lifetime_totals(self) -> dict[str, int | float] | None:
        """Return available lifetime totals, or None on request failure."""
        with self._api_lock:
            api = self.login()
            if api is None:
                return None
            try:
                totals = api.get_lifetime_totals()
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                if isinstance(err, GarminConnectAuthenticationError):
                    self._api = None
                self.logger.error('Error retrieving Garmin lifetime totals: %s', err)
                return None
        if not isinstance(totals, dict):
            self.logger.error('Invalid Garmin lifetime totals response')
            return None
        result = {}
        for key in self.LIFETIME_FIELDS.values():
            value = totals.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                self.logger.warning('Missing or invalid Garmin lifetime value: %s', key)
                continue
            result[key] = value
        return result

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

            date = self._get_date(date_str).strftime('%Y-%m-%d')
            try:
                activities = api.get_activities_by_date(date, date)
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                if isinstance(err, GarminConnectAuthenticationError):
                    self._api = None
                self.logger.error('Error retrieving activities: %s', err)
                return None

            if not isinstance(activities, list):
                self.logger.error('Invalid Garmin activities response')
                return None
            matching_activities = [
                activity
                for activity in activities
                if isinstance(activity, dict)
                and isinstance(activity.get('startTimeLocal'), str)
                and activity['startTimeLocal'].startswith(date)
            ]

            return {
                'date': date,
                'activities': matching_activities,
                'totals': self._activity_totals(matching_activities),
            }
        except Exception as err:
            self.logger.error('Error retrieving activities: %s', err)
            return None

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
