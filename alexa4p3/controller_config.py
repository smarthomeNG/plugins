"""Validation for Alexa controller item attributes."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lib.item.item import Item
    from .action import AlexaAction


GARAGE_DOOR_MODE = {
    'instance': 'GarageDoor.Position',
    'capabilityResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}]},
    'configuration': {
        'ordered': False,
        'supportedModes': [
            {
                'value': 'Position.Up',
                'modeResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Open'}}]},
            },
            {
                'value': 'Position.Down',
                'modeResources': {'friendlyNames': [{'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Close'}}]},
            },
            {
                'value': 'Position.Unknown',
                'modeResources': {
                    'friendlyNames': [
                        {'@type': 'text', 'value': {'text': 'Unbekannt', 'locale': 'de-DE'}},
                        {'@type': 'text', 'value': {'text': 'Unknown', 'locale': 'en-US'}},
                        {'@type': 'text', 'value': {'text': 'Unknown', 'locale': 'en-GB'}},
                    ]
                },
            },
        ],
    },
    'semantics': {
        'actionMappings': [
            {
                '@type': 'ActionsToDirective',
                'actions': ['Alexa.Actions.Open', 'Alexa.Actions.Raise'],
                'directive': {'name': 'SetMode', 'payload': {'mode': 'Position.Up'}},
            },
            {
                '@type': 'ActionsToDirective',
                'actions': ['Alexa.Actions.Close', 'Alexa.Actions.Lower'],
                'directive': {'name': 'SetMode', 'payload': {'mode': 'Position.Down'}},
            },
        ],
        'stateMappings': [
            {'@type': 'StatesToValue', 'states': ['Alexa.States.Open'], 'value': 'Position.Up'},
            {'@type': 'StatesToValue', 'states': ['Alexa.States.Closed'], 'value': 'Position.Down'},
        ],
    },
}


def input_controller_config(items: list[Item]) -> list[str]:
    """Validate and return the shared input list for an endpoint's items."""
    if not items:
        raise ValueError('No items configured for SelectInput')
    input_config = []
    for item in items:
        inputs = item.conf.get('alexa_inputs')
        if not isinstance(inputs, list) or not inputs or not all(isinstance(value, str) and value for value in inputs):
            raise ValueError(f'{item.property.path} requires a nonempty alexa_inputs list')
        if input_config and input_config != inputs:
            raise ValueError('conflicting alexa_inputs')
        input_config = inputs
    return input_config


def controller_config(item: Item, attribute: str) -> dict[str, Any]:
    """Validate and return the controller configuration stored on an item."""
    config = item.conf.get(attribute)
    if attribute == 'alexa_mode_config' and attribute not in item.conf and 'alexa_mode_preset' in item.conf:
        preset = item.conf['alexa_mode_preset']
        if preset != 'garage_door':
            raise ValueError(f'Unsupported alexa_mode_preset {preset!r}')
        config = deepcopy(GARAGE_DOOR_MODE)
    if not isinstance(config, dict):
        raise ValueError(f'{attribute} must be a mapping')
    if not isinstance(config.get('instance'), str) or not config['instance']:
        raise ValueError(f'{attribute} requires a nonempty instance')
    resources = config.get('capabilityResources')
    if not isinstance(resources, dict) or not resources.get('friendlyNames'):
        raise ValueError(f'{attribute} requires capabilityResources.friendlyNames')
    if attribute == 'alexa_mode_config':
        settings = config.get('configuration')
        if not isinstance(settings, dict) or not isinstance(settings.get('ordered'), bool):
            raise ValueError(f'{attribute} requires configuration.ordered')
        modes = settings.get('supportedModes')
        if not isinstance(modes, list) or len(modes) < 2:
            raise ValueError(f'{attribute} requires at least two supportedModes')
        values = []
        for mode in modes:
            if not isinstance(mode, dict) or not isinstance(mode.get('value'), str) or not mode['value']:
                raise ValueError(f'{attribute} contains an invalid mode value')
            names = mode.get('modeResources')
            if not isinstance(names, dict) or not names.get('friendlyNames'):
                raise ValueError(f'{attribute} requires modeResources.friendlyNames for every mode')
            values.append(mode['value'])
        if len(set(values)) != len(values):
            raise ValueError(f'{attribute} contains duplicate mode values')
    return config


def controller_items(action: AlexaAction, directive: dict[str, Any], attribute: str) -> list[Item]:
    """Return action items matching a directive's controller instance."""
    instance = directive['header']['instance']
    if not isinstance(instance, str) or not instance:
        raise ValueError('Controller instance must be a nonempty string')
    names = ('SetMode', 'AdjustMode') if attribute == 'alexa_mode_config' else ('TurnToggleOn', 'TurnToggleOff')
    device = action.devices.get(directive['endpoint']['endpointId'])
    configs = []
    items = []
    for name in names:
        for item in device.items_for_action(name):
            try:
                config = controller_config(item, attribute)
            except ValueError as error:
                action.logger.error('Alexa: invalid %s for %s: %s', attribute, item.property.path, error)
                continue
            if config['instance'] == instance:
                configs.append(config)
                if name == action.name:
                    items.append(item)
    fields = ('instance', 'capabilityResources', 'configuration', 'semantics')
    settings = [{field: config[field] for field in fields if field in config} for config in configs]
    if settings and any(config != settings[0] for config in settings[1:]):
        raise ValueError(f'Conflicting configuration for controller instance {instance}')
    if not items:
        raise ValueError(f'No item configured for controller instance {instance}')
    return items
