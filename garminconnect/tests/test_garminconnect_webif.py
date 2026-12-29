import json
import logging
import sqlite3
from datetime import datetime, timezone
from threading import RLock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cherrypy
import pytest
from garminconnect import GarminConnectAuthenticationError
from jinja2 import DictLoader, Environment, FileSystemLoader

from lib.model.smartplugin import Modules, SmartPlugin
from lib.db import Database as Connection
from lib.shtime import Shtime
from plugins.database import Database
from plugins.database.store import ItemStore, LogStore
from dateutil.tz import gettz
from plugins.garminconnect import GarminConnect, WebInterface as ExportedWebInterface
from plugins.garminconnect.webif import WebInterface
from tests import common
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance


TEMPLATES = Path(__file__).resolve().parents[1] / 'webif' / 'templates'


def test_webif_registers_from_its_own_module(monkeypatch):
    common.register_shng_log_levels()
    monkeypatch.setattr(Modules, 'get_instance', lambda: None)
    plugin = make_plugin_instance(
        GarminConnect,
        MockSmartHome(),
        {'email': 'test', 'password': 'test', 'is_cn': False, 'cycle': 3600, 'database_plugin': ''},
    )
    http = Mock()
    http.gtemplates_dir = str(Path(__file__).resolve().parents[3] / 'modules' / 'http' / 'webif' / 'gtemplates')
    modules = Mock()
    modules.get_module.side_effect = lambda name: http if name == 'http' else None
    monkeypatch.setattr(Modules, 'get_instance', lambda: modules)

    assert plugin.init_webinterface()

    webif = http.register_webif.call_args.args[0]
    assert ExportedWebInterface is WebInterface
    assert isinstance(webif, WebInterface)
    assert webif.plugin is plugin
    assert webif.logger.name == 'plugins.garminconnect'
    assert Path(webif.tplenv.get_template('index.html').filename).resolve() == (TEMPLATES / 'index.html').resolve()


def test_overview_renders_without_fetching_secondary_data():
    plugin = SimpleNamespace(
        get_stats=Mock(
            return_value={
                'calendarDate': '2026-12-28',
                'totalKilocalories': 100,
                'activeKilocalories': 50,
                'totalSteps': 12,
                'totalDistanceMeters': 20,
                'highlyActiveSeconds': 10,
                'activeSeconds': 20,
                'moderateIntensityMinutes': 23,
                'sedentarySeconds': 30,
                'sleepingSeconds': 40,
                'averageStressLevel': 9,
            }
        ),
        get_heart_rates=Mock(),
        get_activities=Mock(),
        _moderately_active_seconds=GarminConnect._moderately_active_seconds,
        shtime=SimpleNamespace(
            seconds_to_displaystring=lambda seconds: f'{seconds}s', now=lambda: datetime(2026, 12, 29)
        ),
        get_sh=lambda: SimpleNamespace(get_defaultlanguage=lambda: 'de'),
        get_shortname=lambda: 'garminconnect',
        get_version=lambda: GarminConnect.PLUGIN_VERSION,
        get_info=lambda: '',
        get_parameter_value_for_display=lambda name: '',
        metadata=SimpleNamespace(plugin_functions={}),
    )
    base = (
        '{% block scripts %}{% endblock %}{% block styles %}{% endblock %}{% block headtable %}{% endblock %}'
        '{{ tabcount }}|{{ tab1title }}|{{ tab2title }}|{{ tab3title }}|{{ tab4title }}|{{ tab5title }}'
        '{% block bodytab1 %}{% endblock %}{% block bodytab2 %}{% endblock %}'
        '{% block bodytab3 %}{% endblock %}{% block bodytab4 %}{% endblock %}{% block bodytab5 %}{% endblock %}'
    )
    env = Environment(
        loader=DictLoader(
            {'index.html': (TEMPLATES / 'index.html').read_text(encoding='utf-8'), 'base_plugin.html': base}
        )
    )

    env.globals['_'] = lambda text: text
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    webif.tplenv = env

    html = webif.index(day='28', month='12', year='2026')

    plugin.get_stats.assert_called_once_with('2026-12-28')
    plugin.get_heart_rates.assert_not_called()
    plugin.get_activities.assert_not_called()
    assert '5|Tagesüberblick|Aktivitäten|Items|Plugin-API|Rohdaten' in html
    assert '1380s' in html
    assert 'detailsUrl.searchParams.set' in html
    assert '2026-12-28' in html
    assert html.count('class="garmin-datepicker"') == 2
    assert 'id="update-history"' in html
    assert '<output id="garmin-page-loading"' in html
    assert 'id="garmin-page-loading" role="status"' not in html
    assert '<output id="history-update-status"' in html
    assert 'id="history-update-status" role="status"' not in html
    assert '<output id="items-status"' in html
    assert 'id="items-status" role="status"' not in html
    assert '<output id="heart-rate-status"' in html
    assert 'id="heart-rate-status" role="status"' not in html
    assert '<output id="activities-content"' in html
    assert 'id="activities-content" role="status"' not in html
    missing_neighbours = (
        'Einfügen nicht möglich: Ein abgeschlossener früherer und ein späterer gespeicherter Datenbankeintrag '
        'werden benötigt.'
    )
    assert f"'missing-neighbours': {json.dumps(missing_neighbours)}" in html
    assert '<th scope="row" class="py-1 text-left" style="width: 50%"><strong>E-Mail</strong></th>' in html
    assert '<th scope="row" class="py-1 text-left" style="font-weight: bold;">Schritte</th>' in html
    for chart in ('activity-time', 'energy', 'activity-comparison', 'steps', 'stress', 'body_battery'):
        assert f'id="{chart}-chart"' in html
        assert f'<output id="{chart}-status" class="d-block mb-3">' in html

    plugin.get_stats.return_value = None
    html = webif.index(day='28', month='12', year='2026')
    assert '<th scope="row" class="py-1"><span class="sr-only">Keine Daten verfügbar</span></th>' in html


def test_details_use_selected_date_and_escape_activity_names():
    date = datetime(2026, 12, 28, tzinfo=timezone.utc)
    plugin = SimpleNamespace(
        _get_date=Mock(return_value=date),
        get_heart_rates=Mock(return_value={'heartRateValues': [[date.timestamp() * 1000, 60]]}),
        get_activities=Mock(
            return_value={
                'activities': [{'activityName': '<script>alert(1)</script>', 'steps': 0}],
                'totals': {'count': 1},
            }
        ),
        shtime=SimpleNamespace(
            datetime_transform=lambda timestamp: datetime.fromtimestamp(timestamp, timezone.utc),
            tzinfo=lambda: timezone.utc,
            seconds_to_displaystring=lambda seconds: f'{seconds}s',
        ),
    )
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    webif.tplenv = Environment(loader=FileSystemLoader(str(TEMPLATES)))
    webif.tplenv.globals['_'] = lambda text: text

    result = webif.get_details('2026-12-28')

    plugin.get_heart_rates.assert_called_once_with('2026-12-28')
    plugin.get_activities.assert_called_once_with('2026-12-28')
    assert result['heart_rate_labels'] == ['00:00']
    assert result['heart_rate_values'] == [60]
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in result['activities_html']
    assert '<script>alert(1)</script>' not in result['activities_html']
    assert '<td>0</td>' in result['activities_html']
    assert result['activities'] == plugin.get_activities.return_value


@pytest.mark.parametrize(
    ('chart', 'payload', 'expected'),
    [
        ('steps', [{'startGMT': '2026-12-28T10:00:00', 'steps': 0}], [0]),
        ('stress', {'stressValuesArray': [[1798452000000, -1], [1798452000000, 42]]}, [None, 42]),
        ('body_battery', [{'date': '2026-12-28', 'bodyBatteryValuesArray': [[1798452000000, 80]]}], [80]),
        ('body_battery', [{'date': '2026-12-28', 'bodyBatteryValuesArray': [[1798452000000, 'MEASURED', 70]]}], [70]),
        (
            'body_battery',
            [
                {'date': '2026-12-27', 'bodyBatteryValuesArray': [[1798452000000, 10]]},
                {'bodyBatteryValuesArray': [[1798452000000, 80]]},
                {'date': '2026-12-28', 'bodyBatteryValuesArray': [[1798452000000, 70]]},
            ],
            [80, 70],
        ),
        ('steps', [], []),
        ('stress', {'stressValuesArray': [[1798452000000, None], [1798452000000, 0]]}, [None, 0]),
    ],
)
def test_chart_endpoint_uses_selected_date_and_preserves_missing_values(chart, payload, expected):
    api = Mock()
    method = {'steps': api.get_steps_data, 'stress': api.get_stress_data, 'body_battery': api.get_body_battery}[chart]
    method.return_value = payload
    webif = object.__new__(WebInterface)
    webif.logger = logging.getLogger(__name__)
    webif.plugin = SimpleNamespace(
        _api_lock=RLock(),
        login=Mock(return_value=api),
        _get_date=Mock(return_value=datetime(2026, 12, 28)),
        shtime=SimpleNamespace(
            datetime_transform=lambda timestamp: datetime.fromtimestamp(timestamp, timezone.utc),
            tzinfo=lambda: timezone.utc,
        ),
    )

    result = webif.get_chart(chart, '2026-12-28')

    method.assert_called_once_with('2026-12-28')
    assert result['values'] == expected
    assert result['labels'] == ['10:00'] * len(expected)


@pytest.mark.parametrize(('chart', 'payload'), [('steps', {}), ('stress', []), ('body_battery', {})])
def test_chart_rejects_invalid_response_shapes(chart, payload, caplog, monkeypatch):
    api = Mock()
    method = {'steps': api.get_steps_data, 'stress': api.get_stress_data, 'body_battery': api.get_body_battery}[chart]
    monkeypatch.setattr(method, 'return_value', payload)
    webif = object.__new__(WebInterface)
    webif.logger = logging.getLogger(__name__)
    webif.plugin = SimpleNamespace(_api_lock=RLock(), login=lambda: api, _get_date=lambda date: datetime(2026, 12, 28))

    with pytest.raises(cherrypy.HTTPError) as exc:
        webif.get_chart(chart, '2026-12-28')

    assert exc.value.status == 502
    assert f'Invalid Garmin {chart} chart response' in caplog.text


def test_chart_ignores_invalid_samples_and_keeps_negative_and_missing_values(caplog):
    api = Mock()
    api.get_stress_data.return_value = {
        'stressValuesArray': [
            None,
            [1798452000000],
            [1798452000000, True],
            [1798452000000, float('nan')],
            ['invalid', 10],
            [1798452000000, -1],
            [1798452000000, None],
            [1798452000000, 42],
        ]
    }
    webif = object.__new__(WebInterface)
    webif.logger = logging.getLogger(__name__)
    webif.plugin = SimpleNamespace(
        _api_lock=RLock(),
        login=lambda: api,
        _get_date=lambda date: datetime(2026, 12, 28),
        shtime=SimpleNamespace(
            datetime_transform=lambda timestamp: datetime.fromtimestamp(timestamp, timezone.utc),
            tzinfo=lambda: timezone.utc,
        ),
    )

    result = webif.get_chart('stress', '2026-12-28')

    assert result == {'labels': ['10:00'] * 3, 'values': [None, None, 42]}
    assert 'Ignoring invalid Garmin stress chart entry' in caplog.text
    assert 'Ignoring invalid Garmin stress chart value' in caplog.text
    assert 'Ignoring invalid Garmin stress chart timestamp' in caplog.text


def test_chart_authentication_failure_discards_client(caplog):
    api = Mock()
    api.get_stress_data.side_effect = GarminConnectAuthenticationError('expired')
    webif = object.__new__(WebInterface)
    webif.logger = logging.getLogger(__name__)
    webif.plugin = SimpleNamespace(
        _api=api, _api_lock=RLock(), login=lambda: api, _get_date=lambda date: datetime(2026, 12, 28)
    )
    with pytest.raises(cherrypy.HTTPError) as exc:
        webif.get_chart('stress', '2026-12-28')
    assert exc.value.status == 502
    assert webif.plugin._api is None
    assert 'expired' in caplog.text


def test_invalid_chart_is_rejected_before_accessing_garmin():
    webif = object.__new__(WebInterface)
    with pytest.raises(cherrypy.HTTPError) as exc:
        webif.get_chart('invalid')
    assert exc.value.status == 400


def test_activity_display_rounds_durations_and_distances_without_changing_data(monkeypatch):
    clock = object.__new__(Shtime)
    monkeypatch.setattr(clock, 'translate', lambda text: text)
    activities = {
        'totals': {'count': 1, 'distance': 5225.66015625, 'duration': 2210.970947265625, 'calories': 418.0},
        'activities': [
            {
                'startTimeLocal': '2026-12-29 11:10:23',
                'distance': 5225.66015625,
                'duration': 2210.970947265625,
                'calories': 418.0,
            },
            {'distance': 999.6, 'duration': 59.9, 'calories': 12.3456789},
            {'distance': 0, 'duration': 0},
            {},
        ],
    }
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
    env.globals['_'] = lambda text: text

    html = env.get_template('activities.html').render(
        p=SimpleNamespace(shtime=clock), activities=activities, display_date='2026-12-29'
    )

    assert html.count('5 km 226 m') == 2
    assert html.count('36 Minuten, 51 Sekunden') == 2
    assert html.count('418 kcal') == 2
    assert '29.12.2026 11:10:23' in html
    assert '1 km 0 m' in html
    assert '1 Minute' in html
    assert '12.3456789 kcal' in html
    assert '0 km 0 m' in html
    assert '0 s' in html
    assert '<td>-</td>' in html
    assert html.count('<th scope="row"') == 5
    assert html.count('<th scope="col"') == 6
    assert activities['totals']['distance'] == 5225.66015625
    assert activities['totals']['duration'] == 2210.970947265625


def test_items_endpoint_reads_registered_items_without_garmin_requests():
    common.register_shng_log_levels()
    items = MockSmartHome().items
    plugin = SmartPlugin()
    steps = items.create_item('garmin_test_steps', {'type': 'num'}, persist=False)
    activities = items.create_item('garmin_test_activities', {'type': 'dict'}, persist=False)
    plugin.add_item(steps, mapping='total_steps')
    plugin.add_item(activities, mapping='activities')
    activities({'name': '<walk>', 'totals': {'count': 1}, 'notes': None})
    webif = object.__new__(WebInterface)
    webif.plugin = plugin

    result = webif.get_items()

    assert [(item['path'], item['type'], item['mapping'], item['value']) for item in result] == [
        ('garmin_test_activities', 'dict', 'activities', {'name': '<walk>', 'totals': {'count': 1}, 'notes': None}),
        ('garmin_test_steps', 'num', 'total_steps', '0'),
    ]
    assert json.loads(json.dumps(result))[0]['value']['totals']['count'] == 1
    steps(12)
    assert webif.get_items()[1]['value'] == '12'


@pytest.fixture
def history_webif(monkeypatch):
    common.register_shng_log_levels()
    clock = SimpleNamespace(
        now=lambda: datetime(2026, 12, 30, tzinfo=gettz('Europe/Berlin')), tzinfo=lambda: gettz('Europe/Berlin')
    )
    sh = MockSmartHome()
    plugin = object.__new__(GarminConnect)
    SmartPlugin.__init__(plugin)
    plugin._items = {}
    plugin.shtime = clock
    plugin._database_plugin = ''
    plugin.get_stats = Mock(return_value={'totalSteps': 321})
    item = sh.items.create_item(
        'garmin_test_history', {'type': 'num', 'garmin_history': 'total_steps', 'database': 'init'}, persist=False
    )
    plugin.parse_item(item)
    connection = Connection('garmin-history-test', 'sqlite3', {'database': ':memory:'})
    connection.connect()
    with connection.transaction() as cur:
        connection.execute(
            'CREATE TABLE item (id INTEGER PRIMARY KEY, name TEXT, time BIGINT, '
            'val_str TEXT, val_num REAL, val_bool BOOLEAN, changed BIGINT)',
            cur=cur,
        )
        connection.execute(
            'CREATE TABLE log (time BIGINT, item_id INTEGER, duration BIGINT, val_str TEXT, '
            'val_num REAL, val_bool BOOLEAN, changed BIGINT, val_quality INTEGER DEFAULT 0)',
            cur=cur,
        )
    tables = {
        'item': 'item',
        'log': 'log',
        'item_columns': 'id, name, time, val_str, val_num, val_bool, changed',
        'log_columns': 'time, item_id, duration, val_str, val_num, val_bool, changed, val_quality',
    }
    database = object.__new__(Database)
    database._db = connection
    database._item_store = ItemStore(connection, tables)
    database._log_store = LogStore(connection, tables)
    database._item_id_cache = {}
    database._db_initialized = True
    database._shortname = 'database'
    database._configname = 'database_timescale'
    database.alive = True
    with connection.transaction() as cur:
        item_id = database.insertItem(item.property.path, cur=cur)
    item(88)
    item.add_method_trigger(database.update_item)
    plugin._set_sh(
        SimpleNamespace(
            plugins=SimpleNamespace(return_plugin=lambda name: database if name == database.get_configname() else None)
        )
    )
    monkeypatch.setattr(cherrypy.request, 'method', 'POST')
    monkeypatch.setattr(cherrypy.request, 'headers', {'X-Garmin-History': '1'})
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    webif.logger = logging.getLogger(__name__)
    snapshot = int(datetime(2026, 12, 28, 23, 59, 59, tzinfo=clock.tzinfo()).timestamp() * 1000)
    yield SimpleNamespace(webif=webif, database=database, item=item, item_id=item_id, snapshot=snapshot)
    connection.close()


@pytest.mark.parametrize('configuration', ['', 'database_timescale'])
def test_history_update_changes_only_closed_log_not_current_items(history_webif, configuration):
    h = history_webif
    h.webif.plugin._database_plugin = configuration
    h.item(88)
    h.database.insertLog(h.item_id, h.snapshot + 123, duration=86400000, val=1, it='num')
    h.database.insertLog(h.item_id, h.snapshot + 86400123, duration=None, val=88, it='num')
    h.database.updateItem(h.item_id, h.snapshot + 86400123, val=88, it='num')

    result = h.webif.update_history('2026-12-28')

    assert result['results'] == [{'item': h.item.property.path, 'status': 'updated', 'value': 321}]
    h.webif.plugin.get_stats.assert_called_once_with('2026-12-28')
    row = h.database.readLog(h.item_id, h.snapshot + 123)[0]
    assert row[2] == 86400000
    assert row[4] == 321
    assert h.database.readItem(h.item_id)[4] == 88
    assert h.item() == 88
    assert h.webif.plugin._items == {}


@pytest.mark.parametrize('problem', ['missing-callback', 'inactive', 'multiple-callbacks', 'wrong-explicit-name'])
def test_history_database_resolution_rejects_invalid_owners_before_fetching(history_webif, problem):
    h = history_webif
    if problem == 'missing-callback':
        h.item.remove_method_trigger(h.database.update_item)
    elif problem == 'inactive':
        h.database.alive = False
    elif problem == 'wrong-explicit-name':
        h.webif.plugin._database_plugin = 'database'
    else:
        other = object.__new__(Database)
        other._configname = 'other_database'
        other.alive = True
        h.item.add_method_trigger(other.update_item)
    with pytest.raises(cherrypy.HTTPError) as exc:
        h.webif.update_history('2026-12-28')
    assert exc.value.status == (400 if problem == 'multiple-callbacks' else 503)
    h.webif.plugin.get_stats.assert_not_called()
    assert h.database.readLogs(h.item_id) == []


def test_history_items_using_different_databases_are_rejected_before_fetching(history_webif):
    h = history_webif
    second = MockSmartHome().items.create_item(
        'garmin_test_other_history', {'type': 'num', 'garmin_history': 'total_steps', 'database': 'init'}, persist=False
    )
    other = object.__new__(Database)
    other._configname = 'other_database'
    other.alive = True
    second.add_method_trigger(other.update_item)
    h.webif.plugin.parse_item(second)
    with pytest.raises(cherrypy.HTTPError) as exc:
        h.webif.update_history('2026-12-28')
    assert exc.value.status == 400
    assert 'same database plugin' in str(exc.value)
    h.webif.plugin.get_stats.assert_not_called()
    assert h.database.readLogs(h.item_id) == []


def test_history_detects_instance_specific_database_from_item(history_webif):
    h = history_webif
    h.item.conf.pop('database')
    h.item.conf['database@timescale'] = 'init'
    h.database._set_instance_name('timescale')
    h.database.insertLog(h.item_id, h.snapshot, duration=86400000, val=1, it='num')
    h.database.insertLog(h.item_id, h.snapshot + 86400000, duration=None, val=88, it='num')

    assert h.webif.update_history('2026-12-28')['results'][0]['status'] == 'updated'
    assert h.database.readLog(h.item_id, h.snapshot)[0][4] == 321


@pytest.mark.parametrize('selected', ['2026-12-28', '2026-03-29', '2026-10-25'])
def test_history_inserts_missing_local_snapshot_and_preserves_neighbours(history_webif, selected):
    h = history_webif
    end_day = datetime.fromisoformat(selected).date()
    snapshot = int(
        datetime(
            end_day.year, end_day.month, end_day.day, 23, 59, 59, tzinfo=h.webif.plugin.shtime.tzinfo()
        ).timestamp()
        * 1000
    )
    previous, following = snapshot - 172800000, snapshot + 86400000
    h.database.insertLog(h.item_id, previous, duration=following - previous, val=5, it='num', quality=2)
    h.database.insertLog(h.item_id, following, duration=None, val=88, it='num')

    assert h.webif.update_history(selected)['results'][0]['status'] == 'inserted'

    rows = sorted(h.database.readLogs(h.item_id))
    assert [row[0] for row in rows] == [previous, snapshot, following]
    assert [(row[2], row[4], row[7]) for row in rows] == [
        (snapshot - previous, 5, 2),
        (following - snapshot, 321, 0),
        (None, 88, 0),
    ]
    assert datetime.fromtimestamp(rows[1][0] / 1000, h.webif.plugin.shtime.tzinfo()).strftime('%H:%M:%S') == '23:59:59'
    assert h.webif.update_history(selected)['results'][0]['status'] == 'updated'
    assert len(h.database.readLogs(h.item_id)) == 3


@pytest.mark.parametrize('duration', [None, 86400000])
def test_history_rejects_latest_snapshot_even_if_closed(history_webif, duration):
    h = history_webif
    h.database.insertLog(h.item_id, h.snapshot, duration=duration, val=1, it='num')
    assert h.webif.update_history('2026-12-28')['results'][0]['reason'] == 'open-snapshot'
    assert h.database.readLog(h.item_id, h.snapshot)[0][4] == 1


@pytest.mark.parametrize('missing', ['previous', 'following', 'closed-previous'])
def test_history_does_not_insert_without_safe_neighbours(history_webif, missing):
    h = history_webif
    if missing != 'previous':
        h.database.insertLog(
            h.item_id,
            h.snapshot - 86400000,
            duration=None if missing == 'closed-previous' else 172800000,
            val=1,
            it='num',
        )
    if missing != 'following':
        h.database.insertLog(h.item_id, h.snapshot + 86400000, duration=None, val=88, it='num')
    before = h.database.readLogs(h.item_id)
    assert h.webif.update_history('2026-12-28')['results'][0]['reason'] == 'missing-neighbours'
    assert h.database.readLogs(h.item_id) == before


def test_history_ambiguous_snapshots_are_not_modified(history_webif):
    h = history_webif
    for offset in (0, 500, 86400000):
        h.database.insertLog(h.item_id, h.snapshot + offset, duration=86400000, val=1, it='num')
    before = h.database.readLogs(h.item_id)
    assert h.webif.update_history('2026-12-28')['results'][0]['reason'] == 'multiple-snapshots'
    assert h.database.readLogs(h.item_id) == before


@pytest.mark.parametrize('stats', [None, {'calendarDate': '2026-12-29', 'totalSteps': 999}])
def test_history_failed_garmin_request_preserves_database(history_webif, stats):
    h = history_webif
    h.webif.plugin.get_stats.return_value = stats
    h.database.insertLog(h.item_id, h.snapshot, duration=86400000, val=1, it='num')
    with pytest.raises(cherrypy.HTTPError) as exc:
        h.webif.update_history('2026-12-28')
    assert exc.value.status == 502
    assert h.database.readLog(h.item_id, h.snapshot)[0][4] == 1


@pytest.mark.parametrize('value', [None, True, float('nan'), '321', -1])
def test_history_missing_values_do_not_overwrite_existing_data(history_webif, value):
    h = history_webif
    h.webif.plugin.get_stats.return_value = {'totalSteps': value}
    h.database.insertLog(h.item_id, h.snapshot, duration=86400000, val=1, it='num')
    h.database.insertLog(h.item_id, h.snapshot + 86400000, duration=None, val=88, it='num')
    assert h.webif.update_history('2026-12-28')['results'][0]['reason'] == 'missing-value'
    assert h.database.readLog(h.item_id, h.snapshot)[0][4] == 1


@pytest.mark.parametrize(('problem', 'reason'), [('disabled', 'wrong-database'), ('missing', 'missing-item')])
def test_history_skips_disabled_or_missing_database_items(history_webif, problem, reason):
    h = history_webif
    if problem == 'disabled':
        h.item.conf['database'] = 'no'
    else:
        h.database.deleteItem(h.item_id)

    result = h.webif.update_history('2026-12-28')

    assert result['results'] == [{'item': h.item.property.path, 'status': 'skipped', 'reason': reason}]
    assert h.database.readLogs(h.item_id) == []


def test_history_insert_failure_rolls_back_shortened_predecessor(history_webif):
    h = history_webif
    previous, following = h.snapshot - 86400000, h.snapshot + 86400000
    h.database.insertLog(h.item_id, previous, duration=172800000, val=1, it='num')
    h.database.insertLog(h.item_id, following, duration=None, val=88, it='num')
    with h.database.db().transaction() as cur:
        h.database.db().execute(
            'CREATE TRIGGER fail_insert BEFORE INSERT ON log BEGIN SELECT RAISE(ABORT, "test failure"); END', cur=cur
        )
    with pytest.raises(sqlite3.IntegrityError, match='test failure'):
        h.webif.update_history('2026-12-28')
    assert h.database.readLog(h.item_id, previous)[0][2] == 172800000
    assert len(h.database.readLogs(h.item_id)) == 2


def test_history_failure_rolls_back_earlier_item_updates(history_webif):
    h = history_webif
    second = MockSmartHome().items.create_item(
        'garmin_test_second_history',
        {'type': 'num', 'garmin_history': 'total_steps', 'database': 'init'},
        persist=False,
    )
    second.add_method_trigger(h.database.update_item)
    h.webif.plugin.parse_item(second)
    with h.database.db().transaction() as cur:
        second_id = h.database.insertItem(second.property.path, cur=cur)
    h.database.insertLog(h.item_id, h.snapshot, duration=86400000, val=1, it='num')
    h.database.insertLog(h.item_id, h.snapshot + 86400000, duration=None, val=88, it='num')
    h.database.insertLog(second_id, h.snapshot - 86400000, duration=172800000, val=2, it='num')
    h.database.insertLog(second_id, h.snapshot + 86400000, duration=None, val=88, it='num')
    with h.database.db().transaction() as cur:
        h.database.db().execute(
            f'CREATE TRIGGER fail_second BEFORE INSERT ON log WHEN NEW.item_id = {second_id} '
            'BEGIN SELECT RAISE(ABORT, "test failure"); END',
            cur=cur,
        )

    with pytest.raises(sqlite3.IntegrityError, match='test failure'):
        h.webif.update_history('2026-12-28')

    assert h.database.readLog(h.item_id, h.snapshot)[0][4] == 1
    assert h.database.readLog(second_id, h.snapshot - 86400000)[0][2] == 172800000
    assert len(h.database.readLogs(second_id)) == 2


@pytest.mark.parametrize(
    ('method', 'headers', 'date', 'status'),
    [
        ('GET', {}, '2026-12-28', 405),
        ('POST', {}, '2026-12-28', 403),
        ('POST', {'X-Garmin-History': '1'}, 'invalid', 400),
        ('POST', {'X-Garmin-History': '1'}, '2026-12-30', 400),
    ],
)
def test_history_rejects_invalid_requests_before_garmin(history_webif, monkeypatch, method, headers, date, status):
    monkeypatch.setattr(cherrypy.request, 'method', method)
    monkeypatch.setattr(cherrypy.request, 'headers', headers)
    with pytest.raises(cherrypy.HTTPError) as exc:
        history_webif.webif.update_history(date)
    assert exc.value.status == status
    history_webif.webif.plugin.get_stats.assert_not_called()
