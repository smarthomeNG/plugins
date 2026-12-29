#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2016-     Oliver Hinckel                  github@ollisnet.de
#  Based on ideas of sqlite plugin by Marcus Popp marcus@popp.mx
#########################################################################
#  This file is part of SmartHomeNG.
#
#  Sample Web Interface for new plugins to run with SmartHomeNG version 1.4
#  and upwards.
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

from lib.item import Items
from lib.model.smartplugin import SmartPluginWebIf

from ..constants import (
    COL_LOG_CHANGED,
    COL_LOG_DURATION,
    COL_LOG_ITEM_ID,
    COL_LOG_TIME,
    COL_LOG_VAL_BOOL,
    COL_LOG_VAL_NUM,
    COL_LOG_VAL_QUALITY,
    COL_LOG_VAL_STR,
    QUALITY_INVALID,
    QUALITY_VALID,
)

# ------------------------------------------
#    Webinterface of the plugin
# ------------------------------------------

import cherrypy
import csv
from jinja2 import Environment, FileSystemLoader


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

        self.tplenv = self.init_template_environment()

    def _log_webif_error(self, context, e):
        """One-line, no-traceback log for a webif request that failed against
        the database - graded the same way as every other DB call site in
        this plugin (INFO for a known/self-healing connection failure, ERROR
        otherwise), never lets the exception itself reach cherrypy's own
        handler (which would log a full traceback and 500 the request)."""
        level = self.logger.info if self.plugin._db.is_connection_error(e) else self.logger.error
        level(f'{context}: {e}')

    def _ms_to_datetime(self, ms, tzinfo=None):
        """Convert an epoch-ms log timestamp to a timezone-aware datetime, or None for None input."""
        if ms is None:
            return None
        return datetime.datetime.fromtimestamp(ms / 1000, tz=tzinfo or self.plugin.shtime.tzinfo())

    @cherrypy.expose
    def index(
        self,
        reload=None,
        action=None,
        item_id=None,
        item_path=None,
        day=None,
        month=None,
        year=None,
        time_orig=None,
        changed_orig=None,
    ):
        """Build index.html for cherrypy - thin wrapper, see _index()."""
        try:
            return self._index(reload, action, item_id, item_path, day, month, year, time_orig, changed_orig)
        except Exception as e:
            self._log_webif_error('database webif index', e)
            return 'Database temporarily unavailable, please try again shortly.'

    def _mark_log(self, mark, item_id, time_orig, changed_orig):
        """
        Mark a single log entry as invalid or valid

        :param mark: markLogInvalid or markLogValid of the plugin
        :return: True on success, False if the database could not be written
        """
        try:
            mark(item_id, time=time_orig, changed=changed_orig)
        except Exception as e:
            self.logger.error(f'Changing the quality of log entry {time_orig} of item id {item_id} failed: {e}')
            return False
        return True

    def _index(self, reload, action, item_id, item_path, day, month, year, time_orig, changed_orig):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :return: contents of the template after beeing rendered
        """
        # try to get the webif pagelength from the module.yaml configuration
        pagelength = self.plugin.get_parameter_value('webif_pagelength')
        if action is not None and item_id is not None:
            # both end up in the page, so neither is taken over as sent
            item_id = int(item_id)
            item = self.plugin.items.return_item(item_path)
            if item is None:
                return 'Unknown item.'
            item_path = item.property.path
        invalidate_triggered = False
        restore_triggered = False
        quality_failed = False
        if action is not None:
            # Single-row deletion was replaced with a reversible invalidate/restore
            # toggle (see markLogInvalid/markLogValid) - hard-deleting one entry
            # corrupted duration-based aggregations for its neighbors. Clearing
            # the entire history of an item is a real delete, see delete_log().
            if (
                action == 'invalidate_log'
                and item_id is not None
                and time_orig is not None
                and changed_orig is not None
            ):
                invalidate_triggered = self._mark_log(self.plugin.markLogInvalid, item_id, time_orig, changed_orig)
                quality_failed = not invalidate_triggered
                action = 'item_details'
            if action == 'restore_log' and item_id is not None and time_orig is not None and changed_orig is not None:
                restore_triggered = self._mark_log(self.plugin.markLogValid, item_id, time_orig, changed_orig)
                quality_failed = not restore_triggered
                action = 'item_details'
            if action == 'item_details' and item_id is not None:
                if day is not None and month is not None and year is not None:
                    time_start = (
                        time.mktime(datetime.datetime.strptime('%s/%s/%s' % (month, day, year), '%m/%d/%Y').timetuple())
                        * 1000
                    )
                else:
                    now = self.plugin.shtime.now()
                    time_start = (
                        time.mktime(
                            datetime.datetime.strptime(
                                '%s/%s/%s' % (now.month, now.day, now.year), '%m/%d/%Y'
                            ).timetuple()
                        )
                        * 1000
                    )
                time_end = time_start + 24 * 60 * 60 * 1000
                tmpl = self.tplenv.get_template('item_details.html')

                rows = self.plugin.readLogs(item_id, time_start=time_start, time_end=time_end)
                log_array = []
                if rows is None:
                    reversed_arr = []
                else:
                    for row in rows:
                        value_dict = {}
                        for key in [
                            COL_LOG_TIME,
                            COL_LOG_ITEM_ID,
                            COL_LOG_DURATION,
                            COL_LOG_VAL_STR,
                            COL_LOG_VAL_NUM,
                            COL_LOG_VAL_BOOL,
                            COL_LOG_CHANGED,
                            COL_LOG_VAL_QUALITY,
                        ]:
                            if key not in [COL_LOG_TIME, COL_LOG_CHANGED]:
                                value_dict[key] = row[key]
                            else:
                                value_dict[key] = self._ms_to_datetime(row[key])
                                value_dict['%s_orig' % key] = row[key]

                        log_array.append(value_dict)
                    reversed_arr = log_array[::-1]

                chart_data = None
                if item.property.type in ('num', 'bool'):
                    # only num/bool populate val_num in the log, see utils.encode_value()
                    val_col = COL_LOG_VAL_NUM if item.property.type == 'num' else COL_LOG_VAL_BOOL
                    chart_data = [
                        [row['%s_orig' % COL_LOG_TIME], row[val_col], row[COL_LOG_DURATION], row[COL_LOG_VAL_QUALITY]]
                        for row in log_array
                    ]

                return tmpl.render(
                    p=self.plugin,
                    webif_pagelength=pagelength,
                    item=item,
                    tabcount=2,
                    action=action,
                    item_id=item_id,
                    item_path=item_path,
                    language=self.plugin.get_sh().get_defaultlanguage(),
                    now=self.plugin.shtime.now(),
                    log_array=reversed_arr,
                    day=day,
                    month=month,
                    year=year,
                    csv_time_start=int(time_start),
                    csv_time_end=int(time_end),
                    invalidate_triggered=invalidate_triggered,
                    restore_triggered=restore_triggered,
                    quality_failed=quality_failed,
                    quality_invalid=QUALITY_INVALID,
                    chart_data=json.dumps(chart_data),
                )

        tmpl = self.tplenv.get_template('index.html')

        unbounded_items, silent_delete_items = self.plugin.audit_maxage()

        return tmpl.render(
            p=self.plugin,
            webif_pagelength=pagelength,
            tabcount=2,
            action=action,
            item_id=item_id,
            language=self.plugin.get_sh().get_defaultlanguage(),
            unbounded_items=unbounded_items,
            silent_delete_items=silent_delete_items,
        )

    def _is_page_request(self):
        """
        Tell whether the current request was sent by a script of this web interface

        A link or a form on another page can't set the header, which jQuery adds to every request of its own.
        """
        request = cherrypy.request
        if request.method == 'POST' and request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return True
        cherrypy.response.status = 403
        return False

    @cherrypy.expose
    def delete_log(self, item_id=None):
        """Delete the entire history of an item"""
        if not self._is_page_request():
            return
        try:
            deleted = self.plugin.deleteLog(int(item_id))
        except Exception as e:
            self._log_webif_error(f'database webif delete_log (item_id={item_id!r})', e)
            deleted = False
        return json.dumps({'operation': 'request', 'result': 'success' if deleted else 'error'})

    @cherrypy.expose
    def reassign(self):
        cl = cherrypy.request.headers['Content-Length']
        if not cl:
            return
        try:
            rawbody = cherrypy.request.body.read(int(cl))
            data = json.loads(rawbody)
        except Exception:
            return
        orphan_id = data.get('orphan_id')
        new_id = data.get('new_id')
        if orphan_id is not None and new_id is not None and orphan_id != new_id:
            self.logger.info(f'reassigning orphaned id {orphan_id} to new id {new_id}')
            err = self.plugin.reassign_orphaned_id(orphan_id, to=new_id)
            if err:
                self._log_webif_error(f'database webif reassign (orphan_id={orphan_id}, new_id={new_id})', err)
                return json.dumps({'operation': 'request', 'result': 'error', 'message': str(err)})
            return json.dumps({'operation': 'request', 'result': 'success'})
        else:
            self.logger.warning(f'reassigning orphaned id {orphan_id} to new id {new_id} failed')
            return json.dumps({'operation': 'request', 'result': 'error', 'message': 'invalid orphan_id/new_id'})

    @cherrypy.expose
    def delete_orphan_now(self):
        cl = cherrypy.request.headers['Content-Length']
        if not cl:
            return
        try:
            rawbody = cherrypy.request.body.read(int(cl))
            data = json.loads(rawbody)
        except Exception:
            return
        orphan_path = data.get('orphan_path')
        if orphan_path is None:
            self.logger.warning('delete_orphan_now: no orphan_path given')
            return
        try:
            self.plugin.delete_orphan_now(orphan_path)
        except Exception as e:
            self._log_webif_error(f'database webif delete_orphan_now (orphan_path={orphan_path!r})', e)
            return
        return json.dumps({'operation': 'request', 'result': 'success'})

    @cherrypy.expose
    def convert_legacy_item_schema(self):
        try:
            backup_name = self.plugin.convert_legacy_item_schema()
        except Exception as e:
            self._log_webif_error('database webif convert_legacy_item_schema', e)
            return
        return json.dumps({'operation': 'request', 'result': 'success', 'backup_name': backup_name})

    @cherrypy.expose
    def get_data_html(self, dataSet=None, params=None):
        """Return data to update the webpage - thin wrapper, see _get_data_html()."""
        try:
            return self._get_data_html(dataSet, params)
        except Exception as e:
            self._log_webif_error('database webif get_data_html', e)
            return '{}'

    def _get_data_html(self, dataSet, params):
        """
        Return data to update the webpage

        For the standard update mechanism of the web interface, the dataSet to return the data for is None

        :param dataSet: Dataset for which the data should be returned (standard: None)
        :return: dict with the data needed to update the web page.
        """
        if dataSet == 'overview':
            # get the new data
            data = self.plugin._webdata
            try:
                data = json.dumps(data)
                return data
            except Exception as e:
                self.logger.error(f'get_data_html exception: {e}')
        if dataSet == 'item_details':
            item_id = params
            now = self.plugin.shtime.now()
            time_start = (
                time.mktime(
                    datetime.datetime.strptime('%s/%s/%s' % (now.month, now.day, now.year), '%m/%d/%Y').timetuple()
                )
                * 1000
            )
            time_end = time_start + 24 * 60 * 60 * 1000
            if item_id is not None:
                rows = self.plugin.readLogs(item_id, time_start=time_start, time_end=time_end)
            else:
                rows = []
            log_array = []
            if rows is None:
                reversed_arr = []
            else:
                for row in rows:
                    value_dict = {}
                    for key in [
                        COL_LOG_TIME,
                        COL_LOG_ITEM_ID,
                        COL_LOG_DURATION,
                        COL_LOG_VAL_STR,
                        COL_LOG_VAL_NUM,
                        COL_LOG_VAL_BOOL,
                        COL_LOG_CHANGED,
                        COL_LOG_VAL_QUALITY,
                    ]:
                        if key not in [COL_LOG_TIME, COL_LOG_CHANGED]:
                            value_dict[key] = row[key]
                        else:
                            value_dict[key] = self._ms_to_datetime(row[key]).isoformat()
                            value_dict['%s_orig' % key] = row[key]

                    log_array.append(value_dict)
                reversed_arr = log_array[::-1]
            try:
                data = json.dumps(reversed_arr)
                if data:
                    return data
                else:
                    return None
            except Exception as e:
                self.logger.error(f'get_data_html exception: {e}')

        return {}

    @cherrypy.expose
    def item_csv(self, item_id, time_start=None, time_end=None, tz='local'):
        """Returns CSV Output for item log data - thin wrapper, see _item_csv()."""
        try:
            return self._item_csv(item_id, time_start=time_start, time_end=time_end, tz=tz)
        except Exception as e:
            self._log_webif_error(f'database webif item_csv (item_id={item_id!r})', e)
            return None

    def _item_csv(self, item_id, time_start=None, time_end=None, tz='local'):
        """
        Returns CSV Output for item log data

        :param time_start: restrict export to entries at/after this time, epoch ms (optional)
        :param time_end: restrict export to entries at/before this time, epoch ms (optional)
        :param tz: timezone to format the 'time'/'changed' columns in - 'local' (default) or 'utc'
        :return: item log data as CSV
        """
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            self.logger.warning(f'item_csv: invalid item_id {item_id!r}')
            return None
        else:

            def _parse_ms(value, param_name):
                if value in (None, ''):
                    return None
                try:
                    return int(value)
                except (TypeError, ValueError):
                    self.logger.warning(f'item_csv: invalid {param_name} {value!r}, ignoring')
                    return None

            time_start = _parse_ms(time_start, 'time_start')
            time_end = _parse_ms(time_end, 'time_end')
            tzinfo = datetime.timezone.utc if tz == 'utc' else self.plugin.shtime.tzinfo()

            def _format_ms(ms):
                dt = self._ms_to_datetime(ms, tzinfo=tzinfo)
                return None if dt is None else dt.isoformat(sep=' ', timespec='milliseconds')

            csv_file_path = os.path.join(
                self.plugin.get_sh().get_vardir(), 'db', f'{self.plugin.get_instance_name()}_item_{item_id}.csv'
            )

            with open(csv_file_path, 'w', encoding='utf-8', newline='') as f:
                cherrypy.request.fileName = csv_file_path
                cherrypy.request.hooks.attach('on_end_request', self.download_complete)
                writer = csv.writer(f, dialect='excel')
                writer.writerow(
                    ['time', 'item_id', 'duration', 'val_str', 'val_num', 'val_bool', 'changed', 'val_quality']
                )
                for row in self.plugin._log_store.iter_range(
                    item_id, time_start=time_start, time_end=time_end, newest_first=True
                ):
                    writer.writerow(
                        [
                            _format_ms(row[COL_LOG_TIME]),
                            row[COL_LOG_ITEM_ID],
                            row[COL_LOG_DURATION],
                            row[COL_LOG_VAL_STR],
                            row[COL_LOG_VAL_NUM],
                            row[COL_LOG_VAL_BOOL],
                            _format_ms(row[COL_LOG_CHANGED]),
                            row[COL_LOG_VAL_QUALITY],
                        ]
                    )

            return cherrypy.lib.static.serve_download(csv_file_path)

    def download_complete(self):
        os.unlink(cherrypy.request.fileName)

    @cherrypy.expose
    def db_csvdump(self):
        """Returns the smarthomeNG database as download in csv format - thin wrapper, see _db_csvdump()."""
        try:
            return self._db_csvdump()
        except Exception as e:
            self._log_webif_error('database webif db_csvdump', e)
            return 'Database temporarily unavailable, please try again shortly.'

    def _db_csvdump(self):
        filename = 'smarthomeng'
        extension = '_dump.csv'
        if self.plugin.get_instance_name() == '':
            filename += extension
        else:
            filename += '_' + self.plugin.get_instance_name() + extension
        pathname = os.path.join(self.plugin.get_sh().get_vardir(), 'db', filename)

        self.plugin.dump(pathname)
        # self.plugin.dump(
        #    '%s/var/db/smarthomedb_%s.dump' % (self.plugin.get_sh().get_basedir(), self.plugin.get_instance_name()))

        mime = 'application/octet-stream'
        # disposition should bie 'attachment' or 'inline'
        return cherrypy.lib.static.serve_file(pathname, mime, disposition='attachment', name=filename)
        # return cherrypy.lib.static.serve_file(
        #    "%s/var/db/smarthomedb_%s.dump" % (self.plugin.get_sh().get_basedir(), self.plugin.get_instance_name()),
        #    mime, "%s/var/db/" % self.plugin.get_sh().get_basedir())

    @cherrypy.expose
    def db_sqldump(self):
        """Returns the smarthomeNG sqlite database as a sql dump download - thin wrapper, see _db_sqldump()."""
        try:
            return self._db_sqldump()
        except Exception as e:
            self._log_webif_error('database webif db_sqldump', e)
            return 'Database temporarily unavailable, please try again shortly.'

    def _db_sqldump(self):
        filename = 'smarthomeng'
        extension = '_dump.sql'
        if self.plugin.get_instance_name() == '':
            filename += extension
        else:
            filename += '_' + self.plugin.get_instance_name() + extension
        pathname = os.path.join(self.plugin.get_sh().get_vardir(), 'db', filename)

        if self.plugin.sqlite_dump(pathname):
            mime = 'application/octet-stream'
            # disposition should bie 'attachment' or 'inline'
            return cherrypy.lib.static.serve_file(pathname, mime, disposition='attachment', name=filename)

        return

    @cherrypy.expose
    def cleanup(self):
        if self._is_page_request():
            self.plugin.cleanup()

    @cherrypy.expose
    @cherrypy.tools.json_out()
    def countall(self, item_path):
        try:
            if item_path is not None:
                item = self.plugin.items.return_item(item_path)
                count = item.db('countall', 0)
                if count is not None:
                    return int(count)
                else:
                    return 0
        except Exception as e:
            self._log_webif_error(f'database webif countall (item_path={item_path!r})', e)
            return 0
