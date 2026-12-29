"""Values and commands of smarthome devices using the AHA-HTTP Interface."""

import unittest
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

from plugins.avm import FritzHome, FritzHomeRest
from plugins.avm.tests.test_plugin_lifecycle import Item, create_plugin


def create_home(home_class=FritzHome):
    plugin = create_plugin()
    connector = SimpleNamespace(
        sid='1234567890abcdef',
        prefixed_host='http://fritz.box',
        verify=False,
        session=mock.Mock(),
        renew_sid=mock.Mock(),
    )
    home = plugin.fritz_home = home_class(connector, 0, plugin)
    home.aha_request = mock.Mock(return_value=None)
    return home


class TestThermostat(unittest.TestCase):
    def test_target_temperature_is_encoded(self):
        home = create_home()
        for temperature, param in ((7.5, 253), (8, 16), (21.5, 43), (27.5, 55), (28, 56), (28.5, 254)):
            with self.subTest(temperature=temperature):
                home.set_target_temperature('1', temperature)
                self.assertEqual(home.aha_request.call_args.kwargs['param'], {'param': param})

    def test_values_read_for_off_and_on_can_be_written(self):
        home = create_home()
        for temperature, param in ((126.5, 253), (127, 254)):
            home.set_target_temperature('1', temperature)
            self.assertEqual(home.aha_request.call_args.kwargs['param'], {'param': param})

    def test_values_read_for_off_and_on_can_be_written_by_rest(self):
        home = create_home(FritzHomeRest)
        home._units = {'1': {'interfaces': {'thermostatInterface': {}}}}
        home._put_unit = mock.Mock()
        for temperature, set_point in (
            (126.5, {'mode': 'off'}),
            (127, {'mode': 'on'}),
            (28, {'mode': 'temperature', 'celsius': 28}),
        ):
            home.set_target_temperature('1', temperature)
            home._put_unit.assert_called_with('1', {'thermostatInterface': {'setPointTemperature': set_point}})


DEVICE = """<device identifier="1" id="16" functionbitmask="237572" fwversion="1" manufacturer="AVM" productname="Lamp">
<present>1</present><txbusy>0</txbusy><name>Lamp</name><simpleonoff><state>1</state></simpleonoff>
<levelcontrol><level>128</level><levelpercentage>50</levelpercentage></levelcontrol>
<colorcontrol supported_modes="5" current_mode="1" fullcolorsupport="1" mapped="{mapped}">{hue}{saturation}
<unmapped_hue>111</unmapped_hue><unmapped_saturation>222</unmapped_saturation><temperature/></colorcontrol></device>"""


def create_lamp(home, mapped=0, hue='<hue>10</hue>', saturation='<saturation>20</saturation>'):
    node = ElementTree.fromstring(DEVICE.format(mapped=mapped, hue=hue, saturation=saturation))
    device = home._devices['1'] = FritzHome.FritzhomeDevice(home, node=node)
    return device


class TestColor(unittest.TestCase):
    def test_color_depends_on_mapped(self):
        for mapped, color in ((0, [111, 222]), (1, [10, 20])):
            with self.subTest(mapped=mapped):
                lamp = create_lamp(create_home(), mapped)
                self.assertIs(lamp.mapped, bool(mapped))
                self.assertEqual(lamp.color, color)
                self.assertEqual(lamp.hsv, [*color, 128])

    def test_hue_and_saturation_zero_are_valid(self):
        home = create_home()
        home.set_color = mock.Mock()
        create_lamp(home, hue='<hue>0</hue>', saturation='<saturation>0</saturation>')
        self.assertTrue(home.set_saturation('1', 100))
        self.assertEqual(home.set_color.call_args.kwargs['hs'], [0, 100])
        self.assertTrue(home.set_hue('1', 100))
        self.assertEqual(home.set_color.call_args.kwargs['hs'], [100, 0])

        home._devices['1'].unmapped_hue = home._devices['1'].unmapped_saturation = 0
        self.assertTrue(home.set_unmapped_saturation('1', 100))
        self.assertEqual(home.set_color.call_args.kwargs['hs'], [0, 100])
        self.assertTrue(home.set_unmapped_hue('1', 100))
        self.assertEqual(home.set_color.call_args.kwargs['hs'], [100, 0])

    def test_missing_color_is_logged(self):
        # the device does not deliver hue and saturation, if a color temperature is set
        home = create_home()
        home.set_color = mock.Mock()
        lamp = create_lamp(home, mapped=1, hue='<hue/>', saturation='<saturation/>')
        self.assertIsNone(lamp.hue)
        self.assertIsNone(lamp.color)
        self.assertIsNone(lamp.hsv)
        for function in (home.set_hue, home.set_saturation):
            with self.assertLogs(level='WARNING'):
                self.assertFalse(function('1', 100))
        home.set_color.assert_not_called()

        lamp.unmapped_hue = lamp.unmapped_saturation = None
        for function in (home.set_unmapped_hue, home.set_unmapped_saturation):
            with self.assertLogs(level='WARNING'):
                self.assertFalse(function('1', 100))

    def test_color_items_can_be_written(self):
        for avm_data_type, value, color in (
            ('hue', 30, (30, 20)),
            ('saturation', 100, (10, 100)),
            ('unmapped_hue', 50, (50, 222)),
            ('unmapped_saturation', 90, (111, 90)),
            ('color', [200, 150], (200, 150)),
            ('hsv', [200, 150, 128], (200, 150)),
        ):
            with self.subTest(avm_data_type=avm_data_type):
                home = create_home()
                create_lamp(home)
                home.update_items_of_ain = mock.Mock()
                home._plugin_instance.get_item_config = lambda item: {'index': '1'}
                home.handle_updated_item(Item(value), avm_data_type, 0)
                command, params = home.aha_request.call_args_list[0]
                self.assertEqual(command, ('setunmappedcolor',))
                self.assertEqual((params['param']['hue'], params['param']['saturation']), color)
                if avm_data_type == 'hsv':
                    self.assertEqual(home.aha_request.call_args.kwargs['param'], {'level': 128})


class TestBattery(unittest.TestCase):
    def test_device_without_battery_has_no_value(self):
        lamp = create_lamp(create_home())
        self.assertIsNone(lamp.battery_level)
        self.assertIsNone(lamp.battery_low)

    def test_device_with_battery(self):
        node = ElementTree.fromstring(DEVICE.format(mapped=0, hue='', saturation=''))
        for name, value in (('battery', '70'), ('batterylow', '0')):
            ElementTree.SubElement(node, name).text = value
        device = FritzHome.FritzhomeDevice(create_home(), node=node)
        self.assertEqual(device.battery_level, 70)
        self.assertIs(device.battery_low, False)


class TestCyclicUpdate(unittest.TestCase):
    def setUp(self):
        self.home = create_home()
        self.home._devices = {'1': SimpleNamespace(energy=5, power=None)}
        self.home.update_devices = mock.Mock(return_value=True)
        self.item_configs = {}
        plugin = self.home._plugin_instance
        plugin.get_item_config = self.item_configs.get
        plugin.get_item_list = lambda filter_key, filter_value: list(self.item_configs)

    def add_item(self, avm_data_type, cycle=60):
        item = Item(None)
        self.item_configs[item] = {
            'avm_data_type': avm_data_type,
            'index': '1',
            'avm_data_cycle': cycle,
            'next_update': 0,
        }
        return item

    def test_read_all_updates_items_not_due(self):
        item = self.add_item('energy')
        for read_all, writes in ((False, 1), (False, 1), (True, 2)):
            self.home.cyclic_item_update(read_all=read_all)
            self.assertEqual(len(item.writes), writes)

    def test_device_is_requested_only_if_items_are_due(self):
        item, once = self.add_item('energy'), self.add_item('energy', cycle=0)
        self.add_item('power')
        self.add_item('set_level')
        with mock.patch('plugins.avm.time.time') as now:
            for now.return_value, requests, writes in ((1000, 1, 1), (1030, 1, 1), (1060, 2, 2), (1090, 2, 2)):
                self.home.cyclic_item_update()
                self.assertEqual(self.home.update_devices.call_count, requests)
                self.assertEqual(len(item.writes), writes)
        self.assertEqual(len(once.writes), 1)

    def test_failed_request_is_repeated(self):
        item = self.add_item('energy')
        self.home.update_devices.side_effect = [False, True]
        with self.assertLogs(level='WARNING'):
            self.home.cyclic_item_update()
        self.home.cyclic_item_update()
        self.assertEqual(len(item.writes), 1)


class TestReadTemperature(unittest.TestCase):
    def test_temperature(self):
        home = create_home()
        for raw, temperature in ((43, 21.5), (253, 126.5), (254, 127), (None, None)):
            home.aha_request.return_value = raw
            for function in (home.get_target_temperature, home.get_comfort_temperature, home.get_eco_temperature):
                self.assertEqual(function('1'), temperature)

    def test_reading_unmapped_color_does_not_log(self):
        home = create_home()
        create_lamp(home)
        with self.assertNoLogs(level='WARNING'):
            self.assertEqual(home.get_unmapped_hue('1'), 111)
            self.assertEqual(home.get_unmapped_saturation('1'), 222)


if __name__ == '__main__':
    unittest.main()
