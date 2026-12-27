"""SOAP requests of TR-064 actions."""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import lxml.etree as ET

from plugins.avm.tr064.action import Action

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


if __name__ == '__main__':
    unittest.main()
