"""SOAP requests of TR-064 actions."""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import lxml.etree as ET
import requests

from plugins.avm.tr064.action import Action
from plugins.avm.tr064.client import Client
from plugins.avm.tr064.config import REQUEST_TIMEOUT

SERVICE_TYPE = 'urn:dslforum-org:service:X_AVM-DE_Homeauto:1'
ACTION_XML = """
<action xmlns="urn:dslforum-org:service-1-0">
    <name>GetInfo</name>
    <argumentList>
        <argument><name>NewAIN</name><direction>in</direction></argument>
        <argument><name>NewState</name><direction>out</direction></argument>
    </argumentList>
</action>
"""


class TestAction(unittest.TestCase):
    def test_parallel_calls_send_their_own_arguments(self):
        action = Action(ET.fromstring(ACTION_XML), None, 'http://fritz.box', 'GetInfo', SERVICE_TYPE, 'id', '/control')
        ains = [str(number) for number in range(8)]
        # all threads have built their request before the first one is evaluated
        barrier = threading.Barrier(len(ains))
        tostring = ET.tostring

        def delayed_tostring(*args, **kwargs):
            barrier.wait(5)
            return tostring(*args, **kwargs)

        def post(url, data=None, **kwargs):
            sent = [element.text for element in ET.fromstring(data.encode()).iter('NewAIN')]
            content = (
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                f'<u:GetInfoResponse xmlns:u="{SERVICE_TYPE}"><NewState>{",".join(sent)}</NewState></u:GetInfoResponse>'
                '</s:Body></s:Envelope>'
            )
            return SimpleNamespace(status_code=200, content=content.encode())

        result = {}
        with (
            mock.patch('plugins.avm.tr064.action.ET.tostring', delayed_tostring),
            mock.patch('plugins.avm.tr064.action.requests.post', post),
        ):
            threads = [
                threading.Thread(target=lambda ain=ain: result.update({ain: action(NewAIN=ain)['NewState']}))
                for ain in ains
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual(result, {ain: ain for ain in ains})


class TestTimeout(unittest.TestCase):
    """No request waits endlessly for the device"""

    DEVICE = b"""<root xmlns="urn:dslforum-org:device-1-0"><device>
        <deviceType>urn:dslforum-org:device:InternetGatewayDevice:1</deviceType>
        <serviceList><service><serviceType>urn:dslforum-org:service:DeviceInfo:1</serviceType>
        <serviceId>urn:DeviceInfo-com:serviceId:DeviceInfo1</serviceId><controlURL>/control</controlURL>
        <eventSubURL>/event</eventSubURL><SCPDURL>/scpd.xml</SCPDURL></service></serviceList></device></root>"""
    SERVICE = f'<scpd xmlns="urn:dslforum-org:service-1-0"><actionList>{ACTION_XML}</actionList></scpd>'.encode()

    def test_all_requests_have_a_timeout(self):
        def get(url, **kwargs):
            return SimpleNamespace(status_code=200, content=self.SERVICE if url.endswith('/scpd.xml') else self.DEVICE)

        with (
            mock.patch('requests.get', side_effect=get) as get_request,
            mock.patch('requests.post', side_effect=requests.exceptions.ReadTimeout) as post_request,
        ):
            client = Client('user', 'password', 'http://fritz.box:49000')
            with self.assertRaises(requests.exceptions.ReadTimeout):
                client.InternetGatewayDevice.DeviceInfo.GetInfo(NewAIN='1')
        self.assertEqual(get_request.call_count, 2)
        for call in (*get_request.call_args_list, *post_request.call_args_list):
            self.assertEqual(call.kwargs['timeout'], REQUEST_TIMEOUT)


if __name__ == '__main__':
    unittest.main()
