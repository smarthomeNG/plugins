"""Login and Session ID management."""

import hashlib
import logging
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from plugins.avm import (
    AVM,
    FritzAuthorizationError,
    FritzBoxConnector,
    FritzHome,
    FritzHttpInterfaceError,
    FritzHttpTimeoutError,
)

NO_SID = '0000000000000000'
SID_1 = '1111111111111111'
SID_2 = '2222222222222222'
CHALLENGE = '2$10$5a1711$20$5a1722'


def login_response(sid=NO_SID, challenge=CHALLENGE, blocktime=0):
    return SimpleNamespace(
        status_code=200,
        text=f'<SessionInfo><SID>{sid}</SID><Challenge>{challenge}</Challenge><BlockTime>{blocktime}</BlockTime></SessionInfo>',
    )


def create_connector(*responses):
    connector = FritzBoxConnector('fritz.box', True, False, 'user', 'secret', logging.getLogger(__name__))
    connector.session = mock.Mock()
    connector.session.get.side_effect = responses
    return connector


class TestLogin(unittest.TestCase):
    def test_host_prefix(self):
        for host, ssl, expected in (
            ('fritz.box', True, 'https://fritz.box'),
            ('fritz.box', False, 'http://fritz.box'),
            ('http://fritz.box/', True, 'http://fritz.box'),
        ):
            with self.subTest(host=host, ssl=ssl):
                connector = FritzBoxConnector(host, ssl, False, '', '', logging.getLogger(__name__))
                self.assertEqual(connector.prefixed_host, expected)

    def test_pbkdf2_login(self):
        connector = create_connector(login_response(), login_response(SID_1))
        self.assertEqual(connector.login(), SID_1)
        self.assertEqual(connector.sid, SID_1)

        static_hash = hashlib.pbkdf2_hmac('sha256', b'secret', bytes.fromhex('5a1711'), 10)
        expected = hashlib.pbkdf2_hmac('sha256', static_hash, bytes.fromhex('5a1722'), 20).hex()
        call = connector.session.get.call_args
        self.assertEqual(call.args, ('https://fritz.box/login_sid.lua?version=2',))
        self.assertEqual(call.kwargs['params'], {'username': 'user', 'response': f'5a1722${expected}'})
        for call in connector.session.get.call_args_list:
            self.assertEqual(call.kwargs['timeout'], 10)
            self.assertIs(call.kwargs['verify'], False)

    def test_md5_login(self):
        # example of the AVM documentation of login_sid.lua
        connector = create_connector(login_response(challenge='1234567z'), login_response(SID_1))
        connector.password = '\xe4bc'
        connector.login()
        self.assertEqual(
            connector.session.get.call_args.kwargs['params']['response'], '1234567z-9e224a41eeefa284df7bb0f26c2913e2'
        )

    def test_device_without_login(self):
        connector = create_connector(login_response(SID_1))
        self.assertEqual(connector.login(), SID_1)
        connector.session.get.assert_called_once()

    def test_block_time_is_waited_before_login(self):
        connector = create_connector(login_response(blocktime=8), login_response(SID_1))
        with mock.patch('plugins.avm.time.sleep') as sleep:
            connector.login()
        sleep.assert_called_once_with(8)

    def test_errors(self):
        for responses, error in (
            ([login_response(), login_response()], FritzAuthorizationError),
            ([login_response(challenge='')], FritzAuthorizationError),
            ([SimpleNamespace(status_code=500, text='<html>')], FritzHttpInterfaceError),
            ([SimpleNamespace(status_code=200, text='<a/>')], FritzHttpInterfaceError),
            ([requests.exceptions.ConnectTimeout()], FritzHttpTimeoutError),
            ([requests.exceptions.ConnectionError('url?response=hash')], FritzHttpInterfaceError),
        ):
            with self.subTest(responses=responses):
                connector = create_connector(*responses)
                connector.sid = SID_1
                with self.assertRaises(error) as context:
                    connector.login()
                self.assertIsNone(connector.sid)
                self.assertNotIn('hash', str(context.exception))

    def test_sid_is_renewed_once_for_parallel_requests(self):
        connector = create_connector(login_response(), login_response(SID_2))
        connector.sid = SID_1
        result = []
        threads = [threading.Thread(target=lambda: result.append(connector.renew_sid(SID_1))) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(result, [SID_2] * 5)
        self.assertEqual(connector.session.get.call_count, 2)

    def test_logout(self):
        connector = create_connector(SimpleNamespace(status_code=200))
        connector.logout()
        connector.session.get.assert_not_called()

        connector.sid = SID_1
        connector.logout()
        self.assertEqual(connector.session.get.call_args.kwargs['params'], {'logout': '1', 'sid': SID_1})
        self.assertIsNone(connector.sid)


class TestAhaWithConnector(unittest.TestCase):
    def create_home(self, *responses):
        connector = create_connector(*responses)
        connector.sid = SID_1
        return FritzHome(connector, 0, SimpleNamespace(logger=connector.logger, debug_log=False))

    def test_expired_sid_is_renewed(self):
        sids = []
        replies = iter([(403, ''), None, None, (200, '1')])
        logins = iter([login_response(), login_response(SID_2)])

        def get(url, params=None, **kwargs):
            reply = next(replies)
            if reply is None:
                return next(logins)
            sids.append(params['sid'])
            return SimpleNamespace(
                status_code=reply[0], headers={'content-type': 'text/plain; charset=utf-8'}, text=reply[1]
            )

        home = self.create_home()
        home.connector.session.get.side_effect = get
        self.assertIs(home.aha_request('getswitchstate', '12345', result_type='bool'), True)
        self.assertEqual(sids, [SID_1, SID_2])

    def test_unreachable_device_is_logged(self):
        offline = requests.exceptions.ConnectionError('offline')
        home = self.create_home(offline, offline)
        with self.assertLogs(home.logger, 'WARNING') as logs:
            self.assertIsNone(home.aha_request('getswitchstate', '12345'))
        self.assertIn('HTTP request failed: ConnectionError', logs.output[-1])

    def test_closed_connection_is_repeated_with_same_sid(self):
        home = self.create_home(
            requests.exceptions.ConnectionError('closed'),
            SimpleNamespace(status_code=200, headers={'content-type': 'text/plain; charset=utf-8'}, text='1'),
        )
        self.assertIs(home.aha_request('getswitchstate', '12345', result_type='bool'), True)
        self.assertEqual(home.connector.sid, SID_1)

    def test_parameters_of_content_type_are_optional(self):
        for parameters in ('', '; charset=utf-8', ';charset=utf-8; version=1'):
            with self.subTest(parameters=parameters):
                home = self.create_home(
                    SimpleNamespace(status_code=200, headers={'content-type': f'text/plain{parameters}'}, text='215\n'),
                    SimpleNamespace(status_code=200, headers={'content-type': f'text/xml{parameters}'}, text='<list/>'),
                )
                self.assertEqual(home.aha_request('gettemperature', '12345', result_type='int'), 215)
                self.assertEqual(home.aha_request('getdevicelistinfos').tag, 'list')

    def test_refused_request_neither_renews_nor_logs_sid(self):
        for result in (
            [SimpleNamespace(status_code=400)],
            [SimpleNamespace(status_code=500)],
            [requests.exceptions.ConnectionError(f'url: ?sid={SID_1}')] * 2,
            [SimpleNamespace(status_code=200, headers={'content-type': 'text/plain; charset=utf-8'}, text='inval')],
        ):
            with self.subTest(result=result), self.assertLogs(level='DEBUG') as logs:
                home = self.create_home(*result)
                self.assertIsNone(home.aha_request('getswitchstate', '12345'))
                self.assertEqual(home.connector.session.get.call_count, len(result))
                self.assertNotIn(SID_1, ''.join(logs.output))


class TestPluginInit(unittest.TestCase):
    PARAMETERS = {'host': 'fritz.box', 'avm_smarthome': 'aha', 'call_monitor': False, 'ssl': True, 'verify': True}

    def create_plugin(self, session):
        with (
            mock.patch('plugins.avm.SmartPlugin.__init__'),
            mock.patch.object(AVM, 'logger', logging.getLogger(__name__), create=True),
            mock.patch.object(AVM, 'get_fullname', lambda _: 'avm'),
            mock.patch.object(AVM, 'get_parameter_value', lambda _, name: self.PARAMETERS.get(name, '')),
            mock.patch.object(AVM, 'init_webinterface', create=True),
            mock.patch('plugins.avm.FritzDevice'),
            mock.patch('plugins.avm.requests.Session', return_value=session),
        ):
            plugin = AVM(None)
            plugin._connect()
            return plugin

    def test_interface_uses_connector(self):
        session = mock.Mock()
        session.get.side_effect = [login_response(), login_response(SID_1)]
        plugin = self.create_plugin(session)
        self.assertEqual(plugin.connector.sid, SID_1)
        self.assertIs(plugin.fritz_home.connector, plugin.connector)

    def test_failing_login_disables_interface(self):
        for result in ([login_response(), login_response()], requests.exceptions.ConnectionError('offline')):
            with self.subTest(result=result), self.assertLogs(__name__, 'WARNING'):
                session = mock.Mock()
                session.get.side_effect = result
                plugin = self.create_plugin(session)
                self.assertIsNone(plugin.connector)
                self.assertIsNone(plugin.fritz_home)
                session.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
