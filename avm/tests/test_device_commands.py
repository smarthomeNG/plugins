"""Requests sent to the Fritz!Box via TR-064 and AHA-HTTP interface."""

import datetime
import logging
import unittest
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

from plugins.avm import AHA_STATS_ATTRIBUTES, FritzBoxConnector, FritzDevice, FritzHome


class TestTr064Commands(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.device = object.__new__(FritzDevice)
        self.device.logger = logging.getLogger(__name__)
        self.device.debug_log = False
        self.device._data_cache = {}
        self.device.default_connection_service = 'IP'
        self.device.client = None

    def test_get_phone_name_sends_index(self):
        def get_phone_port(NewIndex):
            return {'NewX_AVM_DE_PhoneName': f'phone {NewIndex}'}

        voip = SimpleNamespace(X_AVM_DE_GetPhonePort=get_phone_port)
        client = SimpleNamespace(InternetGatewayDevice=SimpleNamespace(X_VoIP=voip))
        with mock.patch.object(self.device, 'client', client):
            self.assertEqual(self.device.get_phone_name(2), 'phone 2')

    def test_poll_data_accepts_mapping_like_response(self):
        response = SimpleNamespace(get=lambda key: {'result': 'value'}.get(key))
        service = SimpleNamespace(Action=lambda: response)
        client = SimpleNamespace(Device=SimpleNamespace(Service=service))

        with mock.patch.object(self.device, 'client', client):
            self.assertEqual(
                self.device._poll_data('client', 'Device', 'Service', 'Action', out_argument='result'), 'value'
            )

    def test_poll_data_logs_unexpected_response_types(self):
        for response in (None, 42, SimpleNamespace(get='not callable')):
            with self.subTest(response=response):
                self.device._data_cache.clear()
                service = SimpleNamespace(Action=lambda: response)
                client = SimpleNamespace(Device=SimpleNamespace(Service=service))

                with (
                    mock.patch.object(self.device, 'client', client),
                    self.assertLogs(self.device.logger, level='WARNING') as logs,
                ):
                    result = self.device._poll_data('client', 'Device', 'Service', 'Action', out_argument='result')

                self.assertIsNone(result)
                self.assertIn(f"unexpected response type '{type(response).__name__}'", logs.output[0])

    def test_get_hosts_count_with_unavailable_host_list(self):
        with mock.patch.object(self.device, '_poll_fritz_device', return_value=None):
            self.assertEqual(self.device.get_hosts_count(), 0)

    def test_get_hosts_count_filters_inactive_hosts(self):
        response = SimpleNamespace(
            content=b'<hosts><host><Index>1</Index><Active>1</Active></host>'
            b'<host><Index>2</Index><Active>0</Active></host></hosts>'
        )
        self.device._timeout = 10
        self.device.verify = False
        with (
            mock.patch.object(self.device, '_poll_fritz_device', return_value='/hosts'),
            mock.patch.object(self.device, '_build_url', return_value='http://fritz.box'),
            mock.patch.object(self.device, '_request', return_value=response),
        ):
            self.assertEqual(self.device.get_hosts_count(), 2)
            self.assertEqual(self.device.get_hosts_count(only_active=True), 1)

    def test_reconnect_without_ppp_uses_wan_ip_connection(self):
        service = SimpleNamespace(ForceTermination=lambda: self.calls.append('terminated'))
        client = SimpleNamespace(WANConnectionDevice=SimpleNamespace(WANIPConnection=service))

        with mock.patch.object(self.device, 'client', client):
            self.device.reconnect()

        self.assertEqual(self.calls, ['terminated'])

    def test_wol_addresses_lan_device(self):
        hosts = SimpleNamespace(X_AVM_DE_GetAutoWakeOnLANByMACAddress=lambda **kwargs: self.calls.append(kwargs))
        client = SimpleNamespace(LANDevice=SimpleNamespace(Hosts=hosts))

        with mock.patch.object(self.device, 'client', client):
            self.device.wol('00:11:22:33:44:55')

        self.assertEqual(self.calls, [{'NewMACAddress': '00:11:22:33:44:55'}])

    def test_enabling_wlan_refreshes_matching_guest_time(self):
        switch = mock.Mock(return_value=True)
        guest_time = mock.Mock()
        other_guest_time = mock.Mock()
        configs = {
            switch: {'index': 3},
            guest_time: {'index': 3, 'avm_data_type': 'wlan_guest_time_remaining'},
            other_guest_time: {'index': 2, 'avm_data_type': 'wlan_guest_time_remaining'},
        }
        self.device._plugin_instance = SimpleNamespace(
            get_item_config=configs.get,
            get_tr064_items=lambda: [guest_time, other_guest_time],
            get_fullname=lambda: 'avm',
        )
        service = SimpleNamespace(
            SetEnable=lambda **kwargs: self.calls.append(('set', kwargs)),
            X_AVM_DE_GetWLANExtInfo=lambda: self.calls.append(('poll',)) or {'NewX_AVM_DE_TimeRemain': 120},
        )
        self.device.client = SimpleNamespace(LANDevice=SimpleNamespace(WLANConfiguration={3: service}))
        self.device._data_cache['LANDevice_WLANConfiguration_X_AVM_DE_GetWLANExtInfo_NewWLAN_3'] = {
            'NewX_AVM_DE_TimeRemain': 10
        }

        self.device.handle_updated_item(switch, 'wlanconfig', 0)

        self.assertEqual(self.calls, [('set', {'NewEnable': 1}), ('poll',)])
        guest_time.assert_called_once_with(120, 'avm')
        other_guest_time.assert_not_called()

    def test_wlan_refresh_skips_missing_or_unavailable_guest_time(self):
        switch = mock.Mock(return_value=True)
        guest_time = mock.Mock()
        configs = {switch: {'index': 3}, guest_time: {'index': 3, 'avm_data_type': 'wlan_guest_time_remaining'}}
        items = []
        self.device._plugin_instance = SimpleNamespace(
            get_item_config=configs.get, get_tr064_items=lambda: items, get_fullname=lambda: 'avm'
        )
        service = SimpleNamespace(
            SetEnable=lambda **kwargs: self.calls.append(('set', kwargs)),
            X_AVM_DE_GetWLANExtInfo=lambda: self.calls.append(('poll',)) or {},
        )
        self.device.client = SimpleNamespace(LANDevice=SimpleNamespace(WLANConfiguration={3: service}))

        self.device.handle_updated_item(switch, 'wlanconfig', 0)
        items.append(guest_time)
        self.device.handle_updated_item(switch, 'wlanconfig', 0)
        switch.return_value = False
        self.device.handle_updated_item(switch, 'wlanconfig', 0)

        self.assertEqual(
            self.calls, [('set', {'NewEnable': 1}), ('set', {'NewEnable': 1}), ('poll',), ('set', {'NewEnable': 0})]
        )
        guest_time.assert_not_called()


class TestDeviceStatistics(unittest.TestCase):
    SOCKET = """<devicestats>
        <temperature><stats count="3" grid="900" datatime="10000">245,-,250</stats></temperature>
        <voltage><stats count="2" grid="10" datatime="10000">228615,229040</stats></voltage>
        <power><stats count="2" grid="10" datatime="10000">1067,0</stats></power>
        <energy><stats count="1" grid="2678400" datatime="10000">413</stats>
            <stats count="3" grid="86400" datatime="1000000">41,0,126</stats></energy>
    </devicestats>"""
    SENSOR = """<devicestats>
        <temperature><stats count="1" grid="900" datatime="10000">200</stats></temperature>
        <humidity><stats count="1" grid="900" datatime="10000">55</stats></humidity>
    </devicestats>"""

    def setUp(self):
        self.home = object.__new__(FritzHome)
        self.home.logger = logging.getLogger(__name__)
        self.home.device_statistics_min_grid = 0
        self.responses = {'socket': self.SOCKET, 'sensor': self.SENSOR, 'unused': self.SENSOR, 'offline': None}
        self.devices = {ain: SimpleNamespace(ain=ain) for ain in self.responses}
        self.home.get_devices = lambda: list(self.devices.values())
        self.home.aha_request = mock.Mock(side_effect=self.get_response)

        configs = [{'avm_data_type': name, 'index': ain} for name in AHA_STATS_ATTRIBUTES for ain in self.responses]
        configs = [config for config in configs if config['index'] != 'unused']
        configs.append({'avm_data_type': 'power', 'index': 'unused'})
        self.home._plugin_instance = SimpleNamespace(
            get_smarthome_items=lambda: configs, get_item_config=lambda config: config
        )

    def get_response(self, command, ain):
        response = self.responses[ain]
        return None if response is None else ElementTree.fromstring(response)

    def test_all_statistics_of_a_device(self):
        self.home.add_device_statistics_to_devices()
        socket = self.devices['socket']
        self.assertEqual(socket.statistics_temp, [[8200, 25.0], [10000, 24.5]])
        self.assertEqual(socket.statistics_voltage, [[9990, 229.04], [10000, 228.615]])
        self.assertEqual(socket.statistics_power, [[9990, 0.0], [10000, 10.67]])
        self.assertEqual(socket.statistics_energy, [[10000, 413]])
        self.assertEqual(socket.statistics_energy_daily, [[827200, 126], [913600, 0], [1000000, 41]])
        self.assertFalse(hasattr(socket, 'statistics_hum'))
        self.assertEqual(self.devices['sensor'].statistics_temp, [[10000, 20.0]])
        self.assertEqual(self.devices['sensor'].statistics_hum, [[10000, 55]])
        self.assertFalse(hasattr(self.devices['sensor'], 'statistics_energy_daily'))
        self.assertEqual(self.home.device_statistics_min_grid, 10)

    def test_monthly_statistics_use_calendar_months(self):
        def timestamp(*date):
            return int(datetime.datetime(*date, 12, 30).timestamp())

        newest = timestamp(2026, 3, 31)
        self.responses['socket'] = f"""<devicestats><energy>
            <stats count="5" grid="2678400" datatime="{newest}">5,4,3,-,1</stats></energy></devicestats>"""
        self.assertEqual(
            self.home.get_device_statistics_series('socket')['statistics_energy'],
            [[timestamp(2025, 11, 30), 1], [timestamp(2026, 1, 31), 3], [timestamp(2026, 2, 28), 4], [newest, 5]],
        )

    def test_one_request_for_devices_used_by_items(self):
        self.home.add_device_statistics_to_devices()
        requested = [call.kwargs['ain'] for call in self.home.aha_request.call_args_list]
        self.assertEqual(sorted(requested), ['offline', 'sensor', 'socket'])

    def test_statistics_match_item_attributes(self):
        self.assertEqual(set(FritzHome.STATISTICS), set(AHA_STATS_ATTRIBUTES))


class TestAhaRequests(unittest.TestCase):
    def setUp(self):
        self.home = object.__new__(FritzHome)
        self.home.logger = logging.getLogger(__name__)
        self.home.connector = FritzBoxConnector('fritz.box', False, False, 'user', 'password', self.home.logger)
        self.home.connector.sid = '1234567890abcdef'
        self.home._timeout = 10
        self.home.get_state = lambda ain: True

    def test_request_passes_timeout(self):
        session = mock.MagicMock()
        session.get.return_value = SimpleNamespace(
            status_code=200, headers={'content-type': 'text/plain; charset=utf-8'}, text='1'
        )
        self.home.connector.session = session

        self.home._request('http://fritz.box', {})

        self.assertEqual(session.get.call_args.kwargs['timeout'], 10)

    def test_set_hsv_succeeds_if_both_commands_succeed(self):
        with mock.patch.object(self.home, 'aha_request', side_effect=[1, 128]):
            self.assertTrue(self.home.set_hsv('12345', [120, 160, 128], mapped=False))

    def test_set_hsv_fails_if_commands_fail(self):
        with mock.patch.object(self.home, 'aha_request', return_value=None):
            self.assertFalse(self.home.set_hsv('12345', [120, 160, 128], mapped=False))


if __name__ == '__main__':
    unittest.main()
