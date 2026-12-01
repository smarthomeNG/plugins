"""A listed SunSpec device exports to an item struct the plugin reads and writes through."""

import asyncio
import pathlib
from dataclasses import replace
from datetime import datetime

import pytest

from lib.shyaml import yaml_load
from tests.sdp_harness import load_plugin

from plugins.modbus import sunspec, sunspec_export
from plugins.modbus.profiles import write_struct
from plugins.modbus.tests.profile_rig import expand_structs, running
from plugins.modbus.tests.sunspec_rig import image, model, reader
from plugins.modbus.tests.test_async_io import wait_until
from plugins.modbus.tests.test_shipped_structs import item_paths

_NOT_AVAILABLE = {'int16': [0x8000], 'sunssf': [0x8000], 'int32': [0x8000, 0], 'int64': [0x8000, 0, 0, 0]}


def not_available(model_id: int, length: int) -> list[int]:
    """Body of ``length`` registers in which no point of the model has a value."""
    definition = sunspec.default_catalog().get(model_id)
    body = [0xFFFF] * length
    for located in sunspec.layout(definition, [model_id, length, *body]).values():
        point, start = located.point, located.offset - sunspec.HEADER
        if start < 0:
            continue
        if point.type == 'string':
            words = [0] * point.size
        elif point.type == 'float32':
            words = [0x7FC0, 0]
        else:
            words = _NOT_AVAILABLE.get(point.type, [0xFFFF] * point.size)
        body[start : start + point.size] = words
    return body


COMMON = model(1, [0x4163, 0x6D65] + not_available(1, 66)[2:])  # Mn = 'Acme'


def inverter(watts: int, scale: int) -> list[int]:
    """Model 103 with every point "not available" except W and its scale factor."""
    body = not_available(103, 50)
    body[12], body[13] = watts, scale & 0xFFFF
    return model(103, body)


def controls(limit: int) -> list[int]:
    """Model 123 with only WMaxLimPct (writable) and its scale factor."""
    body = not_available(123, 24)
    body[3], body[21] = limit, 0
    return model(123, body)


def holding(*models: list[int]) -> dict[int, list[int]]:
    registers = image(40000, *models)
    return {40000: [registers[a] for a in sorted(registers)]}


def listing(*models: list[int], unit: int = 1) -> sunspec.DeviceListing:
    """Listing of a device holding ``models``."""
    found = asyncio.run(sunspec.list_device(reader(image(40000, *models)), sunspec.default_catalog()))
    return sunspec.DeviceListing(unit, datetime.now(), tuple(found))


def exported(tmp_path: pathlib.Path, device: sunspec.DeviceListing, name: str = 'wr', **options) -> dict:
    """Struct definitions as SmartHomeNG loads them after exporting ``device`` with ``ExportOptions(**options)``."""
    result = sunspec_export.export(device, name, tmp_path / 'structs', sunspec_export.ExportOptions(**options))
    return {f'my.{result.path.stem}': yaml_load(str(result.path), ordered=True)}


ITEMS = 'dev:\n    struct: my.modbus_sunspec.wr\n'


def test_exported_struct_reads_the_values_of_the_device(tmp_path, modbus_server):
    models = (COMMON, inverter(1234, -1))
    server = modbus_server(1, holding(*models))

    with running(tmp_path, server, ITEMS, exported(tmp_path, listing(*models))) as rig:
        assert rig.item('dev.inverter_three_phase.W')() == 123.4
        assert rig.item('dev.common.Mn')() == 'Acme'


def test_export_leaves_out_unavailable_points_headers_and_scale_factors(tmp_path):
    structs = exported(tmp_path, listing(COMMON, inverter(1234, -1)))

    tree = structs['my.modbus_sunspec']['wr']

    assert list(tree['inverter_three_phase']) == ['W']
    assert not {'ID', 'L'} & set(tree['common'])


def test_exported_item_names_its_point_and_label(tmp_path):
    tree = exported(tmp_path, listing(COMMON, inverter(1234, -1)))['my.modbus_sunspec']['wr']

    assert tree['inverter_three_phase']['W'] == {
        'type': 'num',
        'name': 'Watts [W]',
        'modBusSunSpec@instance': '103.W',
        'modBusDirection@instance': 'read',
    }
    assert tree['common']['Mn']['type'] == 'str'


def test_export_is_read_only_unless_writable(tmp_path):
    point = exported(tmp_path, listing(controls(80)))['my.modbus_sunspec']['wr']['controls']['WMaxLimPct']

    assert point['modBusDirection@instance'] == 'read'
    assert point['remark'] == 'writable (modBusDirection: read_write)'


def test_writable_export_writes_the_device(tmp_path, modbus_server):
    server = modbus_server(1, holding(controls(80)))
    structs = exported(tmp_path, listing(controls(80)), writable=True)

    with running(tmp_path, server, ITEMS, structs) as rig:
        item = rig.item('dev.controls.WMaxLimPct')
        item(55, 'test')
        wait_until(lambda: server.holding(40007) == [55])


def mppt(module_watts: list[int]) -> list[int]:
    """Model 160 with only the DC power of each module."""
    body = not_available(160, 8 + 20 * len(module_watts))
    body[2], body[6] = 0, len(module_watts)
    for index, watts in enumerate(module_watts):
        body[8 + 20 * index + 11] = watts
    return model(160, body)


def test_repeated_groups_and_second_models_keep_their_item_addresses(tmp_path, modbus_server):
    models = (mppt([100, 200]), inverter(11, 0), inverter(22, 0))
    server = modbus_server(1, holding(*models))

    with running(tmp_path, server, ITEMS, exported(tmp_path, listing(*models))) as rig:
        assert rig.item('dev.mppt.module_1.DCW')() == 100
        assert rig.item('dev.mppt.module_2.DCW')() == 200
        assert rig.item('dev.inverter_three_phase.W')() == 11
        assert rig.item('dev.inverter_three_phase_2.W')() == 22


def test_models_sharing_a_name_stay_apart(tmp_path):
    first, second = listing(inverter(11, 0)).models[0], listing(inverter(22, 0)).models[0]
    renamed = replace(second, location=replace(second.location, model=113, instance=1))

    tree, points = sunspec_export.to_struct((first, renamed))

    assert list(tree) == ['inverter_three_phase', 'inverter_three_phase_113']
    assert points == 2


def test_unit_is_written_only_if_given(tmp_path):
    tree = exported(tmp_path, listing(COMMON), unit=126)['my.modbus_sunspec']['wr']

    assert tree['common']['Mn']['modBusUnit@instance'] == 126
    assert 'modBusUnit@instance' not in exported(tmp_path, listing(COMMON))['my.modbus_sunspec']['wr']['common']['Mn']


def test_export_keeps_other_structs_and_reports_a_replacement(tmp_path):
    first = sunspec_export.export(listing(COMMON), 'one', tmp_path)
    second = sunspec_export.export(listing(COMMON), 'two', tmp_path)
    again = sunspec_export.export(listing(inverter(1, 0)), 'one', tmp_path)

    assert (first.replaced, second.replaced, again.replaced) == (False, False, True)
    assert (first.struct, first.points) == ('my.modbus_sunspec.one', 1)
    assert set(yaml_load(str(first.path))) == {'one', 'two'}


@pytest.mark.parametrize('name', ['', 'a.b', '../x', 'with space'])
def test_export_rejects_unusable_struct_names(tmp_path, name):
    with pytest.raises(sunspec.SunSpecError, match='name'):
        sunspec_export.export(listing(COMMON), name, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    'device',
    [sunspec.DeviceListing(1, datetime.now(), error='no marker'), sunspec.DeviceListing(1, datetime.now())],
    ids=['failed scan', 'no models'],
)
def test_export_without_values_writes_nothing(tmp_path, device):
    with pytest.raises(sunspec.SunSpecError, match='nothing to export'):
        sunspec_export.export(device, 'wr', tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    'registers, expected',
    [
        ([0x4163, 0x6D65] + [0] * 14 + [0x5354, 0x5020, 0x3135, 0x2D35, 0x3000] + [0] * 45, 'acme_stp_15_50'),
        ([], 'sunspec'),
    ],
    ids=['maker and model', 'no common model'],
)
def test_default_name_comes_from_the_common_model(registers, expected):
    models = (model(1, registers),) if registers else (inverter(1, 0),)

    assert sunspec_export.default_name(listing(*models)) == expected


def full_listing(definition: sunspec.ModelDef) -> sunspec.ModelListing:
    """Every point of ``definition`` with a value, repeated groups twice."""

    def paths(group, prefix):
        yield from ((prefix + (point.name,), point) for point in group.points if point.datatype)
        for sub in group.groups:
            indices = [()] if sub.count is None else [(1,), (2,)]
            for index in indices:
                yield from paths(sub, prefix + (sub.name, *index))

    rows = tuple(
        sunspec.Row(sunspec.PointRef(definition.id, 1, path), point, 0, 1)
        for path, point in paths(definition.group, ())
    )
    return sunspec.ModelListing(sunspec.ModelLocation(definition.id, 1, 0, 0), definition, rows)


def test_every_model_of_the_definitions_creates_all_its_items(tmp_path):
    models = [full_listing(definition) for definition in sunspec.default_catalog().models.values()]
    tree, points = sunspec_export.to_struct(models, sunspec_export.ExportOptions(writable=True))
    path = tmp_path / 'structs' / sunspec_export.FILE_NAME
    write_struct(path, 'wr', tree)
    structs = {'my.modbus_sunspec': yaml_load(str(path), ordered=True)}

    rig = load_plugin(
        str(tmp_path),
        'plugins.modbus',
        'Modbus',
        expand_structs(ITEMS, tmp_path, structs),
        params={'host': '127.0.0.1', 'port': 1, 'cycle': 0},
    )

    paths = item_paths(tree, 'dev')
    assert len(paths) > points > 1000
    assert not [path for path in paths if rig.item(path) is None]
    assert not [message for message in rig.logs.messages() if 'ignored' in message or 'invalid' in message]


@pytest.mark.parametrize(
    'options, name, unit',
    [([], 'acme', None), (['--name', 'wr', '--unit', '1', '--writable'], 'wr', 1)],
    ids=['defaults', 'name, unit, writable'],
)
def test_command_line_exports_a_device(tmp_path, modbus_server, capsys, options, name, unit):
    server = modbus_server(1, holding(COMMON, controls(80)))

    sunspec.main(
        ['export', '--host', server.host, '--port', str(server.port), '--structs-dir', str(tmp_path), *options]
    )

    struct = yaml_load(str(tmp_path / sunspec_export.FILE_NAME))[name]
    point = struct['controls']['WMaxLimPct']
    assert point.get('modBusUnit@instance') == unit
    assert point['modBusDirection@instance'] == ('read_write' if '--writable' in options else 'read')
    assert f'my.modbus_sunspec.{name}' in capsys.readouterr().out


def test_command_line_reports_devices_without_sunspec(tmp_path, modbus_server):
    server = modbus_server(1, {})

    with pytest.raises(SystemExit, match='no SunSpec marker'):
        sunspec.main(['export', '--host', server.host, '--port', str(server.port), '--structs-dir', str(tmp_path)])

    assert not list(tmp_path.glob('*.yaml'))
