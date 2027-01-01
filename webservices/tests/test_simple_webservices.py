import io
import json
import logging
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import cherrypy
import pytest

import lib.item.item
import lib.item.items
import lib.logic
import lib.scheduler
import lib.shtime
from lib.item.item import Item
from lib.item.items import Items
from lib.plugin import Plugins
from plugins.webservices import RESTWebServicesInterface, SimpleWebServiceInterface, WebServices
from tests.common import register_shng_log_levels
from tests.mock.core import MockSmartHome


@pytest.fixture
def service(monkeypatch):
    register_shng_log_levels()
    for module, name in (
        (lib.item.item, '_items_instance'),
        (lib.item.item, 'items_count'),
        (lib.item.items, '_items_instance'),
        (lib.logic, '_logics_instance'),
        (lib.scheduler, '_scheduler_instance'),
        (lib.shtime, '_shtime_instance'),
    ):
        monkeypatch.setattr(module, name, getattr(module, name))
    for name in (
        '_Items__items',
        '_Items__item_dict',
        '_children',
        'plugin_attributes',
        'plugin_attribute_prefixes',
        'plugin_prefixes_tuple',
    ):
        monkeypatch.setattr(Items, name, getattr(Items, name))

    monkeypatch.setattr(lib.item.item, '_items_instance', None)
    monkeypatch.setattr(MockSmartHome, 'with_modules_from', lambda self, conf: None)
    monkeypatch.setattr(MockSmartHome, 'with_plugins_from', lambda self, conf: None)
    monkeypatch.setattr(Plugins, 'get_instance', staticmethod(lambda: SimpleNamespace(return_plugins=lambda: [])))
    sh = MockSmartHome()
    plugin = object.__new__(WebServices)
    plugin.items = sh.items
    plugin._sh = sh
    plugin._mode = 'all'
    plugin._readonly = False
    plugin._set_shortname('webservices')
    plugin.mod_http = SimpleNamespace(
        get_local_ip_address=lambda: '0.0.0.0', get_local_port=lambda: 8383, get_local_servicesport=lambda: 8384
    )
    interface = SimpleWebServiceInterface('', plugin)
    return sh, plugin, interface, cherrypy.Application(interface, script_name='')


def add_item(sh, path, item_type, value, **attributes):
    item = Item(sh, sh.items, path, {'type': item_type, 'value': value, **attributes})
    sh.items.add_item(path, item)
    return item


def request(app, path='/items', method='GET', json_body=None, expected_status='200', client='127.0.0.1', **params):
    environ = {}
    setup_testing_defaults(environ)
    body = json.dumps(json_body).encode() if json_body is not None else b''
    environ.update(
        PATH_INFO=path,
        QUERY_STRING=urlencode(params),
        REQUEST_METHOD=method,
        REMOTE_ADDR=client,
        HTTP_HOST='192.0.2.1:8384',
        CONTENT_LENGTH=str(len(body)),
        **{'wsgi.input': io.BytesIO(body)},
    )
    if json_body is not None:
        environ['CONTENT_TYPE'] = 'application/json'
    response = {}

    def start_response(status, headers, exc_info=None):
        response['status'] = status
        response['headers'] = dict(headers)

    result = app(environ, start_response)
    try:
        body = b''.join(result)
    finally:
        result.close()
    assert response['status'].startswith(expected_status + ' ')
    assert response['headers']['Content-Type'].startswith('application/json')
    return json.loads(body)


@pytest.mark.parametrize(
    ('set_id', 'item_sets', 'expected'),
    [
        ('sensors', 'sensors', True),
        ('sensors', 'lights', False),
        ('sensors', ['lights', 'sensors'], True),
        ('sensors', ['lights'], False),
        ('sensors', [], False),
        ('sensors', None, False),
    ],
)
def test_check_set(service, set_id, item_sets, expected):
    assert service[2].check_set(set_id, item_sets) is expected


def test_assemble_item_data_history_scheduler_and_config(service):
    sh, _, interface, _ = service
    item = add_item(sh, 'temperature', 'num', 21, Zebra='last', alpha='first')
    item(23, caller='pytest')
    item.add_logic_trigger('heating_logic')
    item.add_method_trigger(lambda: None)
    sh.scheduler._scheduler['unrelated'] = {'cycle': 1, 'cron': None}
    sh.scheduler._scheduler['temperature'] = {'cycle': 60, 'cron': ['0 6 * *']}

    assert interface.assemble_item_data(item, 'val') == {'path': 'temperature', 'value': 23}
    data = interface.assemble_item_data(item)
    assert data['path'] == 'temperature'
    assert data['type'] == 'num'
    assert data['value'] == 23
    assert data['previous_value'] == 21
    assert data['changed_by'] == 'pytest'
    assert data['cycle'] == '60'
    assert data['crontab'] == "['0 6 * *']"
    assert list(data['config']) == ['alpha', 'Zebra']
    assert data['logics'] == ['heating_logic']
    assert len(data['triggers']) == 1
    assert data['triggers'][0]
    assert interface.assemble_item_data(item, 'unknown') is None


def test_assemble_item_data_foo_datetime_and_unsupported_items(service):
    sh, _, interface, _ = service
    sunrise = add_item(sh, 'env.location.sunrise', 'foo', None)
    sunrise(datetime(2026, 1, 1, 7, 0))
    sunrise(datetime(2026, 1, 1, 7, 30))
    data = interface.assemble_item_data(sunrise)
    assert data['value'] == '2026-01-01 07:30:00'
    assert data['previous_value'] == '2026-01-01 07:00:00'
    assert interface.assemble_item_data(sunrise, 'val') == {
        'path': 'env.location.sunrise',
        'value': '2026-01-01 07:30:00',
    }
    assert interface.assemble_item_data(None) is None
    assert interface.assemble_item_data(add_item(sh, 'other', 'foo', None)) is None
    assert interface.assemble_item_data(add_item(sh, 'list_item', 'list', [])) is None


def test_items_list_filtering_and_modes_through_cherrypy(service):
    sh, plugin, _, app = service
    add_item(sh, 'zeta', 'str', 'hello', webservices_set='sensors', webservices_data='val')
    add_item(sh, 'Alpha', 'num', 21)
    add_item(sh, 'unsupported', 'list', [])
    plugin._mode = 'all'

    data = request(app)
    assert list(data) == ['Alpha', 'zeta']
    assert data['Alpha']['value'] == 21
    assert data['Alpha']['url'] == 'http://192.0.2.1:8384/ws/items/Alpha'
    assert data['zeta'] == {'path': 'zeta', 'value': 'hello'}
    assert request(app, mode='val') == {
        'Alpha': {'path': 'Alpha', 'value': 21},
        'zeta': {'path': 'zeta', 'value': 'hello'},
    }
    assert request(app, mode='full')['zeta']['type'] == 'str'

    plugin._mode = 'set'
    assert list(request(app)) == ['zeta']
    assert request(app, method='POST') == {'Error': 'POST requests not allowed for this URL'}


@pytest.mark.parametrize(
    ('item_type', 'initial', 'new_value', 'expected'),
    [('num', 1, '42', 42), ('str', 'old', 'new', 'new'), ('bool', False, 'true', True)],
)
def test_items_read_and_write_through_cherrypy(service, item_type, initial, new_value, expected):
    sh, _, _, app = service
    item = add_item(sh, 'target', item_type, initial, webservices_data='val')

    assert request(app, '/items/target') == {'path': 'target', 'value': initial}
    assert request(app, '/items/target', mode='full')['type'] == item_type
    assert request(app, '/items/target', value=new_value) == {
        'Success': f'Item with item path target set to {new_value}.'
    }
    assert item() == expected
    assert request(app, '/items/target', mode='val') == {'path': 'target', 'value': expected}


def test_items_errors_and_read_only_foo_through_cherrypy(service):
    sh, plugin, _, app = service
    add_item(sh, 'private', 'num', 1)
    add_item(sh, 'unsupported', 'list', [], webservices_set='sensors')
    sunrise = add_item(sh, 'env.location.sunrise', 'foo', None, webservices_set='sensors')
    sunrise(datetime(2026, 1, 1, 7, 30))
    plugin._mode = 'set'

    assert request(app, '/items/missing') == {'Error': 'No item with item path missing found.'}
    assert request(app, '/items/private') == {
        'Error': 'Item with path private not allowed for access via Webservice plugin.'
    }
    assert 'type list' in request(app, '/items/unsupported')['Error']
    assert request(app, '/items/env.location.sunrise', value='ignored', mode='val') == {
        'path': 'env.location.sunrise',
        'value': '2026-01-01 07:30:00',
    }
    assert sunrise() == datetime(2026, 1, 1, 7, 30)


@pytest.mark.parametrize('value', [' hello ', '   '])
def test_simple_item_write_preserves_string_whitespace(service, value):
    sh, _, _, app = service
    item = add_item(sh, 'message', 'str', 'before')

    assert request(app, '/items/message/' + value) == {'Success': f'Item with item path message set to {value}.'}
    assert item() == value


def test_itemset_uses_scalar_and_list_membership_through_cherrypy(service):
    sh, _, _, app = service
    add_item(sh, 'temperature', 'num', 21, webservices_set='sensors', webservices_data='val')
    add_item(sh, 'humidity', 'num', 40, webservices_set=['sensors', 'climate'])
    add_item(sh, 'light', 'bool', True, webservices_set='lights')

    data = request(app, '/itemset/sensors')
    assert data['temperature'] == 21
    assert data['humidity']['value'] == 40
    assert data['humidity']['url'] == 'http://192.0.2.1:8384/ws/items/humidity'
    assert 'light' not in data
    assert request(app, '/itemset/sensors', mode='val') == {'humidity': 40, 'temperature': 21}
    assert request(app, '/itemset/missing', mode='val') == {}


def test_rest_item_services_remain_available_through_cherrypy(service):
    sh, plugin, _, _ = service
    item = add_item(sh, 'temperature', 'num', 21, webservices_set='sensors')
    app = cherrypy.Application(RESTWebServicesInterface('', plugin), script_name='')

    assert request(app, '/items', mode='val') == {'temperature': {'path': 'temperature', 'value': 21}}
    assert request(app, '/items/temperature', mode='val') == {'path': 'temperature', 'value': 21}
    assert request(app, '/itemsets') == ['sensors']
    assert request(app, '/itemset/sensors', mode='val') == {'temperature': 21}
    assert request(app, '/items/temperature', method='PUT', json_body=23) is None
    assert item() == 23
    assert request(app, '/items/temperature', mode='val') == {'path': 'temperature', 'value': 23}
    assert request(app, '/items/temperature', method='POST', json_body=24) is None
    assert item() == 24
    assert request(app, '/items/temperature', method='PUT', json_body='invalid') == {
        'Error': 'Item with item path temperature is type num, value is invalid.'
    }
    assert item() == 24


@pytest.fixture(params=['rest', 'ws'])
def any_app(service, request):
    """Each of the two interfaces, with the name it has in the urls."""
    classes = {'rest': RESTWebServicesInterface, 'ws': SimpleWebServiceInterface}
    return request.param, cherrypy.Application(classes[request.param]('', service[1]), script_name='')


def test_urls_use_the_address_of_the_request(service, any_app):
    name, app = any_app
    add_item(service[0], 'room.light', 'bool', True, webservices_set='lights')
    url = f'http://192.0.2.1:8384/{name}/items/room.light'

    assert request(app, '/items')['room.light']['url'] == url
    if name == 'rest':
        assert request(app, '/items/room.light')['url'] == url
    assert request(app, '/itemset/lights')['room.light']['url'] == url


def test_itemset_mode_flat_returns_values_with_keys_without_dots(service, any_app):
    _, app = any_app
    sh = service[0]
    add_item(sh, 'room.light', 'bool', True, webservices_set='lights')
    add_item(sh, 'room.light.level', 'num', 42, webservices_set=['lights', 'levels'], webservices_data='full')
    add_item(sh, 'room.other', 'num', 1)

    assert request(app, '/itemset/lights', mode='flat') == {'room_light': True, 'room_light_level': 42}


def test_itemset_mode_flat_keeps_first_of_two_items_with_the_same_key(service, any_app, caplog):
    _, app = any_app
    sh = service[0]
    add_item(sh, 'a_b.c', 'num', 2, webservices_set='both')
    add_item(sh, 'a.b_c', 'num', 1, webservices_set='both')

    with caplog.at_level(logging.WARNING, logger='plugins.webservices'):
        assert request(app, '/itemset/both', mode='flat') == {'a_b_c': 1}
    assert 'Item a_b.c left out of set both' in caplog.text

    assert request(app, '/itemset/both', mode='val') == {'a.b_c': 1, 'a_b.c': 2}


def test_item_list_mode_flat_returns_values_with_keys_without_dots(service, any_app, caplog):
    _, app = any_app
    sh, plugin, _, _ = service
    add_item(sh, 'room.light', 'bool', True, webservices_set='lights')
    add_item(sh, 'room.level', 'num', 42, webservices_data='full')
    add_item(sh, 'room_light', 'num', 1)
    add_item(sh, 'room.list', 'list', [])

    with caplog.at_level(logging.WARNING, logger='plugins.webservices'):
        assert request(app, '/items', mode='flat') == {'room_level': 42, 'room_light': True}
    assert 'Item room_light left out of the item list' in caplog.text

    plugin._mode = 'set'
    assert request(app, '/items', mode='flat') == {'room_light': True}


def test_writes_name_plugin_and_client_as_origin(service):
    sh, plugin, _, simple_app = service
    rest_app = cherrypy.Application(RESTWebServicesInterface('', plugin), script_name='')
    origin = f'{plugin.get_fullname()}:192.0.2.7'

    for item_type, initial, rest_value, simple_value in (
        ('num', 1, 2, '3'),
        ('bool', False, 1, 'true'),
        ('str', 'a', 'b', 'c'),
    ):
        item = add_item(sh, item_type, item_type, initial)
        request(rest_app, f'/items/{item_type}', method='PUT', json_body=rest_value, client='192.0.2.7')
        assert item() == rest_value
        assert item.changed_by() == origin
        item(initial, 'pytest')
        request(simple_app, f'/items/{item_type}', value=simple_value, client='192.0.2.7')
        assert item.changed_by() == origin

    item = add_item(sh, 'switch', 'bool', False)
    request(rest_app, '/items/switch', method='POST', json_body='yes', client='192.0.2.7')
    assert item() is True
    assert item.changed_by() == origin


def test_readonly_refuses_writes_and_still_delivers_values(service):
    sh, plugin, _, simple_app = service
    rest_app = cherrypy.Application(RESTWebServicesInterface('', plugin), script_name='')
    item = add_item(sh, 'light', 'bool', False, webservices_set='lights')
    plugin._readonly = True
    error = {'Error': 'Item with item path light not changed, the Webservice plugin is configured readonly.'}

    for method in ('PUT', 'POST'):
        assert request(rest_app, '/items/light', method=method, json_body=1, expected_status='403') == error
    assert request(simple_app, '/items/light/1', expected_status='403') == error
    assert request(simple_app, '/items/light', value='1', expected_status='403') == error
    assert item() is False

    for app in (rest_app, simple_app):
        assert request(app, '/items/light', mode='val') == {'path': 'light', 'value': False}
        assert request(app, '/itemset/lights', mode='val') == {'light': False}


def test_service_logs_include_plugin_name(service, caplog):
    sh, plugin, _, simple_app = service
    plugin._set_shortname('webservices')
    add_item(sh, 'temperature', 'num', 21)
    rest_app = cherrypy.Application(RESTWebServicesInterface('', plugin), script_name='')

    with caplog.at_level(logging.DEBUG, logger='plugins.webservices'):
        request(simple_app, '/items', mode='val')
        request(rest_app, '/items/temperature', method='PUT', json_body=23)

    messages = [record.getMessage() for record in caplog.records if record.name == 'plugins.webservices']
    assert "Plugin 'webservices': GET" in messages
    assert "Plugin 'webservices': 23" in messages
    assert "Plugin 'webservices': Item with item path temperature set to 23." in messages


@pytest.mark.parametrize(
    ('method', 'path'),
    [
        ('GET', '/status'),
        ('GET', '/logics'),
        ('GET', '/plugins'),
        ('GET', '/plugins/example'),
        ('POST', '/logic/example/trigger'),
        ('GET', '/scheduler'),
        ('PUT', '/scheduler/example'),
        ('POST', '/restart'),
        ('DELETE', '/logs/rotated'),
    ],
)
def test_removed_core_endpoints_return_404(service, method, path):
    _, plugin, _, _ = service
    app = cherrypy.Application(RESTWebServicesInterface('', plugin), script_name='')
    environ = {}
    setup_testing_defaults(environ)
    environ.update(PATH_INFO=path, REQUEST_METHOD=method, CONTENT_LENGTH='0', **{'wsgi.input': io.BytesIO()})
    statuses = []

    def start_response(status, headers, exc_info=None):
        statuses.append(status)

    result = app(environ, start_response)
    try:
        b''.join(result)
    finally:
        result.close()
    assert statuses[0].startswith('404 ')
