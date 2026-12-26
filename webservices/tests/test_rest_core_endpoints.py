from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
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
    assert len(parser.outputs) == len(parser.forms) and all(parser.outputs)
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
