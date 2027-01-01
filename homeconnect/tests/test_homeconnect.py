import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import lib.shyaml as shyaml
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from plugins.homeconnect import SHNGHomeConnect
from plugins.homeconnect.api import TIMEOUT_S, HomeConnect, HomeConnectAppliance, HomeConnectError
from requests import Response
from requests.exceptions import HTTPError
from tests.plugin_contract._mockitem import MockItem
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class FakeHomeConnect:
    def __init__(self):
        self.responses = {
            '/status': {
                'status': [
                    {'key': 'BSH.Common.Status.OperationState', 'value': 'BSH.Common.EnumType.OperationState.Run'},
                    {'key': 'BSH.Common.Status.DoorState', 'value': 'BSH.Common.EnumType.DoorState.Closed'},
                    {'key': 'Dishcare.Dishwasher.Status.SaltNearlyEmpty', 'value': False},
                ]
            },
            '/programs/active': {
                'key': 'Dishcare.Dishwasher.Program.Eco50',
                'options': [
                    {'key': 'BSH.Common.Option.RemainingProgramTime', 'value': 10836, 'unit': 'seconds'},
                    {'key': 'BSH.Common.Option.ProgramProgress', 'value': 39, 'unit': '%'},
                ],
            },
            '/programs/selected': {
                'key': 'Dishcare.Dishwasher.Program.Eco50',
                'options': [{'key': 'Dishcare.Dishwasher.Option.HalfLoad', 'value': False}],
            },
            '/programs/available': {'programs': [{'key': 'Dishcare.Dishwasher.Program.Eco50'}]},
        }
        self.appliance = HomeConnectAppliance(self, haId='dishwasher-id', connected=True)

    def token_expired(self, token):
        return False

    def ensure_token(self):
        return True

    def get_appliances(self):
        return [self.appliance]

    def get(self, endpoint):
        response = self.responses[endpoint.removeprefix('/api/homeappliances/dishwasher-id')]
        if isinstance(response, Exception):
            raise response
        import copy

        return copy.deepcopy(response)


class ChildItem(MockItem):
    def __init__(self, path, conf, parent):
        super().__init__(path, conf)
        self.parent = parent

    def return_parent(self):
        return self.parent


class TestHomeConnect(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = SHNGHomeConnect
    ITEM_ATTR_SETS = [{'ha_id': 'dishwasher-id', 'homeconnect_data_type': 'status'}]

    def setUp(self):
        parameter_patch = patch.object(SHNGHomeConnect, 'get_parameter_value', return_value=None)
        webif_patch = patch.object(SHNGHomeConnect, 'init_webinterface', return_value=False)
        parameter_patch.start()
        webif_patch.start()
        self.addCleanup(parameter_patch.stop)
        self.addCleanup(webif_patch.stop)
        super().setUp()

    def _prepare_poll(self, types):
        self.plugin._hc = FakeHomeConnect()
        self.plugin._token = {'expires_at': 123}
        self.plugin.alive = True
        parent = MockItem('dishwasher', {'ha_id': 'dishwasher-id'})
        items = {}
        for data_type in types:
            item = ChildItem(f'dishwasher.{data_type}', {'homeconnect_data_type': data_type}, parent)
            self.plugin.parse_item(item)
            items[data_type] = item
        return items

    def test_poll_reads_status_and_programs(self):
        types = [
            'status',
            'statuses',
            'operation_state',
            'door_state',
            'available_programs',
            'active_program',
            'selected_program',
            'active_options',
            'selected_options',
            'remaining_program_time',
            'program_progress',
        ]
        items = self._prepare_poll(types)
        self.plugin._update()
        self.assertIs(items['status'](), True)
        self.assertEqual(items['operation_state'](), 'BSH.Common.EnumType.OperationState.Run')
        self.assertEqual(items['door_state'](), 'BSH.Common.EnumType.DoorState.Closed')
        self.assertEqual(items['available_programs'](), ['Dishcare.Dishwasher.Program.Eco50'])
        self.assertIs(items['statuses']()['Dishcare.Dishwasher.Status.SaltNearlyEmpty'], False)
        self.assertEqual(items['active_program'](), 'Dishcare.Dishwasher.Program.Eco50')
        self.assertEqual(items['selected_program'](), 'Dishcare.Dishwasher.Program.Eco50')
        self.assertEqual(items['remaining_program_time'](), 10836)
        self.assertEqual(items['program_progress'](), 39)
        self.assertEqual(items['active_options']()['BSH.Common.Option.RemainingProgramTime'], 10836)
        self.assertIs(items['selected_options']()['Dishcare.Dishwasher.Option.HalfLoad'], False)

    def test_no_active_program_clears_only_program_name(self):
        items = self._prepare_poll(['active_program', 'remaining_program_time', 'active_options'])
        self.plugin._update()
        self.plugin._hc.responses['/programs/active'] = HomeConnectError({'key': 'SDK.Error.NoProgramActive'})
        self.plugin._update()
        self.assertEqual(items['active_program'](), '')
        self.assertEqual(items['remaining_program_time'](), 10836)
        self.assertEqual(items['active_options']()['BSH.Common.Option.ProgramProgress'], 39)

    def test_failures_offline_and_removed_items_preserve_values(self):
        items = self._prepare_poll(['status', 'operation_state', 'active_program', 'selected_program'])
        self.plugin._update()
        self.plugin._hc.responses['/programs/active'] = HomeConnectError({'key': 'temporary'})
        self.plugin._hc.responses['/status'] = HomeConnectError({'key': 'temporary'})
        self.plugin.remove_item(items['selected_program'])
        self.plugin.run()
        self.plugin._hc.responses['/programs/selected']['key'] = 'another-program'
        self.plugin._update()
        self.assertEqual(items['active_program'](), 'Dishcare.Dishwasher.Program.Eco50')
        self.assertEqual(items['operation_state'](), 'BSH.Common.EnumType.OperationState.Run')
        self.assertEqual(items['selected_program'](), 'Dishcare.Dishwasher.Program.Eco50')
        self.plugin._hc.appliance.connected = False
        self.plugin._update()
        self.assertIs(items['status'](), False)
        self.assertEqual(items['active_program'](), 'Dishcare.Dishwasher.Program.Eco50')

    def test_incomplete_responses_preserve_previous_values(self):
        items = self._prepare_poll(['available_programs', 'active_program', 'remaining_program_time'])
        self.plugin._update()
        self.plugin._hc.responses['/programs/available'] = {}
        self.plugin._hc.responses['/programs/active'] = {}
        self.plugin._update()
        self.assertEqual(items['available_programs'](), ['Dishcare.Dishwasher.Program.Eco50'])
        self.assertEqual(items['active_program'](), 'Dishcare.Dishwasher.Program.Eco50')
        self.assertEqual(items['remaining_program_time'](), 10836)

    def test_unknown_appliance_is_reported_without_changing_values(self):
        items = self._prepare_poll(['status'])
        self.plugin._hc.get_appliances = lambda: []
        with self.assertLogs(self.plugin.logger, level='WARNING') as logs:
            self.plugin._update()
        self.assertIn('dishwasher-id', logs.output[0])
        self.assertIsNone(items['status']())

    def _client_with_token(self, directory, lifetime, transport):
        token_file = Path(directory) / 'token.json'
        token = {
            'access_token': 'old-access',
            'refresh_token': 'old-refresh',
            'token_type': 'Bearer',
            'expires_at': int(time.time()) + lifetime,
        }
        token_file.write_text(json.dumps(token))
        patcher = patch('requests.Session.request', side_effect=transport)
        patcher.start()
        self.addCleanup(patcher.stop)
        return HomeConnect('client', 'secret', token_cache=str(token_file)), token_file

    @staticmethod
    def _response(payload, status=200):
        response = Response()
        response.status_code = status
        response._content = json.dumps(payload).encode()
        return response

    def test_poll_renews_token_about_to_expire(self):
        self._assert_poll_renews_token(30)

    def test_poll_renews_expired_token(self):
        self._assert_poll_renews_token(-3600)

    def _assert_poll_renews_token(self, lifetime):
        sent = []

        def transport(method, url, **kwargs):
            if url.endswith('/security/oauth/token'):
                sent.append(dict(kwargs['data']))
                return self._response({'access_token': 'new-access', 'token_type': 'Bearer', 'expires_in': 3600})
            sent.append(kwargs['headers']['Authorization'])
            return self._response({'data': {'homeappliances': [{'haId': 'dishwasher-id', 'connected': True}]}})

        with TemporaryDirectory() as directory:
            items = self._prepare_poll(['status'])
            client, token_file = self._client_with_token(directory, lifetime, transport)
            client.token_listener = self.plugin.set_token
            self.plugin._hc = client
            self.plugin._token = client.token_load()

            self.plugin._update()

            saved = json.loads(token_file.read_text())

        self.assertIs(items['status'](), True)
        self.assertEqual(sent[0]['grant_type'], 'refresh_token')
        self.assertEqual(sent[0]['refresh_token'], 'old-refresh')
        self.assertEqual(sent[0]['client_secret'], 'secret')
        self.assertEqual(sent[1:], ['Bearer new-access'])
        self.assertEqual(saved['access_token'], 'new-access')
        self.assertEqual(saved['refresh_token'], 'old-refresh')
        self.assertEqual(self.plugin._token['access_token'], 'new-access')

    def test_failed_token_renewal_warns_once_and_sends_no_api_request(self):
        urls = []

        def transport(method, url, **kwargs):
            urls.append(url)
            return self._response({'error': 'invalid_grant'}, status=400)

        with TemporaryDirectory() as directory:
            client, _ = self._client_with_token(directory, -10, transport)
            with self.assertLogs('plugins.homeconnect.api', level='DEBUG') as logs:
                for _ in range(2):
                    with self.assertRaises(HomeConnectError):
                        client.get('/test')

        self.assertEqual([record.levelname for record in logs.records], ['WARNING', 'DEBUG'])
        self.assertEqual(urls, [client.get_uri('/security/oauth/token')] * 2)

    def test_api_get_has_network_timeout(self):
        with (
            patch.object(HomeConnect, 'token_load', return_value=None),
            patch('plugins.homeconnect.api.OAuth2Session') as session,
        ):
            response = session.return_value.get.return_value
            response.content = b'{}'
            response.json.return_value = {'data': {'result': 'ok'}}
            client = HomeConnect('client')
            self.assertEqual(client.get('/test'), {'result': 'ok'})
            session.return_value.get.assert_called_once_with(client.get_uri('/test'), timeout=TIMEOUT_S)

    def test_initialization_uses_plugin_directory_for_token_cache(self):
        with (
            patch.object(SHNGHomeConnect, 'init_webinterface', return_value=True),
            patch('plugins.homeconnect.HomeConnect') as client,
        ):
            client.return_value.token_load.return_value = None
            plugin = SHNGHomeConnect(self.sh)
        self.assertEqual(
            Path(client.call_args.kwargs['token_cache']), Path(plugin.get_plugin_dir()) / 'homeconnect_oauth_token.json'
        )

    def test_token_dump_without_listener(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(HomeConnect, 'token_load', return_value=None),
            patch('plugins.homeconnect.api.OAuth2Session'),
        ):
            token_file = Path(directory) / 'token.json'
            client = HomeConnect('client', token_cache=str(token_file))
            client.token_dump({'access_token': 'synthetic'})
            self.assertEqual(json.loads(token_file.read_text()), {'access_token': 'synthetic'})
            listener = Mock()
            client.token_listener = listener
            client.token_dump({'access_token': 'other-synthetic'})
            listener.assert_called_once_with({'access_token': 'other-synthetic'})

    def test_stop_program_uses_appliance_stop_endpoint(self):
        self.plugin._hc = FakeHomeConnect()
        with patch.object(self.plugin._hc, 'delete', create=True, return_value={}) as delete:
            self.assertEqual(self.plugin.stop_program('dishwasher-id', 'program'), {})
        delete.assert_called_once_with('/api/homeappliances/dishwasher-id/programs/active')

    def test_api_delete_checks_status_and_has_network_timeout(self):
        with (
            patch.object(HomeConnect, 'token_load', return_value=None),
            patch('plugins.homeconnect.api.OAuth2Session') as session,
        ):
            response = Response()
            response.status_code = 403
            response._content = b''
            session.return_value.delete.return_value = response
            client = HomeConnect('client')
            with self.assertRaises(HTTPError):
                client.delete('/test')
            session.return_value.delete.assert_called_once_with(client.get_uri('/test'), timeout=TIMEOUT_S)

    def test_start_program_sends_program_and_optional_options(self):
        with (
            patch.object(HomeConnect, 'token_load', return_value=None),
            patch('plugins.homeconnect.api.OAuth2Session') as session,
        ):
            get_response = session.return_value.get.return_value
            get_response.content = b'{}'
            get_response.json.return_value = {'data': {'homeappliances': [{'haId': 'dishwasher-id'}]}}
            response = Response()
            response.status_code = 204
            response._content = b''
            session.return_value.put.return_value = response
            self.plugin._hc = HomeConnect('client')
            program = 'Dishcare.Dishwasher.Program.Eco50'
            options = [{'key': 'Dishcare.Dishwasher.Option.HalfLoad', 'value': True}]

            self.assertEqual(self.plugin.start_program('dishwasher-id', program), {})
            self.assertEqual(self.plugin.start_program('dishwasher-id', program, options), {})

            calls = session.return_value.put.call_args_list
            self.assertEqual(len(calls), 2)
            for call, data in zip(calls, ({'key': program}, {'key': program, 'options': options})):
                self.assertEqual(
                    call.args[0], self.plugin._hc.get_uri('/api/homeappliances/dishwasher-id/programs/active')
                )
                self.assertEqual(json.loads(call.args[1]), {'data': data})
                self.assertEqual(call.kwargs['timeout'], TIMEOUT_S)

    def test_start_program_logs_http_failure_and_unknown_appliance(self):
        with (
            patch.object(HomeConnect, 'token_load', return_value=None),
            patch('plugins.homeconnect.api.OAuth2Session') as session,
        ):
            get_response = session.return_value.get.return_value
            get_response.content = b'{}'
            get_response.json.return_value = {'data': {'homeappliances': [{'haId': 'dishwasher-id'}]}}
            response = Response()
            response.status_code = 403
            response._content = b''
            session.return_value.put.return_value = response
            self.plugin._hc = HomeConnect('client')

            with self.assertLogs(self.plugin.logger, level='WARNING') as logs:
                self.assertEqual(self.plugin.start_program('dishwasher-id', 'program'), '')
            self.assertIn('program', logs.output[0])
            with self.assertLogs(self.plugin.logger, level='WARNING') as logs:
                self.assertIsNone(self.plugin.start_program('unknown-id', 'program'))
            self.assertIn('unknown-id', logs.output[0])
            self.assertEqual(session.return_value.put.call_count, 1)

    def test_start_program_logs_home_connect_error_response(self):
        with (
            patch.object(HomeConnect, 'token_load', return_value=None),
            patch('plugins.homeconnect.api.OAuth2Session') as session,
        ):
            get_response = session.return_value.get.return_value
            get_response.content = b'{}'
            get_response.json.return_value = {'data': {'homeappliances': [{'haId': 'dishwasher-id'}]}}
            response = Response()
            response.status_code = 409
            response._content = b'{"error":{"key":"SDK.Error.RemoteControlNotActive"}}'
            session.return_value.put.return_value = response
            self.plugin._hc = HomeConnect('client')

            with self.assertLogs(self.plugin.logger, level='WARNING') as logs:
                self.assertEqual(self.plugin.start_program('dishwasher-id', 'program'), '')
            self.assertIn('SDK.Error.RemoteControlNotActive', logs.output[0])

    def test_start_program_plugin_api_describes_options_and_result(self):
        plugin_yaml = Path(__file__).resolve().parents[1] / 'plugin.yaml'
        metadata = shyaml.yaml_load(str(plugin_yaml), ordered=True)
        assert metadata is not None
        self.plugin.metadata = type('Metadata', (), {'plugin_functions': metadata['plugin_functions']})()
        environment = Environment(
            loader=ChoiceLoader(
                [
                    FileSystemLoader(str(plugin_yaml.parent / 'webif' / 'templates')),
                    DictLoader({'base_plugin.html': '{% block bodytab3 %}{% endblock %}'}),
                ]
            )
        )
        with patch.object(self.sh, 'get_defaultlanguage', return_value='en'):
            rendered = environment.get_template('index.html').render(p=self.plugin, _=lambda text: text)
        self.assertIn('start_program(', rendered)
        self.assertIn('options: list', rendered)
        self.assertIn('empty dictionary', rendered)

    def test_stop_during_poll_does_not_write(self):
        items = self._prepare_poll(['status'])

        def stop_during_request():
            self.plugin.alive = False
            return [self.plugin._hc.appliance]

        self.plugin._hc.get_appliances = stop_during_request
        self.plugin._update()
        self.assertIsNone(items['status']())

    def test_restart_during_poll_does_not_write_old_readings(self):
        items = self._prepare_poll(['status'])

        def restart_during_request():
            self.plugin.stop()
            self.plugin.run()
            return [self.plugin._hc.appliance]

        self.plugin._hc.get_appliances = restart_during_request
        self.plugin._update()
        self.assertIsNone(items['status']())

    def test_struct_expands_and_inherits_appliance_id(self):
        plugin_yaml = Path(__file__).resolve().parents[1] / 'plugin.yaml'
        metadata = shyaml.yaml_load(str(plugin_yaml), ordered=True)
        assert metadata is not None
        struct_names = list(metadata['item_structs']['dishwasher'])
        assert self.sh.items is not None
        assert self.sh.items.structs is not None
        self.sh.items.structs.add_struct_definition('homeconnect', 'dishwasher', metadata['item_structs']['dishwasher'])
        self.sh.items.create_item(
            'contract_dishwasher', {'struct': 'homeconnect.dishwasher', 'ha_id': 'dishwasher-id'}, persist=False
        )
        self.plugin._hc = FakeHomeConnect()
        self.plugin._token = {'expires_at': 123}
        self.plugin.alive = True
        actual_items = {}
        for name in struct_names:
            item = self.sh.items.return_item(f'contract_dishwasher.{name}')
            assert item is not None, name
            self.plugin.parse_item(item)
            actual_items[name] = item

        environment = Environment(
            loader=ChoiceLoader(
                [
                    FileSystemLoader(str(plugin_yaml.parent / 'webif' / 'templates')),
                    DictLoader({'base_plugin.html': '{% block bodytab1 %}{% endblock %}'}),
                ]
            )
        )
        rendered = environment.get_template('index.html').render(p=self.plugin, _=lambda text: text)
        self.assertIn('contract_dishwasher.is_running', rendered)
        self.assertIn('contract_dishwasher.door_closed', rendered)

        def run_trigger(name, obj=None, value=None, **kwargs):
            if obj is not None:
                assert isinstance(value, dict)
                obj(**value)

        with patch.object(self.sh, 'trigger', side_effect=run_trigger):
            self.plugin._update()
            self.assertEqual(actual_items['remaining_program_time'](), 10836)
            self.assertIs(actual_items['connected'](), True)
            self.assertEqual(actual_items['available_programs'](), ['Dishcare.Dishwasher.Program.Eco50'])
            self.assertEqual(
                actual_items['statuses']()['BSH.Common.Status.DoorState'], 'BSH.Common.EnumType.DoorState.Closed'
            )
            self.assertIs(actual_items['is_running'](), True)
            self.assertIs(actual_items['door_closed'](), True)

            statuses = self.plugin._hc.responses['/status']['status']
            self.plugin._hc.responses['/status']['status'] = []
            self.plugin._update()
            self.assertIs(actual_items['is_running'](), True)
            self.assertIs(actual_items['door_closed'](), True)

            statuses[0]['value'] = ''
            statuses[1]['value'] = ''
            self.plugin._hc.responses['/status']['status'] = statuses
            self.plugin._update()
            self.assertIs(actual_items['is_running'](), True)
            self.assertIs(actual_items['door_closed'](), True)

            statuses[0]['value'] = 'BSH.Common.EnumType.OperationState.Pause'
            statuses[1]['value'] = 'BSH.Common.EnumType.DoorState.Open'
            self.plugin._hc.responses['/status']['status'] = statuses
            self.plugin._update()
            self.assertIs(actual_items['is_running'](), False)
            self.assertIs(actual_items['door_closed'](), False)
