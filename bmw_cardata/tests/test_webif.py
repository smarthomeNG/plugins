import json
from datetime import datetime, timedelta, timezone
from html import unescape
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from wsgiref.util import setup_testing_defaults

import cherrypy
import pytest
from jinja2 import Environment, FileSystemLoader

from lib import shyaml, translation
from lib.item.item import Item
from plugins.bmw_cardata import BmwCarData, CarDataError
from plugins.bmw_cardata.webif import WebInterface
from tests.mock.core import MockSmartHome
from tests.plugin_contract._mockitem import MockItem
from tests.plugin_contract.base import make_plugin_instance


@pytest.fixture
def plugin():
    return make_plugin_instance(BmwCarData, MockSmartHome(), {'client_id': 'test-client', 'vin': 'WBA12345678901234'})


@pytest.fixture
def webif(plugin):
    webif = WebInterface.__new__(WebInterface)
    plugin._plgtype = 'interface'
    webif.plugin = plugin
    root = Path(__file__).resolve().parents[3]
    webif.tplenv = Environment(
        loader=FileSystemLoader(
            [
                root / 'plugins' / 'bmw_cardata' / 'webif' / 'templates',
                root / 'modules' / 'http' / 'webif' / 'gtemplates',
            ]
        ),
        autoescape=lambda name: name == 'index.html',
    )
    webif.tplenv.globals.update(_=lambda text: text, isfile=lambda path: False, dark_mode_default=False)
    return webif


def test_authorization_is_visible_only_while_pending(plugin, webif):
    device = {
        'verification_uri': 'https://customer.bmwgroup.com/authorize',
        'user_code': 'ABCD',
        'device_code': 'secret-device-code',
        'expires_in': 300,
        'interval': 5,
    }
    tokens = {
        'id_token': 'secret-id-token',
        'refresh_token': 'secret-refresh-token',
        'gcid': 'account',
        'expires_in': 3600,
    }
    responses = iter([(200, device), (200, tokens)])

    def post(url, data):
        if 'device_code' in data:
            status = json.loads(webif.get_data_html())
            assert status == {
                'state': 'authorization_pending',
                'verification_uri': device['verification_uri'],
                'user_code': device['user_code'],
                'items': [],
            }
        return next(responses)

    with (
        patch.object(plugin, '_post', side_effect=post),
        patch.object(plugin._stop_event, 'wait', return_value=False),
        patch.object(plugin, '_save_tokens'),
    ):
        plugin._authorize()
    assert json.loads(webif.get_data_html()) == {
        'state': 'starting',
        'verification_uri': '',
        'user_code': '',
        'items': [],
    }
    assert cherrypy.response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize(
    'url',
    [
        'https://bmwgroup.com.example.com/authorize',
        'http://customer.bmwgroup.com/authorize',
        'https://user@customer.bmwgroup.com/authorize',
        'javascript:alert(1)',
    ],
)
def test_invalid_authorization_url_is_not_shown(plugin, webif, url):
    device = {'verification_uri': url, 'user_code': 'ABCD', 'device_code': 'device', 'expires_in': 300}
    with patch.object(plugin, '_post', return_value=(200, device)):
        with pytest.raises(CarDataError, match='invalid authorization URL'):
            plugin._authorize()
    assert json.loads(webif.get_data_html())['user_code'] == ''


def test_authorization_failure_and_stop_clear_code(plugin):
    device = {
        'verification_uri': 'https://customer.bmwgroup.com/authorize',
        'user_code': 'ABCD',
        'device_code': 'device',
        'expires_in': 300,
    }
    with (
        patch.object(plugin, '_post', side_effect=[(200, device), (400, {'error': 'access_denied'})]),
        patch.object(plugin._stop_event, 'wait', return_value=False),
    ):
        with pytest.raises(CarDataError, match='authorization failed'):
            plugin._authorize()
    assert plugin.get_web_status()['user_code'] == ''
    plugin._set_web_status('authorization_pending', device['verification_uri'], device['user_code'])
    plugin.stop()
    plugin._set_web_status('authorization_pending', device['verification_uri'], device['user_code'])
    assert plugin.get_web_status() == {'state': 'stopped', 'verification_uri': '', 'user_code': ''}


def test_index_renders_with_status_and_setup_instructions(webif):
    html = webif.index()
    assert 'bmw-status' in html
    assert 'bmw-authorization' in html
    assert 'bmw-link' in html
    assert 'bmw-items-table' in html
    assert 'bmw-no-items' in html
    assert 'id="bmw-loading" role="status"' in html
    assert 'id="bmw-refresh-items"' in html
    assert 'id="bmw-items-error"' in html
    assert 'bodytab_2' in html
    assert 'bmw-description-modal' not in html
    assert '<th>Item-Typ</th>' in html
    assert '<th>Beschreibung</th>' in html
    assert cherrypy.response.headers['Cache-Control'] == 'no-store'


def test_header_displays_vehicle_and_registered_item_count(plugin, webif):
    plugin.parse_item(MockItem('bmw.door', {'bmw_cardata': 'vehicle.door'}))
    html = webif.index()

    assert '<td class="py-1" id="bmw-header-status">-</td>' in html
    assert '<td class="py-1" id="bmw-header-item-count">1</td>' in html
    assert 'WBA12345678901234' in html
    assert 'MQTT (TLS)' in html
    assert 'test-client' not in html


@pytest.mark.parametrize(
    ('language', 'url'),
    [
        ('de', 'https://www.bmw.de/de-de/mybmw/public/cardata-telematic-catalogue/'),
        ('en', 'https://www.bmw.co.uk/en-gb/mybmw/public/cardata-telematic-catalogue/'),
        ('fr', 'https://www.bmw.fr/fr-fr/mybmw/public/cardata-telematic-catalogue/'),
        ('it', 'https://www.bmw.de/de-de/mybmw/public/cardata-telematic-catalogue/'),
    ],
)
def test_index_links_to_localized_bmw_catalogue(plugin, webif, language, url):
    plugin.get_sh().set_defaultlanguage(language)
    html = webif.index()
    assert f'href="{url}"' in html
    assert 'target="_blank" rel="noopener noreferrer">BMW CarData Katalog öffnen</a>' in html


def test_webif_shows_registered_items_and_stream_updates(plugin, webif):
    door = MockItem(
        'bmw.door',
        {
            'bmw_cardata': 'vehicle.door',
            'bmw_cardata_description_de': 'Tuerstatus',
            'bmw_cardata_description_en': 'Door status',
        },
    )
    battery = MockItem('bmw.battery', {'bmw_cardata': 'vehicle.battery'})
    plugin.parse_item(door)
    plugin.parse_item(battery)
    updated = datetime(2026, 12, 20, 17, 38, 15, 123456, tzinfo=timezone(timedelta(hours=1)))
    with patch.object(battery, 'last_update', return_value=updated):
        items = json.loads(webif.get_data_html())['items']
    assert [(item['path'], item['descriptor'], item['value']) for item in items] == [
        ('bmw.battery', 'vehicle.battery', None),
        ('bmw.door', 'vehicle.door', None),
    ]
    assert items[0]['last_update'] == '20.12.2026 17:38:15'
    assert items[0]['description'] == ''
    assert items[1]['description'] == 'Tuerstatus'
    plugin.get_sh().set_defaultlanguage('en')
    assert json.loads(webif.get_data_html())['items'][1]['description'] == 'Door status'
    plugin.get_sh().set_defaultlanguage('fr')
    assert json.loads(webif.get_data_html())['items'][1]['description'] == ''

    plugin.alive = True
    message = SimpleNamespace(
        payload=json.dumps(
            {'vin': 'WBA12345678901234', 'data': {'vehicle.battery': {'value': 0}, 'vehicle.door': {'value': '<open>'}}}
        ).encode()
    )
    plugin._on_message(None, None, message)
    items = json.loads(webif.get_data_html())['items']
    assert [item['value'] for item in items] == ['0', '<open>']
    plugin.alive = False
    plugin.remove_item(door)
    assert [item['path'] for item in json.loads(webif.get_data_html())['items']] == ['bmw.battery']


@pytest.mark.parametrize('item_type', ['bool', 'num', 'str', 'foo'])
def test_webif_reports_actual_item_type(plugin, webif, item_type):
    sh = plugin.get_sh()
    item = Item(sh, sh, 'bmw.typed', {'type': item_type, 'bmw_cardata': 'vehicle.typed'})
    plugin.parse_item(item)

    assert json.loads(webif.get_data_html())['items'][0]['type'] == item_type


@pytest.mark.parametrize(
    ('language', 'door_description', 'pressure_description'),
    [
        ('de', 'Vordere Fahrertuer. BMW-Werte: true = offen, false = geschlossen.', 'nicht als Zahl speicherbar'),
        ('en', 'Front driver door. BMW values: true = open, false = closed.', 'cannot be stored as a number'),
        (
            'fr',
            'Porte avant conducteur. Valeurs BMW : true = ouverte, false = fermée.',
            'ne peut pas être stocké comme nombre',
        ),
    ],
)
def test_webif_shows_struct_value_descriptions(plugin, webif, language, door_description, pressure_description):
    metadata = shyaml.yaml_load(str(Path(__file__).parents[1] / 'plugin.yaml'), ordered=True)
    vehicle = metadata['item_structs']['vehicle']
    plugin.parse_item(MockItem('bmw.door', vehicle['doors']['front_driver']))
    plugin.parse_item(MockItem('bmw.pressure', vehicle['tire_pressure']['front_left']))
    plugin.get_sh().set_defaultlanguage(language)

    items = json.loads(webif.get_data_html())['items']

    assert items[0]['description'] == door_description
    assert pressure_description in items[1]['description']
    assert '0-1000 kPa' in items[1]['description']
    assert '-NA-' in items[1]['description']


def test_webif_shows_received_door_value_and_description(plugin, webif):
    metadata = shyaml.yaml_load(str(Path(__file__).parents[1] / 'plugin.yaml'), ordered=True)
    door = metadata['item_structs']['vehicle']['doors']['rear_passenger']
    plugin.parse_item(MockItem('bmw.doors.rear_passenger', door))
    plugin.get_sh().set_defaultlanguage('de')
    plugin.alive = True
    message = SimpleNamespace(
        payload=json.dumps({'vin': 'WBA12345678901234', 'data': {door['bmw_cardata']: {'value': False}}}).encode()
    )

    plugin._on_message(None, None, message)

    item = json.loads(webif.get_data_html())['items'][0]
    assert item['value'] == 'False'
    assert 'false = geschlossen' in item['description']


def test_webif_renders_french_interface_translations(webif):
    root = Path(__file__).resolve().parents[3]
    with (
        patch.object(translation, '_base_dir', str(root)),
        patch.object(translation, '_translations', {}),
        patch.object(translation, '_translation_files', {}),
        patch.object(translation, '_default_language', 'fr'),
        patch.object(translation, '_fallback_language_order', []),
    ):
        translation.load_translations(
            'plugin', from_dir=str(Path('plugins') / 'bmw_cardata'), translation_id='bmw_cardata_test'
        )
        webif.tplenv.globals['_'] = lambda text: translation.translate(text, plugin_translations='bmw_cardata_test')
        html = webif.index()
        assert translation.translate('Verbunden', plugin_translations='bmw_cardata_test') == 'Connecté'

    assert 'Connexion BMW CarData' in html
    assert '<th>Descripteur</th>' in html
    assert "<th>Type d'item</th>" in unescape(html)
    assert '<th>Valeur</th>' in html
    assert 'Ouvrir le catalogue BMW CarData' in html
    assert 'Items enregistrés' in html
    assert 'Véhicule (VIN)' in html
    assert 'Actualiser les items' in html
    assert 'Chargement des items...' in html


def test_webif_registers_with_http_module(plugin):
    root = Path(__file__).resolve().parents[3]
    http = MagicMock()
    http.gtemplates_dir = str(root / 'modules' / 'http' / 'webif' / 'gtemplates')
    modules = MagicMock()
    modules.get_module.side_effect = lambda name: http if name == 'http' else None
    with patch('lib.model.smartplugin.Modules.get_instance', return_value=modules):
        assert plugin.init_webinterface(WebInterface)
    registered = http.register_webif.call_args.args[0]
    assert isinstance(registered, WebInterface)
    assert registered.plugin is plugin
    assert registered.is_staticfile('static/img/plugin_logo.svg')
    registered.tplenv.globals['_'] = lambda text: text
    plugin._plgtype = 'interface'
    assert 'src="static/img/plugin_logo.svg"' in registered.index()


@pytest.mark.parametrize('path', ['/', '/get_data.html'])
def test_webif_responses_through_cherrypy(webif, path):
    webif.plugin._set_web_status('authorization_pending', 'https://customer.bmwgroup.com/authorize', 'ABCD')
    app = cherrypy.Application(webif, script_name='', config={'/': {'tools.staticdir.root': str(Path.cwd())}})
    environ = {}
    setup_testing_defaults(environ)
    environ.update(PATH_INFO=path, REQUEST_METHOD='GET', **{'wsgi.input': BytesIO()})
    result = {}

    def start_response(status, headers, exc_info=None):
        result['status'] = status
        result['headers'] = dict(headers)

    response = app(environ, start_response)
    try:
        body = b''.join(response)
    finally:
        response.close()
    assert result['status'].startswith('200 '), body.decode('utf-8', errors='replace')
    if path == '/get_data.html':
        assert json.loads(body) == {
            'state': 'authorization_pending',
            'verification_uri': 'https://customer.bmwgroup.com/authorize',
            'user_code': 'ABCD',
            'items': [],
        }
        assert result['headers']['Content-Type'] == 'application/json'
        assert result['headers']['Cache-Control'] == 'no-store'
    else:
        assert b'bmw-status' in body
