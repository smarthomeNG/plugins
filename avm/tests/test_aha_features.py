"""Groups, unknown values, event times, blinds, templates and triggers of the AHA-HTTP Interface."""

import copy
import logging
import unittest
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

from plugins.avm import FritzHome, FritzHomeRest
from plugins.avm.tests.test_aha import create_home
from plugins.avm.tests.test_rest_api import OVERVIEW, SCENARIO, SOCKET, THERMOSTAT, create_response

GROUP = 'grp1'
TRIGGER = 'trg695F2D-3CBF1DC25'
TEMPLATE = 'tmp653A18-38AE7FDE9'

# thermostat and temperature sensor, alarm sensor, button, power meter
FUNCTIONS = 0x0010 | 0x0020 | 0x0040 | 0x0080 | 0x0100

HKR = """<hkr><tist>43</tist><tsoll>42</tsoll><komfort>42</komfort><absenk>32</absenk><boostactive>1</boostactive>
<adaptiveHeatingActive>1</adaptiveHeatingActive><adaptiveHeatingRunning>0</adaptiveHeatingRunning>
<nextchange><endperiod>1700000000</endperiod><tchange>32</tchange></nextchange></hkr>"""


def create_node(content='', ain='1', tag='device', functions=FUNCTIONS):
    return ElementTree.fromstring(
        f'<{tag} identifier="{ain}" id="16" functionbitmask="{functions}" fwversion="1" manufacturer="AVM" '
        f'productname=""><present>1</present><name>{ain}</name>{content}</{tag}>'
    )


def create_device(content, **kwargs):
    return FritzHome.FritzhomeDevice(create_home(), node=create_node(content, **kwargs))


class Item:
    def __init__(self, avm_data_type, ain, value=None):
        self.value = value
        self.writes = []
        self.config = {'avm_data_type': avm_data_type, 'index': ain, 'avm_data_cycle': 60, 'next_update': 0}
        self.property = SimpleNamespace(path=f'test.{avm_data_type}')

    def __call__(self, value=None, caller=None):
        if caller is not None:
            self.writes.append(value)
        return self.value


def create_home_with_items(items, home_class=FritzHome, devices=(), triggers=None):
    """Return a home, whose AHA-HTTP Interface answers with the given devices and triggers"""
    home = create_home(home_class)
    plugin = home._plugin_instance
    plugin.get_item_config = lambda item: item.config
    plugin.get_item_list = lambda filter_key, filter_value: [
        item for item in items if item.config.get(filter_key, 'smarthome') == filter_value
    ]

    def answer(cmd, ain=None, **kwargs):
        if cmd == 'getdevicelistinfos':
            root = ElementTree.Element('devicelist')
            root.extend(devices)
            return root
        if cmd == 'gettriggerlistinfos':
            root = ElementTree.Element('triggerlist')
            for identifier, active in (triggers or {}).items():
                ElementTree.SubElement(root, 'trigger', identifier=identifier, active=str(active))
            return root
        return '1'

    home.aha_request.side_effect = answer
    return home


def get_commands(home):
    return [call.args[0] for call in home.aha_request.call_args_list]


class TestGroups(unittest.TestCase):
    def test_devices_and_groups_are_read(self):
        home = create_home_with_items([], devices=(create_node(), create_node(ain=GROUP, tag='group')))
        self.assertTrue(home.update_devices())
        self.assertEqual(list(home.get_devices_as_dict()), ['1', GROUP])


class TestUnknownValues(unittest.TestCase):
    def test_thermostat_without_hkr(self):
        device = create_device('')
        self.assertIsNone(device.target_temperature)
        self.assertIsNone(device.next_change_time)

    def test_empty_values_are_unknown(self):
        device = create_device(
            '<hkr><tist/><tsoll/><komfort/><absenk/><battery/><batterylow/><errorcode/><lock/></hkr>'
            '<powermeter><power/><voltage/><energy/></powermeter>'
        )
        for name in (
            'current_temperature',
            'target_temperature',
            'temperature_comfort',
            'temperature_reduced',
            'battery_level',
            'battery_low',
            'errorcode',
            'lock',
            'power',
            'voltage',
            'current',
            'energy',
        ):
            with self.subTest(name=name):
                self.assertIsNone(getattr(device, name))

    def test_zero_is_a_value(self):
        device = create_device(
            '<hkr><errorcode>0</errorcode><battery>0</battery></hkr>'
            '<powermeter><power>0</power><voltage>230000</voltage><energy>0</energy></powermeter>'
        )
        self.assertEqual(
            (device.errorcode, device.battery_level, device.power, device.current, device.energy), (0, 0, 0, 0, 0)
        )


class TestValuesSharedWithRestApi(unittest.TestCase):
    def test_thermostat(self):
        device = create_device(HKR)
        self.assertIs(device.boost_active, True)
        self.assertIs(device.adaptive_heating_active, False)
        self.assertEqual((device.next_change_time, device.next_change_temperature), (1700000000, 16.0))

    def test_unknown_next_temperature(self):
        device = create_device('<hkr><nextchange><endperiod>0</endperiod><tchange>255</tchange></nextchange></hkr>')
        self.assertEqual((device.next_change_time, device.next_change_temperature), (0, None))

    def test_current_and_alert_time(self):
        device = create_device(
            '<powermeter><power>9200</power><voltage>230000</voltage><energy>1</energy></powermeter>'
            '<alert><state>1</state><lastalertchgtimestamp>1700000000</lastalertchgtimestamp></alert>'
        )
        self.assertEqual(device.current, 0.04)
        self.assertEqual(device.last_alert_time, 1700000000)

    def test_button_times(self):
        buttons = (
            '<button identifier="1-1" id="5000"><name>a</name><lastpressedtimestamp>100</lastpressedtimestamp></button>'
            '<button identifier="1-3" id="5001"><name>b</name><lastpressedtimestamp>200</lastpressedtimestamp></button>'
            '<button identifier="1-5" id="5002"><name>c</name><lastpressedtimestamp/></button>'
        )
        home = create_home_with_items([], devices=(create_node(buttons),))
        for ain, expected in (('1', 200), ('1-1', 100), ('1-3', 200), ('1-5', None), ('2', None)):
            with self.subTest(ain=ain):
                self.assertEqual(home._get_item_value(ain, 'last_button_time'), expected)


class TestCommands(unittest.TestCase):
    def test_blind_by_item(self):
        home = create_home_with_items([])
        for action in ('open', 'Close', 'stop'):
            home.handle_updated_item(Item('blind_action', '1', action), 'blind_action', 0)
        self.assertEqual(
            [call for call in home.aha_request.call_args_list if call.args[0] == 'setblind'],
            [mock.call('setblind', ain='1', param={'target': action}) for action in ('open', 'close', 'stop')],
        )
        with self.assertLogs(home.logger, 'WARNING'):
            self.assertFalse(home.set_blind_action('1', 'up'))

    def test_blind_action_is_not_read(self):
        item = Item('blind_action', '1')
        home = create_home_with_items([item], devices=(create_node(),))
        home.cyclic_item_update()
        home.aha_request.assert_not_called()
        self.assertEqual(item.writes, [])

    def test_template_by_item(self):
        home = create_home_with_items([])
        home.handle_updated_item(Item('template_apply', TEMPLATE, False), 'template_apply', 0)
        self.assertNotIn('applytemplate', get_commands(home))
        home.handle_updated_item(Item('template_apply', TEMPLATE, True), 'template_apply', 0)
        self.assertIn(mock.call('applytemplate', ain=TEMPLATE), home.aha_request.call_args_list)

    def test_trigger_is_switched_and_read(self):
        item = Item('trigger_enabled', TRIGGER, False)
        home = create_home_with_items([item], triggers={TRIGGER: 0})
        home.handle_updated_item(item, 'trigger_enabled', 0)
        self.assertIn(mock.call('settriggeractive', ain=TRIGGER, param={'active': 0}), home.aha_request.call_args_list)
        self.assertEqual(item.writes, [False])

    def test_triggers_are_requested_only_if_used(self):
        home = create_home_with_items([Item('power', '1')], devices=(create_node(),))
        home.update_devices()
        self.assertEqual(get_commands(home), ['getdevicelistinfos'])


class TestTemplatesAndTriggersList(unittest.TestCase):
    def test_list_of_the_web_interface(self):
        home = create_home()
        lists = {
            'gettemplatelistinfos': f'<templatelist><template identifier="{TEMPLATE}"><name>Weekend</name>'
            '<applymask><hkr_temperature/></applymask></template><template identifier="tmp2"><name>Leaving</name>'
            '<applymask><sub_templates/></applymask></template></templatelist>',
            'gettriggerlistinfos': f'<triggerlist><trigger identifier="{TRIGGER}" active="1"><name>Alert</name>'
            '</trigger></triggerlist>',
        }
        home.aha_request.side_effect = lambda cmd, **kwargs: ElementTree.fromstring(lists[cmd])
        self.assertEqual(
            home.get_templates_and_triggers(),
            (
                {TEMPLATE: {'name': 'Weekend'}, 'tmp2': {'name': 'Leaving', 'scenario': True}},
                {TRIGGER: {'name': 'Alert', 'enabled': True}},
            ),
        )


class TestAhaReplacesRestApi(unittest.TestCase):
    def setUp(self):
        self.items = [Item('trigger_enabled', TRIGGER)]
        self.home = create_home_with_items(self.items, FritzHomeRest, triggers={TRIGGER: 1})
        self.home.connector.session.request = mock.Mock(side_effect=AssertionError('REST API requested'))
        # the REST API is not available
        self.home._next_rest_try = float('inf')

    def test_template_and_trigger(self):
        self.assertTrue(self.home.apply_template(TEMPLATE))
        self.assertTrue(self.home.set_trigger_enabled(TRIGGER, True))
        self.assertEqual(get_commands(self.home), ['applytemplate', 'settriggeractive'])

    def test_trigger_is_read(self):
        with self.assertLogs(self.home.logger, logging.INFO):
            self.home.cyclic_item_update()
        self.assertEqual(self.items[0].writes, [True])

    def test_former_blind_action_is_not_repeated(self):
        self.home._devices['1'] = SimpleNamespace(blind_action='stop', buttons={})
        self.assertIsNone(self.home._get_item_value('1', 'blind_action'))


def create_rest_home(items, smarthome, *overviews):
    """Return a home, whose REST API answers with the given overviews one after the other, the last one repeatedly"""
    home = create_home_with_items(items, FritzHomeRest)
    home._plugin_instance.get_parameter_value = lambda name: None
    home.aha_enabled = 'AHA' in smarthome
    responses = [create_response(content=overview) for overview in overviews]

    def request(method, route, body=None):
        if method == 'GET' and route == home.OVERVIEW_ROUTE:
            return responses.pop(0) if len(responses) > 1 else responses[0]
        return create_response()

    home._rest_request = mock.Mock(side_effect=request)
    return home


class TestRestWithoutReadableItems(unittest.TestCase):
    def test_first_command_reads_the_overview(self):
        commands = {
            'template_apply': lambda home: home.apply_template(SCENARIO),
            'set_target_temperature': lambda home: home.set_target_temperature(THERMOSTAT, 21),
        }
        for avm_data_type, command in commands.items():
            with self.subTest(avm_data_type=avm_data_type):
                home = create_rest_home([Item(avm_data_type, THERMOSTAT)], 'REST', OVERVIEW)
                home.cyclic_item_update(read_all=True)
                self.assertIsNot(command(home), False)
                self.assertIn(home._rest_request.call_args.args[0], ('POST', 'PUT'))


class TestValuesMissingInLaterResponses(unittest.TestCase):
    def test_former_value_is_not_written_again(self):
        second = copy.deepcopy(OVERVIEW)
        for unit in second['units']:
            if unit['ain'] == SOCKET:
                unit['interfaces']['multimeterInterface']['state'] = 'unknown'
        # with REST+AHA the request of the AHA-HTTP Interface fails in the second cycle
        for smarthome in ('REST', 'REST+AHA'):
            with self.subTest(smarthome=smarthome):
                item = Item('power', SOCKET)
                home = create_rest_home([item], smarthome, OVERVIEW, second)
                home.cyclic_item_update(read_all=True)
                home.aha_request.side_effect, home.aha_request.return_value = None, None
                home.cyclic_item_update(read_all=True)
                self.assertEqual(len(item.writes), 1)


if __name__ == '__main__':
    unittest.main()
