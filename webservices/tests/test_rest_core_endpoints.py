from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from ruamel.yaml import YAML

import plugins.webservices as webservices
from plugins.webservices import _delete_rotated_log_files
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
    monkeypatch.setattr(webif.Logics, 'get_instance', staticmethod(lambda: None))
    monkeypatch.setattr(webif.Scheduler, 'get_instance', staticmethod(lambda: None))
    monkeypatch.setattr(webif.Plugins, 'get_instance', staticmethod(lambda: None))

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
    assert any(attrs['data-base-path'] == '/rest' for attrs, _ in parser.forms)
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
        property = SimpleNamespace(path='room.light', type='bool')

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
    monkeypatch.setattr(
        webif.Logics, 'get_instance', staticmethod(lambda: SimpleNamespace(get_loaded_logics=lambda: ['<logic>']))
    )
    monkeypatch.setattr(
        webif.Scheduler,
        'get_instance',
        staticmethod(lambda: SimpleNamespace(get_entries=lambda: [SimpleNamespace(name='logics.test')])),
    )
    monkeypatch.setattr(
        webif.Plugins,
        'get_instance',
        staticmethod(
            lambda: SimpleNamespace(return_plugins=lambda: [SimpleNamespace(get_configname=lambda: 'kitchen')])
        ),
    )

    html = interface.index()

    for value in ('&lt;logic&gt;', 'logics.test', 'kitchen', 'room.light', 'ground'):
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


def test_status_endpoint_returns_runtime_state_and_version(monkeypatch):
    sh = SimpleNamespace(
        shng_status={'code': 20, 'text': 'Running'},
        shtime=SimpleNamespace(runtime_as_dict=lambda: {'days': 2, 'total_seconds': 172800}),
    )
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace(get_sh=lambda: sh))
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='GET'))
    monkeypatch.setattr(webservices, 'get_shng_version', lambda: '1.6.6')

    assert interface.status() == {
        'status': {'code': 20, 'text': 'Running'},
        'version': '1.6.6',
        'uptime': {'days': 2, 'total_seconds': 172800},
    }


def test_logic_and_scheduler_endpoints_return_public_fields(monkeypatch):
    logic_info = {
        'name': 'morning',
        'enabled': True,
        'next_exec': '2026-03-26 07:00:00+0100',
        'cycle': None,
        'crontab': [],
        'pathname': 'private/path',
    }
    logics = SimpleNamespace(get_loaded_logics=lambda: ['morning'], get_logic_info=lambda name: logic_info)
    scheduler_entry = SimpleNamespace(
        name='logics.morning',
        prio=3,
        active=True,
        next=datetime(2026, 3, 26, 7, 0),
        cycle={60: None},
        cron={'0 7 * * *': None},
        obj=object(),
        value='private',
    )
    scheduler = SimpleNamespace(get_entries=lambda: [scheduler_entry])
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='GET'))
    monkeypatch.setattr(webservices.Logics, 'get_instance', staticmethod(lambda: logics))
    monkeypatch.setattr(webservices.Scheduler, 'get_instance', staticmethod(lambda: scheduler))
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace())

    assert interface.logics() == [
        {'name': 'morning', 'enabled': True, 'next_exec': '2026-03-26 07:00:00+0100', 'cycle': None, 'crontab': []}
    ]
    assert interface.scheduler() == [
        {
            'name': 'logics.morning',
            'priority': 3,
            'active': True,
            'next': '2026-03-26T07:00:00',
            'cycle': [60],
            'crontab': ['0 7 * * *'],
        }
    ]


def test_plugins_endpoint_lists_status_and_returns_plugin_details(monkeypatch):
    sample = SimpleNamespace(
        get_configname=lambda: 'sample',
        get_shortname=lambda: 'sample_plugin',
        get_instance_name=lambda: 'kitchen',
        get_fullname=lambda: 'sample_plugin_kitchen',
        get_classname=lambda: 'SamplePlugin',
        get_version=lambda extended=False: '1.2.3',
        alive=True,
    )
    manager = SimpleNamespace(return_plugins=lambda: iter([sample]))
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='GET'))
    monkeypatch.setattr(webservices.Plugins, 'get_instance', staticmethod(lambda: manager))
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace())
    expected = {
        'config_name': 'sample',
        'plugin_name': 'sample_plugin',
        'instance_name': 'kitchen',
        'name': 'sample_plugin_kitchen',
        'class_name': 'SamplePlugin',
        'version': '1.2.3',
        'status': 'running',
        'alive': True,
    }

    assert interface.plugins() == [expected]
    assert interface.plugins('sample') == expected


def test_logic_trigger_endpoint_only_triggers_enabled_logics(monkeypatch):
    calls = []
    logics = SimpleNamespace(
        is_logic_loaded=lambda name: name in ('morning', 'disabled'),
        is_logic_enabled=lambda name: name == 'morning',
        trigger_logic=lambda name, by: calls.append((name, by)),
    )
    response = SimpleNamespace(status=200)
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='POST'))
    monkeypatch.setattr(webservices.cherrypy, 'response', response)
    monkeypatch.setattr(webservices.Logics, 'get_instance', staticmethod(lambda: logics))
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace())

    assert interface.logic('morning', 'trigger') == {'result': 'triggered', 'name': 'morning'}
    assert response.status == 202
    assert calls == [('morning', 'webservices REST API')]

    assert interface.logic('disabled', 'trigger') == {'Error': 'Logic disabled is disabled.'}
    assert response.status == 409
    assert interface.logic('missing', 'trigger') == {'Error': 'No loaded logic with name missing found.'}
    assert response.status == 404
    assert calls == [('morning', 'webservices REST API')]


def test_scheduler_endpoint_updates_only_active_state(monkeypatch):
    active = {'value': True}
    changes = []
    scheduler_entry = SimpleNamespace(
        name='plugins.test.job', prio=3, active=True, next=None, cycle={60: None}, cron=None
    )

    def get_entries():
        scheduler_entry.active = active['value']
        return [scheduler_entry]

    def change(name, **kwargs):
        assert name == 'plugins.test.job'
        changes.append(kwargs)
        active['value'] = kwargs['active']

    scheduler = SimpleNamespace(get_entries=get_entries, change=change)
    response = SimpleNamespace(status=200)
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='PUT', json={'active': False}))
    monkeypatch.setattr(webservices.cherrypy, 'response', response)
    monkeypatch.setattr(webservices.Scheduler, 'get_instance', staticmethod(lambda: scheduler))
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace())

    assert interface.scheduler('plugins.test.job') == {'result': 'ok', 'name': 'plugins.test.job', 'active': False}
    assert active['value'] is False
    assert changes == [{'active': False}]

    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='PUT', json={'active': True}))
    assert interface.scheduler('plugins.test.job') == {'result': 'ok', 'name': 'plugins.test.job', 'active': True}
    assert changes[-1] == {'active': True, 'cycle': {60: None}}

    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='PUT', json={'active': 'false'}))
    assert interface.scheduler('plugins.test.job') == {
        'Error': 'The request body must contain only a boolean "active" value.'
    }
    assert response.status == 400
    assert active['value'] is True
    assert len(changes) == 2


def test_restart_endpoint_uses_core_restart_only_when_running(monkeypatch):
    sh = SimpleNamespace(shng_status={'code': 20}, restart=lambda source: None)
    calls = []
    sh.restart = calls.append
    response = SimpleNamespace(status=200)
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='POST'))
    monkeypatch.setattr(webservices.cherrypy, 'response', response)
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace(get_sh=lambda: sh))

    assert interface.restart() == {'result': 'ok'}
    assert response.status == 202
    assert calls == ['webservices REST API']

    sh.shng_status = {'code': 31}
    assert interface.restart() == {'Error': "SmartHomeNG is not in state 'running'."}
    assert response.status == 409
    assert calls == ['webservices REST API']


def test_delete_rotated_log_files_preserves_active_and_nonrotated_files(tmp_path):
    rotated_log = tmp_path / 'smarthome.2026-03-25.log'
    rotated_time_log = tmp_path / 'smarthome.2026-03-25-10.15.30.log'
    active_log = tmp_path / 'smarthome.2026-03-26.log'
    invalid_date_log = tmp_path / 'smarthome.2026-99-99.log'
    other_file = tmp_path / 'smarthome.log'
    for path in (rotated_log, rotated_time_log, active_log, invalid_date_log, other_file):
        path.write_text('log entry', encoding='utf-8')

    deleted = _delete_rotated_log_files(str(tmp_path), {str(active_log)})

    assert deleted == sorted([rotated_log.name, rotated_time_log.name])
    assert not rotated_log.exists()
    assert not rotated_time_log.exists()
    assert active_log.exists()
    assert invalid_date_log.exists()
    assert other_file.exists()


def test_delete_rotated_logs_endpoint_returns_deleted_filenames(tmp_path, monkeypatch):
    log_dir = tmp_path / 'log'
    log_dir.mkdir()
    rotated_log = log_dir / 'smarthome.2026-03-25.log'
    active_log = log_dir / 'smarthome.2026-03-26.log'
    rotated_log.write_text('old log', encoding='utf-8')
    active_log.write_text('current log', encoding='utf-8')
    sh = SimpleNamespace(get_vardir=lambda: str(tmp_path))
    response = SimpleNamespace(status=200)
    monkeypatch.setattr(webservices.cherrypy, 'request', SimpleNamespace(method='DELETE'))
    monkeypatch.setattr(webservices.cherrypy, 'response', response)
    monkeypatch.setattr(webservices, '_get_active_log_paths', lambda: {str(active_log)})
    interface = webservices.RESTWebServicesInterface(None, SimpleNamespace(get_sh=lambda: sh))

    assert interface.logs('rotated') == {'deleted': [rotated_log.name], 'count': 1}
    assert not rotated_log.exists()
    assert active_log.exists()
