"""Requests to the web interface through an HTTP server of their own."""

import datetime
import http.client
import json
import os
import re
import threading
import urllib.parse
from types import SimpleNamespace
from unittest import mock

import cherrypy
import pytest
from cheroot import wsgi

import lib
from lib.model.smartplugin import SmartPluginWebIf
from plugins.knx.webif import WebInterface

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GLOBAL_TEMPLATES = os.path.join(os.path.dirname(lib.__file__), '..', 'modules', 'http', 'webif', 'gtemplates')
MARKUP = '<img src=x>'


def make_item(path, value, conf):
    item = mock.MagicMock(_path=path, _type='str', conf=conf, return_value=value)
    item.property.path = path
    item.__str__.return_value = path
    return item


def attribute_key(conf, attr):
    """The part of the attribute lookup relevant here, for the instance ``second``."""
    return f'{attr}@second' if f'{attr}@second' in conf else None


@pytest.fixture
def plugin(tmp_path):
    now = datetime.datetime(2026, 12, 30, 12, 0, tzinfo=datetime.timezone.utc)
    plugin = mock.MagicMock(
        use_project_file=True,
        projectpath=tmp_path / 'projectfile',
        project_file_password='old',
        knxproj_ga={
            '1/1/1': {'HG': 'a', 'MG': 'b', 'Name': MARKUP, 'Description': '', 'Comment': '', 'DatapointType': ''}
        },
    )
    plugin.has_iattr.side_effect = lambda conf, attr: attribute_key(conf, attr) is not None
    plugin.get_iattr_value.side_effect = lambda conf, attr: conf[attribute_key(conf, attr)]
    plugin.path_join = os.path.join
    plugin.mod_http.gtemplates_dir = GLOBAL_TEMPLATES
    plugin.get_shortname.return_value = 'knx'
    plugin.get_parameter_value.return_value = 0
    plugin.get_unsatisfied_cache_read_ga.return_value = []
    plugin.get_stats_last_action.return_value = now
    plugin.get_stats_ga.return_value = {'1/1/1': {'write': 2, 'last_write': now}}
    plugin.get_stats_pa.return_value = {'1.1.5': {'write': 2, 'last_write': now}}
    return plugin


@pytest.fixture
def request_page(plugin):
    """Send a request to the web interface; return status, headers and body."""
    items = [
        make_item('mine', MARKUP, {'knx_dpt@second': '16', 'knx_send@second': ['1/1/1', '1/1/2']}),
        make_item('polled', 5, {'knx_dpt@second': '9', 'knx_poll@second': ['1/1/3', 60]}),
        make_item('other_instance', 'x', {'knx_dpt': '1', 'knx_listen': '1/1/9'}),
        make_item('no_knx', 'x', {}),
    ]
    with (
        mock.patch('plugins.knx.webif.Items.get_instance', return_value=mock.Mock(return_items=lambda: items)),
        mock.patch.object(WebInterface, 'get_process_info', return_value=''),
        mock.patch('lib.model.smartplugin.Modules.get_instance'),
        mock.patch.object(SmartPluginWebIf, 'translate', lambda self, text, *args: text),
    ):
        webif = WebInterface(os.path.join(PLUGIN_DIR, 'webif'), plugin)
    webif.tplenv.globals.update(_=lambda text, *args: text, isfile=lambda path: False, dark_mode_default=False)

    app = cherrypy.Application(webif, '', {'/': {'tools.encode.on': True}})
    server = wsgi.Server(('127.0.0.1', 0), app, shutdown_timeout=0)
    server.prepare()
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()

    def send(method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*server.bind_addr, timeout=10)
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        answer = SimpleNamespace(status=response.status, headers=response.headers, text=response.read().decode())
        connection.close()
        return answer

    yield send
    server.stop()
    thread.join(5)


def form_token(request_page):
    return re.search(r'name="token" value="([^"]+)"', request_page('GET', '/').text).group(1)


def upload(request_page, password='', token=None):
    """Send the upload form; ``token`` replaces the one of the page, an empty one leaves it out."""
    token = form_token(request_page) if token is None else token
    token_part = f'--X\r\nContent-Disposition: form-data; name="token"\r\n\r\n{token}\r\n' if token else ''
    body = token_part + (
        '--X\r\nContent-Disposition: form-data; name="knxprojfile"; filename="a.knxproj"\r\n'
        'Content-Type: application/octet-stream\r\n\r\nproject data\r\n'
        f'--X\r\nContent-Disposition: form-data; name="password"\r\n\r\n{password}\r\n--X--\r\n'
    )
    return request_page('POST', '/upload', body.encode(), {'Content-Type': 'multipart/form-data; boundary=X'})


def test_page_shows_only_items_of_this_instance(request_page):
    page = request_page('GET', '/').text

    assert 'id="mine_path"' in page
    assert '<td class="py-1" id="mine_send">1/1/1, 1/1/2</td>' in page
    assert '<td class="py-1" id="polled_poll">1/1/3, 60</td>' in page
    assert 'other_instance' not in page
    assert 'no_knx' not in page


def test_values_are_escaped_and_tab_titles_are_not(request_page):
    page = request_page('GET', '/').text

    assert MARKUP not in page
    assert page.count('&lt;img src=x&gt;') == 2  # item value and name in the ETS project
    assert '<strong>knx Items</strong> (2)' in page


def test_project_table_is_initialized_once(request_page):
    assert request_page('GET', '/').text.count("$('#knxprojtable').DataTable(") == 1


def test_project_file_and_password_are_stored(request_page, plugin):
    answer = upload(request_page, 'new')

    assert (answer.status, answer.headers['Location']) == (303, './')
    assert plugin.projectpath.read_bytes() == b'project data'
    assert plugin.project_file_password == 'new'
    plugin._parse_projectfile.assert_called_once()


def test_empty_password_keeps_the_stored_one(request_page, plugin):
    upload(request_page)

    assert plugin.project_file_password == 'old'


@pytest.mark.parametrize('path', ['/?password=new', '/index?password=new', '/upload?password=new'])
def test_password_is_not_accepted_by_get(request_page, plugin, path):
    assert request_page('GET', path).status in (404, 405)
    assert plugin.project_file_password == 'old'


@pytest.mark.parametrize('token', ['', 'guessed', 'gerät'])
def test_upload_without_the_token_of_the_page_is_refused(request_page, plugin, token):
    assert upload(request_page, 'new', token).status == 403
    assert plugin.project_file_password == 'old'
    assert not plugin.projectpath.exists()


def test_upload_without_project_file_support_is_refused(request_page, plugin):
    token = form_token(request_page)
    plugin.use_project_file = False
    assert upload(request_page, 'new', token).status == 403

    assert plugin.project_file_password == 'old'
    assert not plugin.projectpath.exists()


def test_table_data_is_not_taken_for_a_page(request_page):
    headers = request_page('GET', '/get_data_html?dataSet=itemtable').headers

    assert headers['Content-Type'].split(';')[0] == 'application/json'
    assert headers['X-Content-Type-Options'] == 'nosniff'


def test_table_data_is_delivered_as_json(request_page):
    def data(name):
        return json.loads(request_page('GET', f'/get_data_html?{urllib.parse.urlencode({"dataSet": name})}').text)

    assert data('itemtable') == {'mine': MARKUP, 'polled': 5}
    assert data('gatable')['1/1/1'] == {'write': 2, 'last_write': '2026-12-30 12:00:00+00:00'}
    assert data('patable')['1.1.5']['write'] == 2
    assert data('unknown') == {}
