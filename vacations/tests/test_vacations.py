import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytz
import requests
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader

from plugins.vacations import Vacation, Vacations
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.base import make_plugin_instance
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestVacationsContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Vacations
    PLUGIN_INIT_PARAMS = {'cycle': 21600}

    def setUp(self):
        def get(url, timeout):
            payload = {'data': {'availableYears': [2027]}} if url.endswith('/status') else []
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

        api = patch('requests.get', side_effect=get)
        api.start()
        self.addCleanup(api.stop)
        super().setUp()


@pytest.mark.parametrize(
    ('message', 'expected'),
    [('', 'HTTPError'), ('429 Client Error: Too Many Requests', '429 Client Error: Too Many Requests')],
)
def test_api_error_reports_only_available_details(monkeypatch, caplog, message, expected):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin._vacation_list = {'BY': ['existing']}

    def fail(*args, **kwargs):
        raise requests.HTTPError(message)

    monkeypatch.setattr(requests, 'get', fail)

    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        plugin._update_vacations()

    assert len(caplog.records) == 1
    assert expected in caplog.records[0].getMessage()
    assert plugin._vacation_list == {'BY': ['existing']}


def test_empty_exception_still_reports_error_type(monkeypatch, caplog):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')

    def fail(*args, **kwargs):
        raise ValueError()

    monkeypatch.setattr(requests, 'get', fail)
    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        plugin._update_vacations()

    assert caplog.records[0].getMessage().endswith('ValueError')


def test_missing_time_service_prevents_initialization(monkeypatch, capfd):
    smarthome = MockSmartHome()
    monkeypatch.setattr('plugins.vacations.Shtime.get_instance', lambda: None)
    plugin = make_plugin_instance(Vacations, smarthome, {'cycle': 21600})

    assert plugin._init_complete is False
    captured = capfd.readouterr()
    assert 'time service is unavailable' in captured.out + captured.err


@pytest.mark.parametrize(
    ('location', 'expected'),
    [
        (None, 'No location configured'),
        ({'province': 'BY'}, 'country "None" not supported'),
        ({'country': 'DE'}, 'No province configured'),
        ({'country': 'DE', 'province': 'XX'}, 'Province XX is not available'),
    ],
)
def test_missing_or_invalid_location_reports_error(caplog, location, expected):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin.shtime = SimpleNamespace(config={'location': location})
    plugin._province_codes = ['BY']

    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        assert plugin.get_vacation() is None

    assert expected in caplog.text


def test_missing_holiday_config_reports_error(caplog):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin.shtime = SimpleNamespace(config=None)

    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        assert plugin.get_vacation() is None

    assert 'No location configured' in caplog.text


@pytest.mark.parametrize('modules', [None, SimpleNamespace(get_module=lambda name: None)])
def test_webinterface_handles_missing_http_module(monkeypatch, caplog, modules):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    monkeypatch.setattr('plugins.vacations.Modules.get_instance', lambda: modules)

    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        assert plugin.init_webinterface() is False

    assert 'Not initializing the web interface' in caplog.text


def test_webinterface_does_not_hide_unexpected_module_errors(monkeypatch):
    plugin = Vacations.__new__(Vacations)

    def fail(name):
        raise RuntimeError('module lookup failed')

    monkeypatch.setattr('plugins.vacations.Modules.get_instance', lambda: SimpleNamespace(get_module=fail))

    with pytest.raises(RuntimeError, match='module lookup failed'):
        plugin.init_webinterface()


def test_api_fetches_available_years_and_preserves_calendar_dates(monkeypatch):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin._province_codes = ['BY']
    plugin._vacation_list = {}
    plugin.shtime = SimpleNamespace(datetime_transform=lambda value: value)
    responses = {
        'https://schulferien-api.de/status': {'data': {'availableYears': [2027, 2029]}},
        'https://schulferien-api.de/api/v2/2027': [
            {
                'start': '2027-03-22T00:00Z',
                'end': '2027-04-02T23:59Z',
                'year': 2027,
                'stateCode': 'BY',
                'name': 'osterferien',
                'slug': 'osterferien-2027-BY',
            }
        ],
        'https://schulferien-api.de/api/v2/2029': [],
    }
    requested_urls = []

    def get(url, timeout):
        requested_urls.append((url, timeout))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: responses[url])

    monkeypatch.setattr(requests, 'get', get)

    plugin._update_vacations()

    assert requested_urls == [(url, 5) for url in responses]
    vacation = plugin._vacation_list['BY'][0]
    assert isinstance(vacation, Vacation)
    assert vacation.province_code == 'BY'
    assert vacation.name == vacation.short_name == 'osterferien'
    assert vacation.full_name == 'Osterferien Bayern 2027'
    berlin = pytz.timezone('Europe/Berlin')
    assert vacation.start == berlin.localize(datetime(2027, 3, 22))
    assert vacation.end == berlin.localize(datetime(2027, 4, 2, 23, 59, 59))
    assert plugin.get_vacation(berlin.localize(datetime(2027, 3, 22)), 'BY') is vacation
    assert plugin.get_vacation_name(berlin.localize(datetime(2027, 3, 22)), 'BY') == 'Osterferien'
    assert plugin.get_vacation(berlin.localize(datetime(2027, 4, 2, 23, 59, 59)), 'BY') is vacation
    assert plugin.get_vacation(berlin.localize(datetime(2027, 4, 3)), 'BY') is None


@pytest.mark.parametrize(
    ('province_code', 'province_name'),
    [
        ('BW', 'Baden-Württemberg'),
        ('SL', 'Saarland'),
        ('SN', 'Sachsen'),
        ('ST', 'Sachsen-Anhalt'),
        ('SH', 'Schleswig-Holstein'),
        ('TH', 'Thüringen'),
    ],
)
def test_vacation_full_name_uses_the_matching_province(province_code, province_name):
    vacation = Vacation(datetime(2027, 3, 22), datetime(2027, 4, 2), 2027, province_code, 'osterferien', 'slug')

    assert vacation.short_name == 'osterferien'
    assert vacation.full_name == f'Osterferien {province_name} 2027'


def test_vacation_full_name_preserves_internal_capitalization():
    vacation = Vacation(datetime(2027, 3, 22), datetime(2027, 4, 2), 2027, 'BY', 'osterFerien', 'slug')

    assert vacation.full_name == 'OsterFerien Bayern 2027'


def test_failed_year_fetch_preserves_existing_vacations(monkeypatch, caplog):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin._vacation_list = {'BY': ['existing']}

    def get(url, timeout):
        if url.endswith('/status'):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'data': {'availableYears': [2027]}})
        raise requests.Timeout('year request timed out')

    monkeypatch.setattr(requests, 'get', get)
    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        plugin._update_vacations()

    assert plugin._vacation_list == {'BY': ['existing']}
    assert 'year request timed out' in caplog.text


def test_invalid_available_years_preserve_existing_vacations(monkeypatch, caplog):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin._vacation_list = {'BY': ['existing']}
    monkeypatch.setattr(
        requests,
        'get',
        lambda *args, **kwargs: SimpleNamespace(
            raise_for_status=lambda: None, json=lambda: {'data': {'availableYears': []}}
        ),
    )

    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        plugin._update_vacations()

    assert plugin._vacation_list == {'BY': ['existing']}
    assert 'invalid list of available years' in caplog.text


@pytest.mark.parametrize(('configured_province', 'active_province'), [('BY', 'BY'), ('XX', 'BW')])
@pytest.mark.parametrize(
    ('today', 'current_year'),
    [
        (datetime(2027, 3, 21).date(), None),
        (datetime(2027, 3, 22).date(), '2027'),
        (datetime(2027, 4, 2).date(), '2027'),
        (datetime(2027, 4, 3).date(), None),
        (datetime(2028, 3, 25).date(), '2028'),
    ],
)
def test_webif_province_tabs_target_their_panels(configured_province, active_province, today, current_year):
    template_dir = Path(__file__).resolve().parents[1] / 'webif' / 'templates'
    environment = Environment(loader=FileSystemLoader(str(template_dir)), autoescape=True)
    template = environment.get_template('index.html')
    plugin = SimpleNamespace(
        shtime=SimpleNamespace(config={'location': {'province': configured_province}}, today=lambda: today),
        get_province_codes=lambda: ['BW', 'BY'],
        get_vacation_list=lambda: {
            'BW': [Vacation(datetime(2028, 3, 20), datetime(2028, 4, 1), 2028, 'BW', 'osterferien', 'ostern')],
            'BY': [
                Vacation(datetime(2027, 3, 22), datetime(2027, 4, 2), 2027, 'BY', 'osterferien', 'osterferien'),
                Vacation(datetime(2026, 3, 30), datetime(2026, 4, 10), 2026, 'BY', 'osterferien', 'ostern'),
            ],
        },
    )
    context = template.new_context({'p': plugin, '_': lambda text: text})
    rendered = ''.join(template.blocks['bodytab1'](context))
    html = BeautifulSoup(rendered, 'html.parser')

    for province in ('BW', 'BY'):
        tab = html.select_one(f'#{province}-tab')
        panel = html.select_one(f'#{province}')
        assert tab is not None
        assert panel is not None
        assert tab['data-bs-toggle'] == 'tab'
        assert tab['data-bs-target'] == f'#{province}'
        assert ('active' in tab['class']) == (province == active_province)
        assert ('active' in panel['class']) == (province == active_province)

    assert 'BY (BY)' in html.get_text()
    name_cell = html.select_one('#BY tbody tr td')
    assert name_cell is not None
    assert name_cell.get_text(strip=True) == 'Osterferien Bayern 2027'
    assert html.select_one('#vacation-year-filter option[value=""]') is not None
    assert [row.get('data-year') for row in html.select('#myTabContent tbody tr')] == ['2028', '2027', '2026']
    assert [row.get('data-year') for row in html.select('#myTabContent tbody tr.table-success')] == (
        [current_year] if current_year else []
    )
