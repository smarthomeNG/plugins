"""The web interface lists the registers read and written, with their last values, and SunSpec devices."""

import pathlib

import cherrypy
import jinja2
import pytest

from lib.shyaml import yaml_load

from plugins.modbus import webif
from plugins.modbus.tests.sunspec_rig import image, model
from plugins.modbus.tests.test_async_io import Simulator, rig_for, wait_until
from tests.sdp_harness import load_plugin

BASE = jinja2.DictLoader(
    {
        'base_plugin.html': '{% block headtable %}{% endblock %}'
        '{{ tab1title }}{% block bodytab1 %}{% endblock %}'
        '{{ tab2title }}{% block bodytab2 %}{% endblock %}'
        '{{ tab3title }}{% block bodytab3 %}{% endblock %}'
    }
)


@pytest.fixture
def simulator():
    server = Simulator()
    try:
        yield server
    finally:
        server.close()


def web(plugin) -> webif.WebInterface:
    """Web interface of ``plugin`` rendering the plugin templates into a minimal base page."""
    templates = pathlib.Path(webif.__file__).parent / 'templates'
    env = jinja2.Environment(
        loader=jinja2.ChoiceLoader([BASE, jinja2.FileSystemLoader(templates)]), extensions=['jinja2.ext.i18n']
    )
    env.install_null_translations()
    interface = webif.WebInterface.__new__(webif.WebInterface)
    interface.plugin = plugin
    interface.logger = plugin.logger
    interface.tplenv = env
    interface.items = plugin._sh.items
    return interface


def render(plugin, **params) -> str:
    return web(plugin).index(**params)


def test_index_shows_read_and_written_registers(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator, cycle=0)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        assert 'registers to read</strong> (4)' in render(plugin)

        plugin._trigger_async_read()
        wait_until(lambda: rig.item('dev.value')() == 123.4)
        rig.item('dev.value')(43.2, 'test')
        wait_until(lambda: simulator.registers[0] == 432)

        html = render(plugin)
    finally:
        plugin.stop()

    assert 'registers to write</strong> (2)' in html
    assert 'HoldingRegister' in html
    assert 'InputRegister' in html
    assert 'dev.value' in html
    assert 'uint16' in html
    assert '123.4' in html
    assert '432' in html


def test_sunspec_scan_lists_the_points_of_the_device(tmp_path, modbus_server):
    body = [0] * 50
    body[12], body[13] = 1234, 0xFFFF
    registers = image(40000, model(1, [0x4163, 0x6D65] + [0] * 64), model(103, body), model(123, [0] * 24))
    server = modbus_server(1, {40000: [registers[a] for a in sorted(registers)]})
    rig = load_plugin(
        str(tmp_path),
        'plugins.modbus',
        'Modbus',
        'dev:\n    poll:\n        type: bool\n        modbusPoll: true\n',
        params={'host': server.host, 'port': server.port, 'cycle': 0, 'slaveUnit': 1},
    )
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        assert '103.W' not in render(plugin)

        html = render(plugin, sunspec_unit='1')
    finally:
        plugin.stop()

    assert 'inverter_three_phase' in html
    assert '103.W' in html
    assert '123.4' in html
    assert '1.Mn' in html and 'Acme' in html


def test_sunspec_scan_reports_devices_without_sunspec(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator, cycle=0)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        html = render(plugin, sunspec_unit='7')
    finally:
        plugin.stop()

    assert 'no SunSpec marker' in html


@pytest.fixture
def sunspec_device(tmp_path, modbus_server):
    """Running plugin on a SunSpec device (maker 'Acme'), its structs directory below ``tmp_path``."""
    body = [0] * 50
    body[12], body[13] = 1234, 0xFFFF
    registers = image(40000, model(1, [0x4163, 0x6D65] + [0] * 64), model(103, body), model(123, [0] * 24))
    server = modbus_server(1, {40000: [registers[a] for a in sorted(registers)]})
    rig = load_plugin(
        str(tmp_path),
        'plugins.modbus',
        'Modbus',
        'dev:\n    poll:\n        type: bool\n        modbusPoll: true\n',
        params={'host': server.host, 'port': server.port, 'cycle': 0, 'slaveUnit': 1},
    )
    rig.sh._structs_dir = str(tmp_path / 'structs')
    rig.plugin.run()
    wait_until(lambda: rig.plugin.connected)
    yield rig
    rig.plugin.stop()


def request(monkeypatch, method: str) -> None:
    monkeypatch.setattr(cherrypy.request, 'method', method, raising=False)


def export(interface, **form) -> str:
    """Submit the export form; returns the page the browser is redirected to."""
    with pytest.raises(cherrypy.HTTPRedirect):
        interface.export_sunspec(csrf=interface.csrf_token, **form)
    return interface.index()


def test_sunspec_tab_offers_the_export_only_after_listing_a_device(sunspec_device):
    interface = web(sunspec_device.plugin)
    assert 'action="export_sunspec"' not in interface.index()

    html = interface.index(sunspec_unit='1')

    assert 'action="export_sunspec"' in html
    assert 'value="acme"' in html
    assert interface.csrf_token in html


def test_sunspec_export_writes_the_listed_device_into_the_structs_directory(sunspec_device, tmp_path, monkeypatch):
    interface = web(sunspec_device.plugin)
    interface.index(sunspec_unit='1')
    request(monkeypatch, 'POST')

    html = export(interface, name='wr')

    written = yaml_load(str(tmp_path / 'structs' / 'modbus_sunspec.yaml'))['wr']
    assert written['inverter_three_phase']['W']['modBusDirection@instance'] == 'read'
    assert written['controls']['WMaxLimPct']['modBusDirection@instance'] == 'read'
    assert 'modBusUnit@instance' not in written['inverter_three_phase']['W']
    assert 'my.modbus_sunspec.wr' in html
    assert 'my.modbus_sunspec.wr' not in interface.index()


def test_sunspec_export_takes_the_writable_choice_and_names_a_foreign_unit(sunspec_device, tmp_path, monkeypatch):
    plugin = sunspec_device.plugin
    monkeypatch.setattr(plugin, '_slaveUnit', 7)
    interface = web(plugin)
    interface.index(sunspec_unit='1')
    request(monkeypatch, 'POST')

    export(interface, name='wr', writable='1')

    written = yaml_load(str(tmp_path / 'structs' / 'modbus_sunspec.yaml'))['wr']
    assert written['inverter_three_phase']['W']['modBusUnit@instance'] == 1
    assert written['controls']['WMaxLimPct']['modBusDirection@instance'] == 'read_write'


@pytest.mark.parametrize(
    'listed, name, message', [(False, 'wr', 'list a SunSpec device first'), (True, 'a.b', 'only letters')]
)
def test_sunspec_export_reports_why_nothing_was_written(sunspec_device, tmp_path, monkeypatch, listed, name, message):
    interface = web(sunspec_device.plugin)
    if listed:
        interface.index(sunspec_unit='1')
    request(monkeypatch, 'POST')

    html = export(interface, name=name)

    assert message in html
    assert not (tmp_path / 'structs').exists()


@pytest.mark.parametrize('method, token, status', [('GET', None, 405), ('POST', 'wrong', 403)])
def test_sunspec_export_needs_a_post_with_the_page_token(sunspec_device, tmp_path, monkeypatch, method, token, status):
    interface = web(sunspec_device.plugin)
    interface.index(sunspec_unit='1')
    request(monkeypatch, method)

    with pytest.raises(cherrypy.HTTPError) as error:
        interface.export_sunspec(csrf=token or interface.csrf_token, name='wr')

    assert error.value.status == status
    assert not (tmp_path / 'structs').exists()
