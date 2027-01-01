"""Web interface of the plugin, rendered with the templates of the http module."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

import cherrypy
from ruamel.yaml import YAML

import lib.translation
import plugins.tankerkoenig as tankerkoenig
from plugins.tankerkoenig.webif import WebInterface

from .base import API_KEY, OPEN_ID, TankerkoenigTestBase

PLUGIN_DIR = Path(tankerkoenig.__file__).parent


class TestWebInterface(TankerkoenigTestBase):
    def setUp(self):
        super().setUp()
        # the language is global, tests of other plugins may have changed it
        language = patch.object(lib.translation, '_default_language', 'de')
        language.start()
        self.addCleanup(language.stop)

    def webif(self, plugin) -> WebInterface:
        core = Path(core_dir())
        plugin.mod_http = SimpleNamespace(gtemplates_dir=str(core / 'modules' / 'http' / 'webif' / 'gtemplates'))
        return WebInterface(str(PLUGIN_DIR / 'webif'), plugin)

    def test_page_shows_items_and_stations_without_the_api_key(self):
        plugin = self.load()
        plugin.update_status_data()
        plugin.update_detail_data()
        html = self.webif(plugin).index()

        self.assertIn('id="first.e10_value">1.389<', html)
        self.assertIn(f'id="{OPEN_ID}_e10">1.389<', html)
        self.assertIn('Mo-Fr: 06:00 - 22:30', html)
        self.assertNotIn('id="update_value"', html)
        self.assertNotIn(API_KEY, html)

    def test_page_without_data(self):
        html = self.webif(self.load()).index()

        self.assertIn(f'id="{OPEN_ID}_e10">-<', html)

    def test_values_are_escaped(self):
        self.server.details[OPEN_ID]['name'] = '<script>alert(1)</script>'
        plugin = self.load()
        plugin.update_detail_data()

        self.assertNotIn('<script>alert(1)', self.webif(plugin).index())

    def test_data_for_the_page_update(self):
        plugin = self.load()
        plugin.update_status_data()
        data = json.loads(self.webif(plugin).get_data_html())

        items = {item['path']: item['value'] for item in data['items']}
        self.assertEqual(items['first.isopen'], 'True')
        self.assertNotIn('update', items)
        self.assertEqual([station['status'] for station in data['stations']], ['geöffnet', 'geschlossen'])
        self.assertNotEqual(data['last_price_update'], '-')
        self.assertNotIn(API_KEY, json.dumps(data))

    def test_update_button(self):
        plugin = self.load()
        webif = self.webif(plugin)
        with patch.object(plugin, 'scheduler_trigger') as trigger:
            self.assertEqual(json.loads(webif.update_prices()), {'started': True})
            plugin.stop()
            self.assertEqual(json.loads(webif.update_prices()), {'started': False})
        trigger.assert_called_once()

    def test_update_needs_post(self):
        app = cherrypy.Application(self.webif(self.load()), script_name='')
        statuses = []
        environ = {'REQUEST_METHOD': 'GET', 'PATH_INFO': '/update_prices'}
        setup_testing_defaults(environ)
        result = app(environ, lambda status, headers, exc_info=None: statuses.append(status))
        b''.join(result)
        result.close()

        self.assertTrue(statuses[0].startswith('405'), statuses)

    def test_texts_are_translated(self):
        plugin_texts = YAML(typ='safe').load((PLUGIN_DIR / 'locale.yaml').read_text(encoding='utf-8'))
        known = set(plugin_texts['plugin_translations'])
        core_texts = YAML(typ='safe').load((Path(core_dir()) / 'bin' / 'locale.yaml').read_text(encoding='utf-8'))
        known |= {text for texts in core_texts.values() for text in texts}
        template = (PLUGIN_DIR / 'webif' / 'templates' / 'index.html').read_text(encoding='utf-8')
        used = set(re.findall(r"_\('([^']+)'\)", template))

        self.assertEqual(used - known, set())
        for text, translations in plugin_texts['plugin_translations'].items():
            self.assertTrue(translations['en'] and translations['fr'], text)


def core_dir() -> str:
    """Directory of the SmartHomeNG core the tests run with."""
    import lib.model.smartplugin

    return str(Path(lib.model.smartplugin.__file__).parents[2])
