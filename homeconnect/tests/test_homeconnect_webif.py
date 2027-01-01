import logging
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from lib import translation
from plugins.homeconnect.api import HomeConnectAppliance, HomeConnectError
from plugins.homeconnect.webif import WebInterface
from requests.exceptions import RequestException
from ruamel.yaml import YAML


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inputs = {}
        self.buttons = []
        self.outputs = {}
        self.text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input':
            self.inputs[attrs['id']] = attrs
        elif tag == 'button':
            self.buttons.append(attrs)
        elif tag == 'output':
            self.outputs[attrs['id']] = attrs

    def handle_data(self, data):
        self.text.append(data)


def render_webif(language, client_id, client_secret):
    plugin_dir = Path(__file__).resolve().parents[1]
    plugin = SimpleNamespace(
        _cycle=300,
        get_sh=lambda: SimpleNamespace(get_defaultlanguage=lambda: language),
        get_client_id=lambda: client_id,
        get_client_secret=lambda: client_secret,
        get_redirect_uri=lambda: 'https://example.invalid/callback',
    )
    env = Environment(
        loader=ChoiceLoader(
            [
                FileSystemLoader(str(plugin_dir / 'webif' / 'templates')),
                DictLoader(
                    {
                        'base_plugin.html': '{% block pluginstyles %}{% endblock %}'
                        '{% block pluginscripts %}{% endblock %}{% block headtable %}{% endblock %}'
                    }
                ),
            ]
        )
    )
    with mock.patch.multiple(
        translation,
        _base_dir=str(plugin_dir.parents[1]),
        _default_language=language,
        _fallback_language_order=[],
        _translations={},
        _translation_files={},
    ):
        translation.load_translations(
            'plugin', from_dir=str(Path('plugins') / 'homeconnect'), translation_id='plugin/homeconnect'
        )
        return env.get_template('index.html').render(
            p=plugin, _=lambda text: translation.translate(text, plugin_translations='plugin/homeconnect')
        )


def test_credentials_are_masked_escaped_and_accessible():
    client_id = 'id"><script>bad</script>'
    client_secret = 'secret"><script>bad</script>'
    rendered = render_webif('en', client_id, client_secret)
    elements = Elements()
    elements.feed(rendered)

    for field_id, value, show, hide, copy in (
        ('homeconnect-client-id', client_id, 'Show client ID', 'Hide client ID', 'Copy client ID'),
        ('homeconnect-client-secret', client_secret, 'Show client secret', 'Hide client secret', 'Copy client secret'),
    ):
        field = elements.inputs[field_id]
        assert field['type'] == 'password'
        assert field['value'] == value
        assert 'readonly' in field
        buttons = [button for button in elements.buttons if button.get('aria-controls') == field_id]
        reveal, copy_button = buttons
        assert reveal['aria-label'] == show
        assert reveal['data-hide-label'] == hide
        assert reveal['aria-pressed'] == 'false'
        assert copy_button['aria-label'] == copy
        assert copy_button['aria-describedby'] == f'{field_id}-copy-status'
        assert elements.outputs[f'{field_id}-copy-status']['aria-live'] == 'polite'
    assert '<script>bad</script>' not in rendered
    assert 'Polling cycle' in elements.text
    assert any('300 seconds' in text for text in elements.text)


def test_german_labels_are_localized():
    elements = Elements()
    elements.feed(render_webif('de', 'id', 'secret'))
    labels = [button.get('aria-label') for button in elements.buttons]
    assert 'Client ID anzeigen' in labels
    assert 'Client Secret kopieren' in labels
    assert 'Abfragezyklus' in elements.text
    assert any('300 Sekunden' in text for text in elements.text)


def test_credential_fields_grow_for_long_values():
    elements = Elements()
    elements.feed(render_webif('en', 'i' * 80, 's' * 120))
    assert int(elements.inputs['homeconnect-client-id']['size']) >= 80
    assert int(elements.inputs['homeconnect-client-secret']['size']) >= 120


def test_appliance_programs_render_nested_values_without_python_repr():
    plugin_dir = Path(__file__).resolve().parents[1]
    appliance = SimpleNamespace(
        haId='test-id',
        vib='vib',
        brand='brand',
        type='Dishwasher',
        name='name',
        enumber='model',
        connected=True,
        get_status=lambda: {},
        get_programs_available=lambda: ['Dishcare.Program.Eco'],
        get_programs_selected=lambda: {
            'key': 'Dishcare.Program.Eco',
            'constraints': {'access': 'read'},
            'options': [
                {'key': 'Dishcare.Option.<unsafe>', 'value': False},
                {'key': 'Duration', 'value': 42, 'unit': 'seconds'},
            ],
        },
        get_programs_active=lambda: {},
    )
    hc = SimpleNamespace(token_expired=lambda token: False, get_appliances=lambda: [appliance])
    plugin = SimpleNamespace(get_sh=lambda: SimpleNamespace(get_defaultlanguage=lambda: 'en'), get_hc=lambda: hc)
    env = Environment(
        loader=ChoiceLoader(
            [
                FileSystemLoader(str(plugin_dir / 'webif' / 'templates')),
                DictLoader({'base_plugin.html': '{% block bodytab4 %}{% endblock %}'}),
            ]
        )
    )

    def get_program_data(appliance, category):
        return {
            'all': ['Dishcare.Program.Eco'],
            'available': appliance.get_programs_available(),
            'selected': appliance.get_programs_selected(),
            'active': appliance.get_programs_active(),
        }[category]

    rendered = env.get_template('index.html').render(
        p=plugin,
        token={'synthetic': True},
        _=lambda text: text,
        get_status=lambda appliance: appliance.get_status(),
        get_program_data=get_program_data,
    )
    assert 'Dishcare.Program.Eco' in rendered
    assert 'Dishcare.Option.&lt;unsafe&gt;' in rendered
    assert 'False' in rendered
    assert '42' in rendered
    assert 'seconds' in rendered
    assert 'access' in rendered
    assert 'read' in rendered
    assert "{'key':" not in rendered
    assert 'homeconnect-program-details' in rendered


def render_appliance_index(
    all_programs, active_program=None, available_programs=None, translate=lambda text: text, status=None
):
    plugin_dir = Path(__file__).resolve().parents[1]
    responses = {
        '/programs': all_programs,
        '/programs/available': available_programs or {'programs': [{'key': 'Dishcare.Program.Eco'}]},
        '/programs/selected': {'key': 'Dishcare.Program.Eco'},
        '/programs/active': active_program or {'key': 'Dishcare.Program.Eco'},
        '/status': status or {'status': []},
    }

    def api_get(endpoint):
        response = responses[endpoint.removeprefix('/api/homeappliances/test-id')]
        if isinstance(response, Exception):
            raise response
        return response

    hc = SimpleNamespace(
        get=mock.Mock(side_effect=api_get),
        token_load=lambda: {'expires_at': 2000000000},
        token_expired=lambda token: False,
        ensure_token=lambda: True,
    )
    appliance = HomeConnectAppliance(hc, 'test-id', connected=True)
    hc.get_appliances = lambda: [appliance]
    plugin = SimpleNamespace(
        logger=logging.getLogger('test.homeconnect.webif'),
        get_sh=lambda: SimpleNamespace(get_defaultlanguage=lambda: 'en'),
        get_hc=lambda: hc,
        get_shortname=lambda: 'homeconnect',
        get_version=lambda: 'test',
        get_items=lambda: {},
        get_info=lambda: {},
    )
    env = Environment(
        loader=ChoiceLoader(
            [
                FileSystemLoader(str(plugin_dir / 'webif' / 'templates')),
                DictLoader({'base_plugin.html': '{% block bodytab4 %}{% endblock %}'}),
            ]
        )
    )
    env.globals['_'] = translate
    with mock.patch.object(WebInterface, 'init_template_environment', return_value=env):
        webif = WebInterface('', plugin)
    return webif.index(), hc


def test_all_programs_displayed_separately_even_when_none_active():
    all_programs = {'programs': [{'key': 'Dishcare.Program.Eco'}, {'key': 'Dishcare.Program.Intensive'}]}
    rendered, hc = render_appliance_index(all_programs, HomeConnectError({'key': 'SDK.Error.NoProgramActive'}))
    assert 'Alle Programme' in rendered
    assert 'Dishcare.Program.Intensive' in rendered
    assert 'Verfügbare Programme' in rendered
    assert 'Dishcare.Program.Eco' in rendered
    hc.get.assert_any_call('/api/homeappliances/test-id/programs')
    hc.get.assert_any_call('/api/homeappliances/test-id/programs/available')


@pytest.mark.parametrize(
    'response',
    [
        HomeConnectError({'key': 'SDK.Error.HomeAppliance.Connection.Error'}),
        HomeConnectError({}),
        {},
        {'programs': [{'name': 'missing key'}]},
    ],
)
def test_all_programs_failure_is_visible_and_logged(response, caplog):
    with caplog.at_level(logging.WARNING, logger='test.homeconnect.webif'):
        rendered, _ = render_appliance_index(response)
    assert 'Programme konnten nicht geladen werden. Siehe Protokoll.' in rendered
    assert 'Could not retrieve all programs' in caplog.text


def test_empty_all_programs_is_not_reported_as_failure(caplog):
    with caplog.at_level(logging.WARNING, logger='test.homeconnect.webif'):
        rendered, _ = render_appliance_index({'programs': []})
    assert 'Keine Programme gemeldet.' in rendered
    assert 'Could not retrieve all programs' not in caplog.text


@pytest.mark.parametrize(
    'status', [HomeConnectError({'key': 'SDK.Error.HomeAppliance.Connection.Error'}), RequestException('offline')]
)
def test_status_failure_keeps_page_and_programs_visible(status, caplog):
    with caplog.at_level(logging.WARNING, logger='test.homeconnect.webif'):
        rendered, _ = render_appliance_index({'programs': [{'key': 'Dishcare.Program.Intensive'}]}, status=status)
    assert 'Status konnte nicht geladen werden. Siehe Protokoll.' in rendered
    assert 'Dishcare.Program.Intensive' in rendered
    assert 'Could not retrieve status for appliance test-id' in caplog.text


def test_every_template_text_and_description_has_all_languages():
    plugin_dir = Path(__file__).resolve().parents[1]
    yaml = YAML(typ='safe')
    translations = yaml.load((plugin_dir / 'locale.yaml').read_text(encoding='utf-8'))['plugin_translations']
    template = (plugin_dir / 'webif' / 'templates' / 'index.html').read_text(encoding='utf-8')
    for key in re.findall(r"_\('((?:[^'\\]|\\.)*)'\)", template):
        assert {'de', 'en', 'fr'} <= translations[key].keys(), key

    def check(node):
        if isinstance(node, dict):
            if isinstance(node.get('description'), dict):
                assert {'de', 'en', 'fr'} <= node['description'].keys(), node['description']
            for value in node.values():
                check(value)

    check(yaml.load((plugin_dir / 'plugin.yaml').read_text(encoding='utf-8')))


@pytest.mark.parametrize(
    'language, expected',
    [
        ('en', ['All Programs', 'Available Programs', 'Selected Program', 'Active Program', 'Connected']),
        ('fr', ['Tous les programmes', 'Programmes disponibles', 'Programme sélectionné', 'Programme actif']),
    ],
)
def test_appliance_headings_use_plugin_translation(language, expected):
    plugin_dir = Path(__file__).resolve().parents[1]
    with mock.patch.multiple(
        translation,
        _base_dir=str(plugin_dir.parents[1]),
        _default_language=language,
        _fallback_language_order=[],
        _translations={},
        _translation_files={},
    ):
        translation.load_translations(
            'plugin', from_dir=str(Path('plugins') / 'homeconnect'), translation_id='plugin/homeconnect'
        )
        rendered, _ = render_appliance_index(
            {'programs': []},
            translate=lambda text: translation.translate(text, plugin_translations='plugin/homeconnect'),
        )
    for text in expected:
        assert text in rendered


def test_unavailable_current_program_list_does_not_hide_all_programs(caplog):
    all_programs = {'programs': [{'key': 'Dishcare.Program.Intensive'}]}
    unavailable = HomeConnectError({'key': 'SDK.Error.WrongOperationState'})
    with caplog.at_level(logging.WARNING, logger='test.homeconnect.webif'):
        rendered, _ = render_appliance_index(all_programs, available_programs=unavailable)
    assert 'Dishcare.Program.Intensive' in rendered
    assert 'Programme konnten nicht geladen werden. Siehe Protokoll.' in rendered
    assert 'Could not retrieve available programs' in caplog.text
