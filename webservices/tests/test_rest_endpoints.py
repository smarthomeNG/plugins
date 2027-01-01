from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
import pytest
from ruamel.yaml import YAML

import plugins.webservices as webservices
from plugins.webservices import webif


def test_init_requires_item_manager(monkeypatch, caplog):
    registered = []
    monkeypatch.setattr(webservices.WebServices, 'get_parameter_value', lambda self, name: None)
    monkeypatch.setattr(webservices.WebServices, 'get_fullname', lambda self: 'webservices')
    monkeypatch.setattr(webservices.WebServices, 'init_webinterfaces', lambda self: registered.append(True) or True)
    monkeypatch.setattr(webservices.Items, 'get_instance', staticmethod(lambda: None))

    plugin = webservices.WebServices(None)

    assert plugin._init_complete is False
    assert not registered
    assert 'item manager is not available' in caplog.text
    assert "Plugin 'webservices': Cannot initialize webservices" in caplog.text

    items = SimpleNamespace()
    monkeypatch.setattr(webservices.Items, 'get_instance', staticmethod(lambda: items))
    plugin = webservices.WebServices(None)

    assert plugin.items is items
    assert registered == [True]


def test_init_webinterfaces_requires_http_module(monkeypatch, caplog):
    plugin = object.__new__(webservices.WebServices)
    monkeypatch.setattr(webservices.WebServices, 'get_fullname', lambda self: 'webservices')

    for modules in (None, SimpleNamespace(get_module=lambda name: None)):
        monkeypatch.setattr(webservices.Modules, 'get_instance', staticmethod(lambda: modules))
        assert plugin.init_webinterfaces() is False
        assert plugin.mod_http is None

    assert 'Not initializing the web interface' in caplog.text


def test_webif_renders_collapsible_tryout_for_rest_and_simple_endpoints(monkeypatch):
    class FormParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.details = []
            self.forms = []
            self.outputs = []
            self.boxes = []
            self.messages = None

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            classes = (attrs.get('class') or '').split()
            if tag == 'details':
                self.details.append('open' in attrs)
            elif tag == 'div' and attrs.get('id') == 'api-messages':
                self.messages = attrs
            elif tag == 'form' and 'api-tryout-form' in classes:
                self.forms.append((attrs, list(self.details)))
                self.boxes.append(set())
            elif tag == 'div' and 'api-tryout-output' in classes:
                self.outputs.append('hidden' in attrs)
            elif tag == 'pre' and self.boxes:
                self.boxes[-1].update(classes)

        def handle_endtag(self, tag):
            if tag == 'details':
                self.details.pop()

    template_dir = Path(webservices.__file__).parent / 'webif' / 'templates'
    base = (
        '{{ tabcount }}:{{ tab1title }}:{{ tab2title }}:{{ tab3title }}'
        '{% block headtable %}{% endblock %}'
        '{% block bodytab1 %}{% endblock %}'
        '{% block bodytab2 %}{% endblock %}'
        '{% block bodytab3 %}{% endblock %}'
    )
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(template_dir), DictLoader({'base_plugin.html': base})]), autoescape=True
    )
    translated_message = '\'"<&</script>Ü'
    env.globals['_'] = lambda text: translated_message if text == 'Bitte das Feld ausfüllen:' else text
    plugin = SimpleNamespace(
        _mode='all',
        _use_service_auth=False,
        is_readonly=lambda: False,
        _get_item_sets=lambda: {},
        items=SimpleNamespace(return_items=lambda: []),
        mod_http=SimpleNamespace(get_local_port=lambda: 8383, get_local_servicesport=lambda: 8384),
    )
    interface = webservices.WebInterface.__new__(webservices.WebInterface)
    interface.plugin = plugin
    interface.tplenv = env
    interface.translate = lambda text: text
    monkeypatch.setattr(webif.Utils, 'get_local_ipv4_address', staticmethod(lambda: '127.0.0.1'))
    html = interface.index()
    parser = FormParser()
    parser.feed(html)

    assert '3:REST:Simple Webservice:Item-Sets' in html
    assert parser.forms
    assert all(len(details) == 2 and not any(details) for _, details in parser.forms)
    assert len(parser.outputs) == len(parser.forms)
    assert all(parser.outputs)
    assert all({'api-tryout-curl', 'api-tryout-result'} <= boxes for boxes in parser.boxes)
    assert parser.messages is not None
    assert parser.messages['data-missing'] == translated_message
    assert '</script>Ü' not in html
    simple = {attrs['data-path']: attrs for attrs, _ in parser.forms if attrs['data-base-path'] == '/ws'}
    assert set(simple) == {'/items', '/items/{item_path}', '/items/{item_path}/{value}', '/itemset/{set_id}'}
    assert simple['/items/{item_path}/{value}']['data-mutating'] == 'true'
    rest = {
        (attrs['data-method'], attrs['data-path']) for attrs, _ in parser.forms if attrs['data-base-path'] == '/rest'
    }
    assert rest == {
        ('GET', '/items'),
        ('GET', '/items/{item_path}'),
        ('PUT', '/items/{item_path}'),
        ('POST', '/items/{item_path}'),
        ('GET', '/itemsets'),
        ('GET', '/itemset/{set_id}'),
    }
    assert html.count('Bei Erfolg JSON null; bei ungültigem Item oder Wert ein Fehlerobjekt.') == 2
    assert 'id="rest-service-password"' not in html
    plugin._use_service_auth = True
    assert 'id="rest-service-password"' in interface.index()

    assert 'Lesen und schreiben' in html
    plugin.is_readonly = lambda: True
    html = interface.index()
    parser = FormParser()
    parser.feed(html)
    assert 'Nur lesen' in html
    assert {(attrs['data-method'], attrs['data-base-path'] + attrs['data-path']) for attrs, _ in parser.forms} == {
        ('GET', '/rest/items'),
        ('GET', '/rest/items/{item_path}'),
        ('GET', '/rest/itemsets'),
        ('GET', '/rest/itemset/{set_id}'),
        ('GET', '/ws/items'),
        ('GET', '/ws/items/{item_path}'),
        ('GET', '/ws/itemset/{set_id}'),
    }


def test_itemsets_endpoint_lists_unique_configured_sets(monkeypatch):
    items = [
        SimpleNamespace(conf={'webservices_set': ['lights', 'ground']}),
        SimpleNamespace(conf={'webservices_set': 'lights'}),
        SimpleNamespace(conf={}),
    ]
    item_manager = object.__new__(webservices.Items)
    monkeypatch.setattr(item_manager, 'return_items', lambda: items)
    plugin = object.__new__(webservices.WebServices)
    plugin.items = item_manager
    interface = webservices.RESTWebServicesInterface(None, plugin)
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='GET'))

    assert interface.itemsets() == ['ground', 'lights']
    assert plugin._get_item_sets()['lights'] == items[:2]

    response = SimpleNamespace(status=200)
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='POST'))
    monkeypatch.setattr(webservices.cherrypy, 'response', response)
    assert 'Error' in interface.itemsets()
    assert response.status == 405


def test_webif_populates_selector_options_and_escapes_names(monkeypatch):
    class Item:
        conf = {'webservices_set': 'ground'}
        property = SimpleNamespace(path='room.<light>', type='bool')

        def __getitem__(self, key):
            return self.property.path

        def type(self):
            return 'bool'

        def id(self):
            return self.property.path

    item = Item()
    plugin = SimpleNamespace(
        _mode='all',
        _use_service_auth=False,
        is_readonly=lambda: False,
        _get_item_sets=lambda: {'ground': [item]},
        get_mode=lambda: 'all',
        has_iattr=lambda conf, name: name in conf,
        ALLOWED_FOO_PATHS=[],
        items=SimpleNamespace(return_items=lambda: [item]),
        mod_http=SimpleNamespace(get_local_port=lambda: 8383, get_local_servicesport=lambda: 8384),
    )
    template_dir = Path(webservices.__file__).parent / 'webif' / 'templates'
    base = '{% block headtable %}{% endblock %}{% block bodytab1 %}{% endblock %}{% block bodytab2 %}{% endblock %}{% block bodytab3 %}{% endblock %}'
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(template_dir), DictLoader({'base_plugin.html': base})]), autoescape=True
    )
    env.globals['_'] = lambda text: text
    interface = webservices.WebInterface.__new__(webservices.WebInterface)
    interface.plugin = plugin
    interface.tplenv = env
    interface.translate = lambda text: text
    monkeypatch.setattr(webif.Utils, 'get_local_ipv4_address', staticmethod(lambda: '127.0.0.1'))
    html = interface.index()

    for value in ('room.&lt;light&gt;', 'ground'):
        assert f'<option value="{value}">{value}</option>' in html
    assert '<select class="form-select"' in html
    assert 'Item-Set: ground' in html


def test_all_endpoint_descriptions_have_english_and_french_translations():
    locale_path = Path(webservices.__file__).parent / 'locale.yaml'
    translations = YAML(typ='safe').load(locale_path.read_text(encoding='utf-8'))['plugin_translations']

    for endpoint in (*webif.REST_API_ENDPOINTS, *webif.SIMPLE_API_ENDPOINTS):
        for field in ('summary', 'request', 'response'):
            assert translations[endpoint[field]]['en']
            assert translations[endpoint[field]]['fr']
    for label in ('cURL-Beispiel (POSIX-Shell)', 'Das Service-Passwort wird von cURL abgefragt und nicht angezeigt.'):
        assert translations[label]['en']
        assert translations[label]['fr']


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js is required to exercise the web interface script')
def test_tryout_requests_and_path_substitution():
    template = (Path(webservices.__file__).parent / 'webif' / 'templates' / 'index.html').read_text(encoding='utf-8')
    script = template.split('<script>', 1)[1].split('</script>', 1)[0]
    runner = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
let submit;
let requests = [];
let headers = [];
let bodies = [];
let response;
const context = {
    URL, TextEncoder,
    btoa: (value) => Buffer.from(value, 'binary').toString('base64'),
    document: {
        getElementById: () => ({
            dataset: {missing: 'missing', running: 'running', failed: 'failed', invalidJson: 'invalid JSON', authHint: 'check credentials'}
        }),
        addEventListener: (event, handler) => { if (event === 'submit') submit = handler; }
    },
    window: {location: {origin: 'http://example.test'}, confirm: () => true},
    fetch: async (url, options) => {
        requests.push(url.href);
        headers.push(options.headers);
        bodies.push(options.body);
        return response;
    }
};
vm.runInNewContext(source, context);

async function send(itemPath, value, pathTemplate = '/items/{item_path}/{value}', username = '', password = '', config = {}) {
    requests = [];
    headers = [];
    bodies = [];
    response = {
        status: config.status || 200,
        statusText: config.statusText || 'OK',
        text: async () => config.responseText === undefined ? '{}' : config.responseText
    };
    const nodes = {
        '.api-tryout-result': {},
        '.api-tryout-output': {},
        '.api-tryout-curl-section': {},
        '.api-tryout-curl': {},
        '.api-tryout-curl-auth': {}
    };
    const form = {
        dataset: {method: config.method || 'GET', basePath: '/ws', path: pathTemplate, mutating: 'true'},
        elements: {path_item_path: {value: itemPath}, path_value: {value}},
        matches: () => true,
        querySelector: (selector) => nodes[selector],
        closest: () => ({querySelector: (selector) => ({
            '.api-service-user': config.noCredentials ? null : {value: username},
            '.api-service-password': config.noCredentials ? null : {value: password}
        })[selector]})
    };
    if (config.body !== undefined) form.elements.request_body = {value: config.body};
    await submit({target: form, preventDefault: () => {}});
    return {requests, headers, bodies, nodes};
}

(async () => {
    const padded = await send('  room.message  ', ' hello ');
    assert.deepEqual(padded.requests, ['http://example.test/ws/items/room.message/%20hello%20']);
    assert.ok(padded.nodes['.api-tryout-curl'].textContent.includes(padded.requests[0]));
    const spaces = await send('room.message', '   ');
    assert.deepEqual(spaces.requests, ['http://example.test/ws/items/room.message/%20%20%20']);
    const special = await send('room.message', ' a/b & c ');
    assert.deepEqual(special.requests, ['http://example.test/ws/items/room.message/%20a%2Fb%20%26%20c%20']);
    const quoted = await send('room.message', "O'Reilly's");
    assert.deepEqual(quoted.requests, ["http://example.test/ws/items/room.message/O'Reilly's"]);
    assert.equal(
        quoted.nodes['.api-tryout-curl'].textContent,
        "curl --request 'GET' --url 'http://example.test/ws/items/room.message/O'\"'\"'Reilly'\"'\"'s' " +
            "--header 'Accept: application/json'"
    );
    const username = 'us\u00e9r';
    const password = 'p\u00e4ss';
    const authenticated = await send('room.message', 'value', undefined, username, password);
    assert.equal(
        authenticated.headers[0].Authorization,
        'Basic ' + Buffer.from(username + ':' + password, 'utf8').toString('base64')
    );
    assert.ok(authenticated.nodes['.api-tryout-curl'].textContent.includes("--user '" + username + "'"));
    assert.ok(!authenticated.nodes['.api-tryout-curl'].textContent.includes(password));
    const anonymous = await send('room.message', 'value', undefined, '', '', {noCredentials: true});
    assert.equal(anonymous.headers[0].Authorization, undefined);
    assert.equal(anonymous.nodes['.api-tryout-curl-auth'].hidden, true);
    const passwordOnly = await send('room.message', 'value', undefined, '', password);
    assert.equal(passwordOnly.headers[0].Authorization, 'Basic ' + Buffer.from(':' + password, 'utf8').toString('base64'));
    assert.ok(!passwordOnly.nodes['.api-tryout-curl'].textContent.includes(password));
    const body = '{"message":"O\'Reilly"}';
    const written = await send('room.message', 'value', undefined, username, password, {
        method: 'PUT', body, responseText: '{"updated":true}'
    });
    assert.equal(written.headers[0]['Content-Type'], 'application/json');
    assert.equal(written.bodies[0], body);
    assert.ok(written.nodes['.api-tryout-curl'].textContent.includes('--data-raw \'{"message":"O\'"\'"\'Reilly"}\''));
    assert.equal(written.nodes['.api-tryout-result'].textContent, 'HTTP 200 OK\n{\n  "updated": true\n}');
    const invalid = await send('room.message', 'value', undefined, '', '', {method: 'PUT', body: '{'});
    assert.equal(invalid.requests.length, 0);
    assert.equal(invalid.nodes['.api-tryout-result'].textContent, 'invalid JSON');
    const unauthorized = await send('room.message', 'value', undefined, '', '', {
        status: 401, statusText: 'Unauthorized', responseText: 'Access denied'
    });
    assert.equal(unauthorized.nodes['.api-tryout-result'].textContent, 'HTTP 401 Unauthorized\ncheck credentials\nAccess denied');
    const missingValue = await send('room.message', '');
    assert.equal(missingValue.requests.length, 0);
    assert.equal(missingValue.nodes['.api-tryout-result'].textContent, 'missing value');
    const missingItem = await send('   ', 'value');
    assert.equal(missingItem.requests.length, 0);
    assert.equal(missingItem.nodes['.api-tryout-result'].textContent, 'missing item_path');
    const unmatched = await send('', '', '/items/' + '{'.repeat(500000));
    assert.equal(unmatched.requests.length, 1);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(
        ['node', '-e', runner], input=script, text=True, encoding='utf-8', check=False, capture_output=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
