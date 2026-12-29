import json
import logging
import shutil
import subprocess
from datetime import datetime, timezone
from inspect import signature
from threading import RLock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cherrypy
import pytest
from garminconnect import GarminConnectAuthenticationError
from jinja2 import DictLoader, Environment, FileSystemLoader
from ruamel.yaml import YAML

from lib.model.smartplugin import Modules, SmartPlugin
from lib.shtime import Shtime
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
        GarminConnect, MockSmartHome(), {'email': 'test', 'password': 'test', 'is_cn': False, 'cycle': 3600}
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
    metadata = YAML(typ='safe').load((TEMPLATES.parents[1] / 'plugin.yaml').read_text(encoding='utf-8'))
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
        metadata=SimpleNamespace(plugin_functions=metadata['plugin_functions']),
    )
    base = (
        '{% block scripts %}{% endblock %}{% block styles %}{% endblock %}{% block headtable %}{% endblock %}'
        '{{ tabcount }}|{{ tab1title }}|{{ tab2title }}|{{ tab3title }}|{{ tab4title }}|{{ tab5title }}|{{ tab6title }}'
        '<section id="overview">{% block bodytab1 %}{% endblock %}</section>'
        '{% block bodytab2 %}{% endblock %}'
        '<section id="lifetime">{% block bodytab3 %}{% endblock %}</section>'
        '{% block bodytab4 %}{% endblock %}{% block bodytab5 %}{% endblock %}{% block bodytab6 %}{% endblock %}'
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
    assert '6|Tagesüberblick|Aktivitäten|Aktivitäten gesamt|Items|Plugin-API|Rohdaten' in html
    overview = html.split('<section id="overview">', 1)[1].split('</section>', 1)[0]
    lifetime = html.split('<section id="lifetime">', 1)[1].split('</section>', 1)[0]
    assert 'id="lifetime-activity-body"' not in overview
    assert 'id="lifetime-activity-body"' in lifetime
    assert '<template id="lifetime-activity-template">' in lifetime
    assert '<span class="activity-name">Aktivität</span>' in lifetime
    assert '0 km 20 m' in overview
    assert 'data-bs-target="#bodytab_4"' in html
    assert '1380s' in html
    assert 'detailsUrl.searchParams.set' in html
    assert '2026-12-28' in html
    assert html.count('class="garmin-datepicker"') == 2
    assert 'id="update-history"' not in html
    assert '<output id="garmin-page-loading"' in html
    assert 'id="garmin-page-loading" role="status"' not in html
    assert '<output id="items-status"' in html
    assert 'id="items-status" role="status"' not in html
    assert '<output id="heart-rate-status"' in html
    assert 'id="heart-rate-status" role="status"' not in html
    assert '<output id="activities-content"' in html
    assert 'id="activities-content" role="status"' not in html
    assert '<output id="lifetime-status"' in html
    assert 'id="lifetime-distance"' in html
    assert 'id="lifetime-calories"' in html
    assert 'id="lifetime-steps"' in html
    assert 'id="lifetime-active-days"' in html
    assert 'id="lifetime-activity-body"' in html
    assert "new URL('get_lifetime_activity_stats', window.location.href)" in html
    assert "new URL('get_lifetime_totals', window.location.href)" in html
    assert "sh.plugins.return_plugin('PLUGIN_CONFIG')" in html
    assert "plugin.get_activities('2026-12-29')" in html
    for name in ('get_stats', 'get_heart_rates', 'get_activities'):
        parameters = metadata['plugin_functions'][name]['parameters']
        parameter = next(iter(parameters))
        assert parameter in signature(getattr(GarminConnect, name)).parameters
        assert f'{name}(date_str: str)' in html
        assert {'de', 'en', 'fr'} <= metadata['plugin_functions'][name]['description'].keys()
        assert {'de', 'en', 'fr'} <= parameters[parameter]['description'].keys()
        for description in parameters[parameter]['description'].values():
            assert 'yyyy-mm-dd' in description
            assert 'yyyy-mm-ddd' not in description
    assert '<th scope="row" class="py-1 text-left" style="width: 50%"><strong>E-Mail</strong></th>' in html
    assert '<th scope="row" class="py-1 text-left" style="font-weight: bold;">Schritte</th>' in html
    for chart in ('activity-time', 'energy', 'activity-comparison', 'steps', 'stress', 'body_battery'):
        assert f'id="{chart}-chart"' in html
        assert f'<output id="{chart}-status" class="d-block mb-2">' in html
        assert overview.index('id="overview-charts"') < overview.index(f'id="{chart}-chart"')

    plugin.get_stats.return_value = None
    html = webif.index(day='28', month='12', year='2026')
    assert '<th scope="row" class="py-1"><span class="sr-only">Keine Daten verfügbar</span></th>' in html


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js not installed')
@pytest.mark.parametrize(
    ('locale', 'expected'),
    [
        ('de', ['Minuten: 36,85', 'Minuten: 0', 'Minuten: 1.234,57']),
        ('en', ['Minuten: 36.85', 'Minuten: 0', 'Minuten: 1,234.57']),
    ],
)
def test_bar_chart_tooltips_round_without_changing_data(locale, expected):
    source = (TEMPLATES / 'index.html').read_text(encoding='utf-8')
    render_chart = (
        'function renderChart('
        + source.split('    function renderChart(', 1)[1].split('    const activitySeconds =', 1)[0]
    )
    script = (
        f'const numberLocale = {json.dumps(locale)}; const noData = "No data";'
        'const charts = []; const document = {getElementById: () => ({getContext: () => ({})})};'
        'class Chart { constructor(context, config) { charts.push(config); } }'
        + render_chart
        + """
        renderChart('activity', 'bar', ['a', 'b', 'c'], [36.84951578776042, 0, 1234.56789], 'Minuten');
        renderChart('stress', 'line', ['a'], [17.23456789], 'Stress');
        const chart = charts[0];
        const labels = chart.data.datasets[0].data.map((_, index) =>
            chart.options.tooltips.callbacks.label({datasetIndex: 0, index}, chart.data));
        console.log(JSON.stringify({labels, values: chart.data.datasets[0].data, line: charts[1].options.tooltips}));
        """
    )
    result = subprocess.run(['node', '-e', script], capture_output=True, encoding='utf-8', check=True)
    parsed = json.loads(result.stdout)

    assert parsed['labels'] == expected
    assert parsed['values'] == [36.84951578776042, 0, 1234.56789]
    assert parsed['line'] == {}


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


@pytest.mark.parametrize('totals', [{'totalDistance': 0, 'totalCalories': 456, 'totalSteps': 789}, {}])
def test_lifetime_endpoint_returns_available_values(totals):
    webif = object.__new__(WebInterface)
    webif.plugin = SimpleNamespace(_get_lifetime_totals=Mock(return_value=totals))

    assert webif.get_lifetime_totals() == totals
    assert cherrypy.response.headers['Cache-Control'] == 'no-store'


def test_lifetime_endpoint_reports_request_failure():
    webif = object.__new__(WebInterface)
    webif.plugin = SimpleNamespace(_get_lifetime_totals=Mock(return_value=None))

    with pytest.raises(cherrypy.HTTPError) as exc:
        webif.get_lifetime_totals()
    assert exc.value.status == 502


def test_lifetime_activity_endpoint_returns_grouped_data():
    stats = {'running': {'distance': {'sum': 100, 'avg': 10}}}
    webif = object.__new__(WebInterface)
    webif.plugin = SimpleNamespace(_get_lifetime_activity_stats=Mock(return_value=stats))

    assert webif.get_lifetime_activity_stats() == stats
    webif.plugin._get_lifetime_activity_stats.assert_called_once_with(grouped=True)
    assert cherrypy.response.headers['Cache-Control'] == 'no-store'

    webif.plugin._get_lifetime_activity_stats.return_value = None
    with pytest.raises(cherrypy.HTTPError) as exc:
        webif.get_lifetime_activity_stats()
    assert exc.value.status == 502
