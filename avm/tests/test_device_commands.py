"""Requests sent to the Fritz!Box via TR-064 and AHA-HTTP interface."""

import logging
import unittest
from types import SimpleNamespace
from unittest import mock

from plugins.avm import FritzDevice, FritzHome


class TestTr064Commands(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.device = object.__new__(FritzDevice)
        self.device.logger = logging.getLogger(__name__)
        self.device.debug_log = False
        self.device._data_cache = {}
        self.device.default_connection_service = 'IP'

    def test_get_phone_name_sends_index(self):
        def get_phone_port(NewIndex):
            return {'NewX_AVM_DE_PhoneName': f'phone {NewIndex}'}

        voip = SimpleNamespace(X_AVM_DE_GetPhonePort=get_phone_port)
        self.device.client = SimpleNamespace(InternetGatewayDevice=SimpleNamespace(X_VoIP=voip))

        self.assertEqual(self.device.get_phone_name(2), 'phone 2')

    def test_reconnect_without_ppp_uses_wan_ip_connection(self):
        service = SimpleNamespace(ForceTermination=lambda: self.calls.append('terminated'))
        self.device.client = SimpleNamespace(WANConnectionDevice=SimpleNamespace(WANIPConnection=service))

        self.device.reconnect()

        self.assertEqual(self.calls, ['terminated'])

    def test_wol_addresses_lan_device(self):
        hosts = SimpleNamespace(X_AVM_DE_GetAutoWakeOnLANByMACAddress=lambda **kwargs: self.calls.append(kwargs))
        self.device.client = SimpleNamespace(LANDevice=SimpleNamespace(Hosts=hosts))

        self.device.wol('00:11:22:33:44:55')

        self.assertEqual(self.calls, [{'NewMACAddress': '00:11:22:33:44:55'}])


class TestAhaRequests(unittest.TestCase):
    def setUp(self):
        self.home = object.__new__(FritzHome)
        self.home.logger = logging.getLogger(__name__)
        self.home.verify = False
        self.home._sid = '1234567890abcdef'
        self.home._timeout = 10
        self.home.get_state = lambda ain: True

    def test_request_passes_timeout(self):
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = SimpleNamespace(
            status_code=200, headers={'content-type': 'text/plain; charset=utf-8'}, text='1'
        )
        self.home._session = session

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
