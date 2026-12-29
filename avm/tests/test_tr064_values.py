"""Values read from the device using TR-064."""

import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from plugins.avm import CALL_MONITOR_ATTRIBUTES, TR064_ATTRIBUTES, FritzDevice
from plugins.avm.tests.test_plugin_lifecycle import Item, create_device, create_plugin
from plugins.avm.tr064_links import READ_ACTIONS, READ_METHODS, TRUE_RESPONSES


class TestLinks(unittest.TestCase):
    """Tables of tr064_links.py"""

    def test_all_readable_values_are_linked(self):
        links = {*READ_ACTIONS, *READ_METHODS, 'device_connection_location'}
        self.assertEqual(set(TR064_ATTRIBUTES) - set(CALL_MONITOR_ATTRIBUTES) - {'reboot'} - links, set())
        self.assertEqual(set(TRUE_RESPONSES) - links, set())

    def test_action_is_called_by_type_of_connection(self):
        device = create_device(create_plugin())
        for connection, service in (('IP', 'WANIPConnection'), ('PPP', 'WANPPPConnection'), (None, None)):
            with self.subTest(connection=connection):
                device._data_cache.clear()
                device.default_connection_service = connection
                action = mock.Mock(return_value={'NewUptime': '5'})
                device.client = SimpleNamespace(
                    WANConnectionDevice=SimpleNamespace(**{str(service): SimpleNamespace(GetInfo=action)})
                )
                self.assertEqual(device._poll_fritz_device('wan_uptime'), '5' if connection else None)
                self.assertEqual(action.call_count, 1 if connection else 0)

    def test_index_of_wlan_selects_the_service(self):
        device = create_device(create_plugin())
        services = [mock.Mock(), mock.Mock()]
        services[1].GetInfo.return_value = {'NewSSID': 'guest'}
        device.client = SimpleNamespace(LANDevice=SimpleNamespace(WLANConfiguration=services))
        self.assertEqual(device._poll_fritz_device('wlanconfig_ssid', 1), 'guest')
        device._set_fritz_device('set_wlan', {'NewEnable': 1}, 1)
        services[1].GetInfo.assert_called_once_with()
        services[1].SetEnable.assert_called_once_with(NewEnable=1)
        self.assertEqual(services[0].mock_calls, [])


class TestUnavailableValues(unittest.TestCase):
    def setUp(self):
        self.device = create_device(create_plugin())
        self.device._poll_data = mock.Mock()

    def test_unavailable_state_is_not_taken_for_false(self):
        for avm_data_type in ('wlanconfig', 'tam', 'deflection_enable', 'wan_is_connected', 'wps_active'):
            for data, expected in ((713, 713), (None, None), ('0', False)):
                with self.subTest(avm_data_type=avm_data_type, data=data):
                    self.device._poll_data.return_value = data
                    self.assertIs(self.device._poll_fritz_device(avm_data_type, 0), expected)

        self.device._poll_data.return_value = '1'
        self.assertIs(self.device._poll_fritz_device('wlanconfig', 0), True)

    def test_temperatures_are_converted(self):
        infos = {
            'NewFirmwareVersion': '04.94',
            'NewTemperatureCelsius': '215',
            'NewHkrSetTemperature': '210',
            'NewHkrReduceTemperature': '165',
            'NewHkrComfortTemperature': '220',
        }
        device = create_device(create_plugin())
        for response in (infos, 713, dict.fromkeys(infos)):
            for avm_data_type, expected in (
                ('temperature', 21.5),
                ('set_temperature', 21.0),
                ('set_temperature_reduced', 16.5),
                ('set_temperature_comfort', 22.0),
            ):
                with self.subTest(avm_data_type=avm_data_type, response=response):
                    if response is not infos:
                        expected = 713 if response == 713 else None
                    with mock.patch.object(device, '_call_action', return_value=response):
                        self.assertEqual(device._poll_fritz_device(avm_data_type, '1', enforce_read=True), expected)

    def test_item_keeps_its_value(self):
        item = Item(True)
        for data, successful in ((713, False), (None, True)):
            with self.subTest(data=data):
                self.device._poll_data.return_value = data
                self.assertIs(self.device._update_item_value(item, 'wlanconfig', 0), successful)
        self.assertEqual(item.writes, [])

    def test_functions_return_none_instead_of_error_code(self):
        self.device._poll_data.return_value = 713
        for function in (self.device.get_wlan, self.device.get_tam, self.device.get_deflection):
            self.assertIsNone(function(0))

    def test_unknown_host_is_not_active(self):
        for data, expected in ((714, False), (None, False), ('0', False), ('1', True)):
            with self.subTest(data=data):
                self.device._poll_data.return_value = data
                self.assertIs(self.device.is_host_active('00:00:00:00:00:01'), expected)

    def test_error_code_is_not_used_as_url(self):
        self.device._poll_data.return_value = 713
        self.device._request = mock.Mock()
        self.assertEqual(self.device.get_contact_name_by_phone_number('1234'), '1234')
        self.assertEqual(self.device.get_phone_numbers_by_name('name'), {})
        self.assertEqual(self.device.get_calllist(), [])
        for function in (
            self.device.get_wlan_devices,
            self.device.get_tam_list,
            self.device.get_hosts_dict,
            self.device.get_mesh_topology,
        ):
            self.assertIsNone(function())
        self.device._request.assert_not_called()


class TestCyclicUpdate(unittest.TestCase):
    def setUp(self):
        self.plugin = create_plugin()
        self.device = create_device(self.plugin)
        self.device.use_tr064_blacklist = True
        self.device.initial_read_done = False
        self.item_configs = {}
        self.plugin.get_item_config = self.item_configs.get
        self.plugin.get_item_list = lambda filter_key, filter_value: list(self.item_configs)
        self.item, self.config = self.add_item('uptime')

    def add_item(self, avm_data_type, index=None):
        item = Item(None)
        config = {
            'avm_data_type': avm_data_type,
            'index': index,
            'avm_data_cycle': 60,
            'next_update': 0,
            'error_count': 0,
        }
        self.item_configs[item] = config
        return item, config

    def update(self, *results):
        with mock.patch.object(self.device, '_poll_data', side_effect=results):
            for _ in results:
                self.device.cyclic_item_update(read_all=True)

    def test_item_is_blacklisted_after_consecutive_errors(self):
        self.update(713, '1', 713, '2', 713)
        self.assertEqual(self.config['error_count'], 1)
        self.update(713)
        self.assertEqual(self.config['error_count'], 2)
        self.update('3')
        self.assertEqual([value for value, _ in self.item.writes], ['1', '2'])

    def test_unreachable_device_does_not_blacklist_items(self):
        for error in (requests.exceptions.ConnectionError('offline'), requests.exceptions.ReadTimeout('timeout')):
            self.update(*[error] * 3)
            self.assertEqual(self.config['error_count'], 0)
        self.update(*[requests.exceptions.HTTPError('404')] * 2)
        self.assertEqual(self.config['error_count'], 2)

    def test_blacklisted_item_is_logged_once(self):
        with self.assertLogs(self.plugin.logger, 'INFO') as logs:
            self.update(713, 713, 713, 713)
        self.assertEqual(len([line for line in logs.output if 'is blacklisted' in line]), 1)

    def test_cycle_ends_if_device_is_not_reachable(self):
        others = [self.add_item('software_version')[0], self.add_item('serial_number')[0]]
        timeout = requests.exceptions.ReadTimeout('timeout')
        with (
            mock.patch.object(FritzDevice, '_call_action', side_effect=timeout) as request,
            mock.patch('plugins.avm.time.time', return_value=1000) as now,
        ):
            self.device.cyclic_item_update()
            self.assertEqual(request.call_count, 1)
            self.assertFalse(self.device.initial_read_done)

            # an item, which is never answered, does not block the other ones
            request.side_effect = [{'NewSoftwareVersion': '8.26', 'NewSerialNumber': '1'}]
            now.return_value = 1030
            self.device.cyclic_item_update()
            self.assertEqual([item.writes[-1][0] for item in others], ['8.26', '1'])
            self.assertEqual(self.item.writes, [])

            request.side_effect = [{'NewUpTime': '5'}]
            now.return_value = 1060
            self.device.cyclic_item_update()
            self.assertEqual(self.item.writes[-1][0], '5')
        self.assertEqual(self.config['error_count'], 0)

    def test_cycle_ends_if_list_is_not_reachable(self):
        self.config['avm_data_type'] = 'hosts_count'
        other = self.add_item('uptime')[0]
        self.device.get_hosts_count = mock.Mock(side_effect=requests.exceptions.ConnectionError('offline'))
        with mock.patch.object(self.device, '_poll_data') as poll_data:
            self.device.cyclic_item_update()
        poll_data.assert_not_called()
        self.assertEqual(other.writes, [])


class TestCalllist(unittest.TestCase):
    def test_current_calllist_is_returned(self):
        plugin = create_plugin()
        plugin.get_parameter_value = {'call_monitor_incoming_filter': '1234'}.get
        device = create_device(plugin)
        device.get_calllist = mock.Mock(side_effect=[['old'], ['new'], ['other']])
        self.assertEqual(plugin.get_calllist(), ['old'])
        self.assertEqual(plugin.get_calllist(), ['new'])
        device.get_calllist.assert_called_with('1234')
        self.assertEqual(plugin.get_calllist('5678'), ['other'])
        device.get_calllist.assert_called_with('5678')


class TestHosts(unittest.TestCase):
    def setUp(self):
        self.device = create_device(create_plugin())

    def test_all_hosts_are_returned(self):
        self.device._poll_fritz_device = mock.Mock(return_value='3')
        self.device.get_host_details = lambda index: {'index': index, 'is_active': index == 0}
        self.assertEqual([host['index'] for host in self.device.get_hosts()], [0, 1, 2])
        self.assertEqual([host['index'] for host in self.device.get_hosts(only_active=True)], [0])

    def test_identifier_as_text(self):
        self.device.get_hosts_dict = lambda: {1: {'HostName': 'pc', 'IPAddress': '192.168.178.2'}}
        self.assertEqual(self.device.get_hosts_list('hostname'), [{'hostname': 'pc'}])
        self.assertEqual(self.device.get_hosts_list(['hostname']), [{'hostname': 'pc'}])


class TestPhonebook(unittest.TestCase):
    def test_contact_of_number(self):
        contacts = (
            ('Long', '0891234567'),
            ('Short', '1234'),
            ('International', '+49 30 / 765-4321'),
            ('Internal', '**610'),
            ('Austria', '004312345678'),
        )
        content = ''.join(
            f'<contact><person><realName>{name}</realName></person><number>{number}</number></contact>'
            for name, number in contacts
        )
        device = create_device(create_plugin())
        device._timeout, device.verify = 10, False
        device._poll_fritz_device = mock.Mock(return_value='url')
        device._request = mock.Mock(
            return_value=mock.Mock(content=f'<phonebooks><phonebook>{content}</phonebook></phonebooks>'.encode())
        )
        for number, name in (
            ('0891234567', 'Long'),
            ('+49891234567', 'Long'),
            ('1234567', 'Long'),
            ('1234', 'Short'),
            ('1234#', 'Short'),
            ('0307654321', 'International'),
            ('00493076543210', '00493076543210'),
            ('**610', 'Internal'),
            ('+4312345678', 'Austria'),
            ('4567', '4567'),
            ('', ''),
        ):
            with self.subTest(number=number):
                self.assertEqual(device.get_contact_name_by_phone_number(number), name)


class TestDeviceLog(unittest.TestCase):
    def test_empty_lines_are_skipped(self):
        device = create_device(create_plugin())
        device.log_entry_count = 0
        entry = ['28.12.2026 10:00:00', 'Message', '-', '-']
        for log, expected in (('', None), ('28.12.26 10:00:00 Message\n', [entry])):
            with self.subTest(log=log):
                device._poll_fritz_device = mock.Mock(return_value=log)
                self.assertEqual(device.get_device_log_from_tr064_separated(), expected)


class TestRequestsPerCycle(TestCyclicUpdate):
    HOSTS = (
        b'<List><Item><Index>1</Index><MACAddress>00:00:00:00:00:01</MACAddress><Active>1</Active><X_AVM-DE_VPN>1'
        b'</X_AVM-DE_VPN></Item><Item><Index>2</Index><Active>0</Active></Item></List>'
    )
    MESSAGES = b'<Root><Message><New>1</New></Message><Message><New>0</New></Message></Root>'

    def test_lists_are_read_once(self):
        self.device._timeout, self.device.verify = 10, False
        self.device._build_url = lambda: ''
        self.device.is_fritzbox = lambda: True
        self.device._request = mock.Mock(
            side_effect=lambda url, *args: mock.Mock(content=self.HOSTS if url == '/hosts' else self.MESSAGES)
        )
        self.item_configs.clear()
        expected = {
            self.add_item('hosts_count')[0]: 2,
            self.add_item('device_vpn', '00:00:00:00:00:01')[0]: True,
            self.add_item('device_vpn', '00:00:00:00:00:02')[0]: False,
            self.add_item('tam_total_message_number', 0)[0]: 2,
            self.add_item('tam_new_message_number', 0)[0]: 1,
            self.add_item('tam_old_message_number', 0)[0]: 1,
        }
        for item in expected:
            item.find_attribute_with_instance = lambda *args, **kwargs: None

        def poll_data(client, device, service, *args):
            return '/hosts' if service == 'Hosts' else '/messages'

        with mock.patch.object(self.device, '_poll_data', side_effect=poll_data) as poll:
            for cycle in (1, 2):
                self.device.cyclic_item_update(read_all=True)
                self.assertEqual({item: item.writes[-1][0] for item in expected}, expected)
                self.assertEqual(self.device._request.call_count, 2 * cycle)
                self.assertEqual(poll.call_count, 2 * cycle)

            # functions always return the current values
            self.assertEqual(self.device.get_hosts_count(only_active=True), 1)
            self.assertEqual(self.device.get_hosts_count(), 2)
            self.assertEqual(self.device._request.call_count, 6)

    def test_value_read_before_the_cycle_is_not_used(self):
        with mock.patch.object(FritzDevice, '_call_action', side_effect=[{'NewUpTime': '1'}, {'NewUpTime': '2'}]):
            self.device._poll_fritz_device('uptime', enforce_read=True)
            self.device.cyclic_item_update()
        self.assertEqual([value for value, _ in self.item.writes], ['2'])

    def test_log_is_always_a_list(self):
        device = create_device(create_plugin())
        for log, expected in ((None, []), (401, []), ('', []), ('Entry 1\nEntry 2\n', ['Entry 1', 'Entry 2'])):
            with self.subTest(log=log):
                device._poll_fritz_device = mock.Mock(return_value=log)
                self.assertEqual(device.get_device_log_from_tr064(), expected)


class TestValuesAsDeliveredByTheDevice(unittest.TestCase):
    """Values of single actions, as they are written to the items"""

    MAC = '00:00:00:00:00:01'

    def setUp(self):
        self.plugin = create_plugin()
        self.device = create_device(self.plugin)
        self.device.client_igd = None

    def answer(self, *responses):
        self.device._data_cache.clear()
        self.device._call_action = mock.Mock(side_effect=responses)

    def actions(self):
        return [(call.args[0], call.args[3]) for call in self.device._call_action.call_args_list]

    def update(self, avm_data_type, index=None):
        item = Item(None)
        successful = self.device._update_item_value(item, avm_data_type, index)
        return successful, [value for value, _ in item.writes]

    def test_wps_is_active_according_to_its_status(self):
        for status, mode, expected in (('active', 'pbc', True), ('off', 'stop', False)):
            self.answer({'NewX_AVM_DE_WPSStatus': status, 'NewX_AVM_DE_WPSMode': mode})
            self.assertEqual(self.update('wps_active', 0), (True, [expected]))

    def test_error_codes_are_no_values(self):
        for avm_data_type in ('serial_number', 'uptime', 'wlanconfig'):
            # a busy device is no error of the item
            for code, successful in ((606, False), (599, False), (503, True)):
                with self.subTest(avm_data_type=avm_data_type, code=code):
                    self.answer(code)
                    self.assertEqual(self.update(avm_data_type, 0), (successful, []))

    def test_numbers_counted_by_the_plugin_are_values(self):
        self.device.get_hosts_count = mock.Mock(return_value=503)
        self.assertEqual(self.update('hosts_count'), (True, [503]))

    def test_host_info_of_the_mac_address(self):
        item = Item(None, avm_mac=self.MAC)
        index = self.plugin._get_tr064_item_config(item, 'host_info')['index']
        self.assertEqual(index, self.MAC)

        entry = {'NewIPAddress': '192.168.178.2', 'NewActive': '1', 'NewHostName': 'pc'}
        self.answer(entry)
        successful, values = self.update('host_info', index)
        self.assertEqual(self.actions(), [('client', 'GetSpecificHostEntry')])
        self.assertEqual(values[0]['mac_address'], self.MAC)
        self.assertEqual(values[0]['name'], 'pc')
        self.assertIs(values[0]['is_active'], True)

    def test_host_details_of_an_index(self):
        names = (
            'IPAddress',
            'AddressSource',
            'LeaseTimeRemaining',
            'MACAddress',
            'InterfaceType',
            'Active',
            'HostName',
        )
        self.answer({f'New{name}': '1' for name in names} | {'NewMACAddress': self.MAC})
        self.assertEqual(self.device.get_host_details(3)['mac_address'], self.MAC)
        self.assertEqual(self.actions(), [('client', 'GetGenericHostEntry')])

    def test_deflections_are_a_dict(self):
        entry = (
            '<Item><DeflectionId>{}</DeflectionId><Enable>1</Enable><Type>fromNumber</Type><Number>012345</Number>'
            '<Outgoing></Outgoing></Item>'
        )
        self.answer({'NewDeflectionList': f'<List>{entry.format(0)}{entry.format(1)}</List>'})
        values = {'Enable': '1', 'Type': 'fromNumber', 'Number': '012345', 'Outgoing': ''}
        self.assertEqual(self.update('deflections_details'), (True, [{0: values, 1: values}]))

        self.answer({'NewDeflectionList': '<List></List>'})
        self.assertEqual(self.device.get_deflections(), {})

    def test_counters_of_64_bit_are_preferred(self):
        self.device.client_igd = object()
        self.answer({'NewX_AVM_DE_TotalBytesSent64': '5000000000', 'NewX_AVM_DE_TotalBytesReceived64': '7'})
        self.assertEqual(self.update('wan_total_bytes_sent'), (True, ['5000000000']))
        self.assertEqual(self.update('wan_total_bytes_received'), (True, ['7']))
        self.assertEqual(self.actions(), [('client_igd', 'GetAddonInfos')])

    def test_counter_of_32_bit_without_counter_of_64_bit(self):
        for client_igd, responses in ((None, ()), (object(), ({'NewByteSendRate': '1'},))):
            with self.subTest(client_igd=client_igd):
                self.device.client_igd = client_igd
                self.answer(*responses, {'NewTotalBytesSent': '12'})
                self.assertEqual(self.update('wan_total_bytes_sent'), (True, ['12']))
                self.assertEqual(self.actions()[-1], ('client', 'GetTotalBytesSent'))

    def test_counter_of_32_bit_does_not_replace_a_failed_one_of_64_bit(self):
        self.device.client_igd = object()
        for response, successful in ((606, False), (requests.exceptions.ReadTimeout('timeout'), True)):
            with self.subTest(response=response):
                self.answer(response)
                self.assertEqual(self.update('wan_total_bytes_sent'), (successful, []))
                self.assertEqual(self.actions(), [('client_igd', 'GetAddonInfos')])


if __name__ == '__main__':
    unittest.main()
