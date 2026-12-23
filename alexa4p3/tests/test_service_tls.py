import logging
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from plugins.alexa4p3.device import AlexaDevice, AlexaDevices
from plugins.alexa4p3.service import AlexaRequestHandler, AlexaService


class TestAlexaMissingEndpoints(unittest.TestCase):
    """Unknown endpoints receive a v3 error without executing a directive."""

    def setUp(self):
        self.handler = AlexaRequestHandler.__new__(AlexaRequestHandler)
        self.handler.devices = AlexaDevices()
        self.handler.logger = Mock(spec=logging.Logger)
        self.handler._proto = Mock()
        self.handler.actions = Mock()
        self.handler.respond = Mock()

    def test_unknown_endpoint_returns_v3_error(self):
        for namespace, name in [('Alexa', 'ReportState'), ('Alexa.PowerController', 'TurnOn')]:
            with self.subTest(directive=name):
                self.handler.respond.reset_mock()
                header = {
                    'namespace': namespace,
                    'name': name,
                    'messageId': 'request-id',
                    'correlationToken': 'request-correlation',
                    'payloadVersion': '3',
                }
                directive = {'header': header, 'endpoint': {'endpointId': 'obsolete-device'}, 'payload': {}}

                self.handler.p3_handle_control(header, {}, directive)

                self.handler.respond.assert_called_once()
                response = self.handler.respond.call_args.args[0]
                self.assertEqual(set(response), {'event'})
                event = response['event']
                self.assertEqual(event['header']['namespace'], 'Alexa')
                self.assertEqual(event['header']['name'], 'ErrorResponse')
                self.assertEqual(event['header']['payloadVersion'], '3')
                self.assertEqual(event['header']['correlationToken'], 'request-correlation')
                self.assertNotEqual(event['header']['messageId'], 'request-id')
                self.assertEqual(event['endpoint'], {'endpointId': 'obsolete-device'})
                self.assertEqual(event['payload']['type'], 'NO_SUCH_ENDPOINT')
                self.assertIn('obsolete-device', event['payload']['message'])
                self.assertEqual(header['name'], name)
                self.handler.actions.for_directive.assert_not_called()
                self.handler.logger.warning.assert_called()

    def test_known_endpoint_still_returns_state_report(self):
        self.handler.devices.put(AlexaDevice('known-device'))
        header = {
            'namespace': 'Alexa',
            'name': 'ReportState',
            'messageId': 'request-id',
            'correlationToken': 'request-correlation',
            'payloadVersion': '3',
        }
        directive = {'header': header, 'endpoint': {'endpointId': 'known-device'}, 'payload': {}}

        self.handler.p3_handle_control(header, {}, directive)

        self.handler.respond.assert_called_once()
        response = self.handler.respond.call_args.args[0]
        self.assertEqual(response['event']['header']['name'], 'StateReport')
        self.assertEqual(response['event']['endpoint']['endpointId'], 'known-device')
        self.assertEqual(response['context']['properties'][0]['value'], {'value': 'OK'})
        self.handler.logger.warning.assert_not_called()


@unittest.skipIf(shutil.which('openssl') is None, 'openssl command not available')
class TestAlexaServiceTls(unittest.TestCase):
    """AlexaService serves HTTPS when a certificate is configured."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='alexa4p3_tls.')
        self.addCleanup(self._tmp.cleanup)
        self.cert = os.path.join(self._tmp.name, 'cert.pem')
        self.key = os.path.join(self._tmp.name, 'key.pem')
        subprocess.run(
            [
                'openssl',
                'req',
                '-x509',
                '-newkey',
                'rsa:2048',
                '-nodes',
                '-days',
                '1',
                '-subj',
                '/CN=localhost',
                '-keyout',
                self.key,
                '-out',
                self.cert,
            ],
            check=True,
            capture_output=True,
        )

    def test_server_socket_is_tls_wrapped(self):
        service = AlexaService(
            None,
            logging.getLogger(__name__),
            '3',
            {},
            {},
            '127.0.0.1',
            0,
            https_certfile=self.cert,
            https_keyfile=self.key,
        )
        self.addCleanup(service.server.server_close)

        self.assertIsInstance(service.server.socket, ssl.SSLSocket)
