from copy import deepcopy
from datetime import timezone
from pathlib import Path
import re
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ruamel.yaml import YAML

import lib.metadata
from lib.item.item import Item
from lib.metadata import Metadata
from plugins.alexa4p3 import Alexa4P3
from plugins.alexa4p3.action import AlexaAction, AlexaActions
from plugins.alexa4p3 import p3_action
from plugins.alexa4p3.controller_config import controller_config
from plugins.alexa4p3.device import AlexaDevice, AlexaDevices
from plugins.alexa4p3.service import AlexaRequestHandler
from tests.common import register_shng_log_levels
from tests.mock.core import MockSmartHome


class MockItem:
    def __init__(self, value, path='test.item'):
        self.value = value
        self.property = SimpleNamespace(path=path, name='item')
        self.conf = {}

    def __call__(self, value=None, caller=None):
        if value is not None:
            self.value = value
        return self.value

    def cast(self, value):
        return value


def make_action(func, device_items):
    action = AlexaAction(
        sh=None,
        logger=SimpleNamespace(info=lambda *args, **kwargs: None),
        devices=SimpleNamespace(get=lambda device_id: SimpleNamespace(action_items={}, id=device_id)),
        func=func,
        action_name=func.alexa_action_name,
        directive_type=func.alexa_directive_type,
        response_type=func.alexa_response_type,
        namespace=func.alexa_namespace,
        properties=func.alexa_properties,
        payload_version=func.alexa_payload_version,
        proto=SimpleNamespace(addEntry=lambda *args, **kwargs: None),
    )
    action.items = lambda device_id: device_items
    action.p3_respond = lambda directive: {'value': action.response_Value}
    return action


@pytest.mark.parametrize(
    ('attribute', 'namespace', 'instance'),
    [
        ('alexa_mode_config', 'Alexa.ModeController', 'GarageDoor.Position'),
        ('alexa_toggle_config', 'Alexa.ToggleController', 'Fan.Oscillate'),
    ],
)
def test_documented_controller_config_loads_as_item_attribute(monkeypatch, attribute, namespace, instance):
    documentation = (Path(__file__).parents[1] / 'user_doc.rst').read_text(encoding='utf-8')
    examples = re.findall(r'(?m)^\.\. code:: yaml\n\n((?:    .*\n|\n)+)', documentation)
    example = next(block for block in examples if f'{attribute}:' in block)
    config = next(iter(YAML(typ='safe').load(dedent(example)).values()))

    register_shng_log_levels()
    sh = MockSmartHome()
    monkeypatch.setattr(lib.metadata, 'all_itemdefinitions', lib.metadata.all_itemdefinitions.copy())
    Metadata(sh, 'alexa4p3', 'plugin')
    item = Item(sh, sh.items, 'controller', config, items_instance=sh.items)
    assert isinstance(item.conf[attribute], dict)
    assert not list(item.return_children())

    logger, proto, devices = Mock(), Mock(), AlexaDevices()
    actions = AlexaActions(sh, logger, devices, proto)
    plugin = SimpleNamespace(
        logger=logger,
        _proto=proto,
        devices=devices,
        actions=actions,
        action_count_v2=0,
        action_count_v3=0,
        _pause_item_path=None,
    )
    Alexa4P3.parse_item(plugin, item)
    device = devices.all()[0]
    assert device.validate(logger, proto)
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = devices, actions, logger, proto
    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    assert any(cap['interface'] == namespace and cap.get('instance') == instance for cap in capabilities)


def test_garage_door_preset_discovery_commands_and_state(monkeypatch):
    documentation = (Path(__file__).parents[1] / 'user_doc.rst').read_text(encoding='utf-8')
    examples = re.findall(r'(?m)^\.\. code:: yaml\n\n((?:    .*\n|\n)+)', documentation)
    example = next(block for block in examples if 'alexa_mode_preset:' in block)
    config = next(iter(YAML(typ='safe').load(dedent(example)).values()))
    register_shng_log_levels()
    sh = MockSmartHome()
    monkeypatch.setattr(lib.metadata, 'all_itemdefinitions', lib.metadata.all_itemdefinitions.copy())
    Metadata(sh, 'alexa4p3', 'plugin')
    item = Item(sh, sh.items, 'garage_position', config, items_instance=sh.items)
    assert item.conf['alexa_mode_preset'] == 'garage_door'
    assert 'alexa_mode_config' not in item.conf

    logger, proto, devices = Mock(), Mock(), AlexaDevices()
    actions = AlexaActions(sh, logger, devices, proto)
    plugin = SimpleNamespace(
        logger=logger,
        _proto=proto,
        devices=devices,
        actions=actions,
        action_count_v2=0,
        action_count_v3=0,
        _pause_item_path=None,
    )
    Alexa4P3.parse_item(plugin, item)
    device = devices.all()[0]
    assert device.validate(logger, proto)
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = devices, actions, logger, proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    mode = next(cap for cap in capabilities if cap['interface'] == 'Alexa.ModeController')
    assert mode['instance'] == 'GarageDoor.Position'
    assert [entry['value'] for entry in mode['configuration']['supportedModes']] == [
        'Position.Up',
        'Position.Down',
        'Position.Unknown',
    ]
    assert [
        (mapping['actions'], mapping['directive']['payload']['mode']) for mapping in mode['semantics']['actionMappings']
    ] == [
        (['Alexa.Actions.Open', 'Alexa.Actions.Raise'], 'Position.Up'),
        (['Alexa.Actions.Close', 'Alexa.Actions.Lower'], 'Position.Down'),
    ]

    for value in ('Position.Up', 'Position.Down'):
        header = {
            'namespace': 'Alexa.ModeController',
            'name': 'SetMode',
            'instance': 'GarageDoor.Position',
            'messageId': 'message',
            'payloadVersion': '3',
        }
        payload = {'mode': value}
        handler.p3_handle_control(
            header, payload, {'header': header, 'endpoint': {'endpointId': device.id}, 'payload': payload}
        )
        assert item() == value
        assert handler.respond.call_args.args[0]['event']['header']['name'] == 'Response'

    item('Position.Unknown', 'test')
    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': device.id}}
    )
    prop = next(p for p in report['context']['properties'] if p['namespace'] == 'Alexa.ModeController')
    assert prop['instance'] == 'GarageDoor.Position'
    assert prop['value'] == 'Position.Unknown'


def test_mode_preset_validation_and_custom_override():
    item = MockItem('Position.Down')
    item.conf = {'alexa_mode_preset': 'garage_door'}
    custom = controller_config(item, 'alexa_mode_config')
    custom['instance'] = 'Custom.Position'
    assert controller_config(item, 'alexa_mode_config')['instance'] == 'GarageDoor.Position'
    item.conf['alexa_mode_config'] = custom
    assert controller_config(item, 'alexa_mode_config')['instance'] == 'Custom.Position'
    item.conf['alexa_mode_config'] = None
    with pytest.raises(ValueError, match='must be a mapping'):
        controller_config(item, 'alexa_mode_config')
    del item.conf['alexa_mode_config']
    item.conf['alexa_mode_preset'] = 'unknown'
    with pytest.raises(ValueError, match='Unsupported alexa_mode_preset'):
        controller_config(item, 'alexa_mode_config')


def test_battery_level_discovery_and_read_only_state(monkeypatch):
    documentation = (Path(__file__).parents[1] / 'user_doc.rst').read_text(encoding='utf-8')
    examples = re.findall(r'(?m)^\.\. code:: yaml\n\n((?:    .*\n|\n)+)', documentation)
    example = next(block for block in examples if 'ReportBatteryLevel' in block)
    config = next(iter(YAML(typ='safe').load(dedent(example)).values()))
    register_shng_log_levels()
    sh = MockSmartHome()
    monkeypatch.setattr(lib.metadata, 'all_itemdefinitions', lib.metadata.all_itemdefinitions.copy())
    Metadata(sh, 'alexa4p3', 'plugin')
    item = Item(sh, sh.items, 'battery_level', config, items_instance=sh.items)
    logger, proto, devices = Mock(), Mock(), AlexaDevices()
    actions = AlexaActions(sh, logger, devices, proto)
    plugin = SimpleNamespace(
        logger=logger,
        _proto=proto,
        devices=devices,
        actions=actions,
        action_count_v2=0,
        action_count_v3=0,
        _pause_item_path=None,
    )
    Alexa4P3.parse_item(plugin, item)
    device = devices.all()[0]
    assert device.validate(logger, proto)
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = devices, actions, logger, proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    battery = next(cap for cap in capabilities if cap['interface'] == 'Alexa.RangeController')
    assert battery['instance'] == 'Battery.Charge'
    assert battery['properties']['retrievable'] is True
    assert battery['properties']['proactivelyReported'] is False
    assert battery['properties']['nonControllable'] is True
    assert battery['configuration']['supportedRange'] == {'minimumValue': 0, 'maximumValue': 100, 'precision': 0.01}
    assert battery['configuration']['unitOfMeasure'] == 'Alexa.Unit.Percent'

    def battery_report():
        header = {'name': 'ReportState', 'namespace': 'Alexa', 'correlationToken': 'test-token'}
        handler.p3_handle_control(header, {}, {'header': header, 'endpoint': {'endpointId': device.id}})
        return handler.respond.call_args.args[0]

    error = battery_report()
    assert error['event']['header']['name'] == 'ErrorResponse'
    assert error['event']['header']['correlationToken'] == 'test-token'
    assert error['event']['payload']['type'] == 'INTERNAL_ERROR'
    logger.error.assert_called()
    for value, expected in ((0, 0), (42.567, 42.57), (100, 100)):
        item(value, 'mqtt')
        prop = next(p for p in battery_report()['context']['properties'] if p['namespace'] == 'Alexa.RangeController')
        assert prop['instance'] == 'Battery.Charge'
        assert prop['value'] == expected
        assert prop['timeOfSample'] == (
            item.property.last_update.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        )
    for value in (-1, 101, float('nan')):
        item(value, 'mqtt')
        logger.reset_mock()
        assert battery_report()['event']['header']['name'] == 'ErrorResponse'
        logger.error.assert_called()

    item(42, 'mqtt')
    for name in ('SetRangeValue', 'AdjustRangeValue'):
        header = {
            'namespace': 'Alexa.RangeController',
            'name': name,
            'instance': 'Battery.Charge',
            'payloadVersion': '3',
            'messageId': 'message',
        }
        payload = {'rangeValue': 100, 'rangeValueDelta': 20}
        handler.p3_handle_control(
            header, payload, {'header': header, 'endpoint': {'endpointId': device.id}, 'payload': payload}
        )
        assert item() == 42
        assert handler.respond.call_args.args[0]['event']['header']['name'] == 'ErrorResponse'


def test_power_measurement_discovery_and_read_only_state(monkeypatch):
    documentation = (Path(__file__).parents[1] / 'user_doc.rst').read_text(encoding='utf-8')
    examples = re.findall(r'(?m)^\.\. code:: yaml\n\n((?:    .*\n|\n)+)', documentation)
    example = next(block for block in examples if 'ReportPower' in block)
    config = next(iter(YAML(typ='safe').load(dedent(example)).values()))
    register_shng_log_levels()
    sh = MockSmartHome()
    monkeypatch.setattr(lib.metadata, 'all_itemdefinitions', lib.metadata.all_itemdefinitions.copy())
    Metadata(sh, 'alexa4p3', 'plugin')
    item = Item(sh, sh.items, 'solar_power', config, items_instance=sh.items)
    assert item.conf.pop('alexa_power_precision') == 0.01
    assert item.conf['alexa_power_invert'] is False
    logger, proto, devices = Mock(), Mock(), AlexaDevices()
    actions = AlexaActions(sh, logger, devices, proto)
    plugin = SimpleNamespace(
        logger=logger,
        _proto=proto,
        devices=devices,
        actions=actions,
        action_count_v2=0,
        action_count_v3=0,
        _pause_item_path=None,
    )
    Alexa4P3.parse_item(plugin, item)
    device = devices.all()[0]
    assert device.validate(logger, proto)
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = devices, actions, logger, proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    power = next(cap for cap in capabilities if cap['interface'] == 'Alexa.RangeController')
    assert power['instance'] == 'Power.Measurement'
    assert power['properties'] == {
        'supported': [{'name': 'rangeValue'}],
        'proactivelyReported': False,
        'retrievable': True,
        'nonControllable': True,
    }
    assert power['configuration'] == {
        'supportedRange': {'minimumValue': -100, 'maximumValue': 30000, 'precision': 0.01}
    }

    def report():
        header = {'name': 'ReportState', 'namespace': 'Alexa', 'correlationToken': 'test-token'}
        handler.p3_handle_control(header, {}, {'header': header, 'endpoint': {'endpointId': device.id}})
        return handler.respond.call_args.args[0]

    assert report()['event']['header']['name'] == 'ErrorResponse'
    for value, expected in ((-100, -100), (-42.567, -42.57), (0, 0), (1234.567, 1234.57), (30000, 30000)):
        item(value, 'mqtt')
        prop = next(p for p in report()['context']['properties'] if p['namespace'] == 'Alexa.RangeController')
        assert prop['instance'] == 'Power.Measurement'
        assert prop['value'] == expected
        assert prop['timeOfSample'] == (
            item.property.last_update.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        )
    for value in (-101, 30001, float('nan'), float('inf')):
        item(value, 'mqtt')
        logger.reset_mock()
        assert report()['event']['header']['name'] == 'ErrorResponse'
        logger.error.assert_called()

    item(1234, 'mqtt')
    for name in ('SetRangeValue', 'AdjustRangeValue'):
        header = {
            'namespace': 'Alexa.RangeController',
            'name': name,
            'instance': 'Power.Measurement',
            'payloadVersion': '3',
            'messageId': 'message',
        }
        payload = {'rangeValue': 100, 'rangeValueDelta': 20}
        handler.p3_handle_control(
            header, payload, {'header': header, 'endpoint': {'endpointId': device.id}, 'payload': payload}
        )
        assert item() == 1234
        assert handler.respond.call_args.args[0]['event']['header']['name'] == 'ErrorResponse'

    for minimum, maximum in (
        (None, 30000),
        (-100, None),
        (100, 100),
        (100, -100),
        (float('nan'), 30000),
        (0, 12.345),
        (-1.005, 12),
    ):
        item.conf['alexa_power_min'], item.conf['alexa_power_max'] = minimum, maximum
        logger.reset_mock()
        endpoints = handler.p3_discover_appliances()['event']['payload']['endpoints']
        assert not endpoints or not any(
            cap['interface'] == 'Alexa.RangeController' for cap in endpoints[0]['capabilities']
        )
        response = report()
        assert response['event']['header']['name'] == 'StateReport'
        assert not any(p['namespace'] == 'Alexa.RangeController' for p in response['context']['properties'])
        logger.error.assert_called()

    item.conf['alexa_power_min'], item.conf['alexa_power_max'] = -1.23, 12.34
    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    power = next(cap for cap in capabilities if cap['interface'] == 'Alexa.RangeController')
    assert power['configuration']['supportedRange'] == {'minimumValue': -1.23, 'maximumValue': 12.34, 'precision': 0.01}
    for value, expected in ((-1.23, -1.23), (-1.229, -1.23), (12.339, 12.34), (12.34, 12.34)):
        item(value, 'mqtt')
        prop = next(p for p in report()['context']['properties'] if p['namespace'] == 'Alexa.RangeController')
        assert prop['value'] == expected

    for precision, minimum, maximum, readings in (
        (0.25, -1.25, 12.5, ((-1.24, -1.25), (0.37, 0.25), (0.38, 0.5), (12.49, 12.5))),
        (1, -1, 12, ((-0.8, -1), (10.6, 11), (12, 12))),
    ):
        item.conf.update({'alexa_power_min': minimum, 'alexa_power_max': maximum, 'alexa_power_precision': precision})
        capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
        power = next(cap for cap in capabilities if cap['interface'] == 'Alexa.RangeController')
        assert power['configuration']['supportedRange'] == {
            'minimumValue': minimum,
            'maximumValue': maximum,
            'precision': precision,
        }
        for value, expected in readings:
            item(value, 'mqtt')
            prop = next(p for p in report()['context']['properties'] if p['namespace'] == 'Alexa.RangeController')
            assert prop['value'] == expected

    for precision, minimum, maximum in (
        (0, -1, 12),
        (-1, -1, 12),
        (float('nan'), -1, 12),
        (float('inf'), -1, 12),
        (True, -1, 12),
        (0.25, -1.2, 12.5),
        (0.25, -1.25, 12.4),
    ):
        item.conf.update({'alexa_power_min': minimum, 'alexa_power_max': maximum, 'alexa_power_precision': precision})
        logger.reset_mock()
        endpoints = handler.p3_discover_appliances()['event']['payload']['endpoints']
        assert not endpoints or not any(
            cap['interface'] == 'Alexa.RangeController' for cap in endpoints[0]['capabilities']
        )
        response = report()
        assert response['event']['header']['name'] == 'StateReport'
        assert not any(p['namespace'] == 'Alexa.RangeController' for p in response['context']['properties'])
        logger.error.assert_called()

    item.conf.update(
        {'alexa_power_min': -100, 'alexa_power_max': 50, 'alexa_power_precision': 1, 'alexa_power_invert': True}
    )
    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    power = next(cap for cap in capabilities if cap['interface'] == 'Alexa.RangeController')
    assert power['configuration']['supportedRange'] == {'minimumValue': -100, 'maximumValue': 50, 'precision': 1}
    for value, expected in ((100, -100), (25.6, -26), (0, 0), (-50, 50)):
        item(value, 'mqtt')
        prop = next(p for p in report()['context']['properties'] if p['namespace'] == 'Alexa.RangeController')
        assert prop['value'] == expected
        assert item() == value
    for value in (101, -51):
        item(value, 'mqtt')
        assert report()['event']['header']['name'] == 'ErrorResponse'
        assert item() == value

    item.conf['alexa_power_invert'] = 'invalid'
    logger.reset_mock()
    endpoints = handler.p3_discover_appliances()['event']['payload']['endpoints']
    assert not endpoints or not any(cap['interface'] == 'Alexa.RangeController' for cap in endpoints[0]['capabilities'])
    assert report()['event']['header']['name'] == 'StateReport'
    logger.error.assert_called()


@pytest.mark.parametrize('action_name', ['ReportBatteryLevel', 'ReportPower'])
def test_measurement_rejects_multiple_sources(action_name):
    device = AlexaDevice('battery')
    device.name, device.description, device.icon = 'Battery', 'Battery', ['OTHER']
    for path in ('first', 'second'):
        item = MockItem(50, path)
        item._name = path
        item.conf = {'alexa_actions': action_name, 'alexa_power_min': -100, 'alexa_power_max': 30000}
        device.register(action_name, item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = (
        devices,
        AlexaActions(None, logger, devices, proto),
        logger,
        proto,
    )
    endpoints = handler.p3_discover_appliances()['event']['payload']['endpoints']
    assert not endpoints or not any(cap['interface'] == 'Alexa.RangeController' for cap in endpoints[0]['capabilities'])
    logger.error.assert_called()
    handler.respond = Mock()
    header = {'name': 'ReportState', 'namespace': 'Alexa'}
    handler.p3_handle_control(header, {}, {'header': header, 'endpoint': {'endpointId': device.id}})
    response = handler.respond.call_args.args[0]
    assert response['event']['header']['name'] == 'StateReport'
    assert not any(p['namespace'] == 'Alexa.RangeController' for p in response['context']['properties'])


@pytest.mark.parametrize(
    ('action_name', 'invalid_config'), [('ReportBatteryLevel', False), ('ReportPower', False), ('ReportPower', True)]
)
def test_invalid_measurement_does_not_block_writable_range(action_name, invalid_config):
    device = AlexaDevice('blind')
    device.name, device.description, device.icon = 'Blind', 'Blind', ['EXTERIOR_BLIND']
    device.retrievable = True
    for path in ('first',) if invalid_config else ('first', 'second'):
        item = MockItem(50, path)
        item._name = path
        item.conf = {
            'alexa_actions': action_name,
            'alexa_power_min': 100 if invalid_config else -100,
            'alexa_power_max': 100 if invalid_config else 30000,
        }
        device.register(action_name, item)
    blind = MockItem(40, 'blind')
    blind._name = 'blind'
    blind.alexa_range = (0, 100)
    blind.conf['alexa_actions'] = 'SetRangeValue'
    device.register('SetRangeValue', blind)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = (
        devices,
        AlexaActions(None, logger, devices, proto),
        logger,
        proto,
    )
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    ranges = [c['instance'] for c in capabilities if c['interface'] == 'Alexa.RangeController']
    assert ranges == ['blind']
    logger.error.assert_called()
    logger.reset_mock()
    header = {'name': 'ReportState', 'namespace': 'Alexa'}
    handler.p3_handle_control(header, {}, {'header': header, 'endpoint': {'endpointId': device.id}})
    report = handler.respond.call_args.args[0]
    assert report['event']['header']['name'] == 'StateReport'
    assert [(p['instance'], p['value']) for p in report['context']['properties'] if 'instance' in p] == [('blind', 40)]
    logger.error.assert_called()
    if not invalid_config:
        assert any(
            'multiple items' in str(call).lower() and action_name in str(call) for call in logger.error.call_args_list
        )


def test_battery_level_and_writable_range_remain_separate():
    register_shng_log_levels()
    sh = MockSmartHome()
    battery = Item(sh, sh.items, 'battery', {'type': 'num'}, items_instance=sh.items)
    battery.conf['alexa_actions'] = 'ReportBatteryLevel'
    battery(65, 'mqtt')
    power = Item(sh, sh.items, 'power', {'type': 'num'}, items_instance=sh.items)
    power.conf.update({'alexa_actions': 'ReportPower', 'alexa_power_min': -100, 'alexa_power_max': 30000})
    power(-50, 'mqtt')
    blind = MockItem(40, 'blind')
    blind._name = 'blind'
    blind.alexa_range = (0, 100)
    blind.conf['alexa_actions'] = 'SetRangeValue'
    device = AlexaDevice('blind')
    device.name, device.description, device.icon = 'Blind', 'Blind', ['EXTERIOR_BLIND']
    device.retrievable = True
    device.register('ReportBatteryLevel', battery)
    device.register('ReportPower', power)
    device.register('SetRangeValue', blind)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = (
        devices,
        AlexaActions(sh, logger, devices, proto),
        logger,
        proto,
    )
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    assert {c['instance'] for c in capabilities if c['interface'] == 'Alexa.RangeController'} == {
        'Battery.Charge',
        'Power.Measurement',
        'blind',
    }
    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': device.id}}
    )
    properties = {
        p['instance']: p['value'] for p in report['context']['properties'] if p['namespace'] == 'Alexa.RangeController'
    }
    assert properties == {'Battery.Charge': 65, 'Power.Measurement': -50, 'blind': 40}

    for instance, expected in (
        ('Battery.Charge', 'ErrorResponse'),
        ('Power.Measurement', 'ErrorResponse'),
        ('blind', 'Response'),
    ):
        header = {
            'namespace': 'Alexa.RangeController',
            'name': 'SetRangeValue',
            'instance': instance,
            'payloadVersion': '3',
            'messageId': 'message',
        }
        payload = {'rangeValue': 75}
        handler.p3_handle_control(
            header, payload, {'header': header, 'endpoint': {'endpointId': device.id}, 'payload': payload}
        )
        assert handler.respond.call_args.args[0]['event']['header']['name'] == expected
    assert battery() == 65
    assert power() == -50
    assert blind() == 75
    power(30001, 'mqtt')
    header = {'name': 'ReportState', 'namespace': 'Alexa'}
    handler.p3_handle_control(header, {}, {'header': header, 'endpoint': {'endpointId': device.id}})
    assert handler.respond.call_args.args[0]['event']['header']['name'] == 'ErrorResponse'


@pytest.mark.parametrize('device_id', ['Battery.Charge', 'Power.Measurement'])
@pytest.mark.parametrize(
    'range_actions', [('SetRangeValue',), ('AdjustRangeValue',), ('SetRangeValue', 'AdjustRangeValue')]
)
def test_measurement_instance_does_not_collide_with_writable_range(device_id, range_actions):
    register_shng_log_levels()
    sh = MockSmartHome()
    battery = Item(sh, sh.items, 'battery', {'type': 'num'}, items_instance=sh.items)
    battery.conf['alexa_actions'] = 'ReportBatteryLevel'
    battery(65, 'mqtt')
    power = Item(sh, sh.items, 'power', {'type': 'num'}, items_instance=sh.items)
    power.conf.update({'alexa_actions': 'ReportPower', 'alexa_power_min': -100, 'alexa_power_max': 30000})
    power(-50, 'mqtt')
    blind = MockItem(40, 'blind')
    blind._name = 'blind'
    blind.alexa_range = (0, 100)
    blind.conf['alexa_actions'] = ' '.join(range_actions)
    device = AlexaDevice(device_id)
    device.name, device.description, device.icon = 'Blind', 'Blind', ['EXTERIOR_BLIND']
    device.retrievable = True
    device.register('ReportBatteryLevel', battery)
    device.register('ReportPower', power)
    for action in range_actions:
        device.register(action, blind)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices, handler.actions, handler.logger, handler._proto = (
        devices,
        AlexaActions(sh, logger, devices, proto),
        logger,
        proto,
    )
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    ranges = [c for c in capabilities if c['interface'] == 'Alexa.RangeController']
    assert len(ranges) == len({c['instance'] for c in ranges}) == 3
    measurements = {c['instance'] for c in ranges if c['properties'].get('nonControllable')}
    assert len(measurements) == 2
    assert device_id not in measurements
    properties = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': device_id}}
    )['context']['properties']
    values = {p['instance']: p['value'] for p in properties if p['namespace'] == 'Alexa.RangeController'}
    assert set(values) == measurements | {device_id}
    assert values[device_id] == 40
    assert sorted(values[instance] for instance in measurements) == [-50, 65]

    for action, payload in [('SetRangeValue', {'rangeValue': 75}), ('AdjustRangeValue', {'rangeValueDelta': 5})]:
        for instance in measurements | {device_id}:
            header = {
                'namespace': 'Alexa.RangeController',
                'name': action,
                'instance': instance,
                'payloadVersion': '3',
                'messageId': 'message',
            }
            handler.p3_handle_control(
                header, payload, {'header': header, 'endpoint': {'endpointId': device_id}, 'payload': payload}
            )
            expected = 'Response' if instance == device_id and action in range_actions else 'ErrorResponse'
            assert handler.respond.call_args.args[0]['event']['header']['name'] == expected
    expected_blind = 75 if 'SetRangeValue' in range_actions else 40
    if 'AdjustRangeValue' in range_actions:
        expected_blind += 5
    assert blind() == expected_blind
    assert battery() == 65
    assert power() == -50


def test_set_volume_maps_percentage_to_item_range():
    item = MockItem(128)
    item.alexa_range = (0, 255)
    action = make_action(p3_action.SetVolume, [item])

    response = action({'endpoint': {'endpointId': 'speaker'}, 'payload': {'volume': 50}})

    assert item() == 127.5
    assert response == {'value': 50}


def test_set_mute_writes_configured_on_off_values():
    item = MockItem(0)
    item.alexa_range = (True, False)
    action = make_action(p3_action.SetMute, [item])

    response = action({'endpoint': {'endpointId': 'speaker'}, 'payload': {'mute': True}})

    assert item() is True
    assert response == {'value': True}


@pytest.mark.parametrize('kind', ['mute', 'toggle'])
@pytest.mark.parametrize(
    ('item_type', 'on', 'off', 'expected_on', 'expected_off'),
    [
        ('bool', 'True', 'False', True, False),
        ('num', '5', '0', 5, 0),
        ('str', 'enabled', 'disabled', 'enabled', 'disabled'),
    ],
)
def test_report_state_casts_configured_on_value(kind, item_type, on, off, expected_on, expected_off):
    register_shng_log_levels()
    sh = MockSmartHome()
    item = Item(sh, sh.items, 'alexa_test', {'type': item_type}, items_instance=sh.items)
    item.alexa_range = (on, off)
    if kind == 'mute':
        namespace, action, property_name = 'Alexa.Speaker', 'SetMute', 'muted'
        item.conf['alexa_actions'] = action
    else:
        namespace, action, property_name = 'Alexa.ToggleController', 'TurnToggleOn', 'toggleState'
        item.conf['alexa_actions'] = 'TurnToggleOn TurnToggleOff'
        item.conf['alexa_toggle_config'] = {
            'instance': 'Fan.Toggle',
            'capabilityResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}]},
        }
    device = AlexaDevice('test')
    for action_name in item.conf['alexa_actions'].split():
        device.register(action_name, item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(sh, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    for state, expected in ((True, expected_on), (False, expected_off)):
        header = {'namespace': namespace, 'payloadVersion': '3', 'messageId': 'message'}
        if kind == 'mute':
            header['name'] = 'SetMute'
            payload = {'mute': state}
        else:
            header.update({'name': 'TurnOn' if state else 'TurnOff', 'instance': 'Fan.Toggle'})
            payload = {}
        directive = {'header': header, 'endpoint': {'endpointId': 'test'}, 'payload': payload}
        handler.p3_handle_control(header, payload, directive)
        assert item() == expected
        assert handler.respond.call_args.args[0]['event']['header']['name'] == 'Response'
        report = handler.p3_ReportState(
            {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'test'}}
        )
        prop = next(p for p in report['context']['properties'] if p['namespace'] == namespace)
        assert prop['name'] == property_name
        assert prop['value'] == (state if kind == 'mute' else 'ON' if state else 'OFF')

    if item_type == 'bool':
        item.alexa_range = ('invalid', 'False')
        logger.reset_mock()
        report = handler.p3_ReportState(
            {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'test'}}
        )
        assert not any(p['namespace'] == namespace for p in report['context']['properties'])
        logger.error.assert_called()


def test_speaker_directives_and_report_state_use_alexa_payload():
    volume = MockItem(40)
    volume._name = 'volume'
    volume.conf = {'alexa_actions': 'SetVolume AdjustVolume'}
    mute = MockItem(False, 'test.mute')
    mute._name = 'mute'
    mute.conf = {'alexa_actions': 'SetMute'}
    device = AlexaDevice('speaker')
    for action, item in [('SetVolume', volume), ('AdjustVolume', volume), ('SetMute', mute)]:
        device.register(action, item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()
    header = {
        'namespace': 'Alexa.Speaker',
        'name': 'AdjustVolume',
        'messageId': 'message',
        'correlationToken': 'token',
        'payloadVersion': '3',
    }
    directive = {
        'header': header,
        'endpoint': {'endpointId': 'speaker'},
        'payload': {'volume': -20, 'volumeDefault': False},
    }

    handler.p3_handle_control(header, directive['payload'], directive)

    assert volume() == 20
    response = handler.respond.call_args.args[0]
    assert response['event']['header']['name'] == 'Response'
    assert response['context']['properties'][0]['value'] == 20

    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'speaker'}}
    )
    properties = {(p['namespace'], p['name']): p['value'] for p in report['context']['properties']}
    assert properties[('Alexa.Speaker', 'volume')] == 20
    assert properties[('Alexa.Speaker', 'muted')] is False


def test_report_state_skips_playback_actions_without_properties():
    playback = MockItem(0, 'test.tv.playback')
    playback._name = 'playback'
    playback.conf = {'alexa_actions': 'Play Stop'}
    power = MockItem(1, 'test.tv.power')
    power._name = 'power'
    power.conf = {'alexa_actions': 'TurnOn'}
    device = AlexaDevice('tv')
    device.register('Play', playback)
    device.register('Stop', playback)
    device.register('TurnOn', power)
    devices = AlexaDevices()
    devices.put(device)
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.logger = Mock()
    handler._proto = Mock()
    handler.actions = AlexaActions(None, handler.logger, devices, handler._proto)

    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'tv'}}
    )

    properties = {(prop['namespace'], prop['name']): prop['value'] for prop in report['context']['properties']}
    assert properties[('Alexa.PowerController', 'powerState')] == 'ON'
    assert ('Alexa.EndpointHealth', 'connectivity') in properties
    assert not any(namespace.startswith('Alexa.Playback') for namespace, _ in properties)
    assert all(name for _, name in properties)


def test_select_input_sets_payload_value():
    item = MockItem('HDMI 1')
    item.conf = {'alexa_inputs': ['HDMI 1', 'HDMI 2']}
    action = make_action(p3_action.SelectInput, [item])

    response = action({'endpoint': {'endpointId': 'tv'}, 'payload': {'input': 'HDMI 2'}})

    assert item() == 'HDMI 2'
    assert response == {'value': 'HDMI 2'}


def test_select_input_checks_all_items_before_writing():
    first = MockItem('HDMI 1')
    first.conf = {'alexa_inputs': ['HDMI 1', 'HDMI 2']}
    second = MockItem('HDMI 1')
    second.conf = {'alexa_inputs': ['HDMI 1']}
    action = make_action(p3_action.SelectInput, [first, second])

    with pytest.raises(ValueError, match='Unsupported input'):
        action({'endpoint': {'endpointId': 'tv'}, 'payload': {'input': 'HDMI 2'}})
    assert first() == 'HDMI 1'
    assert second() == 'HDMI 1'


@pytest.mark.parametrize(
    ('second_inputs', 'advertised'),
    [(None, False), ([], False), (['HDMI 1', 2], False), (['HDMI 1'], False), (['HDMI 1', 'HDMI 2'], True)],
)
def test_input_discovery_requires_consistent_valid_lists(second_inputs, advertised):
    first = MockItem('HDMI 1', 'test.tv.first')
    first._name = 'first'
    first.conf = {'alexa_actions': 'SelectInput', 'alexa_inputs': ['HDMI 1', 'HDMI 2']}
    second = MockItem('HDMI 1', 'test.tv.second')
    second._name = 'second'
    second.conf = {'alexa_actions': 'SelectInput'}
    if second_inputs is not None:
        second.conf['alexa_inputs'] = second_inputs
    power = MockItem(False, 'test.tv.power')
    power._name = 'power'
    power.conf = {'alexa_actions': 'TurnOn'}
    device = AlexaDevice('tv')
    device.name, device.description, device.icon = 'TV', 'TV', ['TV']
    device.register('SelectInput', first)
    device.register('SelectInput', second)
    device.register('TurnOn', power)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    input_capabilities = [cap for cap in capabilities if cap['interface'] == 'Alexa.InputController']
    assert bool(input_capabilities) is advertised
    assert any(cap['interface'] == 'Alexa.PowerController' for cap in capabilities)
    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'tv'}}
    )
    properties = {(p['namespace'], p['name']): p['value'] for p in report['context']['properties']}
    assert (('Alexa.InputController', 'input') in properties) is advertised
    assert properties[('Alexa.PowerController', 'powerState')] == 'OFF'
    if advertised:
        assert properties[('Alexa.InputController', 'input')] == 'HDMI 1'
    if advertised:
        assert input_capabilities[0]['inputs'] == [{'name': 'HDMI 1'}, {'name': 'HDMI 2'}]
        header = {'namespace': 'Alexa.InputController', 'name': 'SelectInput', 'payloadVersion': '3'}
        payload = {'input': 'HDMI 2'}
        directive = {'header': header, 'endpoint': {'endpointId': 'tv'}, 'payload': payload}
        handler.p3_handle_control(header, payload, directive)
        assert first() == second() == 'HDMI 2'
        assert handler.respond.call_args.args[0]['event']['header']['name'] == 'Response'
    else:
        logger.error.assert_called()


def test_change_channel_accepts_channel_object():
    item = MockItem(1)
    action = make_action(p3_action.ChangeChannel, [item])

    response = action({'endpoint': {'endpointId': 'tv'}, 'payload': {'channel': {'number': '42'}}})

    assert item() == '42'
    assert response == {'value': {'number': '42'}}


def test_channel_report_preserves_channel_number_or_call_sign():
    item = MockItem('1', 'test.tv.channel')
    item._name = 'channel'
    item.conf = {'alexa_actions': 'ChangeChannel'}
    device = AlexaDevice('tv')
    device.register('ChangeChannel', item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()
    header = {
        'namespace': 'Alexa.ChannelController',
        'name': 'ChangeChannel',
        'messageId': 'message',
        'correlationToken': 'token',
        'payloadVersion': '3',
    }
    directive = {'header': header, 'endpoint': {'endpointId': 'tv'}, 'payload': {'channel': {'callSign': 'KCTS-TV'}}}

    handler.p3_handle_control(header, directive['payload'], directive)
    assert item() == 'KCTS-TV'
    assert handler.respond.call_args.args[0]['event']['header']['name'] == 'Response'
    report_request = {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'tv'}}
    report = handler.p3_ReportState(report_request)
    channel = next(p for p in report['context']['properties'] if p['namespace'] == 'Alexa.ChannelController')
    assert channel['value'] == {'callSign': 'KCTS-TV'}

    item('13.1')
    report = handler.p3_ReportState(report_request)
    channel = next(p for p in report['context']['properties'] if p['namespace'] == 'Alexa.ChannelController')
    assert channel['value'] == {'number': '13.1'}


def test_conflicting_controller_configs_are_not_discovered_or_executed():
    device = AlexaDevice('fan')
    device.name = 'Fan'
    device.description = 'Fan'
    device.icon = ['FAN']
    first = MockItem(False, 'test.fan.first')
    second = MockItem(False, 'test.fan.second')
    for item, action, asset in (
        (first, 'TurnToggleOn', 'Alexa.Setting.Oscillate'),
        (second, 'TurnToggleOff', 'Alexa.Setting.Light'),
    ):
        item._name = 'toggle'
        item.conf = {
            'alexa_actions': action,
            'alexa_toggle_config': {
                'instance': 'Fan.Toggle',
                'capabilityResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': asset}}]},
            },
        }
        device.register(action, item)
    power = MockItem(False, 'test.fan.power')
    power._name = 'power'
    power.conf = {'alexa_actions': 'TurnOn'}
    device.register('TurnOn', power)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    assert not any(c['interface'] == 'Alexa.ToggleController' for c in capabilities)
    header = {'namespace': 'Alexa.ToggleController', 'name': 'TurnOn', 'instance': 'Fan.Toggle', 'payloadVersion': '3'}
    directive = {'header': header, 'endpoint': {'endpointId': 'fan'}, 'payload': {}}
    handler.p3_handle_control(header, {}, directive)
    assert first() is False
    assert second() is False
    assert handler.respond.call_args.args[0]['event']['header']['name'] == 'ErrorResponse'


@pytest.mark.parametrize('kind', ['mode', 'toggle'])
@pytest.mark.parametrize('difference', ['resources', 'optional_field'])
def test_report_state_excludes_conflicting_controller_instances(kind, difference):
    resources = {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}]}
    if kind == 'mode':
        namespace, attribute = 'Alexa.ModeController', 'alexa_mode_config'
        action, other_action, directive_name = 'SetMode', 'AdjustMode', 'SetMode'
        value, payload = 'Speed.Low', {'mode': 'Speed.High'}
        config = {
            'instance': 'Fan.Conflict',
            'capabilityResources': resources,
            'configuration': {
                'ordered': True,
                'supportedModes': [
                    {'value': 'Speed.Low', 'modeResources': resources},
                    {'value': 'Speed.High', 'modeResources': resources},
                ],
            },
        }
    else:
        namespace, attribute = 'Alexa.ToggleController', 'alexa_toggle_config'
        action, other_action, directive_name = 'TurnToggleOn', 'TurnToggleOff', 'TurnOn'
        value, payload = False, {}
        config = {'instance': 'Fan.Conflict', 'capabilityResources': resources}
    conflicting = deepcopy(config)
    if difference == 'resources':
        conflicting['capabilityResources'] = {
            'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Oscillate'}}]
        }
    else:
        conflicting['semantics'] = None
    separate = deepcopy(config)
    separate['instance'] = 'Fan.Valid'

    device = AlexaDevice('fan')
    device.name, device.description, device.icon = 'Fan', 'Fan', ['FAN']
    for path, name, item_config in (
        ('first', action, config),
        ('second', other_action, conflicting),
        ('valid', action, separate),
    ):
        item = MockItem(value, f'test.fan.{path}')
        item._name = path
        item.conf = {'alexa_actions': name, attribute: item_config}
        device.register(name, item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    assert {c['instance'] for c in capabilities if c['interface'] == namespace} == {'Fan.Valid'}
    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'fan'}}
    )
    properties = [p for p in report['context']['properties'] if p['namespace'] == namespace]
    assert [p['instance'] for p in properties] == ['Fan.Valid']

    header = {'namespace': namespace, 'name': directive_name, 'instance': 'Fan.Conflict', 'payloadVersion': '3'}
    directive = {'header': header, 'endpoint': {'endpointId': 'fan'}, 'payload': payload}
    handler.p3_handle_control(header, payload, directive)
    assert handler.respond.call_args.args[0]['event']['header']['name'] == 'ErrorResponse'


@pytest.mark.parametrize('kind', ['mode', 'toggle'])
@pytest.mark.parametrize('same_action', [True, False])
@pytest.mark.parametrize('missing_config', [True, False])
def test_invalid_sibling_does_not_block_discovered_controller(kind, same_action, missing_config):
    resources = {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}]}
    if kind == 'mode':
        namespace, attribute, instance = 'Alexa.ModeController', 'alexa_mode_config', 'Fan.Speed'
        action, other_action, directive_name = 'SetMode', 'AdjustMode', 'SetMode'
        value, expected, payload = 'Speed.Low', 'Speed.High', {'mode': 'Speed.High'}
        config = {
            'instance': instance,
            'capabilityResources': resources,
            'configuration': {
                'ordered': True,
                'supportedModes': [
                    {'value': 'Speed.Low', 'modeResources': resources},
                    {'value': 'Speed.High', 'modeResources': resources},
                ],
            },
        }
    else:
        namespace, attribute, instance = 'Alexa.ToggleController', 'alexa_toggle_config', 'Fan.Oscillate'
        action, other_action, directive_name = 'TurnToggleOn', 'TurnToggleOff', 'TurnOn'
        value, expected, payload = False, True, {}
        config = {'instance': instance, 'capabilityResources': resources}

    valid = MockItem(value, 'test.fan.valid')
    valid._name = 'valid'
    valid.conf = {'alexa_actions': action, attribute: config}
    sibling = MockItem(value, 'test.fan.invalid')
    sibling._name = 'invalid'
    sibling_action = action if same_action else other_action
    sibling.conf = {'alexa_actions': sibling_action}
    if not missing_config:
        sibling.conf[attribute] = {'instance': instance}
    device = AlexaDevice('fan')
    device.name, device.description, device.icon = 'Fan', 'Fan', ['FAN']
    device.register(action, valid)
    device.register(sibling_action, sibling)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    assert any(c['interface'] == namespace and c.get('instance') == instance for c in capabilities)
    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'fan'}}
    )
    assert [p['instance'] for p in report['context']['properties'] if p['namespace'] == namespace] == [instance]
    logger.reset_mock()
    header = {'namespace': namespace, 'name': directive_name, 'instance': instance, 'payloadVersion': '3'}
    directive = {'header': header, 'endpoint': {'endpointId': 'fan'}, 'payload': payload}
    handler.p3_handle_control(header, payload, directive)

    assert valid() == expected
    assert sibling() == value
    assert handler.respond.call_args.args[0]['event']['header']['name'] == 'Response'
    logger.error.assert_called()


def test_generic_controller_discovery_dispatch_and_state():
    mode = MockItem('Speed.Low', 'test.fan.mode')
    mode._name = 'mode'
    mode.conf = {
        'alexa_actions': 'SetMode AdjustMode',
        'alexa_mode_config': {
            'instance': 'Fan.Speed',
            'capabilityResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}]},
            'configuration': {
                'ordered': True,
                'supportedModes': [
                    {
                        'value': 'Speed.Low',
                        'modeResources': {
                            'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Low'}}]
                        },
                    },
                    {
                        'value': 'Speed.High',
                        'modeResources': {
                            'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Value.High'}}]
                        },
                    },
                ],
            },
        },
    }
    toggle = MockItem(False, 'test.fan.oscillate')
    toggle._name = 'oscillate'
    toggle.conf = {
        'alexa_actions': 'TurnToggleOn TurnToggleOff',
        'alexa_toggle_config': {
            'instance': 'Fan.Oscillate',
            'capabilityResources': {
                'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Oscillate'}}]
            },
        },
    }
    toggle2 = MockItem(False, 'test.fan.light')
    toggle2._name = 'light'
    toggle2.conf = {
        'alexa_actions': 'TurnToggleOn TurnToggleOff',
        'alexa_toggle_config': {
            'instance': 'Fan.Light',
            'capabilityResources': {
                'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Oscillate'}}]
            },
        },
    }
    power = MockItem(False, 'test.fan.power')
    power._name = 'power'
    power.conf = {'alexa_actions': 'TurnOn TurnOff'}
    device = AlexaDevice('fan')
    device.name = 'Fan'
    device.description = 'Fan'
    device.icon = ['FAN']
    device.retrievable = True
    for item in (mode, toggle, toggle2, power):
        for action in item.conf['alexa_actions'].split():
            device.register(action, item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    capabilities = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]['capabilities']
    mode_capability = next(c for c in capabilities if c['interface'] == 'Alexa.ModeController')
    toggle_capabilities = {c['instance'] for c in capabilities if c['interface'] == 'Alexa.ToggleController'}
    assert mode_capability['instance'] == 'Fan.Speed'
    assert mode_capability['configuration'] == mode.conf['alexa_mode_config']['configuration']
    assert toggle_capabilities == {'Fan.Oscillate', 'Fan.Light'}

    def send(namespace, name, payload, instance=None):
        header = {'namespace': namespace, 'name': name, 'messageId': 'message', 'payloadVersion': '3'}
        if instance is not None:
            header['instance'] = instance
        directive = {'header': header, 'endpoint': {'endpointId': 'fan'}, 'payload': payload}
        handler.p3_handle_control(header, payload, directive)
        return handler.respond.call_args.args[0]

    result = send('Alexa.ToggleController', 'TurnOn', {}, 'Fan.Oscillate')
    assert toggle() is True
    assert toggle2() is False
    assert power() is False
    assert result['context']['properties'][0]['instance'] == 'Fan.Oscillate'
    assert result['context']['properties'][0]['value'] == 'ON'

    result = send('Alexa.ToggleController', 'TurnOn', {}, 'Fan.Unknown')
    assert result['event']['header']['name'] == 'ErrorResponse'
    assert toggle2() is False

    send('Alexa.PowerController', 'TurnOn', {})
    assert power() is True

    result = send('Alexa.ModeController', 'AdjustMode', {'modeDelta': 1}, 'Fan.Speed')
    assert mode() == 'Speed.High'
    assert result['context']['properties'][0]['instance'] == 'Fan.Speed'
    assert result['context']['properties'][0]['value'] == 'Speed.High'

    result = send('Alexa.ModeController', 'SetMode', {'mode': 'Speed.Invalid'}, 'Fan.Speed')
    assert result['event']['header']['name'] == 'ErrorResponse'
    assert result['event']['payload']['type'] == 'INVALID_VALUE'
    assert mode() == 'Speed.High'

    report = handler.p3_ReportState(
        {'header': {'name': 'ReportState', 'namespace': 'Alexa'}, 'endpoint': {'endpointId': 'fan'}}
    )
    properties = {(p['namespace'], p.get('instance')): p['value'] for p in report['context']['properties']}
    assert properties[('Alexa.ModeController', 'Fan.Speed')] == 'Speed.High'
    assert properties[('Alexa.ToggleController', 'Fan.Oscillate')] == 'ON'
    assert properties[('Alexa.ToggleController', 'Fan.Light')] == 'OFF'


def test_garage_mode_advertises_open_close_semantics():
    item = MockItem('Position.Down', 'test.garage')
    item._name = 'garage'
    semantics = {
        'actionMappings': [
            {
                '@type': 'ActionsToDirective',
                'actions': ['Alexa.Actions.Open'],
                'directive': {'name': 'SetMode', 'payload': {'mode': 'Position.Up'}},
            },
            {
                '@type': 'ActionsToDirective',
                'actions': ['Alexa.Actions.Close'],
                'directive': {'name': 'SetMode', 'payload': {'mode': 'Position.Down'}},
            },
        ],
        'stateMappings': [
            {'@type': 'StatesToValue', 'states': ['Alexa.States.Open'], 'value': 'Position.Up'},
            {'@type': 'StatesToValue', 'states': ['Alexa.States.Closed'], 'value': 'Position.Down'},
        ],
    }
    item.conf = {
        'alexa_actions': 'SetMode',
        'alexa_mode_config': {
            'instance': 'GarageDoor.Position',
            'capabilityResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}]},
            'configuration': {
                'ordered': False,
                'supportedModes': [
                    {
                        'value': 'Position.Up',
                        'modeResources': {
                            'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Open'}}]
                        },
                    },
                    {
                        'value': 'Position.Down',
                        'modeResources': {
                            'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Close'}}]
                        },
                    },
                ],
            },
            'semantics': semantics,
        },
    }
    device = AlexaDevice('garage')
    device.name = 'Garage'
    device.description = 'Garage'
    device.icon = ['GARAGE_DOOR']
    device.register('SetMode', item)
    devices = AlexaDevices()
    devices.put(device)
    logger, proto = Mock(), Mock()
    handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
    handler.devices = devices
    handler.actions = AlexaActions(None, logger, devices, proto)
    handler.logger = logger
    handler._proto = proto
    handler.respond = Mock()

    endpoint = handler.p3_discover_appliances()['event']['payload']['endpoints'][0]
    assert endpoint['displayCategories'] == ['GARAGE_DOOR']
    capability = next(c for c in endpoint['capabilities'] if c['interface'] == 'Alexa.ModeController')
    assert capability['semantics'] == semantics

    header = {
        'namespace': 'Alexa.ModeController',
        'name': 'SetMode',
        'instance': 'GarageDoor.Position',
        'messageId': 'message',
        'payloadVersion': '3',
    }
    directive = {'header': header, 'endpoint': {'endpointId': 'garage'}, 'payload': {'mode': 'Position.Up'}}
    handler.p3_handle_control(header, directive['payload'], directive)
    assert item() == 'Position.Up'
    assert handler.respond.call_args.args[0]['context']['properties'][0]['instance'] == 'GarageDoor.Position'
