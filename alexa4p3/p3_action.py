"""
Created on 23.06.2018

@author: andreK
"""

import os
import sys
import uuid
import colorsys

from datetime import datetime


from . import p3_tools as p3tools
from .action import alexa
from .controller_config import controller_config, controller_items

DEFAULT_RANGE = (0, 100)
DEFAULT_RANGE_LOGIC = (True, False)


def what_percentage(value, range):
    _min, _max = range
    return ((value - _min) / (_max - _min)) * 100


def calc_percentage(percent, range):
    _min, _max = range
    return (_max - _min) * (percent / 100) + _min


def clamp_percentage(percent, range):
    _min, _max = range
    return min(_max, max(_min, percent))


DEFAULT_TEMP_RANGE = (16, 26)


def clamp_temp(temp, range):
    _min, _max = range
    return min(_max, max(_min, temp))


DEFAULT_RANGE_COLOR_TEMP = (1000, 10000)


def kelvin_2_percent(kelvin, device_range):
    _minDevice, _maxDevice = device_range
    range2Set = _maxDevice - _minDevice
    percent_kelvin = 100.0 / range2Set
    kelvin2Set = kelvin - _minDevice
    value_new = kelvin2Set * percent_kelvin
    if value_new > 100.0:
        value_new = 100.0
    if value_new < 0.0:
        value_new = 0.0

    return value_new


def percent_2_kelvin(value, device_range):
    _minDevice, _maxDevice = device_range
    range2Set = _maxDevice - _minDevice

    kelvin2Add = value / 100.0 * range2Set

    value_new = round((kelvin2Add + _minDevice) / 10) * 10
    if value_new > _maxDevice:
        value_new = _maxDevice
    if value_new < _minDevice:
        value_new = _minDevice

    return value_new


# ======================================================
# Start - A.Kohler
# P3 - Directives
# ======================================================


## Alexa-ColorTemperatureController


@alexa(
    'SetColorTemperature',
    'SetColorTemperature',
    'colorTemperatureInKelvin',
    'Alexa.ColorTemperatureController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def SetColorTemperature(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    new_kelvin = float(directive['payload']['colorTemperatureInKelvin'])

    for item in items:
        percent_new = kelvin_2_percent(new_kelvin, item.alexa_range)
        item_new = int(percent_new / 100.0 * 255.0)
        self.logger.info('Alexa P3: SetColorTemperature({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')  # in 0-255
        self.response_Value = None
        self.response_Value = int(new_kelvin)

    return self.p3_respond(directive)


@alexa(
    'IncreaseColorTemperature',
    'IncreaseColorTemperature',
    'colorTemperatureInKelvin',
    'Alexa.ColorTemperatureController',
    [],
    '3',
    item_attributes=('alexa_item_range', 'alexa_color_temp_delta'),
)
def IncreaseColorTemperature(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        item_now = item()
        _min, _max = item.alexa_range
        myPercentage = int(what_percentage(item_now, [0, 255]))
        new_kelvin = percent_2_kelvin(myPercentage, item.alexa_range)
        new_kelvin = new_kelvin + int(item.alexa_color_temp_delta)
        if new_kelvin > _max:
            new_kelvin = _max
        percent_new = kelvin_2_percent(new_kelvin, item.alexa_range)
        item_new = int(percent_new / 100.0 * 255.0)
        item(item_new, 'alexa4p3')

        self.logger.info('Alexa P3: IncreaseColorTemperature({}, {:.1f})'.format(item.property.path, item_new))

        self.response_Value = None
        self.response_Value = int(new_kelvin)

    return self.p3_respond(directive)


@alexa(
    'DecreaseColorTemperature',
    'DecreaseColorTemperature',
    'colorTemperatureInKelvin',
    'Alexa.ColorTemperatureController',
    [],
    '3',
    item_attributes=('alexa_item_range', 'alexa_color_temp_delta'),
)
def DecreaseColorTemperature(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        item_now = item()
        _min, _max = item.alexa_range
        myPercentage = int(what_percentage(item_now, [0, 255]))
        new_kelvin = percent_2_kelvin(myPercentage, item.alexa_range)
        new_kelvin = new_kelvin - int(item.alexa_color_temp_delta)
        if new_kelvin < _min:
            new_kelvin = _min
        percent_new = kelvin_2_percent(new_kelvin, item.alexa_range)
        item_new = int(percent_new / 100.0 * 255.0)
        item(item_new, 'alexa4p3')

        self.logger.info('Alexa P3: DecreaseColorTemperature({}, {:.1f})'.format(item.property.path, item_new))

        self.response_Value = None
        self.response_Value = int(new_kelvin)

    return self.p3_respond(directive)


# Alexa-Range-Controller


@alexa(
    'AdjustRangeValue',
    'AdjustRangeValue',
    'rangeValue',
    'Alexa.RangeController',
    [],
    '3',
    item_attributes=('alexa_item_range', 'alexa_range_delta'),
)
def AdjustRangeValue(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    percentage_delta = float(directive['payload']['rangeValueDelta'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_now = item()
        percentage_now = what_percentage(item_now, item_range)
        percentage_new = clamp_percentage(percentage_now + percentage_delta, item_range)
        item_new = calc_percentage(percentage_new, item_range)
        self.logger.info('Alexa P3: AdjustRangeValue({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(percentage_new)

    return self.p3_respond(directive)


@alexa(
    'SetRangeValue',
    'SetRangeValue',
    'rangeValue',
    'Alexa.RangeController',
    [],
    '3',
    item_attributes=('alexa_item_range', 'alexa_range_delta'),
)
def SetRangeValue(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    new_percentage = float(directive['payload']['rangeValue'])
    newValue = str(new_percentage)
    for item in items:
        oldValue = str(item())
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_new = calc_percentage(new_percentage, item_range)
        self._proto.addEntry('INFO   ', 'Changed item :{} from {} to {}'.format(item.property.name, oldValue, newValue))
        self.logger.info('Alexa P3: SetRangeValue({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(new_percentage)

    return self.p3_respond(directive)


# Alexa ThermostatController


@alexa(
    'SetThermostatMode',
    'SetThermostatMode',
    'thermostatMode',
    'Alexa.ThermostatController',
    ['SetTargetTemperature'],
    '3',
    item_attributes=('alexa_thermo_config',),
)
def SetThermostatMode(self, directive):
    # define Mode-Lists
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    AlexaItem = self.devices.get(device_id)
    myModes = AlexaItem.thermo_config
    myModeList = self.GenerateThermoList(myModes, 2)

    # End of Modes-List

    new_Mode = directive['payload']['thermostatMode']['value']

    item_new = myModeList[new_Mode]
    for item in items:
        self.logger.info('Alexa: SetThermostatMode({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')

    # new_temp = items[0]() if items else 0

    self.response_Value = new_Mode
    myValue = self.p3_respond(directive)
    return myValue


@alexa(
    'AdjustTargetTemperature',
    'AdjustTargetTemperature',
    'targetSetpoint',
    'Alexa.ThermostatController',
    ['SetThermostatMode'],
    '3',
    item_attributes=('alexa_item_range', 'alexa_thermo_config'),
)
def AdjustTargetTemperature(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    delta_temp = float(directive['payload']['targetSetpointDelta']['value'])
    previous_temp = items[0]() if items else 0

    for item in items:
        item_range = self.item_range(item, DEFAULT_TEMP_RANGE)
        item_new = clamp_temp(previous_temp + delta_temp, item_range)
        self.logger.info('Alexa: AdjustTargetTemperature({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')

    new_temp = items[0]() if items else 0

    self.response_Value = None
    self.response_Value = {'value': new_temp, 'scale': 'CELSIUS'}
    myValue = self.p3_respond(directive)
    return myValue


@alexa(
    'SetTargetTemperature',
    'SetTargetTemperature',
    'targetSetpoint',
    'Alexa.ThermostatController',
    ['SetThermostatMode'],
    '3',
    item_attributes=('alexa_item_range', 'alexa_thermo_config'),
)
def SetTargetTemperature(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    target_temp = float(directive['payload']['targetSetpoint']['value'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_TEMP_RANGE)
        item_new = clamp_temp(target_temp, item_range)
        self.logger.info('Alexa: SetTargetTemperature({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')

    new_temp = items[0]() if items else 0

    self.response_Value = None
    self.response_Value = {'value': new_temp, 'scale': 'CELSIUS'}
    myValue = self.p3_respond(directive)
    return myValue


# Alexa PowerController


@alexa(
    'TurnOn',
    'TurnOn',
    'powerState',
    'Alexa.PowerController',
    [],
    '3',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def TurnOn(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        self.logger.info('Alexa: turnOn({}, {})'.format(item.property.path, on))
        if on is not None:
            item(on, 'alexa4p3')
            self.response_Value = 'ON'
            self._proto.addEntry('INFO   ', 'Changed item :{} to {}'.format(item.property.name, self.response_Value))
    myValue = self.p3_respond(directive)
    return myValue


@alexa(
    'TurnOff',
    'TurnOff',
    'powerState',
    'Alexa.PowerController',
    [],
    '3',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def TurnOff(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        self.logger.info('Alexa: turnOff({}, {})'.format(item.property.path, off))
        if off is not None:
            item(off, 'alexa4p3')
            self.response_Value = 'OFF'
    return self.p3_respond(directive)


# Alexa-Doorlock Controller


@alexa(
    'Lock',
    'Lock',
    'lockState',
    'Alexa.LockController',
    [],
    '3',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def Lock(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        self.logger.info('Alexa: Lock({}, {})'.format(item.property.path, on))
        if on is not None:
            item(on, 'alexa4p3')
            self.response_Value = None
            self.response_Value = 'LOCKED'

    return self.p3_respond(directive)


@alexa(
    'Unlock',
    'Unlock',
    'lockState',
    'Alexa.LockController',
    [],
    '3',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def Unlock(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        self.logger.info('Alexa: Unlock({}, {})'.format(item.property.path, off))
        if off is not None:
            item(on, 'alexa4p3')
            self.response_Value = None
            self.response_Value = 'UNLOCKED'

    return self.p3_respond(directive)


# Alexa-Brightness-Controller


@alexa(
    'AdjustBrightness',
    'AdjustBrightness',
    'brightness',
    'Alexa.BrightnessController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def AdjustBrightness(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    percentage_delta = float(directive['payload']['brightnessDelta'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_now = item()
        percentage_now = what_percentage(item_now, item_range)
        percentage_new = clamp_percentage(percentage_now + percentage_delta, item_range)
        item_new = calc_percentage(percentage_new, item_range)
        self.logger.info('Alexa P3: AdjustBrightness({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(percentage_new)

    return self.p3_respond(directive)


@alexa(
    'SetBrightness',
    'SetBrightness',
    'brightness',
    'Alexa.BrightnessController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def SetBrightness(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    new_percentage = float(directive['payload']['brightness'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_new = calc_percentage(new_percentage, item_range)
        self.logger.info('Alexa P3: SetBrightness({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(new_percentage)

    return self.p3_respond(directive)


# Alexa-Percentage-Controller


@alexa(
    'AdjustPercentage',
    'AdjustPercentage',
    'percentage',
    'Alexa.PercentageController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def AdjustPercentage(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    percentage_delta = float(directive['payload']['percentageDelta'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_now = item()
        percentage_now = what_percentage(item_now, item_range)
        percentage_new = clamp_percentage(percentage_now + percentage_delta, item_range)
        item_new = calc_percentage(percentage_new, item_range)
        self.logger.info('Alexa P3: AdjustPercentage({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(percentage_new)

    return self.p3_respond(directive)


@alexa(
    'SetPercentage',
    'SetPercentage',
    'percentage',
    'Alexa.PercentageController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def SetPercentage(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    new_percentage = float(directive['payload']['percentage'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_new = calc_percentage(new_percentage, item_range)
        self.logger.info('Alexa P3: SetPercentage({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(new_percentage)

    return self.p3_respond(directive)


# Alexa.PowerLevelController


@alexa(
    'AdjustPowerLevel',
    'AdjustPowerLevel',
    'powerLevel',
    'Alexa.PowerLevelController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def AdjustPowerLevel(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    percentage_delta = float(directive['payload']['powerLevelDelta'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_now = item()
        percentage_now = what_percentage(item_now, item_range)
        percentage_new = clamp_percentage(percentage_now + percentage_delta, item_range)
        item_new = calc_percentage(percentage_new, item_range)
        self.logger.info('Alexa P3: AdjustPowerLevel({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(percentage_new)

    return self.p3_respond(directive)


@alexa(
    'SetPowerLevel',
    'SetPowerLevel',
    'powerLevel',
    'Alexa.PowerLevelController',
    [],
    '3',
    item_attributes=('alexa_item_range',),
)
def SetPowerLevel(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    new_percentage = float(directive['payload']['powerLevel'])

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_new = calc_percentage(new_percentage, item_range)
        self.logger.info('Alexa P3: SetPowerLevel({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = int(new_percentage)

    return self.p3_respond(directive)


# Alexa SpeakerController


def _action_items(self, directive):
    items = self.items(directive['endpoint']['endpointId'])
    if not items:
        raise ValueError(f'No item configured for {self.name}')
    return items


@alexa('SetVolume', 'SetVolume', 'volume', 'Alexa.Speaker', [], '3', item_attributes=('alexa_item_range',))
def SetVolume(self, directive):
    items = _action_items(self, directive)
    new_volume = directive['payload']['volume']
    if not isinstance(new_volume, int) or isinstance(new_volume, bool) or not 0 <= new_volume <= 100:
        raise ValueError('Volume must be an integer from 0 to 100')

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_new = calc_percentage(clamp_percentage(new_volume, (0, 100)), item_range)
        self.logger.info('Alexa P3: SetVolume({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = int(clamp_percentage(new_volume, (0, 100)))

    return self.p3_respond(directive)


@alexa('AdjustVolume', 'AdjustVolume', 'volume', 'Alexa.Speaker', [], '3', item_attributes=('alexa_item_range',))
def AdjustVolume(self, directive):
    items = _action_items(self, directive)
    volume_delta = directive['payload']['volume']
    if not isinstance(volume_delta, int) or isinstance(volume_delta, bool) or not -100 <= volume_delta <= 100:
        raise ValueError('Volume adjustment must be an integer from -100 to 100')

    for item in items:
        item_range = self.item_range(item, DEFAULT_RANGE)
        item_now = item()
        percentage_now = what_percentage(item_now, item_range)
        percentage_new = clamp_percentage(percentage_now + volume_delta, (0, 100))
        item_new = calc_percentage(percentage_new, item_range)
        self.logger.info('Alexa P3: AdjustVolume({}, {:.1f})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = int(percentage_new)

    return self.p3_respond(directive)


@alexa(
    'SetMute',
    'SetMute',
    'muted',
    'Alexa.Speaker',
    [],
    '3',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def SetMute(self, directive):
    items = _action_items(self, directive)
    muted = directive['payload']['mute']
    if not isinstance(muted, bool):
        raise ValueError('Mute must be a boolean')

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        item_new = on if muted else off
        self.logger.info('Alexa P3: SetMute({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = muted

    return self.p3_respond(directive)


# Alexa ChannelController


@alexa('ChangeChannel', 'ChangeChannel', 'channel', 'Alexa.ChannelController', [], '3')
def ChangeChannel(self, directive):
    items = _action_items(self, directive)
    channel = directive['payload']['channel']
    if not isinstance(channel, dict):
        raise ValueError('Channel must be an object')
    value = next((channel[key] for key in ('number', 'callSign') if channel.get(key)), None)
    if not isinstance(value, str) or not value:
        raise ValueError('Channel must specify a number or call sign')

    for item in items:
        self.logger.info('Alexa P3: ChangeChannel({}, {})'.format(item.property.path, value))
        item(value, 'alexa4p3')
        self.response_Value = channel

    return self.p3_respond(directive)


@alexa('SkipChannels', 'SkipChannels', 'channel', 'Alexa.ChannelController', [], '3')
def SkipChannels(self, directive):
    items = _action_items(self, directive)
    channel_delta = int(directive['payload']['channelCount'])

    for item in items:
        item_new = int(item()) + channel_delta
        self.logger.info('Alexa P3: SkipChannels({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = {'number': str(item_new)}

    return self.p3_respond(directive)


# Alexa InputController


@alexa('SelectInput', 'SelectInput', 'input', 'Alexa.InputController', [], '3', item_attributes=('alexa_inputs',))
def SelectInput(self, directive):
    items = _action_items(self, directive)
    selected_input = directive['payload']['input']

    if any(selected_input not in item.conf.get('alexa_inputs', []) for item in items):
        raise ValueError(f'Unsupported input {selected_input}')
    for item in items:
        self.logger.info('Alexa P3: SelectInput({}, {})'.format(item.property.path, selected_input))
        item(selected_input, 'alexa4p3')
        self.response_Value = selected_input

    return self.p3_respond(directive)


# Alexa ModeController


@alexa(
    'SetMode',
    'SetMode',
    'mode',
    'Alexa.ModeController',
    [],
    '3',
    item_attributes=('alexa_mode_config', 'alexa_mode_preset'),
)
def SetMode(self, directive):
    items = controller_items(self, directive, 'alexa_mode_config')
    mode = directive['payload']['mode']
    if not isinstance(mode, str):
        raise ValueError('Mode must be a string')

    for item in items:
        config = controller_config(item, 'alexa_mode_config')
        values = [entry['value'] for entry in config['configuration']['supportedModes']]
        if mode not in values:
            raise ValueError(f'Unsupported mode {mode}')
        self.logger.info('Alexa P3: SetMode({}, {})'.format(item.property.path, mode))
        item(mode, 'alexa4p3')
        self.response_Value = mode

    return self.p3_respond(directive)


@alexa(
    'AdjustMode',
    'AdjustMode',
    'mode',
    'Alexa.ModeController',
    [],
    '3',
    item_attributes=('alexa_mode_config', 'alexa_mode_preset'),
)
def AdjustMode(self, directive):
    items = controller_items(self, directive, 'alexa_mode_config')
    mode_delta = directive['payload'].get('modeDelta', 1)
    if not isinstance(mode_delta, int) or isinstance(mode_delta, bool):
        raise ValueError('Mode delta must be an integer')

    updates = []
    for item in items:
        config = controller_config(item, 'alexa_mode_config')
        if not config['configuration']['ordered']:
            raise ValueError('AdjustMode requires an ordered mode')
        modes = [entry['value'] for entry in config['configuration']['supportedModes']]
        current = modes.index(item())
        item_new = modes[max(0, min(len(modes) - 1, current + mode_delta))]
        updates.append((item, item_new))
    for item, item_new in updates:
        self.logger.info('Alexa P3: AdjustMode({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = item_new

    return self.p3_respond(directive)


# Alexa ToggleController


def _set_toggle(self, directive, toggle_state):
    items = controller_items(self, directive, 'alexa_toggle_config')
    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        item_new = on if toggle_state else off
        self.logger.info('Alexa P3: SetToggleState({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = 'ON' if toggle_state else 'OFF'

    return self.p3_respond(directive)


@alexa(
    'TurnToggleOn',
    'TurnOn',
    'toggleState',
    'Alexa.ToggleController',
    [],
    '3',
    item_attributes=('alexa_toggle_config', 'alexa_item_turn_on', 'alexa_item_turn_off'),
)
def TurnToggleOn(self, directive):
    return _set_toggle(self, directive, True)


@alexa(
    'TurnToggleOff',
    'TurnOff',
    'toggleState',
    'Alexa.ToggleController',
    [],
    '3',
    item_attributes=('alexa_toggle_config', 'alexa_item_turn_on', 'alexa_item_turn_off'),
)
def TurnToggleOff(self, directive):
    return _set_toggle(self, directive, False)


# Scene Controller


@alexa(
    'Activate',
    'Activate',
    'ActivationStarted',
    'Alexa.SceneController',
    [],
    '3',
    item_attributes=('alexa_item_turn_on', 'alexa_item_turn_off'),
)
def Activate(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        on, off = self.item_range(item, DEFAULT_RANGE_LOGIC)
        item_new = on  # Should be the No. of the Scene
        self.logger.info('Alexa P3: Activate Scene ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


# Playback-Controller


@alexa('Play', 'Play', '', 'Alexa.PlaybackController', [], '3')
def Play(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC Play received ({}, {})'.format(item.property.path, item_new))
        item(item_new)
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('Stop', 'Stop', '', 'Alexa.PlaybackController', [], '3')
def Stop(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC Stop received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('FastForward', 'FastForward', '', 'Alexa.PlaybackController', [], '3')
def FastForward(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC FastForward received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('Next', 'Next', '', 'Alexa.PlaybackController', [], '3')
def Next(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC Next received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('Pause', 'Pause', '', 'Alexa.PlaybackController', [], '3')
def Pause(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC Pause received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('Previous', 'Previous', '', 'Alexa.PlaybackController', [], '3')
def Previous(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC Previous received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('Rewind', 'Rewind', '', 'Alexa.PlaybackController', [], '3')
def Rewind(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC Rewind received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


@alexa('StartOver', 'StartOver', '', 'Alexa.PlaybackController', [], '3')
def StartOver(self, directive):
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        item_new = 1
        self.logger.info('Alexa P3: PBC StartOver received ({}, {})'.format(item.property.path, item_new))
        item(item_new, 'alexa4p3')
        self.response_Value = None
        self.response_Value = item_new

    return self.p3_respond(directive)


# CameraStreamController
@alexa(
    'InitializeCameraStreams',
    'InitializeCameraStreams',
    'cameraStreamConfigurations',
    'Alexa.CameraStreamController',
    [],
    '3',
    item_attributes=(
        'alexa_stream_1',
        'alexa_stream_2',
        'alexa_stream_3',
        'alexa_csc_uri',
        'alexa_auth_cred',
        'alexa_camera_imageUri',
        'alexa_csc_proxy_uri',
        'alexa_proxy_credentials',
    ),
)
def InitializeCameraStreams(self, directive):
    p3tools.DumpStreamInfo(directive)
    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)
    for item in items:
        self.logger.info('Alexa P3: CameraStream Init ({})'.format(item.property.path))
        response_Value = None
        AlexaItem = self.devices.get(device_id)
        response_Value = p3tools.CreateStreamPayLoad(AlexaItem)
        self.response_Value = None
        self.response_Value = response_Value
    return self.p3_respond(directive)


# Authorization Interface
@alexa('AcceptGrant', 'AcceptGrant', 'AcceptGrant.Response', 'Alexa.Authorization', [], '3')
def AcceptGrant(self, directive):
    self.logger.info('Alexa P3: AcceptGrant received ({})')
    myResponse = {
        'event': {
            'header': {
                'messageId': '',
                'namespace': 'Alexa.Authorization',
                'name': 'AcceptGrant.Response',
                'payloadVersion': '3',
            },
            'payload': {},
        }
    }
    self.replace(myResponse, 'messageId', uuid.uuid4().hex)
    return myResponse


# Scene Controller


@alexa('SetColor', 'SetColor', 'color', 'Alexa.ColorController', [], '3', item_attributes=('alexa_color_value_type',))
def SetColor(self, directive):
    new_hue = float(directive['payload']['color']['hue'])
    new_saturation = float(directive['payload']['color']['saturation'])
    new_brightness = float(directive['payload']['color']['brightness'])
    # Calc to RGB
    try:
        r, g, b = p3tools.hsv_to_rgb(new_hue, new_saturation, new_brightness)
    except Exception as err:
        self.logger.error('Alexa P3: SetColor Calculate to RGB failed ({}, {})'.format(directive, err))

    retValue = []
    retValue.append(r)
    retValue.append(g)
    retValue.append(b)

    device_id = directive['endpoint']['endpointId']
    items = self.items(device_id)

    for item in items:
        if 'alexa_color_value_type' in item.conf:
            colortype = item.conf['alexa_color_value_type']
            if colortype == 'HSB':
                old_Values = item()
                retValue = []
                retValue.append(new_hue)
                retValue.append(new_saturation)
                if len(old_Values) > 0:
                    if int(old_Values[2]) > 0:
                        retValue.append(old_Values[2])
                    else:
                        retValue.append(1.0)
                else:
                    retValue.append(new_brightness)

        self.logger.info('Alexa P3: SetColor ({}, {})'.format(item.property.path, str(retValue)))
        item(retValue, 'alexa4p3')
        self.response_Value = None
        self.response_Value = directive['payload']['color']

    return self.p3_respond(directive)


# ======================================================
# No directives only Responses for Reportstate
# ======================================================
@alexa('ReportTemperature', 'ReportTemperature', 'temperature', 'Alexa.TemperatureSensor', [], '3')
def ReportTemperature(self, directive):
    return None


@alexa('ReportLockState', 'ReportLockState', 'lockState', 'Alexa.LockController', [], '3')
def ReportLockState(self, directive):
    return None


@alexa('ReportContactState', 'ReportContactState', 'detectionState', 'Alexa.ContactSensor', [], '3')
def ReportContactState(self, directive):
    return None


@alexa('ReportMotionState', 'ReportMotionState', 'detectionState', 'Alexa.MotionSensor', [], '3')
def ReportMotionState(self, directive):
    return None


@alexa('ReportBatteryLevel', 'ReportBatteryLevel', 'rangeValue', 'Alexa.RangeController', [], '3')
def ReportBatteryLevel(self, directive):
    return None


@alexa(
    'ReportPower',
    'ReportPower',
    'rangeValue',
    'Alexa.RangeController',
    [],
    '3',
    item_attributes=('alexa_power_min', 'alexa_power_max', 'alexa_power_precision', 'alexa_power_invert'),
)
def ReportPower(self, directive):
    return None


# ======================================================
# Ende - A.Kohler
# ======================================================
