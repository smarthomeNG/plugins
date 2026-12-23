#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019-     Michael Wenzel               wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.    https://github.com/smarthomeNG//
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#########################################################################
"""
Conversion of SNMP values into item values.

All functions take the value as received by puresnmp (an x690 type) or its pythonized form.
"""

import ipaddress
import re
import string
from datetime import timedelta
from typing import Any

from x690.types import X690Type

PROPS = ('value', 'string', 'hex-string', 'mac-address', 'ip-address', 'error-state', 'brother')

#: Bits of hrPrinterDetectedErrorState (RFC 3805), bit 0 is the most significant bit of the first octet
PRINTER_ERROR_BITS = (
    'lowPaper',
    'noPaper',
    'lowToner',
    'noToner',
    'doorOpen',
    'jammed',
    'offline',
    'serviceRequested',
    'inputTrayMissing',
    'outputTrayMissing',
    'markerSupplyMissing',
    'outputNearFull',
    'outputFull',
    'inputTrayEmpty',
    'overduePreventMaint',
)

_NUMBER = re.compile(r'[-+]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][-+]?\d+)?')
#: what may follow a number
_UNIT = re.compile(r'[%°µA-Za-z]\S*(?:\s.*)?')
_INTEGER = re.compile(r'[-+]?\d+')
_HEX_TEXT = re.compile(r'^(?:[0-9a-fA-F]{2}[\s:.-]?)+$')
_PADDING = '\x00' + string.whitespace


class ConversionError(ValueError):
    """The SNMP value cannot be converted as the item attribute ``snmp_prop`` demands."""


def pythonize(value: Any) -> Any:
    """
    Return the Python value of an SNMP value.

    :param value: x690 type as returned by puresnmp, or an already pythonized value
    :return: bytes, int, str, IP address, timedelta or None
    """
    return value.pythonize() if isinstance(value, X690Type) else value


def decode_text(raw: bytes) -> str:
    """
    Decode an OctetString as text.

    :param raw: the octets
    :return: the text as UTF-8, else as Latin-1, without surrounding NUL characters and whitespace
    """
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    return text.strip(_PADDING)


def hex_dump(raw: bytes) -> str:
    """Return the octets as hex digits separated by spaces."""
    return raw.hex(' ')


def _number(value: Any) -> int | float:
    """
    Convert a number or a text like ``'45 C'`` or ``'12.5 %'`` into a number.

    A percentage is returned as fraction (``'12.5 %'`` gives 0.125), a temperature in °C and
    a speed in RPM as int.
    """
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, timedelta):
        return value.total_seconds()
    text = decode_text(value) if isinstance(value, bytes) else str(value)
    stripped = text.strip()
    match = _NUMBER.match(stripped)
    rest = stripped[match.end() :].lstrip() if match else ''
    if match is None or (rest and not _UNIT.fullmatch(rest)):
        raise ConversionError(f'no number in {text!r}')
    number_text = match.group().replace(',', '.')
    unit = rest[:1].lower()
    if not unit and _INTEGER.fullmatch(number_text):
        return int(number_text)
    number = float(number_text)
    if unit in ('c', 'r'):
        return int(number)
    if unit == '%':
        return round(number / 100, 3)
    if unit in ('m', 'g', 't'):
        return round(number, 3)
    if not unit and number.is_integer() and '.' not in number_text:
        return int(number)
    return round(number, 2)


def _string(value: Any) -> str:
    if isinstance(value, bytes):
        return decode_text(value)
    if value is None:
        return ''
    if isinstance(value, timedelta):
        return str(timedelta(seconds=int(value.total_seconds())))
    return str(value)


def _hex_string(value: Any) -> str:
    if not isinstance(value, bytes):
        return _string(value)
    text = value.decode('latin-1').strip()
    if text and _HEX_TEXT.match(text):
        return decode_text(bytes.fromhex(re.sub(r'[\s:.-]', '', text)))
    return decode_text(value)


def _mac_address(value: Any) -> str:
    if not isinstance(value, bytes):
        raise ConversionError(f'{value!r} is no MAC address')
    return value.hex(':')


def _ip_address(value: Any) -> str:
    if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(value)
    try:
        return str(ipaddress.ip_address(_string(value)))
    except ValueError:
        pass
    if isinstance(value, bytes) and len(value) in (4, 16):
        return str(ipaddress.ip_address(value))
    raise ConversionError(f'{value!r} is no IP address')


def error_state_names(raw: bytes) -> list[str]:
    """
    Return the names of the bits set in a hrPrinterDetectedErrorState value.

    :param raw: the octets of the value
    :return: names as in RFC 3805, ``bitN`` for bits not defined there
    """
    names = []
    for index in range(len(raw) * 8):
        if raw[index // 8] & (0x80 >> (index % 8)):
            names.append(PRINTER_ERROR_BITS[index] if index < len(PRINTER_ERROR_BITS) else f'bit{index}')
    return names


def _error_state(value: Any, item_type: str) -> Any:
    if not isinstance(value, bytes):
        raise ConversionError(f'{value!r} is no error state')
    if item_type == 'num':
        return int.from_bytes(value, 'big')
    names = error_state_names(value)
    return names if item_type == 'list' else ', '.join(names)


def brother_records(raw: bytes) -> dict[str, int]:
    """
    Split a Brother maintenance value into its records.

    The OctetStrings under ``1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5`` hold records of 7 octets: code, 0x01,
    0x04, 4 octets big endian value; the value ends with 0xff.

    :param raw: the octets of the value
    :return: value per code as two lowercase hex digits
    :raises ConversionError: if the octets do not follow this format
    """
    records = {}
    pos = 0
    while pos < len(raw) and raw[pos] != 0xFF:
        record = raw[pos : pos + 7]
        if len(record) < 7 or record[2] != 4:
            raise ConversionError(f'no Brother record at offset {pos} of {hex_dump(raw)}')
        records[f'{record[0]:02x}'] = int.from_bytes(record[3:7], 'big')
        pos += 7
    return records


def _brother(value: Any, code: str | None) -> int:
    if not isinstance(value, bytes):
        raise ConversionError(f'{value!r} is no Brother maintenance value')
    if not code:
        raise ConversionError('snmp_brother_code is missing')
    records = brother_records(value)
    try:
        return records[code.lower().zfill(2)]
    except KeyError:
        raise ConversionError(f'code {code} not in Brother value, codes: {", ".join(records)}') from None


def convert(value: Any, prop: str, item_type: str = 'foo', code: str | None = None) -> Any:
    """
    Convert an SNMP value into the item value.

    :param value: x690 type as returned by puresnmp, or an already pythonized value
    :param prop: how to convert, one of :data:`PROPS`
    :param item_type: type of the item; ``error-state`` gives a list, a number or a string depending on it
    :param code: record code for ``brother``
    :return: the item value
    :raises ConversionError: if the value cannot be converted
    """
    value = pythonize(value)
    if prop == 'value':
        return _number(value)
    if prop == 'string':
        return _string(value)
    if prop == 'hex-string':
        return _hex_string(value)
    if prop == 'mac-address':
        return _mac_address(value)
    if prop == 'ip-address':
        return _ip_address(value)
    if prop == 'error-state':
        return _error_state(value, item_type)
    if prop == 'brother':
        return _brother(value, code)
    raise ConversionError(f'unknown snmp_prop {prop!r}')


def describe(value: Any) -> dict[str, Any]:
    """
    Describe an SNMP value for display.

    :param value: x690 type as returned by puresnmp
    :return: dict with the SNMP type, the value as text and, for OctetStrings, the hex dump
    """
    python = pythonize(value)
    result: dict[str, Any] = {'type': type(value).__name__, 'value': _string(python), 'hex': ''}
    if isinstance(python, bytes):
        result['hex'] = hex_dump(python)
    elif isinstance(python, timedelta):
        result['value'] = f'{python.total_seconds():g} s ({_string(python)})'
    return result
