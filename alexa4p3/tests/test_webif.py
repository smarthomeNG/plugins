from pathlib import Path
from html import unescape
import json
import re
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape
from ruamel.yaml import YAML

from lib import translation
from plugins.alexa4p3 import Alexa4P3, WebInterface
from plugins.alexa4p3 import action as action_module
from plugins.alexa4p3.action import AlexaActions
from plugins.alexa4p3.device import AlexaDevice, AlexaDevices


def test_load_command_returns_real_json_values(tmp_path):
    directives = tmp_path / 'plugins' / 'alexa4p3' / 'directives'
    directives.mkdir(parents=True)
    payload = {'enabled': False, 'value': None, 'label': 'Fan\'s "mode" \\ test | example'}
    (directives / 'Example.cmd').write_text(
        'apiurl|/localhost:9001\ndescription|Example\njson|' + json.dumps(payload) + '\n', encoding='utf-8'
    )
    plugin = SimpleNamespace(sh=SimpleNamespace(get_basedir=lambda: str(tmp_path)), logger=Mock())
    plugin.load_command_let = lambda name, path: Alexa4P3.load_command_let(plugin, name, path)

    response = json.loads(Alexa4P3.load_cmd_2_webIf(plugin, 'Example'))

    assert response[0]['Status'] == 'OK'
    assert json.loads(response[0]['payload']) == payload


def test_load_command_reports_missing_file(tmp_path):
    plugin = SimpleNamespace(sh=SimpleNamespace(get_basedir=lambda: str(tmp_path)), logger=Mock())
    plugin.load_command_let = lambda name, path: Alexa4P3.load_command_let(plugin, name, path)

    response = json.loads(Alexa4P3.load_cmd_2_webIf(plugin, 'Missing'))

    assert response[0]['Status'] == 'failure'
    assert response[0]['value1']
    plugin.logger.error.assert_called_once()


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js is required to exercise the web interface script')
def test_command_selection_displays_latest_response():
    plugin = SimpleNamespace(
        sh=SimpleNamespace(get_basedir=lambda: str(Path(__file__).resolve().parents[3])), logger=Mock()
    )
    plugin.load_command_let = lambda name, path: Alexa4P3.load_command_let(plugin, name, path)
    responses = [Alexa4P3.load_cmd_2_webIf(plugin, 'AdjustVolume'), Alexa4P3.load_cmd_2_webIf(plugin, 'SetMute')]
    script_path = Path(__file__).resolve().parents[1] / 'webif' / 'static' / 'js' / 'test_handler.js'
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const elements = {};
global.document = {getElementById(id) {
    if (!elements[id]) elements[id] = {value: '', style: {}, dataset: {}};
    return elements[id];
}};
global.myCodeMirrorConf = {
    value: '',
    setValue(value) { this.value = value; },
    lineCount() { return 1; },
    setCursor() {}
};
const requests = [];
global.$ = {ajax(options) { requests.push(options); }};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
global.reloadCmds = () => {};
const [adjustVolume, setMute] = JSON.parse(process.argv[2]);
const legacyPayload = JSON.parse(setMute)[0].payload.split("'").join('"').split('\\').join('');
assert.strictEqual(JSON.parse(legacyPayload).directive.payload.mute, true);
LoadCommand('AdjustVolume');
requests[0].success(adjustVolume);
assert.strictEqual(JSON.parse(myCodeMirrorConf.value).directive.payload.volumeDefault, false);
LoadCommand('AdjustVolume');
LoadCommand('SetMute');
requests[2].success(setMute);
requests[1].success(adjustVolume);
requests[1].error();
assert.strictEqual(document.getElementById('txtCmdName').value, 'SetMute');
assert.strictEqual(JSON.parse(myCodeMirrorConf.value).directive.payload.mute, true);
assert.strictEqual(document.getElementById('txtresult').value, 'OK');
LoadCommand('Missing');
requests[3].success(JSON.stringify([{Status: 'failure', value1: 'Cannot load command'}]));
assert.strictEqual(document.getElementById('txtresult').value, 'Cannot load command');
assert.strictEqual(document.getElementById('txtCmdName').value, 'SetMute');
"""
    result = subprocess.run(
        [shutil.which('node'), '-e', script, str(script_path), json.dumps(responses)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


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


def test_action_catalog_renders_registered_actions_and_related_attributes(monkeypatch):
    plugin_dir = Path(__file__).resolve().parents[1]
    definitions = YAML(typ='safe').load((plugin_dir / 'plugin.yaml').read_text(encoding='utf-8'))['item_attributes']
    definitions['alexa_power_invert']['description']['en'] = '<script>unsafe</script>'
    monkeypatch.setattr(action_module, 'action_func_registry', action_module.action_func_registry.copy())

    @action_module.alexa(
        'TestCatalogAction',
        'TestCatalogAction',
        'value',
        'Alexa.Test',
        [],
        '3',
        item_attributes=('alexa_power_invert',),
    )
    def test_catalog_action(self, payload):
        return payload

    logger, proto, devices = Mock(), SimpleNamespace(log=[]), AlexaDevices()
    actions = AlexaActions(None, logger, devices, proto)
    plugin = SimpleNamespace(
        devices=devices,
        actions=actions,
        metadata=SimpleNamespace(itemdefinitions=definitions),
        get_sh=lambda: SimpleNamespace(get_defaultlanguage=lambda: 'en'),
        _proto=proto,
        action_count_v2=0,
        action_count_v3=0,
    )
    env = Environment(
        loader=ChoiceLoader(
            [
                FileSystemLoader(plugin_dir / 'webif' / 'templates'),
                DictLoader({'base_plugin.html': '{{ tab5title }}{{ self.bodytab5() }}'}),
            ]
        ),
        autoescape=False,
    )
    env.globals['_'] = lambda text: text
    webif = WebInterface.__new__(WebInterface)
    webif.plugin, webif.tplenv = plugin, env
    html = webif.index()
    entries = re.findall(r'<tr class="action-catalog-entry".*?</tr>', html, re.DOTALL)
    rendered_names = [
        unescape(re.search(r'<th scope="row"><strong>(.*?)</strong>', entry).group(1)) for entry in entries
    ]
    assert set(rendered_names) == set(actions.actions)
    assert len(rendered_names) == len(actions.actions)
    power = entries[rendered_names.index('ReportPower')]
    for name in ('alexa_power_min', 'alexa_power_max', 'alexa_power_precision', 'alexa_power_invert'):
        assert f'<code>{name}</code>' in power
    assert '&lt;script&gt;unsafe&lt;/script&gt;' in power
    assert '<script>unsafe</script>' not in html
    assert '<code>alexa_item_range</code>' in entries[rendered_names.index('SetVolume')]
    assert '<code>alexa_mode_preset</code>' in entries[rendered_names.index('SetMode')]
    assert '<code>alexa_inputs</code>' in entries[rendered_names.index('SelectInput')]
    assert '<code>alexa_toggle_config</code>' in entries[rendered_names.index('TurnToggleOn')]
    assert '<code>alexa_power_invert</code>' in entries[rendered_names.index('TestCatalogAction')]
    assert 'No action-specific attributes documented' in entries[rendered_names.index('AcceptGrant')]
    assert '<code>alexa_name</code>' in html
    assert 'id="action-catalog-filter"' in html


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

    base = '{{ tab2title }}{{ tab3title }}{{ tab4title }}{{ tab5title }}{{ self.headtable() }}'
    base += '{{ self.bodytab1() }}{{ self.bodytab2() }}{{ self.bodytab3() }}{{ self.bodytab4() }}{{ self.bodytab5() }}'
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
    assert 'Actions Alexa disponibles' in html
    assert 'data-json-invalid="La structure JSON n\'est pas valide"' in html
    assert 'data-missing-stream="Vous devez activer au moins un flux."' in html
