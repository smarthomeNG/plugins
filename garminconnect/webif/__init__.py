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

import logging
import math
from collections.abc import Iterable
from datetime import date as Date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import cherrypy
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from lib.model.smartplugin import SmartPluginWebIf

if TYPE_CHECKING:
    from lib.item import Item
    from plugins.database import Database

INVALID_DATE = 'Invalid date'


class WebInterface(SmartPluginWebIf):
    def __init__(self, webif_dir, plugin):
        """
        Initialization of instance of class WebInterface

        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        :type webif_dir: str
        :type plugin: object
        """
        self.logger = logging.getLogger(__name__.rsplit('.', 1)[0])
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment()

    @cherrypy.expose
    def index(self, reload=None, day=None, month=None, year=None):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :return: contents of the template after beeing rendered
        """
        tmpl = self.tplenv.get_template('index.html')
        return tmpl.render(
            plugin_shortname=self.plugin.get_shortname(),
            plugin_version=self.plugin.get_version(),
            interface=None,
            plugin_info=self.plugin.get_info(),
            tabcount=5,
            now=self.plugin.shtime.now(),
            day=day,
            month=month,
            year=year,
            p=self.plugin,
        )

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_items(self):
        """Return current values and types of the plugin's registered items."""
        cherrypy.response.headers['Cache-Control'] = 'no-store'
        items = []
        for item in sorted(self.plugin.get_item_list(), key=lambda item: item.property.path):
            mapping = self.plugin.get_item_mapping(item)
            value = item()
            items.append(
                {
                    'path': item.property.path,
                    'type': item.property.type,
                    'mapping': mapping,
                    'value': value if mapping == 'activities' and isinstance(value, dict) else str(value),
                    'last_update': item.property.last_update.strftime('%d.%m.%Y %H:%M:%S')
                    if item.property.last_update
                    else '-',
                }
            )
        return items

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def update_history(self, date: str) -> dict:
        """Refresh mapped, completed database snapshots for a past date.

        :param date: Historical date in YYYY-MM-DD format.
        :return: Per-item update, insertion, or skip results.
        """
        if cherrypy.request.method != 'POST':
            raise cherrypy.HTTPError(405, 'POST required')
        if cherrypy.request.headers.get('X-Garmin-History') != '1':
            raise cherrypy.HTTPError(403, 'History update header required')
        try:
            selected = datetime.strptime(date, '%Y-%m-%d').date()
        except (TypeError, ValueError) as err:
            raise cherrypy.HTTPError(400, INVALID_DATE) from err
        if selected >= self.plugin.shtime.now().date():
            raise cherrypy.HTTPError(400, 'Only past dates may be updated')
        items = [item for item in self.plugin.get_item_list() if self.plugin.has_iattr(item.conf, 'garmin_history')]
        if not items:
            raise cherrypy.HTTPError(400, 'No Garmin history items configured')
        database = self._history_database(items)
        stats = self.plugin.get_stats(selected.isoformat())
        if not isinstance(stats, dict) or not stats:
            raise cherrypy.HTTPError(502, 'Garmin daily statistics unavailable')
        if stats.get('calendarDate') not in (None, selected.isoformat()):
            raise cherrypy.HTTPError(502, 'Garmin returned statistics for a different date')
        results = self._write_history(database, items, stats, selected)
        for result in results:
            self.logger.info('Garmin history %s: %s', date, result)
        cherrypy.response.headers['Cache-Control'] = 'no-store'
        return {'date': date, 'results': results}

    def _history_database(self, items: list['Item']) -> 'Database':
        from plugins.database import Database

        configured = self.plugin._database_plugin
        explicit = self.plugin.get_sh().plugins.return_plugin(configured) if configured else None
        if configured and not isinstance(explicit, Database):
            raise cherrypy.HTTPError(503, f'Database plugin "{configured}" not found')
        database = None
        for item in items:
            owner = self._history_database_owner(item, explicit)
            if database is not None and owner is not database:
                raise cherrypy.HTTPError(400, 'Garmin history items must use the same database plugin')
            database = owner
        if database is None:
            raise cherrypy.HTTPError(400, 'No Garmin history items configured')
        return database

    def _history_database_owner(self, item: 'Item', explicit: 'Database | None') -> 'Database':
        from plugins.database import Database

        owners = set()
        for callback in item.get_method_triggers():
            owner = getattr(callback, '__self__', None)
            if isinstance(owner, Database) and (explicit is None or owner is explicit):
                owners.add(owner)
        if not owners:
            raise cherrypy.HTTPError(503, f'No database callback registered for item "{item.property.path}"')
        if len(owners) != 1:
            raise cherrypy.HTTPError(400, f'Multiple database plugins handle item "{item.property.path}"')
        owner = owners.pop()
        if not owner.alive:
            raise cherrypy.HTTPError(503, f'Database plugin "{owner.get_configname()}" is not active')
        return owner

    def _write_history(self, database: 'Database', items: list['Item'], stats: dict, selected: Date) -> list[dict]:
        from plugins.database.constants import COL_ITEM_ID

        tz = self.plugin.shtime.tzinfo()
        end = datetime.combine(selected + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        snapshot = int(end.timestamp() * 1000) - 1000
        end_ms = int(end.timestamp() * 1000)
        changed = int(self.plugin.shtime.now().timestamp() * 1000)
        results = []
        connection = database.db()
        if connection.verify(2) == 0:
            raise cherrypy.HTTPError(503, 'Database connection unavailable')
        with connection.transaction() as cur:
            for item in items:
                field = self.plugin.get_iattr_value(item.conf, 'garmin_history')
                value = (
                    self.plugin._moderately_active_seconds(stats)
                    if field == 'moderately_active_seconds'
                    else next(
                        (stats[key] for key in self.plugin.DAILY_FIELDS[field] if stats.get(key) is not None), None
                    )
                )
                result = {'item': item.property.path, 'status': 'skipped'}
                results.append(result)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or value < 0
                ):
                    result['reason'] = 'missing-value'
                    continue
                if not database.has_iattr(item.conf, 'database') or str(
                    database.get_iattr_value(item.conf, 'database')
                ).lower() in ('no', 'false'):
                    result['reason'] = 'wrong-database'
                    continue
                stored_item = database.readItem(item.property.path, cur=cur)
                if stored_item is None:
                    result['reason'] = 'missing-item'
                    continue
                status = self._write_history_snapshot(
                    database, stored_item[COL_ITEM_ID], snapshot, end_ms, changed, value, cur
                )
                if status in ('updated', 'inserted'):
                    result['status'] = status
                    result['value'] = value
                else:
                    result['reason'] = status
        return results

    def _write_history_snapshot(
        self, database: 'Database', item_id: int, snapshot: int, end_ms: int, changed: int, value: int | float, cur: Any
    ) -> str:
        from plugins.database.constants import COL_LOG_DURATION, COL_LOG_TIME, COL_LOG_VAL_NUM, COL_LOG_VAL_QUALITY

        rows = database.readLogs(item_id, time_start=snapshot - 1, time_end=end_ms, cur=cur)
        if len(rows) > 1:
            return 'multiple-snapshots'
        if rows:
            row = rows[0]
            latest = database.readLatestLog(item_id, cur=cur)
            if row[COL_LOG_DURATION] is None or latest == row[COL_LOG_TIME]:
                return 'open-snapshot'
            database.updateLog(
                item_id,
                row[COL_LOG_TIME],
                duration=row[COL_LOG_DURATION],
                val=value,
                it='num',
                changed=changed,
                cur=cur,
            )
            return 'updated'

        previous_time = database.readLatestLog(item_id, time=snapshot, cur=cur)
        previous = database.readLog(item_id, previous_time, cur=cur) if previous_time is not None else []
        following = database.readLogs(item_id, time_start=snapshot, cur=cur)
        if len(previous) != 1 or previous[0][COL_LOG_DURATION] is None or not following:
            return 'missing-neighbours'
        next_time = min(row[COL_LOG_TIME] for row in following)
        row = previous[0]
        database.updateLog(
            item_id,
            row[COL_LOG_TIME],
            duration=min(row[COL_LOG_DURATION], snapshot - row[COL_LOG_TIME]),
            val=row[COL_LOG_VAL_NUM],
            it='num',
            changed=changed,
            cur=cur,
            quality=row[COL_LOG_VAL_QUALITY],
        )
        database.insertLog(
            item_id, snapshot, duration=next_time - snapshot, val=value, it='num', changed=changed, cur=cur
        )
        return 'inserted'

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_chart(self, chart: str, date: str | None = None) -> dict[str, list]:
        """Return a selected day's steps, stress, or Body Battery chart data.

        :param chart: steps, stress, or body_battery.
        :param date: Date accepted by SmartHomeNG; defaults to today.
        :return: Time labels and numeric values, with None for missing samples.
        """
        if chart not in ('steps', 'stress', 'body_battery'):
            raise cherrypy.HTTPError(400, 'Invalid chart')
        try:
            selected_date = self.plugin._get_date(date).strftime('%Y-%m-%d')
        except (TypeError, ValueError, OverflowError) as err:
            raise cherrypy.HTTPError(400, INVALID_DATE) from err
        with self.plugin._api_lock:
            api = self.plugin.login()
            if api is None:
                raise cherrypy.HTTPError(502, 'Garmin authentication failed')
            try:
                if chart == 'steps':
                    data = api.get_steps_data(selected_date)
                elif chart == 'stress':
                    data = api.get_stress_data(selected_date)
                else:
                    data = api.get_body_battery(selected_date)
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as err:
                if isinstance(err, GarminConnectAuthenticationError):
                    self.plugin._api = None
                self.logger.error('Error retrieving Garmin %s chart: %s', chart, err)
                raise cherrypy.HTTPError(502, 'Garmin chart request failed') from err

        entries = self._chart_entries(chart, data, selected_date)
        result = self._chart_series(chart, entries)
        cherrypy.response.headers['Cache-Control'] = 'no-store'
        return result

    def _chart_entries(self, chart: str, data: Any, selected_date: str) -> Iterable[object]:
        if chart == 'steps' and isinstance(data, list):
            return [(entry.get('startGMT'), entry.get('steps')) for entry in data if isinstance(entry, dict)]
        if chart == 'stress' and isinstance(data, dict):
            return data.get('stressValuesArray') or []
        if chart == 'body_battery' and isinstance(data, list):
            return [
                point
                for entry in data
                if isinstance(entry, dict) and entry.get('date', selected_date) == selected_date
                for point in entry.get('bodyBatteryValuesArray') or []
            ]
        self.logger.error('Invalid Garmin %s chart response', chart)
        raise cherrypy.HTTPError(502, 'Invalid Garmin chart response')

    def _chart_series(self, chart: str, entries: Iterable[object]) -> dict[str, list]:
        labels = []
        values = []
        for entry in entries:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                self.logger.warning('Ignoring invalid Garmin %s chart entry', chart)
                continue
            timestamp, value = entry[0], entry[-1]
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            ):
                self.logger.warning('Ignoring invalid Garmin %s chart value', chart)
                continue
            try:
                moment = self._chart_moment(chart, timestamp)
                labels.append(moment.astimezone(self.plugin.shtime.tzinfo()).strftime('%H:%M'))
                values.append(value if value is not None and value >= 0 else None)
            except (TypeError, ValueError, OverflowError, OSError) as err:
                self.logger.warning('Ignoring invalid Garmin %s chart timestamp: %s', chart, err)
        return {'labels': labels, 'values': values}

    def _chart_moment(self, chart: str, timestamp: Any) -> datetime:
        if chart == 'steps' and isinstance(timestamp, str):
            moment = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return moment
        return self.plugin.shtime.datetime_transform(timestamp / 1000)

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def get_details(self, date=None):
        """Return heart rates and rendered activities for the selected date."""
        try:
            selected_date = self.plugin._get_date(date).strftime('%Y-%m-%d')
        except (ValueError, TypeError, OverflowError) as err:
            raise cherrypy.HTTPError(400, INVALID_DATE) from err

        heart_rates = self.plugin.get_heart_rates(selected_date)
        activities = self.plugin.get_activities(selected_date)
        labels = []
        values = []
        if isinstance(heart_rates, dict):
            for entry in heart_rates.get('heartRateValues') or []:
                if not isinstance(entry, (list, tuple)) or len(entry) < 2 or entry[1] is None:
                    continue
                try:
                    timestamp = self.plugin.shtime.datetime_transform(entry[0] / 1000)
                    labels.append(timestamp.astimezone(self.plugin.shtime.tzinfo()).strftime('%H:%M'))
                    values.append(entry[1])
                except (TypeError, ValueError, OverflowError, OSError) as err:
                    self.logger.warning('Ignoring invalid Garmin heart-rate timestamp: %s', err)
        else:
            heart_rates = None

        activities_html = None
        if isinstance(activities, dict):
            activities_html = self.tplenv.get_template('activities.html').render(
                p=self.plugin, activities=activities, display_date=selected_date
            )

        cherrypy.response.headers['Cache-Control'] = 'no-store'
        return {
            'heart_rates': heart_rates,
            'heart_rate_labels': labels,
            'heart_rate_values': values,
            'activities_html': activities_html,
            'activities': activities,
        }
