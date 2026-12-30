"""Requests to the web interface through a real HTTP server."""

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace

import cherrypy
import pytest
from cheroot import wsgi
from jinja2 import Environment, FileSystemLoader

import lib
import tests.common as common
from plugins.executor import Executor
from plugins.executor.webif import KEPT_RUNS, WebInterface
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import make_plugin_instance

common.register_shng_log_levels()

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GLOBAL_TEMPLATES = os.path.join(os.path.dirname(lib.__file__), '..', 'modules', 'http', 'webif', 'gtemplates')
XHR = {'X-Requested-With': 'XMLHttpRequest'}


@pytest.fixture(scope='module')
def server():
    """An HTTP server on a free port, independent of the global cherrypy server that other tests switch off."""
    http_server = wsgi.Server(('127.0.0.1', 0), cherrypy.tree, shutdown_timeout=0)
    http_server.prepare()
    thread = threading.Thread(target=http_server.serve, daemon=True)
    thread.start()
    host, port = http_server.bind_addr
    yield f'http://{host}:{port}/plugin/executor/'
    http_server.stop()
    thread.join(5)
    cherrypy.tree.apps.pop('/plugin/executor', None)


@pytest.fixture
def scripts(tmp_path):
    directory = tmp_path / 'var' / 'scripts'
    directory.mkdir(parents=True)
    return directory


@pytest.fixture
def call(server, scripts, monkeypatch):
    """Send a request to the plugin's web interface and return its answer."""
    monkeypatch.setattr(os, 'makedirs', lambda *args, **kwargs: None)
    sh = MockSmartHome()
    plugin = make_plugin_instance(Executor, sh, {'scripts': 'x', 'script_entries': 6})
    monkeypatch.undo()
    plugin.executor_scripts = str(scripts)

    webif = WebInterface.__new__(WebInterface)
    webif.plugin = plugin
    webif.logger = plugin.logger
    webif.items = sh.items
    webif._runs = {}
    webif._runs_lock = threading.Lock()
    webif.tplenv = Environment(loader=FileSystemLoader([os.path.join(PLUGIN_DIR, 'webif/templates'), GLOBAL_TEMPLATES]))
    webif.tplenv.globals.update(
        _=lambda text, *_args: text, isfile=lambda path: False, len=len, dark_mode_default=False
    )
    cherrypy.tree.mount(webif, '/plugin/executor', {'/': {'tools.encode.on': True}})

    def send(path, /, post=True, headers=XHR, **params):
        data = urllib.parse.urlencode(params)
        url = server + path + ('' if post else '?' + data)
        request = urllib.request.Request(url, data.encode() if post else None, headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            answer = response.read().decode()
            is_json = response.headers.get_content_type() == 'application/json'
        return json.loads(answer) if is_json else answer

    def execute(code):
        run_id = send('exec_code', eline=code)['id']
        end = time.monotonic() + 10
        while not (answer := send('get_output', post=False, run_id=run_id))['finished']:
            assert time.monotonic() < end, 'code did not end'
            time.sleep(0.01)
        return answer

    return SimpleNamespace(send=send, execute=execute, webif=webif)


def test_page_contains_editor_and_translations(call):
    page = call.send('', post=False)

    assert 'id="editor"' in page
    assert 'window.executorTexts = {' in page


def test_code_is_executed_unchanged(call):
    result = call.execute("print('a%20b+c %dd')\nprint(sh is not None, items is not None, trigger['by'])")

    assert result['error'] == ''
    assert result['output'] == 'a%20b+c %dd\nTrue True Executor\n'


def test_large_code_is_executed(call):
    result = call.execute('# comment\n' * 30000 + 'print(1)')

    assert result['output'] == '1\n'


def test_eval_statement(call):
    assert call.send('eval_statement', eline="'%20' + str(1 + 1)") == '%202'
    assert "'missing' not found" in call.send('eval_statement', eline='1', path='missing')


@pytest.mark.parametrize('path', ['exec_code', 'cancel_code', 'eval_statement', 'save_code', 'delete_file'])
def test_changing_requests_need_post_from_the_page(call, path):
    with pytest.raises(urllib.error.HTTPError) as by_get:
        call.send(path, post=False)
    with pytest.raises(urllib.error.HTTPError) as from_other_page:
        call.send(path, headers={})

    assert by_get.value.code == 405
    assert from_other_page.value.code == 403


def test_save_list_load_delete(call, scripts):
    code = "print('ä € 100%25')\n"

    assert call.send('save_code', filename='test', code=code) == {'ok': True, 'filename': 'test.py'}
    assert [entry['name'] for entry in call.send('get_filelist', post=False)['scripts']] == ['test.py']
    assert call.send('get_code', post=False, filename='test.py') == {'ok': True, 'code': code}
    assert call.send('delete_file', filename='test.py') == {'ok': True}
    assert list(scripts.iterdir()) == []


def test_examples_can_be_loaded_but_not_changed(call):
    name = call.send('get_filelist', post=False)['examples'][0]['name']

    assert call.send('get_code', post=False, filename=name)['ok']
    assert not call.send('save_code', filename=name, code='x')['ok']
    assert not call.send('delete_file', filename=name)['ok']
    assert os.path.isfile(os.path.join(PLUGIN_DIR, name))


@pytest.mark.parametrize(
    'filename', ['../secret.py', 'examples/../secret.py', '..\\secret.py', '/secret.py', 'C:secret.py', '.py', '']
)
def test_files_outside_the_script_directory_are_out_of_reach(call, scripts, filename):
    secret = scripts.parent / 'secret.py'
    secret.write_text('secret', encoding='utf-8')

    assert not call.send('get_code', post=False, filename=filename)['ok']
    assert not call.send('save_code', filename=filename, code='x')['ok']
    assert not call.send('delete_file', filename=filename)['ok']
    assert secret.read_text(encoding='utf-8') == 'secret'


def test_missing_script_is_reported(call):
    assert not call.send('get_code', post=False, filename='missing.py')['ok']
    assert not call.send('delete_file', filename='missing.py')['ok']


def test_output_is_delivered_in_parts_while_the_code_is_running(call):
    may_end = threading.Event()
    setattr(call.webif.plugin.get_sh(), 'may_end', may_end)
    run_id = call.send('exec_code', eline="print('one')\nsh.may_end.wait(10)\nprint('two')")['id']
    parts, offset, end = [], 0, time.monotonic() + 10
    while True:
        answer = call.send('get_output', post=False, run_id=run_id, offset=offset)
        offset = answer['offset']
        if answer['output']:
            parts.append((answer['output'], may_end.is_set()))
            may_end.set()
        if answer['finished']:
            break
        assert time.monotonic() < end, 'code did not end'
        time.sleep(0.01)

    assert parts == [('one\n', False), ('two\n', True)]


def test_old_runs_are_dropped(call):
    first = call.send('exec_code', eline='')['id']
    for _ in range(KEPT_RUNS + 3):
        call.execute('')

    assert len(call.webif._runs) <= KEPT_RUNS + 1
    assert not call.send('get_output', post=False, run_id=first)['ok']


def test_running_code_is_cancelled(call):
    run_id = call.send('exec_code', eline='while True: time.sleep(0.001)')['id']

    assert call.send('cancel_code', run_id=run_id) == {'ok': True}
    end = time.monotonic() + 10
    while not (answer := call.send('get_output', post=False, run_id=run_id))['finished']:
        assert time.monotonic() < end, 'code did not end'
        time.sleep(0.01)
    assert answer['cancelled']
    assert call.send('cancel_code', run_id=run_id) == {'ok': False}
    assert call.send('cancel_code', run_id='unknown') == {'ok': False}
