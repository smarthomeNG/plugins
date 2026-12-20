"""Conversion of SNMP values into item values."""

import ipaddress
from datetime import timedelta

import pytest
from puresnmp.types import Counter, Gauge, IpAddress, TimeTicks
from x690.types import Integer, ObjectIdentifier, OctetString

from plugins.snmp.converter import ConversionError, brother_records, convert, describe, error_state_names
from plugins.snmp.tests.base import BROTHER_MAINTENANCE


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (Integer(-3), -3),
        (Counter(4711), 4711),
        (Gauge(42), 42),
        (TimeTicks(timedelta(seconds=12.34)), 12.34),
        (OctetString(b'45 C/113 F'), 45),
        (OctetString(b'12.5 %'), 0.125),
        (OctetString(b'1.5 GB'), 1.5),
        (OctetString(b'1200 RPM'), 1200),
        (OctetString(b'17'), 17),
        (OctetString(b'3.14159'), 3.14),
        (OctetString(b'21,5 \xb0C'), 21.5),
    ],
)
def test_value_gives_number(value, expected):
    assert convert(value, 'value') == expected


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        (b'1e3', 1000),
        (b'1.2e3', 1200),
        (b'-1.5E2', -150),
        (b'.5', 0.5),
        (b',5 %', 0.005),
        (b'1e3 RPM', 1000),
        (b'5 EUR', 5),
    ],
)
def test_value_with_exponent_or_without_leading_digit(raw, expected):
    assert convert(OctetString(raw), 'value') == expected


@pytest.mark.parametrize('raw', [b'9007199254740993', b'-9007199254740993', b'18446744073709551615'])
def test_value_keeps_large_integer_text_exact(raw):
    result = convert(OctetString(raw), 'value')

    assert isinstance(result, int)
    assert result == int(raw)


@pytest.mark.parametrize('value', [OctetString(b'abc'), OctetString(b''), IpAddress(ipaddress.IPv4Address('10.0.0.1'))])
def test_value_without_number_raises(value):
    with pytest.raises(ConversionError):
        convert(value, 'value')


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (OctetString('Müller'.encode()), 'Müller'),
        (OctetString(b'M\xfcller'), 'Müller'),
        (OctetString(b'MFC-L2860DWE\x00\x00 '), 'MFC-L2860DWE'),
        (IpAddress(ipaddress.IPv4Address('192.168.2.94')), '192.168.2.94'),
        (ObjectIdentifier('1.3.6.1.4.1.2435'), '1.3.6.1.4.1.2435'),
        (Integer(5), '5'),
        (TimeTicks(timedelta(hours=26, seconds=3.5)), '1 day, 2:00:03'),
    ],
)
def test_string_gives_text(value, expected):
    assert convert(value, 'string') == expected


@pytest.mark.parametrize(
    ('raw', 'expected'), [(b'4d 46 43', 'MFC'), (b'4D4643', 'MFC'), (b'4d:c3:bc', 'Mü'), (b'MFC-L2860', 'MFC-L2860')]
)
def test_hex_string_decodes_hex_digits(raw, expected):
    assert convert(OctetString(raw), 'hex-string') == expected


def test_mac_address():
    assert convert(OctetString(bytes.fromhex('001ba9010203')), 'mac-address') == '00:1b:a9:01:02:03'


def test_mac_address_of_number_raises():
    with pytest.raises(ConversionError):
        convert(Integer(1), 'mac-address')


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (IpAddress(ipaddress.IPv4Address('192.168.2.94')), '192.168.2.94'),
        (OctetString(bytes([192, 168, 2, 94])), '192.168.2.94'),
        (OctetString(b'192.168.2.94'), '192.168.2.94'),
        (OctetString(ipaddress.ip_address('fe80::1').packed), 'fe80::1'),
    ],
)
def test_ip_address(value, expected):
    assert convert(value, 'ip-address') == expected


@pytest.mark.parametrize('raw', [b'2001:db8::ffff:1', b'fe80::12:3456:78'])
def test_ip_address_text_of_16_characters(raw):
    assert len(raw) == 16
    assert convert(OctetString(raw), 'ip-address') == raw.decode()


def test_ip_address_of_text_raises():
    with pytest.raises(ConversionError):
        convert(OctetString(b'printer'), 'ip-address')


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        (b'\x00', []),
        (b'\x20', ['lowToner']),
        (b'\x88\x00', ['lowPaper', 'doorOpen']),
        (b'\x00\x02', ['overduePreventMaint']),
        (b'\x00\x01\x80', ['bit15', 'bit16']),
    ],
)
def test_error_state_names(raw, expected):
    assert error_state_names(raw) == expected


def test_error_state_by_item_type():
    value = OctetString(b'\x88\x00')

    assert convert(value, 'error-state', 'str') == 'lowPaper, doorOpen'
    assert convert(value, 'error-state', 'list') == ['lowPaper', 'doorOpen']
    assert convert(value, 'error-state', 'num') == 0x8800
    assert convert(OctetString(b'\x00'), 'error-state', 'str') == ''


def test_brother_records_of_mfc_l2860dwe():
    assert brother_records(BROTHER_MAINTENANCE) == {'63': 1, '41': 10000, '11': 4, '31': 1, '6f': 9900, '81': 100}


@pytest.mark.parametrize(('code', 'expected'), [('6f', 9900), ('6F', 9900), ('41', 10000), ('11', 4)])
def test_brother_gives_value_of_code(code, expected):
    assert convert(OctetString(BROTHER_MAINTENANCE), 'brother', code=code) == expected


def test_brother_unknown_code_lists_codes():
    with pytest.raises(ConversionError, match='63, 41, 11, 31, 6f, 81'):
        convert(OctetString(BROTHER_MAINTENANCE), 'brother', code='99')


@pytest.mark.parametrize('raw', [b'\x41\x01\x04\x00\x00', b'\x41\x01\x02\x00\x00\x27\x10\xff'])
def test_brother_malformed_value_raises(raw):
    with pytest.raises(ConversionError):
        brother_records(raw)


def test_unknown_prop_raises():
    with pytest.raises(ConversionError):
        convert(Integer(1), 'mac-adress')


def test_describe_octet_string_has_hex_dump():
    assert describe(OctetString(b'MFC\x00')) == {'type': 'OctetString', 'value': 'MFC', 'hex': '4d 46 43 00'}


def test_describe_timeticks_shows_seconds():
    assert describe(TimeTicks(timedelta(seconds=90)))['value'] == '90 s (0:01:30)'
