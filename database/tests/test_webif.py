import datetime
import json
import os
import re
from unittest import mock

import cherrypy
import dateutil.tz
import jinja2

from plugins.database.constants import QUALITY_INVALID
from plugins.database.tests.base import TestDatabaseBase
from plugins.database.webif import WebInterface


class TestDatabaseWebifItemCsv(TestDatabaseBase):
    def _webif(self, plugin):
        # Bypass WebInterface.__init__() (it wires up the Jinja2 template
        # environment via self.plugin.mod_http, which the lightweight test
        # plugin fixture doesn't set up) - item_csv() itself never touches
        # the template environment, only self.plugin.
        webif = WebInterface.__new__(WebInterface)
        webif.logger = plugin.logger
        webif.webif_dir = ''
        webif.plugin = plugin
        webif.items = plugin.items
        return webif

    def test_item_csv_rejects_non_numeric_item_id(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        # A malformed/malicious item_id must not reach the filesystem at all.
        traversal_target = os.path.join(self.sh.get_basedir(), 'var', 'db', '_item_../../../../../../tmp/pwned.csv')
        self.assertFalse(os.path.exists(traversal_target))

        result = webif.item_csv('../../../../../../tmp/pwned')

        self.assertIsNone(result)
        self.assertFalse(os.path.exists(traversal_target))

    def test_item_csv_accepts_numeric_item_id(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=3600, val=10, it='num')

        # item_csv() writes to <base_dir>/var/db/, which is gitignored and
        # not present on a fresh checkout (e.g. CI). Ensure it exists rather
        # than relying on ambient state left behind by a real shng run.
        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)

        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            result = webif.item_csv(str(id))

        self.assertEqual('served', result)
        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(lambda: os.path.exists(csv_path) and os.unlink(csv_path))
        self.assertTrue(os.path.isfile(csv_path))

    def test_item_csv_formats_time_as_local_datetime_string(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        now_ms = int(plugin.shtime.now().timestamp() * 1000)
        plugin.insertLog(id, time=now_ms, duration=3600, val=10, it='num', changed=now_ms)

        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)

        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            webif.item_csv(str(id))

        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(lambda: os.path.exists(csv_path) and os.unlink(csv_path))
        with open(csv_path, encoding='utf-8') as f:
            lines = f.read().splitlines()
        row = lines[1].split(',')
        expected_time = datetime.datetime.fromtimestamp(now_ms / 1000, tz=plugin.shtime.tzinfo()).isoformat(
            sep=' ', timespec='milliseconds'
        )
        # time is the first column, changed is the second-to-last (before val_quality)
        self.assertEqual(expected_time, row[0])
        self.assertEqual(expected_time, row[-2])

    def test_item_csv_formats_time_as_utc_when_requested(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        now_ms = int(plugin.shtime.now().timestamp() * 1000)
        plugin.insertLog(id, time=now_ms, duration=3600, val=10, it='num', changed=now_ms)

        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)

        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            webif.item_csv(str(id), tz='utc')

        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(lambda: os.path.exists(csv_path) and os.unlink(csv_path))
        with open(csv_path, encoding='utf-8') as f:
            lines = f.read().splitlines()
        row = lines[1].split(',')
        expected_time = datetime.datetime.fromtimestamp(now_ms / 1000, tz=datetime.timezone.utc).isoformat(
            sep=' ', timespec='milliseconds'
        )
        self.assertEqual(expected_time, row[0])

    def test_item_csv_filters_by_time_range(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=1000, val=1, it='num', changed=0)
        plugin.insertLog(id, time=5000, duration=1000, val=2, it='num', changed=5000)
        plugin.insertLog(id, time=10000, duration=1000, val=3, it='num', changed=10000)

        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)

        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            webif.item_csv(str(id), time_start='4000', time_end='9000')

        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(lambda: os.path.exists(csv_path) and os.unlink(csv_path))
        with open(csv_path, encoding='utf-8') as f:
            lines = f.read().splitlines()
        # header + exactly the one row inside [4000, 9000]
        self.assertEqual(2, len(lines))
        self.assertEqual(2.0, float(lines[1].split(',')[4]))  # val_num column

    def test_item_csv_ignores_malformed_time_range(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=1000, val=1, it='num', changed=0)

        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)

        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            result = webif.item_csv(str(id), time_start='not-a-number')

        self.assertEqual('served', result)
        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(lambda: os.path.exists(csv_path) and os.unlink(csv_path))
        with open(csv_path, encoding='utf-8') as f:
            lines = f.read().splitlines()
        # malformed time_start is ignored, not fatal - row still exported unbounded
        self.assertEqual(2, len(lines))

    def test_item_csv_includes_val_quality_column(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=3600, val=10, it='num')
        plugin.markLogInvalid(id, time=0)

        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)

        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            webif.item_csv(str(id))

        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(lambda: os.path.exists(csv_path) and os.unlink(csv_path))
        with open(csv_path, encoding='utf-8') as f:
            lines = f.read().splitlines()
        self.assertEqual('time,item_id,duration,val_str,val_num,val_bool,changed,val_quality', lines[0])
        self.assertTrue(lines[1].endswith(str(QUALITY_INVALID)))

    def test_item_csv_uses_a_file_of_its_own_per_request(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=3600, val=10, it='num')
        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)
        paths, names = [], []
        for _ in range(2):
            request = mock.Mock()
            with (
                mock.patch('cherrypy.request', request),
                mock.patch('cherrypy.lib.static.serve_download') as fake_serve,
            ):
                webif.item_csv(str(id))
            paths.append(fake_serve.call_args.args[0])
            names.append(fake_serve.call_args.kwargs['name'])
        self.addCleanup(lambda: os.path.exists(paths[0]) and os.unlink(paths[0]))
        self.assertNotEqual(*paths)
        self.assertEqual([f'{plugin.get_instance_name()}_item_{id}.csv'] * 2, names)

        with mock.patch('cherrypy.request', request):
            webif.download_complete()
        self.assertEqual([True, False], [os.path.exists(path) for path in paths])

    def test_item_csv_serves_nothing_if_a_later_page_cannot_be_read(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        for start in (1000, 2000, 3000):
            plugin.insertLog(id, time=start, duration=1, val=1, it='num')
        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)
        plugin._log_store.read_chunk_rows = 1
        transaction, calls = plugin._db.transaction, []

        def lost_after_the_first(*args, **kwargs):
            calls.append(1)
            if len(calls) > 1:
                raise ConnectionError('lost')
            return transaction(*args, **kwargs)

        request = mock.Mock()
        with (
            mock.patch('cherrypy.request', request),
            mock.patch('cherrypy.lib.static.serve_download') as fake_serve,
            mock.patch.object(plugin._db, 'transaction', side_effect=lost_after_the_first),
        ):
            self.assertIn('unavailable', webif.item_csv(str(id)))
            webif.download_complete()
        fake_serve.assert_not_called()


class TestDatabaseWebifItemDetails(TestDatabaseBase):
    def _webif(self, plugin):
        # Same bypass as TestDatabaseWebifItemCsv - get_data_html() never
        # touches the template environment either, only self.plugin.
        webif = WebInterface.__new__(WebInterface)
        webif.logger = plugin.logger
        webif.webif_dir = ''
        webif.plugin = plugin
        webif.items = plugin.items
        return webif

    def test_get_data_html_item_details_includes_val_quality(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        now_ms = int(plugin.shtime.now().timestamp() * 1000)
        plugin.insertLog(id, time=now_ms, duration=3600, val=10, it='num', changed=now_ms)
        plugin.markLogInvalid(id, time=now_ms)

        data = json.loads(webif.get_data_html(dataSet='item_details', params=str(id)))

        self.assertEqual(1, len(data))
        # dict keys become JSON strings on the wire - same as the existing
        # numeric-index keys (e.g. '4' for val_num) this endpoint already emits.
        self.assertEqual(QUALITY_INVALID, data[0]['7'])  # val_quality column
        self.assertEqual(10, data[0]['4'])  # val_num still present alongside the flag


class TestDatabaseWebifIndexDispatch(TestDatabaseBase):
    def _webif(self, plugin):
        # index() DOES reach the template environment once dispatch falls
        # through to the item_details render - stub it out (unlike the
        # item_csv/get_data_html bypass, which never touches it at all) so
        # the dispatch logic itself can still be exercised for real.
        webif = WebInterface.__new__(WebInterface)
        webif.logger = plugin.logger
        webif.webif_dir = ''
        webif.plugin = plugin
        webif.items = plugin.items
        webif.tplenv = mock.MagicMock()
        return webif

    def test_mark_log_invalidates_and_restores_an_entry(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self._item_with_row(plugin)
        for quality, expected in (('invalid', QUALITY_INVALID), ('valid', 0)):
            with self.subTest(quality=quality), self._request(**{'X-Requested-With': 'XMLHttpRequest'}):
                response = json.loads(webif.mark_log(item_id=str(id), time_orig='0', quality=quality))
                self.assertEqual('success', response['result'])
                row = plugin.readLog(id, time=0)[0]
                self.assertEqual((10, expected), (row[4], row[7]))

    def test_failed_mark_log_is_not_reported_as_success(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self._item_with_row(plugin)
        with self._request(**{'X-Requested-With': 'XMLHttpRequest'}):
            with mock.patch.object(plugin._log_store, 'set_quality', side_effect=TimeoutError('busy')):
                for quality in ('invalid', 'valid'):
                    response = json.loads(webif.mark_log(item_id=str(id), time_orig='0', quality=quality))
                    self.assertEqual('error', response['result'])
            response = json.loads(webif.mark_log(item_id=str(id), time_orig='0', quality='other'))
            self.assertEqual('error', response['result'])

    def test_item_details_render_exposes_day_range_for_csv_export(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=3600, val=10, it='num', changed=0)

        webif.index(action='item_details', item_id=id, item_path='main.num', day=1, month=1, year=2026)

        render_kwargs = webif.tplenv.get_template.return_value.render.call_args.kwargs
        self.assertEqual('item_details', render_kwargs['action'])
        # a full calendar day in ms, matching the day/month/year requested
        self.assertEqual(24 * 60 * 60 * 1000, render_kwargs['csv_time_end'] - render_kwargs['csv_time_start'])
        self.assertIsInstance(render_kwargs['csv_time_start'], int)
        self.assertIsInstance(render_kwargs['csv_time_end'], int)

    def test_day_view_and_csv_cover_exactly_the_calendar_day(self):
        zone = dateutil.tz.gettz('Europe/Berlin')
        for date, hours in (((2025, 3, 30), 23), ((2025, 10, 26), 25), ((2025, 6, 1), 24)):
            with self.subTest(date=date):
                plugin = self.plugin()
                webif = self._webif(plugin)
                id = self.create_item(plugin, 'main.num')
                midnight = datetime.datetime(*date, tzinfo=zone).astimezone(datetime.timezone.utc)
                start = int(midnight.timestamp() * 1000)
                end = start + hours * 3600 * 1000
                for time in (start - 1, start, end - 1, end):
                    plugin.insertLog(id, time=time, duration=1, val=10, it='num', changed=time)
                year, month, day = date
                with mock.patch.object(type(plugin.shtime), 'tzinfo', return_value=zone):
                    webif.index(
                        action='item_details', item_id=id, item_path='main.num', day=day, month=month, year=year
                    )
                kwargs = webif.tplenv.get_template.return_value.render.call_args.kwargs
                self.assertEqual([end - 1, start], [row['0_orig'] for row in kwargs['log_array']])
                self.assertEqual((start, end), (kwargs['csv_time_start'], kwargs['csv_time_end']))

    def test_csv_starts_with_the_given_time_and_ends_before_the_given_end(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self.create_item(plugin, 'main.num')
        for time in (999, 1000, 2999, 3000):
            plugin.insertLog(id, time=time, duration=1, val=time, it='num', changed=time)
        os.makedirs(os.path.join(self.sh.get_basedir(), 'var', 'db'), exist_ok=True)
        with (
            mock.patch('cherrypy.request'),
            mock.patch('cherrypy.lib.static.serve_download', return_value='served') as fake_serve,
        ):
            webif.item_csv(str(id), time_start='1000', time_end='3000')
        csv_path = fake_serve.call_args[0][0]
        self.addCleanup(os.unlink, csv_path)
        with open(csv_path, encoding='utf-8') as f:
            values = [float(line.split(',')[4]) for line in f.read().splitlines()[1:]]
        self.assertEqual([2999.0, 1000.0], values)

    def _item_with_row(self, plugin):
        id = self.create_item(plugin, 'main.num')
        plugin.insertLog(id, time=0, duration=3600, val=10, it='num', changed=0)
        return id

    def _request(self, method='POST', **headers):
        return mock.patch('cherrypy.request', mock.Mock(method=method, headers=headers))

    def test_delete_log_deletes_the_entire_history(self):
        plugin = self.plugin()
        id = self._item_with_row(plugin)
        with self._request(**{'X-Requested-With': 'XMLHttpRequest'}):
            response = json.loads(self._webif(plugin).delete_log(item_id=str(id)))
        self.assertEqual('success', response['result'])
        self.assertEqual(0, plugin.readLogCount(id))

    def test_delete_log_reports_a_failure(self):
        plugin = self.plugin()
        id = self._item_with_row(plugin)
        for error in (ConnectionError('lost'), TimeoutError('busy')):
            with self.subTest(error=error):
                with (
                    self._request(**{'X-Requested-With': 'XMLHttpRequest'}),
                    mock.patch.object(plugin._log_store, 'delete_range', side_effect=error),
                    mock.patch.object(plugin._db, 'is_connection_error', return_value=True),
                ):
                    response = json.loads(self._webif(plugin).delete_log(item_id=str(id)))
                self.assertEqual('error', response['result'])

    def test_a_link_or_foreign_form_changes_nothing(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self._item_with_row(plugin)
        for method, headers in (('GET', {'X-Requested-With': 'XMLHttpRequest'}), ('POST', {})):
            with self.subTest(method=method), self._request(method, **headers):
                self.assertIsNone(webif.delete_log(item_id=str(id)))
                self.assertIsNone(webif.mark_log(item_id=str(id), time_orig='0', quality='invalid'))
                webif.cleanup()
                body = json.dumps({'orphan_id': 1, 'new_id': 2, 'orphan_path': 'main.num'}).encode()
                cherrypy.request.headers['Content-Length'] = str(len(body))
                cherrypy.request.body.read.return_value = body
                for name in ('reassign_orphaned_id', 'delete_orphan_now', 'convert_legacy_item_schema'):
                    action = {'reassign_orphaned_id': 'reassign'}.get(name, name)
                    with mock.patch.object(plugin, name) as changed:
                        self.assertIsNone(getattr(webif, action)())
                    changed.assert_not_called()
        webif.index(action='delete_log', item_id=id, item_path='main.num')
        self.assertEqual(1, plugin.readLogCount(id))
        self.assertEqual(0, plugin.readLog(id, time=0)[0][7])
        self.assertFalse(plugin.remove_orphan)

    def test_index_does_not_take_over_unchecked_parameters(self):
        plugin = self.plugin()
        webif = self._webif(plugin)
        id = self._item_with_row(plugin)
        other = self.create_item(plugin, 'main.str')
        for item_id, path in ((id, '<script>'), (f'{id}<script>', 'main.num'), (id, None), (other, 'main.num')):
            with self.subTest(item_id=item_id, path=path):
                self.assertNotIn('<script>', webif.index(action='item_details', item_id=item_id, item_path=path))
        webif.tplenv.get_template.return_value.render.assert_not_called()


class TestDatabaseWebifTemplates(TestDatabaseBase):
    def _render_block(self, plugin, template, block):
        base = os.path.join(os.path.dirname(__file__), '..')
        loader = jinja2.FileSystemLoader(
            [
                os.path.join(base, 'webif', 'templates'),
                os.path.join(base, '..', '..', 'modules', 'http', 'webif', 'gtemplates'),
            ]
        )
        tmpl = jinja2.Environment(loader=loader).get_template(template)

        def translate(text, vars=None):
            return text.format(**vars) if vars else text

        context = tmpl.new_context({'p': plugin, 'len': len, 'language': 'de', '_': translate})
        return ''.join(tmpl.blocks[block](context))

    def test_connection_table_does_not_contain_a_password(self):
        plugin = self.plugin()
        plugin.driver = 'pymysql'
        plugin._db._params = {
            'host': 'dbhost',
            'passwd': 'geheim1',
            'password': 'geheim2',
            'dsn': 'user:geheim3@dbhost',
        }
        html = self._render_block(plugin, 'base_database.html', 'headtable')
        self.assertIn('dbhost', html)
        self.assertNotIn('geheim', html)

    def test_overview_lists_and_looks_up_handled_items_only(self):
        plugin = self.plugin()
        inactive = plugin._handled_items.pop(0)
        active = sorted(item.property.path for item in plugin._handled_items)
        for block, pattern in (('bodytab1', r'_path">([^<]*)<'), ('bodytab3', r'<td>(main[^<]*)</td>')):
            with self.subTest(block=block):
                with mock.patch.object(plugin, 'id', return_value=1) as lookup:
                    html = self._render_block(plugin, 'index.html', block)
                self.assertEqual(active, re.findall(pattern, html))
                self.assertEqual(len(active), lookup.call_count)
                self.assertNotIn(inactive, [call.args[0] for call in lookup.call_args_list])

    def _item_details(self, plugin, item, **context):
        base = os.path.join(os.path.dirname(__file__), '..')
        loader = jinja2.FileSystemLoader(
            [
                os.path.join(base, 'webif', 'templates'),
                os.path.join(base, '..', '..', 'modules', 'http', 'webif', 'gtemplates'),
            ]
        )
        tmpl = jinja2.Environment(loader=loader).get_template('item_details.html')
        context.update(p=plugin, item=item, len=len, language='de', _=lambda text, vars=None: text)
        return ''.join(tmpl.blocks['bodytab1'](tmpl.new_context(context)))

    def test_text_values_are_escaped(self):
        plugin = self.plugin()
        name = 'main.maxage_last_str'
        item = self.sh.items.return_item(name)
        item.set('<script>1</script>', 'test')
        now = plugin.shtime.now()
        row = {0: now, 1: 1, 2: 5, 3: '<script>2</script>', 4: None, 5: 1, 6: now, 7: 0, '0_orig': 1, '6_orig': 1}
        html = self._item_details(
            plugin, item, item_id=1, item_path=name, now=now, log_array=[row], day=None, quality_invalid=2
        )
        self.assertIn('&lt;script&gt;1', html)
        self.assertIn('&lt;script&gt;2', html)
        self.assertNotIn('<script>1', html)
        self.assertNotIn('<script>2', html)
        self.assertIn("markLog(1, 1, 'invalid')", html)

    def test_delete_text_mentions_native_aggregates_only_if_there_are_any(self):
        plugin = self.plugin()
        for native in (True, False):
            plugin._timescale_native_aggregation = native
            with self.subTest(native=native):
                self.assertEqual(native, 'TimescaleDB' in self._render_block(plugin, 'index.html', 'bodytab1'))
