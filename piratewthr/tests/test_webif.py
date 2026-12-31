"""API key display in the Pirate Weather web interface."""

import unittest
import datetime
import json
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jinja2 import DictLoader, Environment, FileSystemLoader, ChoiceLoader
from lib import translation


class _Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}
        self.tags = {}
        self.values = {}
        self._value_id = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if 'id' in attributes:
            self.by_id[attributes['id']] = attributes
            self.tags[attributes['id']] = tag
            if tag == 'td' and attributes['id'].endswith('_value'):
                self._value_id = attributes['id']
                self.values[self._value_id] = ''

    def handle_data(self, data):
        if self._value_id is not None:
            self.values[self._value_id] += data

    def handle_endtag(self, tag):
        if tag == 'td':
            self._value_id = None


class TestApiKeyDisplay(unittest.TestCase):
    def test_english_and_french_labels_use_plugin_translations(self):
        plugin_dir = Path(__file__).resolve().parents[1]
        plugin = SimpleNamespace(
            _key='synthetic-key',
            _lat=1,
            _lon=2,
            _lang='de',
            _units='ca',
            _cycle=900,
            _base_url='https://example.invalid/',
            _build_url=lambda: 'https://example.invalid/',
            get_items=lambda: {},
        )
        environment = Environment(
            loader=ChoiceLoader(
                [
                    FileSystemLoader(str(plugin_dir / 'webif' / 'templates')),
                    DictLoader(
                        {
                            'base_plugin.html': '{% block headtable %}{% endblock %}{% block pluginscripts %}{% endblock %}'
                        }
                    ),
                ]
            )
        )
        for language, show, copy, copy_url in (
            ('en', 'Show API key', 'Copy API key', 'Copy URL'),
            ('fr', 'Afficher la clé API', 'Copier la clé API', "Copier l'URL"),
        ):
            with (
                self.subTest(language=language),
                mock.patch.multiple(
                    translation,
                    _base_dir=str(plugin_dir.parents[1]),
                    _default_language=language,
                    _fallback_language_order=[],
                    _translations={},
                    _translation_files={},
                ),
            ):
                translation.load_translations(
                    'plugin', from_dir=str(Path('plugins') / 'piratewthr'), translation_id='plugin/piratewthr'
                )

                rendered = environment.get_template('index.html').render(
                    p=plugin, _=lambda text: translation.translate(text, plugin_translations='plugin/piratewthr')
                )
                elements = _Elements()
                elements.feed(rendered)

                self.assertEqual(elements.by_id['pirateweather-toggle-api-key']['aria-label'], show)
                self.assertEqual(elements.by_id['pirateweather-copy-api-key']['aria-label'], copy)
                self.assertEqual(elements.by_id['pirateweather-copy-url']['aria-label'], copy_url)
                for parameter in ('Lang', 'Units', 'Key', 'Cycle'):
                    self.assertIn(f'>{parameter}</td>', rendered)
                self.assertNotIn('API-Schlüssel', rendered)

    def test_key_is_masked_and_escaped_with_accessible_reveal_button(self):
        key = 'synthetic-key"><script>bad</script>'
        plugin = SimpleNamespace(
            _key=key,
            _lat=1,
            _lon=2,
            _lang='de',
            _units='ca',
            _cycle=900,
            _base_url='https://example.invalid/',
            _build_url=lambda: 'https://example.invalid/',
            get_items=lambda: {},
        )
        templates = Path(__file__).resolve().parents[1] / 'webif' / 'templates'
        environment = Environment(
            loader=ChoiceLoader(
                [
                    FileSystemLoader(str(templates)),
                    DictLoader(
                        {
                            'base_plugin.html': '{% block headtable %}{% endblock %}{% block pluginscripts %}{% endblock %}'
                        }
                    ),
                ]
            )
        )

        rendered = environment.get_template('index.html').render(p=plugin, _=lambda text: text)
        elements = _Elements()
        elements.feed(rendered)

        field = elements.by_id['pirateweather-api-key']
        self.assertEqual(field['type'], 'password')
        self.assertEqual(field['value'], key)
        self.assertIn('readonly', field)
        self.assertNotIn('<script>bad</script>', rendered)
        button = elements.by_id['pirateweather-toggle-api-key']
        self.assertEqual(button['type'], 'button')
        self.assertEqual(button['aria-controls'], 'pirateweather-api-key')
        self.assertEqual(button['aria-pressed'], 'false')
        self.assertEqual(button['aria-label'], 'API-Schlüssel anzeigen')
        copy_button = elements.by_id['pirateweather-copy-api-key']
        self.assertEqual(copy_button['type'], 'button')
        self.assertEqual(copy_button['aria-label'], 'API-Schlüssel kopieren')
        self.assertEqual(elements.tags['pirateweather-copy-status'], 'output')
        self.assertNotIn('role', elements.by_id['pirateweather-copy-status'])
        self.assertEqual(elements.by_id['pirateweather-copy-status']['aria-live'], 'polite')
        self.assertIn('visually-hidden', elements.by_id['pirateweather-copy-status']['class'].split())
        url_button = elements.by_id['pirateweather-copy-url']
        self.assertEqual(url_button['type'], 'button')
        self.assertEqual(url_button['aria-label'], 'URL kopieren')
        self.assertEqual(url_button['aria-describedby'], 'pirateweather-url-copy-status')
        self.assertEqual(elements.tags['pirateweather-url-copy-status'], 'output')
        self.assertEqual(elements.by_id['pirateweather-url-copy-status']['aria-live'], 'polite')
        self.assertEqual(elements.by_id['pirateweather-forecast-url']['href'], plugin._build_url())

    def test_item_values_render_as_json_or_escaped_scalar_text(self):
        values = [
            [{'title': 'Wind warning', 'description': '<script>bad</script>', 'regions': ['area']}],
            {'nested': {'temperature': 12}},
            '<script>bad</script>',
            42,
        ]
        items = [
            SimpleNamespace(
                property=SimpleNamespace(
                    path=f'test.item{index}',
                    type='list',
                    value=value,
                    last_update=datetime.datetime(2023, 1, 1),
                    last_change=datetime.datetime(2023, 1, 1),
                )
            )
            for index, value in enumerate(values)
        ]
        plugin = SimpleNamespace(get_items=lambda: {}, get_item_mapping=lambda item: 'alerts')
        templates = Path(__file__).resolve().parents[1] / 'webif' / 'templates'
        environment = Environment(
            loader=ChoiceLoader(
                [
                    FileSystemLoader(str(templates)),
                    DictLoader({'base_plugin.html': '{% block bodytab1 %}{% endblock %}'}),
                ]
            )
        )

        rendered = environment.get_template('index.html').render(p=plugin, items=items, _=lambda text: text)
        elements = _Elements()
        elements.feed(rendered)

        self.assertNotIn('<script>bad</script>', rendered)
        for index, value in enumerate(values[:2]):
            text = elements.values[f'test.item{index}_value']
            self.assertEqual(json.loads(text), value)
            self.assertIn('\n  ', text)
        self.assertEqual(elements.values['test.item2_value'], values[2])
        self.assertEqual(elements.values['test.item3_value'], '42')
