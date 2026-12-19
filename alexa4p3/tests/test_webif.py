from pathlib import Path
from html import unescape
import re
from types import SimpleNamespace

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape
from ruamel.yaml import YAML

from lib import translation
from plugins.alexa4p3 import WebInterface
from plugins.alexa4p3.device import AlexaDevice, AlexaDevices


def test_device_table_shows_configured_icons_and_retrievable_status():
    devices = AlexaDevices()
    light = AlexaDevice('light')
    light.name = 'Light'
    light.icon = ['LIGHT', 'SWITCH']
    light.retrievable = True
    devices.put(light)
    sensor = AlexaDevice('sensor')
    sensor.name = 'Sensor'
    devices.put(sensor)

    webif = WebInterface.__new__(WebInterface)
    webif.plugin = SimpleNamespace(devices=devices)
    count, items = webif.get_alexa_items()

    template_dir = Path(__file__).resolve().parents[1] / 'webif'
    env = Environment(
        loader=ChoiceLoader(
            [FileSystemLoader(template_dir), DictLoader({'base_plugin.html': '{{ self.bodytab1() }}'})]
        ),
        autoescape=select_autoescape(['html']),
    )
    html = env.get_template('templates/index.html').render(
        items=items, item_count=count, p=SimpleNamespace(), payload_action='', _=lambda text: text
    )

    assert count == 2
    assert items[0]['Icon'] == ['LIGHT', 'SWITCH']
    assert items[1]['Icon'] == []
    assert 'Alexa icon' in html
    assert 'LIGHT, SWITCH' in html
    assert items[0]['Retrievable'] is True
    assert items[1]['Retrievable'] is False
    rows = html.split('<tbody>', 1)[1].split('</tbody>', 1)[0].split('</tr>')
    assert 'fa-check-circle' in rows[0]
    assert 'fa-check-circle' not in rows[1]


def test_test_page_has_endpoint_dropdown_and_action_controls():
    template_dir = Path(__file__).resolve().parents[1] / 'webif'
    base = '{{ self.bodytab1() }}{{ self.bodytab2() }}<section id="test-panel">{{ self.bodytab3() }}</section>'
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(template_dir), DictLoader({'base_plugin.html': base})]),
        autoescape=select_autoescape(['html']),
    )
    html = env.get_template('templates/index.html').render(
        items=[{'AlexaName': 'Light', 'DeviceID': 'light', 'Icon': [], 'Retrievable': False}],
        item_count=1,
        p=SimpleNamespace(),
        payload_action='',
        _=lambda text: text,
    )
    test_panel = html.split('<section id="test-panel">', 1)[1].split('</section>', 1)[0]

    assert html.count('id="selectedDevice"') == 1
    assert html.count('id="txtButton"') == 1
    selected = re.search(r'<select\b[^>]*id="selectedDevice"[^>]*>(.*?)</select>', test_panel, re.DOTALL)
    assert selected is not None
    assert 'onchange="selectEndpoint(this.value)"' in selected.group()
    assert '<option value="no Device selected">' in selected.group()
    assert '<option value="light">Light (light)</option>' in selected.group()
    for button in ('btn-save', 'btn-check', 'btn-test', 'btn-delete'):
        assert re.search(rf'<button\b(?=[^>]*id="{button}")(?=[^>]*type="button")[^>]*>', test_panel)


@pytest.mark.parametrize(
    ('language', 'label', 'placeholder', 'device_name', 'device_id', 'missing_fields', 'missing_stream'),
    [
        (
            'de',
            'Ausgewähltes Gerät',
            'kein Gerät ausgewählt',
            'Gerätename',
            'Geräte-ID',
            'Einige Werte fehlen. Siehe rot markierte Felder.',
            'Mindestens ein Stream muss aktiviert sein.',
        ),
        (
            'fr',
            'Appareil sélectionné',
            'Aucun appareil sélectionné',
            "Nom de l'appareil",
            "ID de l'appareil",
            'Certaines valeurs manquent. Consultez les champs en rouge.',
            'Vous devez activer au moins un flux.',
        ),
        (
            'en',
            'Selected Device',
            'no Device selected',
            'Device-Name',
            'Device-ID',
            'Some Values are missing. See red Fields',
            'You have to activate minimum one stream',
        ),
    ],
)
def test_selected_endpoint_is_localized(
    language, label, placeholder, device_name, device_id, missing_fields, missing_stream
):
    plugin_dir = Path(__file__).resolve().parents[1]
    translations = YAML(typ='safe').load((plugin_dir / 'locale.yaml').read_text(encoding='utf-8'))[
        'plugin_translations'
    ]

    def translate(text):
        translated = translations.get(text, {}).get(language) or text
        return text if translated == '=' else translated

    base = '{{ self.headtable() }}{{ self.bodytab1() }}{{ self.bodytab3() }}{{ self.bodytab4() }}'
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(plugin_dir / 'webif'), DictLoader({'base_plugin.html': base})]),
        autoescape=select_autoescape(['html']),
    )
    html = env.get_template('templates/index.html').render(
        items=[], item_count=0, p=SimpleNamespace(), payload_action='', _=translate
    )
    assert html.count(label) == 2
    assert f'<option value="no Device selected">{placeholder}</option>' in html
    assert device_name.replace("'", '&#39;') in html
    assert device_id.replace("'", '&#39;') in html
    assert f'data-missing-fields="{missing_fields}"' in unescape(html)
    assert f'data-missing-stream="{missing_stream}"' in unescape(html)


def test_translations_cover_plugin_tabs_and_render_french(monkeypatch):
    plugin_dir = Path(__file__).resolve().parents[1]
    translations = YAML(typ='safe').load((plugin_dir / 'locale.yaml').read_text(encoding='utf-8'))[
        'plugin_translations'
    ]
    monkeypatch.setattr(translation, '_translations', {'plugin/alexa4p3': translations, 'global': {}})
    monkeypatch.setattr(translation, '_default_language', 'fr')
    monkeypatch.setattr(translation, '_fallback_language_order', ['en'])

    template = (plugin_dir / 'webif' / 'templates' / 'index.html').read_text(encoding='utf-8')
    extractor = Environment(extensions=['jinja2.ext.i18n'])
    keys = {message for _, _, message in extractor.extract_translations(template) if isinstance(message, str)}
    assert {key for key in keys if not translations.get(key, {}).get('fr')} == set()
    assert {key for key in keys if translations.get(key, {}).get('de') in (None, '', '=')} == {'width', 'height'}

    base = '{{ tab2title }}{{ tab3title }}{{ tab4title }}{{ self.headtable() }}'
    base += '{{ self.bodytab1() }}{{ self.bodytab2() }}{{ self.bodytab3() }}{{ self.bodytab4() }}'
    env = Environment(
        loader=ChoiceLoader([FileSystemLoader(plugin_dir / 'webif'), DictLoader({'base_plugin.html': base})]),
        autoescape=select_autoescape(['html']),
    )
    html = unescape(
        env.get_template('templates/index.html').render(
            items=[],
            item_count=0,
            p=SimpleNamespace(),
            payload_action='',
            _=lambda text: translation.translate(text, plugin_translations='plugin/alexa4p3'),
        )
    )
    assert 'Fonctions de test' in html
    assert 'Actions implémentées' in html
    assert 'Effacer le journal' in html
    assert 'Propriétés de la caméra' in html
    assert 'data-json-invalid="La structure JSON n\'est pas valide"' in html
    assert 'data-missing-stream="Vous devez activer au moins un flux."' in html
