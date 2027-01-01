#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2023-     Alexander Schwithal
#  Copyright 2026-     Michael Wenzel               wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Devices, features and commands of the ViCare backend, without any connection.
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

import json
import re
from dataclasses import dataclass, field
from typing import Any

# features of a gateway which describe the connected devices
DEVICE_LIST = 'gateway.devices'


class CommandError(ValueError):
    """A command can not be sent with the given value."""


@dataclass
class Device:
    """A device with its features by lower case name."""

    gateway: str
    id: str
    info: dict[str, Any] = field(default_factory=dict)
    features: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def type(self) -> str:
        """Return the type, e.g. heating."""
        return str(self.info.get('type') or self.info.get('deviceType') or '')

    @property
    def online(self) -> bool:
        """Return whether the device is connected to its gateway."""
        return str(self.info.get('status', '')).lower() == 'online'

    def matches(self, device_id: str | None) -> bool:
        """
        Return whether this is the wanted device.

        :param device_id: id, '<serial number of the gateway>/<id>' or None for any device
        """
        return device_id is None or device_id.lower() in (self.id.lower(), f'{self.gateway}/{self.id}'.lower())


def build_devices(gateway: str, features: list[dict[str, Any]], known: dict[str, dict[str, Any]]) -> list[Device]:
    """
    Sort the features of a gateway by device.

    :param gateway: serial number of the gateway
    :param features: features as delivered by the backend
    :param known: additional information by device id
    :return: devices, the features of the gateway itself are those of a device without id
    """
    devices: dict[str, Device] = {}

    def get_device(device_id: str) -> Device:
        if device_id not in devices:
            devices[device_id] = Device(gateway, device_id, dict(known.get(device_id, {})))
        return devices[device_id]

    for feature in features:
        name = feature['feature']
        if name == DEVICE_LIST:
            for info in feature.get('properties', {}).get('devices', {}).get('value', []):
                get_device(str(info['id'])).info.update(info)
        get_device(str(feature.get('deviceId') or '')).features[name.lower()] = feature
    return list(devices.values())


def is_usable(feature: dict[str, Any]) -> bool:
    """Return whether the device supports the feature and has values for it."""
    return bool(feature.get('isEnabled', True) and feature.get('isReady', True))


def find_value(data: Any, path: list[Any]) -> Any:
    """
    Return the value at a path of keys (in any case) and list indexes.

    :param data: nested dicts and lists
    :param path: keys and indexes
    :return: value, a LookupError is raised if there is none
    """
    for part in path:
        if isinstance(data, list):
            try:
                data = data[int(part)]
            except ValueError:
                raise LookupError(part) from None
        elif isinstance(data, dict):
            data = data[_find_key(data, part)]
        else:
            raise LookupError(part)
    return data


def get_property_path(name: str) -> list[str]:
    """
    Return the path to a property.

    :param name: name of the property, optionally followed by keys or indexes inside its value, e.g. 'day.0'
    :return: path for find_value
    """
    key, *rest = name.split('.')
    return [key, 'value', *rest]


def get_default_path(properties: dict[str, Any]) -> list[str]:
    """
    Return the path to the property which is meant if none is named.

    :param properties: properties of a feature
    :return: path for find_value, a LookupError with a description is raised if there are several candidates
    """
    if 'value' in properties:
        return ['value', 'value']
    if len(properties) == 1:
        return [*properties, 'value']
    raise LookupError(f'vicare_property has to be one of: {", ".join(properties) or "none"}')


def _find_key(data: dict[str, Any], wanted: Any) -> str:
    for key in data:
        if key.lower() == str(wanted).lower():
            return key
    raise LookupError(wanted)


def build_command(feature: dict[str, Any], path: list[Any], value: Any) -> tuple[str, dict[str, Any]] | None:
    """
    Check a value and return what has to be sent.

    :param feature: feature with the command
    :param path: name of the command, optionally followed by 'params' and the name of a parameter
    :param value: value of the item
    :return: url and parameters or None if there is nothing to send, a CommandError is raised for invalid values
    """
    commands = feature.get('commands') or {}
    try:
        name = _find_key(commands, path[0])
    except LookupError:
        raise CommandError(f'unknown command {path[0]}, available: {", ".join(commands) or "none"}') from None
    command = commands[name]
    specs: dict[str, Any] = command.get('params') or {}

    if not specs:
        # a command without a value is triggered by true
        if not value:
            return None
        params = {}
    else:
        params = _get_params(specs, path, value)
    if not command.get('isExecutable', True):
        raise CommandError(f'{name} is not possible at the moment')

    _complete_params(feature, name, specs, params)
    return command['uri'], {param: _check_value(param, value, specs[param]) for param, value in params.items()}


def _complete_params(feature: dict[str, Any], name: str, specs: dict[str, Any], params: dict[str, Any]) -> None:
    """Add the required parameters, which the item does not set, with their current values."""
    for param, spec in specs.items():
        if param not in params and spec.get('required'):
            # e.g. the shift of a heating curve if only the slope is changed
            current = (feature.get('properties') or {}).get(param, {}).get('value')
            if current is None:
                raise CommandError(f'{name} needs the parameter {param}')
            params[param] = current


def _get_params(specs: dict[str, Any], path: list[Any], value: Any) -> dict[str, Any]:
    """Assign the value of an item to the parameters of a command."""
    names = [part for part in path[1:] if str(part).lower() != 'params']
    if names:
        try:
            return {_find_key(specs, names[-1]): value}
        except LookupError:
            raise CommandError(f'unknown parameter {names[-1]}, available: {", ".join(specs)}') from None

    values = _parse_json(value)
    if isinstance(values, dict):
        try:
            return {_find_key(specs, param): param_value for param, param_value in values.items()}
        except LookupError:
            pass
    if len(specs) == 1:
        return {next(iter(specs)): value}
    raise CommandError(f'the value has to be a dict with these parameters: {", ".join(specs)}')


def _parse_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _check_value(name: str, value: Any, spec: dict[str, Any]) -> Any:
    kind = str(spec.get('type', '')).lower()
    constraints = spec.get('constraints') or {}
    if kind in ('number', 'integer'):
        return _check_number(name, value, constraints)
    if kind == 'boolean':
        return _check_bool(name, value)
    if kind == 'string':
        return _check_string(name, str(value), constraints)
    value = _parse_json(value)
    if kind == 'schedule':
        _check_schedule(name, value, constraints)
    return value


def _check_number(name: str, value: Any, constraints: dict[str, Any]) -> int | float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise CommandError(f'{name}: {value!r} is not a number') from None
    low, high = constraints.get('min'), constraints.get('max')
    if not (low is None or number >= low) or not (high is None or number <= high):
        raise CommandError(f'{name}: {value} is not between {low} and {high}')
    step = constraints.get('stepping')
    if step:
        number = float(round(round(number / step) * step, 6))
    return int(number) if number.is_integer() else number


def _check_bool(name: str, value: Any) -> bool:
    text = str(value).lower()
    if text in ('true', '1', 'on'):
        return True
    if text in ('false', '0', 'off'):
        return False
    raise CommandError(f'{name}: {value!r} is not a bool')


def _check_string(name: str, value: str, constraints: dict[str, Any]) -> str:
    allowed = constraints.get('enum')
    if allowed:
        for entry in allowed:
            if entry.lower() == value.lower():
                return entry
        raise CommandError(f'{name}: {value!r} is not allowed, possible values: {", ".join(allowed)}')
    if not constraints.get('minLength', 0) <= len(value) <= constraints.get('maxLength', len(value)):
        raise CommandError(f'{name}: the length of {value!r} is not allowed')
    pattern = constraints.get('regEx')
    if pattern and not re.search(pattern, value):
        raise CommandError(f'{name}: {value!r} does not match {pattern}')
    return value


def _check_entry(name: str, day: str, entry: Any, modes: list[str] | None) -> None:
    """Check one entry of a schedule."""
    if not isinstance(entry, dict) or not {'mode', 'start', 'end'} <= entry.keys():
        raise CommandError(f'{name}: an entry for {day} needs mode, start and end')
    if modes and entry['mode'] not in modes:
        raise CommandError(f'{name}: unknown mode {entry["mode"]}, possible values: {", ".join(modes)}')


def _check_schedule(name: str, value: Any, constraints: dict[str, Any]) -> None:
    """Check modes and number of the entries, everything else is checked by the backend."""
    if not isinstance(value, dict) or not all(isinstance(entries, list) for entries in value.values()):
        raise CommandError(f'{name}: a dict with a list of entries for each day is needed')
    modes, limit = constraints.get('modes'), constraints.get('maxEntries')
    for day, entries in value.items():
        if limit and len(entries) > limit:
            raise CommandError(f'{name}: more than {limit} entries for {day}')
        for entry in entries:
            _check_entry(name, day, entry, modes)
