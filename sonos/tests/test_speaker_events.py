#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Discovery, event subscriptions and event handling of the sonos plugin."""

import os
import subprocess
import threading
import unittest
from queue import Queue
from unittest.mock import MagicMock, patch

import plugins.sonos as sonos
from plugins.sonos.webif import WebInterface

UID = 'rincon_000000000000001400'


def fake_soco() -> MagicMock:
    soco = MagicMock()
    soco.uid = UID.upper()
    soco.ip_address = '192.0.2.1'
    soco.is_coordinator = True
    soco.group.coordinator.uid = UID.upper()
    return soco


def fake_plugin() -> MagicMock:
    plugin = MagicMock()
    plugin._speaker_ips = []
    plugin.zero_zone = False
    plugin.get_fullname.return_value = 'sonos'
    return plugin


class SonosTestCase(unittest.TestCase):
    def setUp(self) -> None:
        sonos.sonos_speaker.clear()
        self.addCleanup(sonos.sonos_speaker.clear)


class TestDiscovery(SonosTestCase):
    def discover(self, plugin: MagicMock, soco: MagicMock, online: bool = True) -> None:
        plugin._is_speaker_up.return_value = online
        with patch.object(sonos, 'discover', return_value={soco}):
            sonos.Sonos._discover(plugin)

    def test_new_speaker_subscribes_events(self) -> None:
        with (
            patch.object(sonos.Speaker, 'subscribe_base_events') as subscribe,
            patch.object(sonos.Speaker, 'refresh_static_properties'),
        ):
            self.discover(fake_plugin(), fake_soco())
        subscribe.assert_called_once_with()

    def test_known_speaker_only_restores_lost_subscriptions(self) -> None:
        plugin, soco = fake_plugin(), fake_soco()
        with (
            patch.object(sonos.Speaker, 'subscribe_base_events') as subscribe,
            patch.object(sonos.Speaker, 'restore_lost_subscriptions') as restore,
            patch.object(sonos.Speaker, 'refresh_static_properties'),
        ):
            self.discover(plugin, soco)
            self.discover(plugin, soco)
        subscribe.assert_called_once_with()
        restore.assert_called_once_with()

    def test_unknown_offline_speaker_is_ignored(self) -> None:
        self.discover(fake_plugin(), fake_soco(), online=False)
        self.assertEqual(sonos.sonos_speaker, {})


class TestPing(SonosTestCase):
    def is_up(self, returncode: int) -> bool:
        with patch.object(sonos.subprocess, 'run', return_value=MagicMock(returncode=returncode)):
            return sonos.Sonos._is_speaker_up(fake_plugin(), UID, '192.0.2.1')

    def test_reply(self) -> None:
        self.assertTrue(self.is_up(0))

    def test_no_reply(self) -> None:
        self.assertFalse(self.is_up(1))

    def test_ping_failing_itself_keeps_speaker(self) -> None:
        self.assertTrue(self.is_up(2))

    def test_timeout(self) -> None:
        with patch.object(sonos.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ping', 1)):
            self.assertFalse(sonos.Sonos._is_speaker_up(fake_plugin(), UID, '192.0.2.1'))


class TestSubscriptions(SonosTestCase):
    def test_subscriptions_are_renewed(self) -> None:
        service = MagicMock()
        handler = sonos.SubscriptionHandler(lambda sub_handler: None, service, MagicMock(), 'test')
        handler.subscribe()
        service.subscribe.assert_called_once_with(auto_renew=True)

    def test_only_lost_subscriptions_are_restored(self) -> None:
        speaker = sonos.Speaker(UID, MagicMock(), 'sonos')
        speaker._soco = fake_soco()
        speaker._is_coordinator = False
        healthy, lost, av = (
            MagicMock(is_subscribed=True),
            MagicMock(is_subscribed=False),
            MagicMock(is_subscribed=False),
        )
        speaker.av_subscription = av
        speaker._events = [av, healthy, lost]

        speaker.restore_lost_subscriptions()

        healthy.subscribe.assert_not_called()
        lost.subscribe.assert_called_once_with()
        av.subscribe.assert_not_called()

    def test_event_loop_survives_a_failing_event(self) -> None:
        speaker = sonos.Speaker(UID, MagicMock(), 'sonos')
        sub_handler = MagicMock()
        sub_handler.signal = threading.Event()
        sub_handler.event.events = Queue()
        for number in (1, 2):
            sub_handler.event.events.put(number)
        handled = []

        def handle(number: int) -> None:
            handled.append(number)
            if number == 1:
                raise KeyError('broken event')
            sub_handler.signal.set()

        with patch.object(sub_handler.signal, 'wait', side_effect=lambda timeout: sub_handler.signal.is_set()):
            speaker._run_event_loop(sub_handler, 'test', handle)

        self.assertEqual(handled, [1, 2])


class TestParseItem(SonosTestCase):
    def test_send_only_item_creates_speaker(self) -> None:
        plugin = fake_plugin()
        plugin._pause_item_path = ''
        plugin._resolve_uid.return_value = UID
        plugin.has_iattr.side_effect = lambda conf, name: name in conf
        plugin.get_iattr_value.side_effect = lambda conf, name: conf[name]
        item = MagicMock()
        item.conf = {'sonos_send': 'play'}

        sonos.Sonos.parse_item(plugin, item)

        self.assertIn(UID, sonos.sonos_speaker)


class TestUnparseItem(SonosTestCase):
    def test_item_is_removed_from_speaker_lists(self) -> None:
        speaker = sonos.sonos_speaker[UID] = sonos.Speaker(UID, MagicMock(), 'sonos')
        removed, kept = MagicMock(), MagicMock()
        speaker.volume_items.extend([removed, kept])
        speaker.mute_items.append(removed)

        sonos.Sonos.unparse_item(fake_plugin(), removed)

        self.assertEqual(speaker.volume_items, [kept])
        self.assertEqual(speaker.mute_items, [])


class TestRunStop(SonosTestCase):
    def test_tts_webservice_is_restarted(self) -> None:
        plugin = fake_plugin()
        plugin._tts = True
        plugin.webservice = None
        plugin._pause_item = None

        def init_webservice() -> None:
            plugin.webservice = MagicMock()

        plugin._init_webservice.side_effect = init_webservice
        with patch.object(sonos, 'event_listener'):
            sonos.Sonos.run(plugin)
            first = plugin.webservice
            sonos.Sonos.stop(plugin)
            self.assertIsNone(plugin.webservice)
            sonos.Sonos.run(plugin)

        first.stop.assert_called_once_with()
        self.assertEqual(plugin._init_webservice.call_count, 2)

    def test_not_alive_while_stopping(self) -> None:
        plugin = fake_plugin()
        plugin.alive = True
        plugin.webservice = None
        plugin._pause_item = None
        alive = []
        plugin.scheduler_remove_all.side_effect = lambda: alive.append(plugin.alive)

        with patch.object(sonos, 'event_listener'):
            sonos.Sonos.stop(plugin)

        self.assertEqual(alive, [False])

    def test_tts_port_can_be_bound_again(self) -> None:
        for _ in range(2):
            server = sonos.SimpleHttpServer('127.0.0.1', 0, '', '')
            server.start()
            server.stop()
            self.assertEqual(server.server.socket.fileno(), -1)


class TestWebinterface(SonosTestCase):
    def test_values_are_escaped_but_tab_titles_are_not(self) -> None:
        plugin = fake_plugin()
        plugin.get_shortname.return_value = 'sonos'
        plugin.get_parameter_value.return_value = 0
        plugin.log_level = 10
        plugin.path_join = os.path.join
        plugin.mod_http.gtemplates_dir = os.path.join('modules', 'http', 'webif', 'gtemplates')
        plugin.sonos_speaker = {}
        plugin.zones = []
        plugin.get_reachable_zones = [MagicMock(_player_name='<b>Bad</b>')]
        item = MagicMock(_value='<script>x()</script>')
        plugin.get_item_list.return_value = [item]
        webif_dir = os.path.join(os.path.dirname(sonos.__file__), 'webif')

        with patch('lib.model.smartplugin.Modules') as modules:
            modules.get_instance.return_value.get_module.return_value = None
            html = WebInterface(webif_dir, plugin).index()

        self.assertNotIn('<script>x()</script>', html)
        self.assertIn('&lt;b&gt;Bad&lt;/b&gt;', html)
        self.assertIn('<strong>sonos Items</strong>', html)


if __name__ == '__main__':
    unittest.main(verbosity=2)
