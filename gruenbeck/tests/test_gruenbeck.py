"""Tests for read-only Grünbeck cloud monitoring."""

import asyncio
import html
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from pygruenbeck_cloud import PyGruenbeckCloud
from pygruenbeck_cloud.exceptions import PyGruenbeckCloudConnectionError
from pygruenbeck_cloud.models import Device

import lib.translation as translation
from plugins.gruenbeck import DEVICE_VALUES, DeviceSelectionError, Gruenbeck
from plugins.gruenbeck.webif import WebInterface
from tests.mock.core import MockSmartHome
from tests.plugin_contract._mockitem import MockItem
from tests.plugin_contract.base import BasePluginContractTest, make_plugin_instance
from tests.plugin_contract.with_yaml import YamlPluginContractTest
from tests.sdp_harness import load_plugin


PARAMS = {'username': 'user', 'password': 'secret', 'device_id': '', 'cycle': 30, 'timeout': 1}


def device():
    return Device(
        type=1, has_error=False, id='device-1', series='softliq:SE', serial_number='123', name='softener', register=True
    )


class TestContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Gruenbeck
    PLUGIN_INIT_PARAMS = PARAMS
    ITEM_ATTR_SETS = [{'gruenbeck_value': 'salt_range'}]


class TestMonitoring(unittest.TestCase):
    def setUp(self):
        self.plugin = make_plugin_instance(Gruenbeck, MockSmartHome(), PARAMS)
        self.plugin.alive = True
        self.water = MockItem('water', {'gruenbeck_value': 'soft_water_quantity'})
        self.salt = MockItem('salt', {'gruenbeck_value': 'salt_range'})
        self.error = MockItem('error', {'gruenbeck_value': 'has_error'})
        for item in (self.water, self.salt, self.error):
            self.assertIsNone(self.plugin.parse_item(item))

    def tearDown(self):
        self.plugin.alive = False

    def test_device_and_realtime_values_update_items_including_zero(self):
        reading = device()
        reading.realtime.soft_water_quantity = 0
        reading.realtime.salt_range = 12

        self.plugin._publish(reading, DEVICE_VALUES)
        self.plugin._receive(reading)

        self.assertEqual(self.water(), 0)
        self.assertEqual(self.salt(), 12)
        self.assertIs(self.error(), False)

    def test_missing_and_removed_values_are_not_written(self):
        self.water(42)
        self.salt(15)
        self.plugin.remove_item(self.salt)
        reading = device()
        reading.realtime.salt_range = 2

        self.plugin._receive(reading)

        self.assertEqual(self.water(), 42)
        self.assertEqual(self.salt(), 15)

    def test_stopped_plugin_discards_late_readings(self):
        self.plugin.alive = False
        reading = device()
        reading.realtime.salt_range = 5

        self.plugin._receive(reading)

        self.assertIsNone(self.salt())

    def test_unknown_attribute_is_not_registered(self):
        item = MockItem('invalid', {'gruenbeck_value': 'unknown'})
        self.plugin.parse_item(item)
        self.assertNotIn(item, self.plugin.get_item_list())

    def test_selects_configured_device_and_suppresses_client_logging(self):
        selected = device()
        client = MagicMock()
        client.login = AsyncMock(return_value=True)
        client.get_devices = AsyncMock(return_value=[selected])
        client.set_device = AsyncMock()
        client.get_device_infos_parameters = AsyncMock(return_value=selected)
        client.device = selected
        client.connect = AsyncMock()
        client.close = AsyncMock()
        client._ws_session = None
        self.plugin._device_id = 'device-1'
        with (
            patch('plugins.gruenbeck.PyGruenbeckCloud', return_value=client),
            patch.object(self.plugin, '_stream', new_callable=AsyncMock),
        ):
            asyncio.run(self.plugin._cloud_session())

        client.set_device.assert_awaited_once_with(selected)
        client.connect.assert_awaited_once()
        client.close.assert_awaited_once()
        self.assertTrue(client.logger.disabled)
        self.assertIs(self.error(), False)

    def test_multiple_devices_require_selection_and_are_cleaned_up(self):
        client = MagicMock()
        client.login = AsyncMock(return_value=True)
        client.get_devices = AsyncMock(return_value=[device(), device()])
        client.close = AsyncMock()
        client._ws_session = None
        with patch('plugins.gruenbeck.PyGruenbeckCloud', return_value=client):
            session = self.plugin._cloud_session()
            with self.assertRaises(DeviceSelectionError):
                asyncio.run(session)
        client.close.assert_awaited_once()
        client.set_device.assert_not_called()

    def test_real_client_parses_se_data_from_cloud_responses(self):
        entry = {
            'type': 1,
            'hasError': False,
            'id': 'device-1',
            'series': 'softliq:SE',
            'serialNumber': '123',
            'name': 'softener',
            'register': True,
        }

        async def connect(client):
            await client.refresh_sd()

        async def stream(client):
            self.plugin._receive(client.device)

        with (
            patch.object(PyGruenbeckCloud, 'login', new_callable=AsyncMock, return_value=True),
            patch.object(PyGruenbeckCloud, '_get_web_access_token', new_callable=AsyncMock, return_value='token'),
            patch.object(
                PyGruenbeckCloud,
                '_http_request',
                new_callable=AsyncMock,
                side_effect=[[entry], {'id': 'device-1'}, {'msaltrange': 12, 'mcountwater1': 125}],
            ) as request,
            patch.object(PyGruenbeckCloud, 'connect', connect),
            patch.object(self.plugin, '_stream', side_effect=stream),
        ):
            asyncio.run(self.plugin._cloud_session())

        self.assertEqual(self.water(), 125)
        self.assertEqual(self.salt(), 12)
        self.assertIs(self.error(), False)
        self.assertEqual(request.await_count, 3)

    def test_se_device_parameters_supply_missing_device_values(self):
        raw = MockItem('raw', {'gruenbeck_value': 'raw_water'})
        soft = MockItem('soft', {'gruenbeck_value': 'soft_water'})
        flow = MockItem('flow', {'gruenbeck_value': 'nominal_flow'})
        for item in (raw, soft, flow):
            self.plugin.parse_item(item)

        with (
            patch.object(PyGruenbeckCloud, 'login', new_callable=AsyncMock, return_value=True),
            patch.object(PyGruenbeckCloud, 'get_devices', new_callable=AsyncMock, return_value=[device()]),
            patch.object(
                PyGruenbeckCloud,
                '_get_device_infos_request',
                new_callable=AsyncMock,
                side_effect=[{'id': 'device-1'}, {'prawhard': 18, 'psetsoft': 0, 'pnomflow': 1.5}],
            ),
            patch.object(PyGruenbeckCloud, 'connect', new_callable=AsyncMock),
            patch.object(self.plugin, '_stream', new_callable=AsyncMock),
        ):
            asyncio.run(self.plugin._cloud_session())

        self.assertEqual(raw(), 18)
        self.assertEqual(soft(), 0)
        self.assertEqual(flow(), 1.5)

    def test_device_values_take_precedence_over_parameters(self):
        raw = MockItem('raw', {'gruenbeck_value': 'raw_water'})
        self.plugin.parse_item(raw)
        with (
            patch.object(PyGruenbeckCloud, 'login', new_callable=AsyncMock, return_value=True),
            patch.object(PyGruenbeckCloud, 'get_devices', new_callable=AsyncMock, return_value=[device()]),
            patch.object(
                PyGruenbeckCloud,
                '_get_device_infos_request',
                new_callable=AsyncMock,
                side_effect=[{'id': 'device-1', 'rawWater': 22}, {'prawhard': 18}],
            ),
            patch.object(PyGruenbeckCloud, 'connect', new_callable=AsyncMock),
            patch.object(self.plugin, '_stream', new_callable=AsyncMock),
        ):
            asyncio.run(self.plugin._cloud_session())
        self.assertEqual(raw(), 22)

    def test_parameter_failure_keeps_other_readings_and_recovers_on_refresh(self):
        raw = MockItem('raw', {'gruenbeck_value': 'raw_water'})
        raw(9)
        self.plugin.parse_item(raw)

        async def connect(client):
            client.device.realtime.salt_range = 12

        async def refresh_sd(client):
            client.device.realtime.salt_range = 10

        async def stream(client):
            self.assertEqual(raw(), 9)
            self.assertEqual(self.salt(), 12)
            with patch(
                'plugins.gruenbeck.asyncio.sleep', new_callable=AsyncMock, side_effect=[None, asyncio.CancelledError]
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await self.plugin._refresh(client)

        with (
            patch.object(PyGruenbeckCloud, 'login', new_callable=AsyncMock, return_value=True),
            patch.object(PyGruenbeckCloud, 'get_devices', new_callable=AsyncMock, return_value=[device()]),
            patch.object(
                PyGruenbeckCloud,
                '_get_device_infos_request',
                new_callable=AsyncMock,
                side_effect=[
                    {'id': 'device-1'},
                    PyGruenbeckCloudConnectionError('secret token'),
                    {'id': 'device-1'},
                    {'prawhard': 24},
                ],
            ),
            patch.object(PyGruenbeckCloud, 'connect', connect),
            patch.object(PyGruenbeckCloud, 'refresh_sd', refresh_sd),
            patch.object(self.plugin, '_stream', side_effect=stream),
            patch.object(self.plugin.logger, 'warning') as warning,
        ):
            asyncio.run(self.plugin._cloud_session())

        self.assertEqual(raw(), 24)
        self.assertEqual(self.salt(), 10)
        warning.assert_called_once()
        self.assertNotIn('secret', str(warning.call_args))

    def test_failed_parameter_refresh_does_not_publish_stale_parameters(self):
        raw = MockItem('raw', {'gruenbeck_value': 'raw_water'})
        self.plugin.parse_item(raw)
        client = PyGruenbeckCloud('user', 'secret')

        async def exercise():
            await client.set_device(device(), init=False)
            with patch.object(
                client,
                '_get_device_infos_request',
                new_callable=AsyncMock,
                side_effect=[{'prawhard': 18}, PyGruenbeckCloudConnectionError('secret')],
            ):
                await self.plugin._refresh_parameters(client)
                self.assertEqual(raw(), 18)
                raw(99)
                await self.plugin._refresh_parameters(client)
                self.assertEqual(raw(), 99)

        asyncio.run(exercise())

    def test_stop_during_parameter_request_discards_response(self):
        raw = MockItem('raw', {'gruenbeck_value': 'raw_water'})
        self.plugin.parse_item(raw)
        client = PyGruenbeckCloud('user', 'secret')

        async def response(*args, **kwargs):
            self.plugin.alive = False
            return {'prawhard': 18}

        async def exercise():
            await client.set_device(device(), init=False)
            with patch.object(client, '_get_device_infos_request', side_effect=response):
                await self.plugin._refresh_parameters(client)

        asyncio.run(exercise())
        self.assertIsNone(raw())

    def test_failed_connection_closes_websocket_session(self):
        client = MagicMock()
        client.login = AsyncMock(return_value=True)
        client.get_devices = AsyncMock(return_value=[device()])
        client.set_device = AsyncMock()
        client.device = device()
        client.get_device_infos_parameters = AsyncMock(return_value=client.device)
        client.connect = AsyncMock(side_effect=PyGruenbeckCloudConnectionError('failed'))
        client.close = AsyncMock()
        client._ws_session.close = AsyncMock()
        with patch('plugins.gruenbeck.PyGruenbeckCloud', return_value=client):
            session = self.plugin._cloud_session()
            with self.assertRaises(PyGruenbeckCloudConnectionError):
                asyncio.run(session)
        client._ws_session.close.assert_awaited_once()

    def test_offline_worker_retries_and_recovers(self):
        async def exercise():
            connected = asyncio.Event()
            attempts = 0

            async def session():
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise PyGruenbeckCloudConnectionError('secret')
                self.plugin._set_online(True)
                connected.set()
                await asyncio.Event().wait()

            self.plugin._cycle = 0.01
            with patch.object(self.plugin, '_cloud_session', side_effect=session):
                task = asyncio.create_task(self.plugin._worker())
                await asyncio.wait_for(connected.wait(), timeout=1)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(attempts, 2)
            self.assertTrue(self.plugin._online)

        asyncio.run(exercise())

    def test_failure_does_not_replace_items_and_is_logged_once(self):
        self.salt(12)
        self.plugin._set_online(False, 'connection failed')
        with patch.object(self.plugin.logger, 'warning') as warning:
            self.plugin._set_online(False, 'connection failed again')
        warning.assert_not_called()
        self.assertEqual(self.salt(), 12)

    def test_stop_and_restart_cancel_connection(self):
        self.plugin.alive = False
        started = threading.Event()
        ended = threading.Event()

        async def cloud_session():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()

        with patch.object(self.plugin, '_cloud_session', side_effect=cloud_session):
            for _ in range(2):
                started.clear()
                ended.clear()
                self.plugin.run()
                self.assertTrue(started.wait(5))
                self.plugin.stop()
                self.assertTrue(ended.is_set())
                self.assertFalse(self.plugin.alive)


class TestPluginLoader(unittest.TestCase):
    def test_real_items_receive_cloud_readings(self):
        items = """
water:
    salt:
        type: num
        gruenbeck_value: salt_range
"""
        with tempfile.TemporaryDirectory() as tmp:
            rig = load_plugin(tmp, 'plugins.gruenbeck', 'Gruenbeck', items, params=PARAMS)
            plugin = rig.plugin
            assert isinstance(plugin, Gruenbeck)
            received = threading.Event()

            async def session():
                reading = device()
                reading.realtime.salt_range = 21
                plugin._receive(reading)
                received.set()
                await asyncio.Event().wait()

            with patch.object(plugin, '_cloud_session', side_effect=session):
                plugin.run()
                try:
                    self.assertTrue(received.wait(5))
                    self.assertEqual(rig.item('water.salt')(), 21)
                finally:
                    plugin.stop()


class TestWebInterface(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with patch.object(Gruenbeck, 'init_webinterface') as init_webinterface:
            rig = load_plugin(self.tmp.name, 'plugins.gruenbeck', 'Gruenbeck', '{}', params=PARAMS)
            self.plugin = rig.plugin
        init_webinterface.assert_called_once_with(WebInterface)
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
        http = os.path.join(root, 'modules', 'http', 'webif')
        self.http = SimpleNamespace(
            gtemplates_dir=os.path.join(http, 'gtemplates'),
            gstatic_dir=os.path.join(http, 'gstatic'),
            register_webif=MagicMock(),
        )
        self.plugin.mod_http = self.http
        with patch('lib.model.smartplugin.Modules'):
            self.webif = WebInterface(os.path.join(root, 'plugins', 'gruenbeck', 'webif'), self.plugin)

    def test_registers_with_http_module(self):
        with patch('lib.model.smartplugin.Modules') as modules:
            modules.get_instance().get_module.side_effect = lambda name: self.http if name == 'http' else None
            self.assertTrue(self.plugin.init_webinterface(WebInterface))
        registered = self.http.register_webif.call_args.args
        self.assertIsInstance(registered[0], WebInterface)
        self.assertEqual(registered[1], 'gruenbeck')

    def test_lists_current_registered_items_and_reflects_changes(self):
        item = MockItem('water.salt', {'gruenbeck_value': 'salt_range'})
        self.plugin.parse_item(item)
        item(12)
        page = self.webif.index()
        self.assertIn('water.salt', page)
        self.assertIn('salt_range', page)
        self.assertIn('>12<', page)

        item(8)
        self.assertIn('>8<', self.webif.index())
        self.plugin.remove_item(item)
        self.assertNotIn('water.salt', self.webif.index())

    def test_escapes_untrusted_item_values_and_paths(self):
        item = MockItem('water.<script>', {'gruenbeck_value': 'name'})
        self.plugin.parse_item(item)
        item('<img src=x onerror=alert(1)>')

        page = self.webif.index()

        self.assertIn('water.&lt;script&gt;', page)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', page)
        self.assertNotIn('<img src=x onerror=alert(1)>', page)

    def test_displays_parameters_safely_without_exposing_password(self):
        self.plugin._parameters.update(
            {'username': '<user>', 'password': 'secret<&>', 'device_id': '<device>', 'cycle': 90, 'timeout': 12}
        )

        page = self.webif.index()

        self.assertIn('&lt;user&gt;', page)
        self.assertIn('&lt;device&gt;', page)
        self.assertIn('>90<', page)
        self.assertIn('>12<', page)
        self.assertIn('>*****<', page)
        self.assertNotIn('secret', page)
        self.assertNotIn('<user>', page)
        self.assertNotIn('<device>', page)

    def test_translates_web_interface_labels(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
        labels = {
            'de': (
                'Items',
                'Item',
                'Gerätewert',
                'Wert',
                'Benutzername',
                'Passwort',
                'Geräte-ID',
                'Abfrageintervall (s)',
                'Zeitlimit (s)',
            ),
            'en': (
                'Items',
                'Item',
                'Device value',
                'Value',
                'Username',
                'Password',
                'Device ID',
                'Polling interval (s)',
                'Timeout (s)',
            ),
            'fr': (
                'Éléments',
                'Élément',
                "Valeur de l'appareil",
                'Valeur',
                "Nom d'utilisateur",
                'Mot de passe',
                "ID de l'appareil",
                'Intervalle de relevé (s)',
                'Délai maximal (s)',
            ),
        }
        removed_headings = {'de': 'Plugin-Parameter', 'en': 'Plugin parameters', 'fr': 'Paramètres du plugin'}
        with (
            patch.object(translation, '_base_dir', root),
            patch.object(translation, '_default_language', ''),
            patch.object(translation, '_fallback_language_order', []),
            patch.object(translation, '_translations', {}),
            patch.object(translation, '_translation_files', {}),
        ):
            translation.load_translations('plugin', os.path.join('plugins', 'gruenbeck'), 'plugin/gruenbeck')
            for language, expected in labels.items():
                with self.subTest(language=language):
                    translation.set_default_language(language)
                    page = html.unescape(self.webif.index())
                    for label in expected:
                        self.assertIn(f'>{label}<', page)
                    self.assertNotIn(f'>{removed_headings[language]}<', page)


if __name__ == '__main__':
    unittest.main()
