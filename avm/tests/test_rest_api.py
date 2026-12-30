"""Smart Home REST API; the units are the examples of the OpenAPI definition for FRITZ!OS 8.50."""

import copy
import json
import logging
import unittest
from types import SimpleNamespace
from unittest import mock

import requests
import ruamel.yaml

from plugins.avm import (
    AVM,
    SMARTHOME_ATTRIBUTES,
    SMARTHOME_REST_ATTRIBUTES,
    SMARTHOME_REST_ONLY_ATTRIBUTES,
    SMARTHOME_RW_ATTRIBUTES,
    SMARTHOME_STATS_ATTRIBUTES,
    SMARTHOME_WO_ATTRIBUTES,
    FritzBoxConnector,
    FritzHome,
    FritzHomeRest,
)
from plugins.avm.update_plugin_yaml import PLUGIN_YAML

SOCKET = '11630 0015376'
THERMOSTAT = '09995 1015710'
LAMP = '13077 0137031-1'
BLIND = '11934 0368330-1'
CONTACT = '15282 0032932-1'
GROUP = 'grp9D4BAB-3F83ED4FC'
METER = '11657 0999999'
SCENARIO = 'tmp9D4BAB-3F42B5C29'
TRIGGER = 'trg9D4BAB-3FC9C824E'


def create_unit(ain, name, interfaces, **properties):
    return {
        'UID': ain,
        'ain': ain,
        'name': name,
        'isConnected': True,
        'interfaces': {key: {'state': 'valid', **value} for key, value in interfaces.items()},
        **properties,
    }


OVERVIEW = {
    'devices': [
        {
            'UID': SOCKET,
            'ain': SOCKET,
            'name': 'FSE200',
            'productName': 'FRITZ!Smart Energy 200',
            'productCategory': 'socket',
            'manufacturer': 'AVM',
            'firmwareVersion': '04.27',
            'isConnected': True,
            'batteryState': 'unknown',
            'isUpdateAvailable': True,
        },
        {
            'UID': THERMOSTAT,
            'ain': THERMOSTAT,
            'name': 'Heizung',
            'productName': 'FRITZ!Smart Thermo 302',
            'productCategory': 'thermostat',
            'manufacturer': 'AVM',
            'firmwareVersion': '05.16',
            'isConnected': True,
            'batteryState': 'known',
            'batteryValue': 70,
            'isBatteryLow': False,
        },
    ],
    'units': [
        create_unit(
            SOCKET,
            'FSE200 Steckdose',
            {
                'multimeterInterface': {'current': 120, 'power': 27360, 'energy': 1053, 'voltage': 228055},
                'onOffInterface': {
                    'active': True,
                    'isLockedDeviceApi': False,
                    'isLockedDeviceLocal': True,
                    'outletState': 'valid',
                },
                'temperatureInterface': {'celsius': 31},
            },
            unitType='avmPlugSocket',
            deviceUid=SOCKET,
            parentUid=SOCKET,
        ),
        create_unit(
            THERMOSTAT,
            'REST_Heizung Wohnzimmer',
            {
                'temperatureInterface': {'celsius': 24},
                'thermostatInterface': {
                    'comfortTemperature': {'celsius': 21.5, 'mode': 'temperature'},
                    'reducedTemperature': {'celsius': 16, 'mode': 'temperature'},
                    'setPointTemperature': {'mode': 'off'},
                    'thermostatState': 'valveInstall',
                    'isAdaptiveActive': True,
                    'nextChange': {
                        'changeTime': 1712614500,
                        'temperatureChange': {'celsius': 16.5, 'mode': 'temperature'},
                    },
                    'isHolidayActive': False,
                    'isSummertimeActive': True,
                    'isLockedDeviceLocal': False,
                    'isLockedDeviceApi': True,
                    'boost': {'enabled': False, 'endTime': 0},
                    'windowOpenMode': {'enabled': True, 'endTime': 1712614500},
                    'temperatureRangeLock': {
                        'isTemperatureLock': False,
                        'minimum': {'celsius': 16, 'mode': 'temperature'},
                        'maximum': {'celsius': 23, 'mode': 'temperature'},
                    },
                },
            },
            deviceUid=THERMOSTAT,
            parentUid=THERMOSTAT,
        ),
        create_unit(
            LAMP,
            'FSL500 Lampe',
            {
                'colorControlInterface': {
                    'activeHsColorPreset': {'hueFromPalette': 212, 'presetId': 8, 'saturationFromPalette': 169},
                    'currentColorMode': 'hueSaturation',
                    'hsColor': {'hue': 215, 'saturation': 255},
                    'supportedColorModes': ['hueSaturation', 'temperature'],
                },
                'levelControlInterface': {'level': 25},
                'onOffInterface': {'active': False},
            },
        ),
        create_unit(
            BLIND,
            'Becker Unterputzrollo',
            {
                'blindInterface': {'blindAction': 'stop', 'blindState': 'endPositionConfigured'},
                'levelControlInterface': {'level': 20},
                'alertInterface': {'lastAlertTime': 0, 'alert': ['none']},
            },
        ),
        create_unit(CONTACT, 'Fensterkontakt', {'alertInterface': {'alerts': ['open'], 'lastAlertTime': 1740392572}}),
        create_unit(
            GROUP,
            'Gruppe_HKRs',
            {'thermostatInterface': {'setPointTemperature': {'celsius': 21, 'mode': 'temperature'}}},
            isGroupUnit=True,
            parentUid=GROUP,
        ),
        create_unit(
            METER,
            'Sensoren',
            {
                'smartmeterInterface': {'smartmeterState': ['reducedResolution', 'scatteredLight']},
                'illuminanceInterface': {'lux': 320},
                'buttonInterface': {'lastEventTime': 1740392000},
            },
        ),
    ],
    'templates': [
        {
            'name': 'Nach Hause kommen',
            'ain': SCENARIO,
            'scenario': {'templateUids': ['tmp9D4BAB-3F42B5C15'], 'type': 'coming', 'icons': []},
            'applyType': ['subTemplates'],
            'UID': SCENARIO,
        }
    ],
    'triggers': [{'ain': TRIGGER, 'enabled': True, 'name': 'Heating on', 'UID': TRIGGER}],
    'groups': [{'UID': GROUP, 'unitUid': GROUP, 'groupCategory': 'thermostat'}],
    'globals': {'energyKeyFigures': {'electricityRate': 27.5, 'co2emmissions': 120}},
}


def create_response(status_code=200, content=None):
    text = '' if content is None else json.dumps(content)

    def get_json():
        return json.loads(text)

    return SimpleNamespace(status_code=status_code, text=text, json=get_json)


class Item:
    def __init__(self, avm_data_type, ain, value=None, cycle=60):
        self.value = value
        self.writes = []
        self.config = {'avm_data_type': avm_data_type, 'index': ain, 'avm_data_cycle': cycle, 'next_update': 0}
        self.property = SimpleNamespace(path=f'test.{avm_data_type}')

    def __call__(self, value=None, caller=None):
        if caller is not None:
            self.writes.append(value)
        return self.value


class RestTestCase(unittest.TestCase):
    def setUp(self):
        self.items = []
        self.overview = copy.deepcopy(OVERVIEW)
        self.sent = []
        self.put_response = create_response()
        plugin = SimpleNamespace(
            logger=logging.getLogger(__name__),
            debug_log=False,
            alive=True,
            get_smarthome_items=lambda: self.items,
            get_item_list=lambda filter_key, filter_value: [
                item for item in self.items if item.config[filter_key] == filter_value
            ],
            get_item_config=lambda item: item.config,
            get_fullname=lambda: 'avm',
        )
        connector = FritzBoxConnector('fritz.box', True, False, 'user', 'password', plugin.logger)
        connector.sid = '1234567890abcdef'
        connector.session = mock.Mock()
        connector.session.request.side_effect = self.answer
        self.home = FritzHomeRest(connector, 0, plugin)
        # no device is known by the AHA-HTTP Interface
        self.home.aha_request = mock.Mock(return_value=None)
        self.home.get_device_elements = mock.Mock(return_value=[])

    def answer(self, method, url, headers, json, verify, timeout):
        self.sent.append((method, url, json))
        self.assertEqual(headers, {'Authorization': f'AVM-SID {self.home.connector.sid}'})
        return create_response(content=self.overview) if method == 'GET' else self.put_response

    def get_unit(self, ain):
        return next(unit for unit in self.overview['units'] if unit['ain'] == ain)

    def get_interfaces_sent(self):
        """Return the interfaces of the last change without the state, which is always needed"""
        method, _, body = [entry for entry in self.sent if entry[0] == 'PUT'][-1]
        interfaces = copy.deepcopy(body['interfaces'])
        for interface in interfaces.values():
            self.assertEqual(interface.pop('state'), 'valid')
        return interfaces


class TestValues(RestTestCase):
    def assert_values(self, ain, **expected):
        device = self.home.get_device_by_ain(ain)
        self.assertEqual({name: getattr(device, name) for name in expected}, expected)

    def test_socket(self):
        self.assert_values(
            SOCKET,
            device_name='FSE200 Steckdose',
            manufacturer='AVM',
            product_name='FRITZ!Smart Energy 200',
            fw_version='04.27',
            connected=True,
            battery_level=None,
            switch_state=True,
            simpleonoff=True,
            lock=False,
            device_lock=True,
            power=27.36,
            voltage=228.055,
            current=0.12,
            energy=1053,
            current_temperature=31,
        )

    def test_thermostat(self):
        self.assert_values(
            THERMOSTAT,
            battery_level=70,
            battery_low=False,
            current_temperature=24,
            target_temperature=126.5,
            temperature_comfort=21.5,
            temperature_reduced=16.0,
            window_open=True,
            windowopenactiveendtime=1712614500,
            hkr_boost=False,
            boostactiveendtime=0,
            holiday_active=False,
            summer_active=True,
            lock=True,
            device_lock=False,
            errorcode=5,
        )

    def test_target_temperature_on(self):
        self.get_unit(THERMOSTAT)['interfaces']['thermostatInterface']['setPointTemperature'] = {'mode': 'on'}
        self.assert_values(THERMOSTAT, target_temperature=127.0)

    def test_thermostat_without_error(self):
        self.get_unit(THERMOSTAT)['interfaces']['thermostatInterface']['thermostatState'] = 'noError'
        self.assert_values(THERMOSTAT, errorcode=0)
        # unknown state delivers no value, so the AHA-HTTP Interface is used
        self.get_unit(THERMOSTAT)['interfaces']['thermostatInterface']['thermostatState'] = 'new state'
        self.home.update_devices()
        self.assertNotIn('errorcode', self.home._rest_values[THERMOSTAT])

    def test_lamp_switched_off_has_level_zero(self):
        self.assert_values(
            LAMP,
            simpleonoff=False,
            level=0,
            levelpercentage=0,
            color_mode=1,
            supported_color_mode=5,
            mapped=True,
            hue=212,
            saturation=169,
            unmapped_hue=215,
            unmapped_saturation=255,
            color=[212, 169],
            hsv=[212, 169, 0],
        )

    def test_lamp_switched_on_without_color_of_palette(self):
        interfaces = self.get_unit(LAMP)['interfaces']
        interfaces['onOffInterface']['active'] = True
        interfaces['levelControlInterface']['level'] = 50
        interfaces['colorControlInterface']['activeHsColorPreset'] = {}
        self.assert_values(LAMP, level=128, levelpercentage=50, mapped=False, hsv=[215, 255, 128])

    def test_blind(self):
        self.assert_values(BLIND, level=51, levelpercentage=20, endpositionsset=True, alert_state=False)

    def test_alert(self):
        for alerts, expected in ((['open'], True), (['closed'], False), (['none'], False), (['smoke'], True)):
            with self.subTest(alerts=alerts):
                self.get_unit(CONTACT)['interfaces']['alertInterface']['alerts'] = alerts
                self.home.update_devices()
                self.assert_values(CONTACT, alert_state=expected)

    def test_invalid_state_delivers_no_value(self):
        self.get_unit(SOCKET)['interfaces']['temperatureInterface']['state'] = 'unknown'
        self.assert_values(SOCKET, current_temperature=None, energy=1053)

    def test_unit_not_connected(self):
        unit = self.get_unit(LAMP)
        unit['isConnected'] = False
        for interface in unit['interfaces'].values():
            interface['state'] = 'notConnected'
        self.assert_values(LAMP, connected=False, simpleonoff=False, level=0, levelpercentage=0, hue=None)

    def test_values_match_generated_attributes(self):
        lamp = self.get_unit(LAMP)
        lamp['interfaces']['colorControlInterface']['colorTemperature'] = 2700
        lamp['interfaces']['humidityInterface'] = {'state': 'valid', 'relativeHumidity': 50}
        self.home.update_devices()

        delivered = set().union(*self.home._rest_values.values())
        self.assertEqual(
            delivered & set(SMARTHOME_ATTRIBUTES),
            # a template can be applied, but has no value; statistics are not part of the overview
            {self.home._get_value_name(avm_data_type) for avm_data_type in SMARTHOME_REST_ATTRIBUTES}
            - {'template_apply'}
            - set(SMARTHOME_STATS_ATTRIBUTES),
        )

    def test_temperature_range_lock_and_category(self):
        self.assert_values(
            THERMOSTAT,
            temperature_lock=False,
            temperature_lock_min=16.0,
            temperature_lock_max=23.0,
            product_category='thermostat',
        )
        self.assert_values(GROUP, product_category='thermostat')
        self.assertIsNone(self.home._get_item_value(GROUP, 'temperature_lock'))

    def test_temperature_range_lock_named_like_in_the_examples(self):
        thermostat = self.get_unit(THERMOSTAT)['interfaces']['thermostatInterface']
        thermostat['temperatureRangeLock'] = {'temperatureLockEnabled': True}
        self.assert_values(THERMOSTAT, temperature_lock=True)
        self.assertIsNone(self.home._get_item_value(THERMOSTAT, 'temperature_lock_min'))

    def test_global_energy_key_figures_of_meters(self):
        self.assert_values(SOCKET, electricity_rate=27.5, co2_emission=120)
        self.assertIsNone(self.home._get_item_value(THERMOSTAT, 'electricity_rate'))
        self.assertIsNone(self.home._get_item_value(THERMOSTAT, 'co2_emission'))

    def test_energy_key_figures_of_the_meter_are_preferred(self):
        meter = self.get_unit(SOCKET)['interfaces']['multimeterInterface']
        meter['energyKeyFigures'] = {'electricityRate': 31, 'co2emmissions': 0}
        self.assert_values(SOCKET, electricity_rate=31, co2_emission=0)

    def test_values_of_rest_api_only(self):
        for ain, expected in (
            (
                SOCKET,
                {'update_available': True, 'unit_type': 'avmPlugSocket', 'current': 0.12, 'outlet_state': 'valid'},
            ),
            (
                THERMOSTAT,
                {
                    'thermostat_state': 'valveInstall',
                    'adaptive_heating_active': True,
                    'next_change_time': 1712614500,
                    'next_change_temperature': 16.5,
                },
            ),
            (CONTACT, {'alert_type': 'open', 'last_alert_time': 1740392572}),
            (BLIND, {'blind_action': 'stop', 'alert_type': 'none'}),
            (
                METER,
                {
                    'smartmeter_state': 'reducedResolution, scatteredLight',
                    'illuminance': 320,
                    'last_button_time': 1740392000,
                },
            ),
            (TRIGGER, {'trigger_enabled': True}),
        ):
            self.items = [Item(avm_data_type, ain) for avm_data_type in expected]
            self.home.cyclic_item_update()
            with self.subTest(ain=ain):
                self.assertEqual(
                    {item.config['avm_data_type']: item.writes for item in self.items},
                    {avm_data_type: [value] for avm_data_type, value in expected.items()},
                )

    def test_outlet_state_is_reported_in_case_of_error(self):
        on_off = self.get_unit(SOCKET)['interfaces']['onOffInterface']
        del on_off['active']
        on_off.update({'state': 'unknown', 'outletState': 'overcurrent'})
        self.home.update_devices()
        self.assertEqual(self.home._get_item_value(SOCKET, 'outlet_state'), 'overcurrent')

    def test_templates_and_triggers_are_no_devices(self):
        self.home.update_devices()
        self.assertEqual(list(self.home.rest_templates), [SCENARIO])
        self.assertEqual(list(self.home.rest_triggers), [TRIGGER])
        self.assertFalse({SCENARIO, TRIGGER} & set(self.home.get_devices_as_dict()))


class TestAhaInterfaceInAddition(RestTestCase):
    def setUp(self):
        super().setUp()
        self.home.update_devices()
        self.aha = self.home.get_device_elements
        self.aha.reset_mock()

    def test_new_devices_are_requested_once(self):
        self.home.update_devices()
        self.aha.assert_not_called()
        self.overview['units'].append(create_unit('12345', 'Neu', {}))
        self.home.update_devices()
        self.home.update_devices()
        self.aha.assert_called_once()

    def test_not_needed_for_values_of_rest_api(self):
        self.items = [Item('power', SOCKET), Item('set_level', LAMP), Item('statistics_temp', SOCKET)]
        self.items += [Item('illuminance', SOCKET), Item('template_apply', SCENARIO), Item('trigger_enabled', TRIGGER)]
        self.home.update_devices()
        self.aha.assert_not_called()
        self.assertEqual(self.home.get_item_source(self.items[0]), 'REST')

    def test_needed_for_missing_values(self):
        for item in (Item('switch_mode', SOCKET), Item('lock', GROUP), Item('power', 'unknown ain')):
            with self.subTest(avm_data_type=item.config['avm_data_type']):
                self.aha.reset_mock()
                self.items = [item]
                self.home.update_devices()
                self.aha.assert_called_once()
                self.assertEqual(self.home.get_item_source(item), 'AHA')

    def test_needed_just_once_for_items_read_at_init(self):
        self.items = [Item('device_id', SOCKET, cycle=0)]
        self.home.cyclic_item_update()
        self.aha.assert_called_once()
        self.home.cyclic_item_update()
        self.aha.assert_called_once()


class TestAvailability(RestTestCase):
    def setUp(self):
        super().setUp()
        self.item = Item('power', SOCKET)
        self.items = [self.item]

    def test_cyclic_update_sets_items(self):
        self.home.cyclic_item_update()
        self.assertEqual(self.item.writes, [27.36])
        self.assertTrue(self.home.rest_active)
        self.assertEqual(self.sent, [('GET', 'https://fritz.box/api/v0/smarthome/overview', None)])

    def test_aha_is_used_and_rest_paused_if_not_supported(self):
        response = create_response(404)
        self.home.connector.session.request.side_effect = lambda *args, **kwargs: response
        with self.assertLogs(self.home.logger, 'WARNING') as logs:
            self.assertTrue(self.home.update_devices())
            self.assertTrue(self.home.update_devices())

        self.assertEqual(self.home.get_device_elements.call_count, 2)
        self.home.connector.session.request.assert_called_once()
        self.assertEqual(len(logs.output), 1)
        self.assertFalse(self.home.rest_active)

        self.home._next_rest_try = 0
        self.home.connector.session.request.side_effect = self.answer
        self.home.update_devices()
        self.assertTrue(self.home.rest_active)
        self.assertIsNone(self.home.rest_error)

    def test_html_response_is_no_overview(self):
        response = SimpleNamespace(status_code=200, text='<html>', json=mock.Mock(side_effect=ValueError))
        self.home.connector.session.request.side_effect = lambda *args, **kwargs: response
        self.assertTrue(self.home.update_devices())
        self.assertFalse(self.home.rest_active)

    def test_rest_is_requested_again_after_temporary_error(self):
        self.home.update_devices()
        self.home.connector.session.request.side_effect = requests.exceptions.ConnectionError
        self.home.update_devices()
        self.assertFalse(self.home.rest_active)
        self.assertEqual(self.home.get_item_source(self.item), 'AHA')

        self.home.connector.session.request.side_effect = self.answer
        self.home.update_devices()
        self.assertTrue(self.home.rest_active)

    def test_values_of_rest_api_only_are_not_repeated_after_error(self):
        self.items = [Item('outlet_state', SOCKET)]
        self.home.cyclic_item_update()
        self.items[0].config['next_update'] = 0
        self.home.connector.session.request.side_effect = requests.exceptions.ConnectionError
        self.home.cyclic_item_update()
        self.assertEqual(self.items[0].writes, ['valid'])

    def test_expired_sid_is_renewed_once(self):
        sids = []

        def answer(method, url, headers, **kwargs):
            sids.append(headers['Authorization'])
            return create_response(401) if len(sids) == 1 else create_response(content=self.overview)

        self.home.connector.session.request.side_effect = answer
        with mock.patch.object(self.home.connector, 'renew_sid', return_value='new') as renew_sid:
            self.home.update_devices()
        renew_sid.assert_called_once_with('1234567890abcdef')
        self.assertEqual(sids, ['AVM-SID 1234567890abcdef', 'AVM-SID new'])
        self.assertTrue(self.home.rest_active)


class TestCommands(RestTestCase):
    def setUp(self):
        super().setUp()
        self.home.update_devices()

    def test_switch_by_item(self):
        self.home.handle_updated_item(Item('switch_state', SOCKET, False), 'switch_state', 0)
        method, url, _ = self.sent[-2]
        self.assertEqual((method, url), ('PUT', 'https://fritz.box/api/v0/smarthome/overview/units/11630%200015376'))
        self.assertEqual(self.get_interfaces_sent(), {'onOffInterface': {'active': False}})

    def test_toggle_uses_current_state(self):
        self.get_unit(SOCKET)['interfaces']['onOffInterface']['active'] = False
        self.home.set_switch_state_toggle(SOCKET)
        self.assertEqual(self.get_interfaces_sent(), {'onOffInterface': {'active': True}})

    def test_target_temperature(self):
        for value, expected in (
            (21.7, {'mode': 'temperature', 'celsius': 21.5}),
            (28, {'mode': 'temperature', 'celsius': 28.0}),
            (0, {'mode': 'off'}),
            (126.5, {'mode': 'off'}),
            (127, {'mode': 'on'}),
        ):
            with self.subTest(value=value):
                self.home.set_target_temperature(THERMOSTAT, value)
                self.assertEqual(self.get_interfaces_sent(), {'thermostatInterface': {'setPointTemperature': expected}})

    @mock.patch('plugins.avm.time.time', return_value=1000)
    def test_window_open_and_boost(self, _):
        self.home.set_window_open(THERMOSTAT, True)
        self.assertEqual(
            self.get_interfaces_sent(), {'thermostatInterface': {'windowOpenMode': {'enabled': True, 'endTime': 44200}}}
        )
        self.home.set_boost(THERMOSTAT, 60)
        self.assertEqual(
            self.get_interfaces_sent(), {'thermostatInterface': {'boost': {'enabled': True, 'endTime': 1060}}}
        )
        self.home.set_boost(THERMOSTAT, False)
        self.assertEqual(self.get_interfaces_sent(), {'thermostatInterface': {'boost': {'enabled': False}}})

    def test_level_switches_lamp(self):
        for level, active, expected in (
            (128, False, {'levelControlInterface': {'level': 50}, 'onOffInterface': {'active': True}}),
            (1, True, {'levelControlInterface': {'level': 1}}),
            (0, True, {'levelControlInterface': {'level': 0}, 'onOffInterface': {'active': False}}),
        ):
            with self.subTest(level=level):
                self.get_unit(LAMP)['interfaces']['onOffInterface']['active'] = active
                self.home.update_devices()
                self.home.set_level(LAMP, level)
                self.assertEqual(self.get_interfaces_sent(), expected)

    def test_level_of_blind(self):
        self.home.set_level_percentage(BLIND, 120)
        self.assertEqual(self.get_interfaces_sent(), {'levelControlInterface': {'level': 100}})

    def test_blind(self):
        for command, action in (('open', 'moveUp'), ('close', 'moveDown'), ('stop', 'stop')):
            getattr(self.home, f'set_blind_{command}')(BLIND)
            self.assertEqual(self.get_interfaces_sent(), {'blindInterface': {'blindAction': action}})

    def test_blind_by_item(self):
        self.home.handle_updated_item(Item('blind_action', BLIND, 'Open'), 'blind_action', 0)
        self.assertEqual(self.get_interfaces_sent(), {'blindInterface': {'blindAction': 'moveUp'}})
        self.sent.clear()
        with self.assertLogs(self.home.logger, 'WARNING'):
            self.home.handle_updated_item(Item('blind_action', BLIND, 'up'), 'blind_action', 0)
        self.assertFalse([entry for entry in self.sent if entry[0] == 'PUT'])

    def test_template_and_trigger_by_item(self):
        self.sent.clear()
        # there is no value to be read after applying a template
        self.home.handle_updated_item(Item('template_apply', SCENARIO, True), 'template_apply', 5)
        self.home.handle_updated_item(Item('template_apply', SCENARIO, False), 'template_apply', 0)
        self.home.handle_updated_item(Item('trigger_enabled', TRIGGER, False), 'trigger_enabled', 0)
        url = 'https://fritz.box/api/v0/smarthome/overview'
        self.assertEqual(
            [entry for entry in self.sent if entry[0] != 'GET'],
            [
                ('POST', f'{url}/templates/{SCENARIO}', {'triggerEvent': True}),
                ('PUT', f'{url}/triggers/{TRIGGER}', {'enabled': False}),
            ],
        )

    def test_unknown_template_and_trigger(self):
        self.sent.clear()
        with self.assertLogs(self.home.logger, 'WARNING') as logs:
            self.assertFalse(self.home.apply_template('tmp1'))
            self.assertFalse(self.home.set_trigger_enabled('trg1', True))
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(self.sent, [])

    def test_all_writeable_attributes_have_a_command(self):
        commands = self.home._get_commands(None)
        for avm_data_type in SMARTHOME_RW_ATTRIBUTES + SMARTHOME_WO_ATTRIBUTES:
            self.assertIn(avm_data_type.removeprefix('set_'), commands)

    def test_color(self):
        self.assertTrue(self.home.set_color(LAMP, [120, 160], mapped=False))
        self.assertEqual(
            self.get_interfaces_sent(), {'colorControlInterface': {'hsColor': {'hue': 120, 'saturation': 160}}}
        )
        self.home.set_color_temp(LAMP, 3000)
        self.assertEqual(self.get_interfaces_sent(), {'colorControlInterface': {'colorTemperature': 3000}})

    def test_refused_command(self):
        self.put_response = create_response(400, {'errors': [{'code': 3001}]})
        with self.assertLogs(self.home.logger, 'WARNING') as logs:
            self.assertFalse(self.home.set_state(LAMP, True))
        self.assertIn('status code 400, error codes [3001]', logs.output[0])
        self.home.aha_request.assert_not_called()

    def test_aha_is_used_for_unknown_unit(self):
        self.home.set_state(ain='unknown', state=True)
        self.home.aha_request.assert_called_once()
        self.assertFalse([entry for entry in self.sent if entry[0] == 'PUT'])


class TestActivation(unittest.TestCase):
    def create_home(self, **parameters):
        with (
            mock.patch('plugins.avm.SmartPlugin.__init__'),
            mock.patch.multiple(
                AVM,
                create=True,
                logger=logging.getLogger(__name__),
                get_fullname=mock.Mock(return_value='avm'),
                get_parameter_value=lambda _, name: ({'verify': True} | parameters).get(name),
                init_webinterface=mock.Mock(),
            ),
            mock.patch('plugins.avm.FritzDevice'),
            mock.patch('plugins.avm.FritzBoxConnector'),
        ):
            plugin = AVM(None)
            plugin._connect()
            return plugin.fritz_home

    def test_interface_depends_on_parameter(self):
        for value, expected, aha_enabled in (
            ('none', type(None), None),
            ('aha', FritzHome, True),
            ('AHA', FritzHome, True),
            ('rest', FritzHomeRest, False),
            ('rest+aha', FritzHomeRest, True),
        ):
            with self.subTest(avm_smarthome=value):
                home = self.create_home(avm_smarthome=value)
                self.assertIs(type(home), expected)
                self.assertEqual(getattr(home, 'aha_enabled', None), aha_enabled)

    def test_deprecated_parameter(self):
        with self.assertLogs(__name__, 'WARNING') as logs:
            self.assertIs(type(self.create_home(avm_smarthome='none', avm_home_automation=True)), FritzHome)
        self.assertIn("'avm_home_automation' is deprecated", logs.output[0])

        with self.assertNoLogs(__name__, 'WARNING'):
            home = self.create_home(avm_smarthome='rest', avm_home_automation=True)
            self.assertFalse(home.aha_enabled)
            self.assertIsNone(self.create_home(avm_smarthome='none', avm_home_automation=False))

    def test_values_in_plugin_yaml(self):
        with open(PLUGIN_YAML, encoding='utf-8') as file:
            parameter = ruamel.yaml.YAML(typ='safe').load(file)['parameters']['avm_smarthome']
        # the first one is used by SmartHomeNG for invalid values
        self.assertEqual(parameter['valid_list_ci'], ['none', 'AHA', 'REST', 'REST+AHA'])
        self.assertEqual(parameter['default'], 'none')
        for language in ('de', 'en'):
            self.assertEqual(len(parameter['valid_list_description'][language]), 4)


class TestRestExclusive(RestTestCase):
    """The AHA-HTTP Interface must not be used, if just the REST API is enabled"""

    def setUp(self):
        super().setUp()
        self.home = FritzHomeRest(self.home.connector, 0, self.home._plugin_instance, aha_enabled=False)
        self.home._request = mock.Mock(side_effect=AssertionError('AHA-HTTP Interface requested'))

    def test_values(self):
        power, unknown = Item('power', SOCKET), Item('power', 'unknown ain')
        self.items = [power, unknown]
        self.home.cyclic_item_update()
        self.assertEqual(self.home.get_device_by_ain(SOCKET).power, 27.36)
        self.assertEqual(self.home.get_item_source(power), 'REST')
        self.assertEqual(self.home.get_item_source(unknown), 'REST')

    def test_commands(self):
        self.home.update_devices()
        self.assertTrue(self.home.set_state(LAMP, True))
        with self.assertLogs(self.home.logger, 'WARNING') as logs:
            self.assertIsNone(self.home.set_switch_state_on('unknown'))
        self.assertIn("'setswitchon' for 'unknown' is not possible", logs.output[0])

    def test_no_fallback_if_not_available(self):
        self.home.connector.session.request.side_effect = requests.exceptions.ConnectionError
        with self.assertLogs(self.home.logger, 'WARNING') as logs:
            self.assertFalse(self.home.update_devices())
        self.assertIn('No data available', logs.output[0])
        self.assertFalse(self.home.rest_active)


class TestParseItem(unittest.TestCase):
    def parse(self, avm_data_type, rest_enabled, aha_enabled):
        """Return, if the item is used by the plugin, and the result of parse_item"""
        plugin = object.__new__(AVM)
        plugin.logger = logging.getLogger(__name__)
        plugin._cycle = 60
        plugin._smarthome_interfaces = ['rest'] * rest_enabled + ['aha'] * aha_enabled
        plugin.add_item = mock.Mock()
        plugin.has_iattr = lambda conf, attribute: attribute in conf
        plugin.get_iattr_value = lambda conf, attribute: conf.get(attribute)
        item = SimpleNamespace(
            conf={'avm_data_type': avm_data_type, 'avm_ain': SOCKET},
            property=SimpleNamespace(path='test.item'),
            find_attribute_with_instance=lambda attribute, default, **_: item.conf.get(attribute, default),
        )
        result = plugin.parse_item(item)
        return plugin.add_item.called, result

    def test_items_depend_on_the_interfaces(self):
        for rest_enabled, aha_enabled in ((False, True), (True, False), (True, True)):
            for avm_data_type in SMARTHOME_ATTRIBUTES:
                aha = avm_data_type not in SMARTHOME_REST_ONLY_ATTRIBUTES
                rest = avm_data_type in SMARTHOME_REST_ATTRIBUTES
                expected = (aha and aha_enabled) or (rest and rest_enabled)
                with self.subTest(rest_enabled=rest_enabled, aha_enabled=aha_enabled, avm_data_type=avm_data_type):
                    used, result = self.parse(avm_data_type, rest_enabled, aha_enabled)
                    self.assertEqual(used, expected)
                    writeable = avm_data_type in SMARTHOME_RW_ATTRIBUTES + SMARTHOME_WO_ATTRIBUTES
                    self.assertEqual(result is not None, expected and writeable)


class TestAhaCommands(unittest.TestCase):
    """The commands shared with the REST API are still sent to the AHA-HTTP Interface"""

    @mock.patch('plugins.avm.time.time', return_value=1000)
    def test_commands(self, _):
        home = object.__new__(FritzHome)
        home.logger = logging.getLogger(__name__)
        with mock.patch.object(home, 'aha_request', return_value=1) as request:
            home.set_window_open('1', True)
            home.set_boost('1', False)
            home.set_color('1', [120, 160], 1, False)
            home.set_color('1', [120, 160], 0, True)
            home.set_color_temp('1', 3000)

        self.assertEqual(
            [(call.kwargs.get('cmd') or call.args[0], call.kwargs['param']) for call in request.call_args_list],
            [
                ('sethkrwindowopen', {'endtimestamp': 44200}),
                ('sethkrboost', {'endtimestamp': 0}),
                ('setunmappedcolor', {'hue': 120, 'saturation': 160, 'duration': 10}),
                ('setcolor', {'hue': 120, 'saturation': 160, 'duration': 0}),
                ('setcolortemperature', {'temperature': 3000, 'duration': 10}),
            ],
        )


if __name__ == '__main__':
    unittest.main()
