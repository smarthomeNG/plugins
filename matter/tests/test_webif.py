#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""
Tests for plugins/matter/webif: pages rendered through the real Jinja
environment (plugin templates extending the http module's global
templates), the action table, and the auto-update payload - with device
data from a WsPeer standing in for matter-server.
"""

import dataclasses
import json
import os
import tempfile
import unittest

import markupsafe

import lib.module
from plugins.matter.server.ble import BleEnvironment
from plugins.matter.tests.support import PluginHarness, connect_client, wait_for
from plugins.matter.tests.test_server_role import NODE_3, MatterServerPeer
from plugins.matter.linkquality import LinkQuality, Transport
from plugins.matter.webif import WebInterface, link_display

GTEMPLATES = os.path.join(os.path.dirname(lib.module.__file__), '..', 'modules', 'http', 'webif', 'gtemplates')
HOSTILE = '<script>alert(1)</script>\'"'

ITEMS = """
matter:
    aliases:
        kitchen:
            type: num
            value: 3
dev:
    matter_node: 3
    matter_endpoint: 1
    label:
        type: str
        matter_cluster: 40
        matter_attribute: 5
"""


class _NoModules:
    def get_module(self, name):
        return None


class _WebifTest(unittest.TestCase):
    # plugin parameter overrides for the harness
    PARAMETERS: dict[str, str] = {}

    def setUp(self):
        saved = lib.module._modules_instance
        lib.module._modules_instance = _NoModules()
        self.addCleanup(setattr, lib.module, '_modules_instance', saved)

        self.harness = PluginHarness(ITEMS, **self.PARAMETERS)
        self.addCleanup(self.harness.close)
        self.plugin = self.harness.plugin
        self.plugin.mod_http = type('ModHttp', (), {'gtemplates_dir': os.path.abspath(GTEMPLATES)})()
        self.webif = WebInterface(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'webif'), self.plugin)

        self.peer = MatterServerPeer().start()
        self.addCleanup(self.peer.stop)
        hostile_node = {**NODE_3, 'attributes': {**NODE_3['attributes'], '0/40/5': HOSTILE, '0/40/3': HOSTILE}}
        self.peer.nodes = [hostile_node]
        self.harness.start_loop()
        connect_client(self.harness, self.plugin.server, self.peer.url + '/ws')


class TestEscaping(_WebifTest):
    def test_device_strings_are_escaped_in_html_and_never_inlined_into_js(self):
        html = self.webif._render_server({})

        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertIn('onclick="unlinkDevice(this)"', html)
        self.assertNotIn("unlinkDevice(3, '", html)

    def test_missing_label_placeholder_is_visible_text(self):
        self.peer.nodes = [NODE_3]

        html = self.webif._render_server({})

        self.assertIn('&lt;nicht gesetzt&gt;', html)

    def test_global_template_markup_stays_unescaped(self):
        html = self.webif._render_server({})

        self.assertIn('<strong>', html)
        self.assertNotIn('&lt;strong&gt;', html)

    def test_poll_payload_carries_raw_values(self):
        self.harness.item('dev.label')(HOSTILE, 'test')

        data = json.loads(self.webif.get_data_html())

        self.assertEqual(data['items']['dev.label'], HOSTILE)
        self.assertEqual(data['devices'], {'3': True})

    def test_page_inserts_polled_values_as_text(self):
        with open(os.path.join(self.webif.webif_dir, 'templates', 'index.html')) as f:
            calls = [line for line in f if 'shngInsertText(' in line]

        self.assertTrue(calls)
        self.assertFalse([line for line in calls if 'true' in line.split('shngInsertText(', 1)[1]])


class TestStructuredValues(_WebifTest):
    NEIGHBORS = [{'2': 27648, '6': -90}]

    def setUp(self):
        super().setUp()
        self.peer.nodes = [{**NODE_3, 'attributes': {**NODE_3['attributes'], '0/53/7': self.NEIGHBORS}}]

    def test_page_and_poll_show_a_list_value_as_the_same_json_text(self):
        expected = '[{"2": 27648, "6": -90}]'

        poll = json.loads(self.webif.get_data_html())['discovery']['3_0/53/7']
        page = tab(self.webif._render_server({}), 3)

        self.assertEqual(poll, expected)
        self.assertIn(f'id="discovery_3_0/53/7_value">{markupsafe.escape(expected)}<', page)

    def test_poll_keeps_plain_values_unchanged(self):
        self.assertEqual(json.loads(self.webif.get_data_html())['discovery']['3_1/6/0'], True)


class TestLinkQuality(_WebifTest):
    def report_wifi_rssi(self):
        self.peer.push({'event': 'attribute_updated', 'data': [3, '0/54/4', -69]})
        self.assertTrue(wait_for(lambda: self.plugin.server.link_quality(3) is not None))

    def test_devices_tab_shows_the_reported_link(self):
        self.report_wifi_rssi()

        html = tab(self.webif._render_server({}), 1)

        self.assertIn('id="3_link_rssi">-69 dBm<', html)
        self.assertIn('id="3_link_lqi">-<', html)

    def test_device_without_a_report_shows_no_link(self):
        html = tab(self.webif._render_server({}), 1)

        self.assertIn('id="3_link_rssi">-<', html)
        self.assertIn('id="3_link_last_heard">-<', html)

    def test_poll_payload_carries_display_text_per_field(self):
        self.report_wifi_rssi()

        links = json.loads(self.webif.get_data_html())['links']

        self.assertEqual(links['3']['rssi'], '-69 dBm')
        self.assertEqual(links['3']['parent'], '-')
        self.assertRegex(links['3']['last_heard'], r'^\d{2}:\d{2}:\d{2}$')

    def test_last_heard_on_an_earlier_day_shows_the_date(self):
        text = link_display(LinkQuality(Transport.THREAD, last_heard=0.0), now=400 * 86400.0)

        self.assertRegex(text['last_heard'], r'^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$')


class TestCreateItemButton(_WebifTest):
    def test_tooltip_names_the_target_item_and_file(self):
        server = self.plugin.server
        server.settings = dataclasses.replace(
            server.settings, generated_items_base='rf.matter', generated_items_file='rf.yaml'
        )

        html = self.webif._render_server({})

        button = next(line for line in html.splitlines() if "nodeAction('create_item_node_id'" in line)
        self.assertIn('rf.matter', button)
        self.assertIn('items/rf.yaml', button)

    def test_tooltip_appends_the_yaml_extension(self):
        server = self.plugin.server
        server.settings = dataclasses.replace(server.settings, generated_items_file='matter_devices')

        html = self.webif._render_server({})

        button = next(line for line in html.splitlines() if "nodeAction('create_item_node_id'" in line)
        self.assertIn('items/matter_devices.yaml', button)


class TestActions(_WebifTest):
    def test_actions_of_the_view_run_and_report_errors_as_flash(self):
        self.peer.error_for.add('interview_node')

        flash = self.webif.run_actions('server', {'interview_node_id': '3', 'fabrics_node_id': '3'})

        self.assertIn('interview_node rejected', flash['interview_error'])
        self.assertEqual(flash['fabrics_result']['node_id'], 3)
        self.assertEqual(self.peer.commands('get_matter_fabrics')[0]['args'], {'node_id': 3})

    def test_bridge_actions_do_not_run_on_the_server_view(self):
        flash = self.webif.run_actions('server', {'open_bridge_window': '1'})

        self.assertEqual(flash, {})

    def test_malformed_request_is_a_flash_error(self):
        flash = self.webif.run_actions('server', {'unlink_node_id': 'x'})

        self.assertIn('invalid request', flash['request_error'])
        self.assertEqual(self.peer.commands('remove_node'), [])

    def test_repoint_action_changes_the_alias(self):
        self.webif.run_actions('server', {'alias_repoint_name': 'kitchen', 'alias_repoint_node_id': '7'})

        self.assertEqual(self.plugin.server.aliases.snapshot()['kitchen'], 7)

    def test_commission_action_starts_a_job_shown_by_the_poll(self):
        flash = self.webif.run_actions('server', {'pairing_code': 'MT:ABC'})

        jobs = json.loads(self.webif.get_data_html())['commission_jobs']
        # See WebInterface._commission() - the code is kept in the flash, not cleared, since the outcome is still pending.
        self.assertEqual(flash, {'pairing_code': 'MT:ABC'})
        self.assertEqual(len(jobs), 1)
        self.assertIn(jobs[0]['state'], ('pending', 'succeeded'))

    def test_clear_commission_jobs_action_drops_a_finished_job(self):
        self.webif.run_actions('server', {'pairing_code': 'MT:ABC'})
        self.assertTrue(wait_for(lambda: self.plugin.server.commission_jobs()[-1]['state'] == 'succeeded'))

        self.webif.run_actions('server', {'clear_commission_jobs': '1'})

        self.assertEqual(self.plugin.server.commission_jobs(), [])

    def test_bridge_view_renders_with_the_bridge_disconnected(self):
        html = self.webif._render_bridge({})

        self.assertIn('Bridge nicht verbunden', html)


def tab(html: str, number: int) -> str:
    """Content of the rendered page's tab *number*."""
    return html.split(f'id="bodytab_{number}"', 1)[1].split('id="bodytab_', 1)[0]


class TestBluetooth(_WebifTest):
    PARAMETERS = {'server_bluetooth_adapter': '0'}

    def _ble_env(self, adapters: tuple[str, ...] = ()) -> None:
        """Point the BLE checks at a /sys tree with *adapters* (an empty tree when none) and no readable file capabilities."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bluetooth = os.path.join(tmp.name, 'sys', 'class', 'bluetooth')
        for hci in adapters:
            os.makedirs(os.path.join(bluetooth, hci))
        self.plugin.server.sidecar.ble_env = BleEnvironment(
            os.path.join(tmp.name, 'proc'), os.path.join(tmp.name, 'sys'), None
        )

    def test_bluetooth_tab_lists_the_ble_checks_of_the_configured_adapter(self):
        self._ble_env()

        html = self.webif._render_server({})

        self.assertIn('data-bs-target="#bodytab_5"', html)
        self.assertIn('Bluetooth-Kommissionierung (hci0)', tab(html, 5))
        for label in ('Adapter', 'Sidecar-Prozess', 'Node-Binary'):
            self.assertIn(label, tab(html, 5))
        self.assertNotIn('Bluetooth-Kommissionierung', tab(html, 1))

    def test_failed_check_is_shown_above_the_pairing_form(self):
        self._ble_env(adapters=('hci1',))

        devices = tab(self.webif._render_server({}), 1)

        self.assertIn('hci0 not found', devices)
        self.assertLess(devices.index('hci0 not found'), devices.index('id="pairing_form"'))

    def test_devices_tab_has_no_ble_alert_without_a_failed_check(self):
        self._ble_env()

        self.assertNotIn('Bluetooth', tab(self.webif._render_server({}), 1))

    def test_restart_action_restarts_the_sidecar(self):
        flash = self.webif.run_actions('server', {'restart_sidecar': '1'})

        self.assertEqual(flash, {'restart_sidecar_done': True})


class TestNoBluetooth(_WebifTest):
    def test_server_page_has_no_bluetooth_tab_without_an_adapter(self):
        html = self.webif._render_server({})

        self.assertNotIn('Bluetooth', html)
        self.assertNotIn('data-bs-target="#bodytab_5"', html)


if __name__ == '__main__':
    unittest.main()
