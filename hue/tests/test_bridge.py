"""Communication with a bridge, served by a local HTTP server."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from plugins.hue import HUE
from tests.mock.core import MockSmartHome
from tests.plugin_contract._mockitem import MockItem
from tests.plugin_contract.base import make_plugin_instance

USER = 'testuser'
SCENES = {'s1': {'name': 'Relax'}}
GROUPS = {'1': {'name': 'Kitchen', 'type': 'Room', 'state': {'on': True, 'bri': 120}}}
AUTHORIZED = [{'success': {'username': USER}}]


class BridgeHandler(BaseHTTPRequestHandler):
    """Answers the requests of the plugin like a bridge."""

    protocol_version = 'HTTP/1.1'
    answers = {
        ('POST', '/api'): AUTHORIZED,
        ('GET', f'/api/{USER}/scenes'): SCENES,
        ('GET', f'/api/{USER}/groups'): GROUPS,
    }

    def _answer(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        body = json.dumps(self.answers[(self.command, self.path)]).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer

    def log_message(self, format, *args):
        pass


class TestBridge(unittest.TestCase):
    def setUp(self):
        server = HTTPServer(('127.0.0.1', 0), BridgeHandler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # the plugin does not use hue_port for its requests
        params = {
            'hue_ip': [f'127.0.0.1:{server.server_port}'],
            'hue_port': [server.server_port],
            'hue_user': [USER],
            'cycle_lamps': 10,
            'cycle_bridges': 60,
            'default_transitionTime': 0.4,
        }
        self.plugin = make_plugin_instance(HUE, MockSmartHome(), params)

    def test_authorizeuser_returns_answer_of_bridge(self):
        self.assertEqual(AUTHORIZED, self.plugin.authorizeuser('0'))

    def test_get_config_returns_groups(self):
        self.assertEqual(GROUPS, self.plugin.get_config('0'))

    def test_group_values_are_written_to_group_items(self):
        conf = {'hue_group_id': '1', 'hue_bridge_id': '0'}
        items = {key: MockItem(f'group.{key}', {**conf, 'hue_listen_group': key}) for key in ('on', 'bri', 'name')}
        for item in items.values():
            item._fading = False
            self.plugin.parse_item(item)

        self.plugin._update_groups()

        self.assertEqual({'on': True, 'bri': 120, 'name': 'Kitchen'}, {key: item() for key, item in items.items()})


if __name__ == '__main__':
    unittest.main()
