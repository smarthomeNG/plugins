"""
Export a listed SunSpec device as an item struct.

The struct holds one sub-struct per model and repeated group, with an item per point the device has a
value for. Items bind by ``modBusSunSpec``, so the plugin finds the points again wherever the device
places its models.
"""

from __future__ import annotations

import pathlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from . import attributes
from .profiles import StructTree, write_struct
from .sunspec import DeviceListing, ModelListing, PathElement, Row, SunSpecError

FILE_NAME = 'modbus_sunspec.yaml'
_HEADER_POINTS = ('ID', 'L')
_TEXT_DATATYPES = ('string', 'ipv4')
_NAME = re.compile(r'[A-Za-z0-9_]+')
_COMMON_MODEL = 1
_NAME_POINTS = ('Mn', 'Md')


@dataclass(frozen=True)
class ExportOptions:
    """
    How exported items bind their points.

    :param writable: writable points get ``modBusDirection: read_write`` instead of ``read``
    :param unit: unit id written to every item; None leaves it to the plugin's ``slaveUnit``
    """

    writable: bool = False
    unit: int | None = None


@dataclass(frozen=True)
class ExportResult:
    """
    A struct written to the structs directory.

    :param struct: name items include it by
    :param points: number of items bound to a point
    :param replaced: the file already held a struct of this name
    """

    path: pathlib.Path
    struct: str
    points: int
    replaced: bool


def export(
    listing: DeviceListing, name: str, structs_dir: pathlib.Path, options: ExportOptions = ExportOptions()
) -> ExportResult:
    """
    Write the device of ``listing`` as struct ``name`` into ``structs_dir``.

    :param name: struct name, letters, digits and ``_``
    :raises SunSpecError: unusable name, or the listing has no point with a value
    """
    if not _NAME.fullmatch(name):
        raise SunSpecError(f'struct name {name!r}: only letters, digits and _')
    tree, points = to_struct(listing.models, options)
    if not points:
        raise SunSpecError('nothing to export: no point of the device has a value')
    path = structs_dir / FILE_NAME
    replaced = write_struct(path, name, tree)
    return ExportResult(path, f'my.{path.stem}.{name}', points, replaced)


def default_name(listing: DeviceListing) -> str:
    """Struct name from manufacturer and model of the common model; ``sunspec`` if the device names neither."""
    values = {
        row.ref.path[-1]: str(row.value)
        for model in listing.models
        if model.location.model == _COMMON_MODEL and model.location.instance == 1
        for row in model.rows
        if row.value is not None
    }
    text = ' '.join(values.get(point, '') for point in _NAME_POINTS)
    return '_'.join(re.findall(r'[a-z0-9]+', text.lower())) or 'sunspec'


def to_struct(models: Sequence[ModelListing], options: ExportOptions = ExportOptions()) -> tuple[StructTree, int]:
    """Struct tree of the points with a value, and their number; models without any are left out."""
    tree: StructTree = {}
    points = 0
    for listing in models:
        rows = [row for row in listing.rows if _exported(row)]
        if not rows:
            continue
        node = tree.setdefault(_model_name(listing, tree), {})
        for row in rows:
            *groups, point = _item_names(row.ref.path)
            parent = node
            for group in groups:
                parent = parent.setdefault(group, {})
            parent[point] = _item(row, options)
        points += len(rows)
    return tree, points


def _model_name(listing: ModelListing, taken: StructTree) -> str:
    """Item name of a model: its definition name, numbered from the second instance, with its id if taken."""
    name = _item_name(listing.definition.name)
    if listing.location.instance > 1:
        name = f'{name}_{listing.location.instance}'
    return f'{name}_{listing.location.model}' if name in taken else name


def _item_name(name: str) -> str:
    """A definition's name as item name (``lithium-ion-module`` -> ``lithium_ion_module``)."""
    return name.replace('-', '_')


def _item_names(path: Sequence[PathElement]) -> list[str]:
    """Item names of a point path; a repetition index is part of its group's name (``module_2``)."""
    names: list[str] = []
    for element in path:
        if isinstance(element, int):
            names[-1] = f'{names[-1]}_{element}'
        else:
            names.append(_item_name(element))
    return names


def _exported(row: Row) -> bool:
    """A point with a value that is data: no model header and no scale factor (applied automatically)."""
    header = len(row.ref.path) == 1 and row.ref.path[0] in _HEADER_POINTS
    return row.value not in (None, '') and not header and row.point.type != 'sunssf'


def _item(row: Row, options: ExportOptions) -> StructTree:
    point = row.point
    text = (point.datatype or '').startswith(_TEXT_DATATYPES)
    item: StructTree = {'type': 'str' if text else 'num'}
    label = ' '.join(part for part in (point.label, f'[{point.units}]' if point.units else '') if part)
    if label:
        item['name'] = label
    item[f'{attributes.SUNSPEC}@instance'] = str(row.ref)
    if options.unit is not None:
        item[f'{attributes.UNIT}@instance'] = options.unit
    direction = 'read_write' if point.writable and options.writable else 'read'
    item[f'{attributes.DIRECTION}@instance'] = direction
    if point.writable:
        item['remark'] = f'writable ({attributes.DIRECTION}: read_write)'
    return item
