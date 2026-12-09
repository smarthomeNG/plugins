#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""OtbrClient against an in-process HTTP server speaking the border router's REST API."""

from __future__ import annotations

import http.server
import itertools
import json
import threading
import unittest
from typing import Any

from plugins.matter.server.otbr import OtbrClient, OtbrError
from plugins.matter.tests.test_linkquality import BR_DIAG, EVE_DIAG

BR_DEVICE = {'id': 'b608602c5b5e3fd3', 'type': 'threadBorderRouter', 'attributes': {'extAddress': 'b608602c5b5e3fd3'}}


class FakeBorderRouter:
    """
    REST API of a border router whose diagnostics answer per destination from
    *diagnostics* (destination -> attribute dicts); a destination missing
    from it makes the action end 'stopped', as on a timeout.
    """

    def __init__(self, diagnostics: dict[str, list[dict[str, Any]]], result_ids_joined: bool = False):
        self.diagnostics = diagnostics
        self.result_ids_joined = result_ids_joined
        self.dataset = '0e080000000000010000'
        self.posted: list[dict[str, Any]] = []
        self._actions: dict[str, dict[str, Any]] = {}
        self._items: dict[str, dict[str, Any]] = {}
        self._ids = itertools.count(1)
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fake.handle(self, 'GET', None)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fake.handle(self, 'POST', body)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def handle(self, handler, method: str, body: Any) -> None:
        path = handler.path
        if path == '/node/dataset/active':
            return self._send(handler, self.dataset.encode(), 'text/plain')
        if path == '/api/devices':
            return self._json(handler, {'data': [BR_DEVICE]})
        if method == 'POST' and path == '/api/actions':
            self.posted.append(body)
            return self._json(handler, {'data': [self._start(body['data'][0])]})
        if path.startswith('/api/actions/'):
            return self._json(handler, {'data': self._poll(path.rsplit('/', 1)[1])})
        if path.startswith('/api/diagnostics/'):
            return self._json(handler, {'data': self._items[path.rsplit('/', 1)[1]]})
        handler.send_error(404)

    def _start(self, task: dict[str, Any]) -> dict[str, Any]:
        action_id = f'action-{next(self._ids)}'
        self._actions[action_id] = {'destination': task['attributes']['destination'], 'polls': 0}
        return {'id': action_id, 'type': task['type'], 'attributes': {'status': 'pending'}}

    def _poll(self, action_id: str) -> dict[str, Any]:
        action = self._actions[action_id]
        action['polls'] += 1
        item = {'id': action_id, 'type': 'getNetworkDiagnosticTask', 'attributes': {'status': 'active'}}
        if action['polls'] < 2:
            return item
        answers = self.diagnostics.get(action['destination'])
        if answers is None:
            item['attributes']['status'] = 'stopped'
            return item
        ids = []
        for attributes in answers:
            item_id = f'diag-{next(self._ids)}'
            self._items[item_id] = {'id': item_id, 'type': 'threadNetworkDiagnostic', 'attributes': attributes}
            ids.append(item_id)
        entries = [{'type': 'diagnostics', 'id': ','.join(ids)}] if self.result_ids_joined else None
        item['attributes']['status'] = 'completed'
        item['relationships'] = {
            'result': {'data': entries[0] if entries else [{'type': 'diagnostics', 'id': i} for i in ids]}
        }
        return item

    def _json(self, handler, document: dict[str, Any]) -> None:
        self._send(handler, json.dumps(document).encode(), 'application/vnd.api+json')

    def _send(self, handler, payload: bytes, content_type: str) -> None:
        handler.send_response(200)
        handler.send_header('Content-Type', content_type)
        handler.send_header('Content-Length', str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)


class _OtbrTest(unittest.TestCase):
    DIAGNOSTICS = {'b608602c5b5e3fd3': [BR_DIAG], '0xd800': [EVE_DIAG]}

    def setUp(self):
        self.border_router = FakeBorderRouter(self.DIAGNOSTICS)
        self.addCleanup(self.border_router.stop)
        self.client = OtbrClient(self.border_router.url, poll_interval=0.01)


class TestLinkQualities(_OtbrTest):
    def test_children_of_the_border_router_and_of_its_routers_are_collected(self):
        links = self.client.link_qualities()

        self.assertEqual(links['ca1cc4e4024643cd'].parent, 0x6C00)
        self.assertEqual(links['3aec41fc9dbd8ff5'].parent, 0xD800)
        self.assertEqual(links['3aec41fc9dbd8ff5'].rssi, -75)

    def test_routers_are_addressed_by_rloc16(self):
        self.client.link_qualities()

        destinations = [(p['data'][0]['attributes']['destination'], p['data'][0]['attributes']['destinationType'])
                        for p in self.border_router.posted]  # fmt: skip
        self.assertEqual(destinations, [('b608602c5b5e3fd3', 'extended'), ('0xd800', 'rloc')])

    def test_unanswered_router_contributes_nothing(self):
        self.border_router.diagnostics = {'b608602c5b5e3fd3': [BR_DIAG]}

        links = self.client.link_qualities()

        self.assertNotIn('3aec41fc9dbd8ff5', links)
        self.assertIn('ca1cc4e4024643cd', links)


class TestMultiHop(_OtbrTest):
    def test_routers_two_hops_away_are_queried_once(self):
        far_child = {**EVE_DIAG['children'][0], 'extAddress': '00000000000000ff', 'rloc16': '0x1001'}
        far_router = {
            'extAddress': '00000000000000ee',
            'rloc16': '0x1000',
            'children': [far_child],
            'routerNeighbors': [{'rloc16': '0xd800', 'extAddress': 'ca3709c0f2d0c3fd', 'averageRssi': -70}],
        }
        eve = {**EVE_DIAG, 'routerNeighbors': [*EVE_DIAG['routerNeighbors'], {'rloc16': '0x1000', 'averageRssi': -70}]}
        self.border_router.diagnostics = {'b608602c5b5e3fd3': [BR_DIAG], '0xd800': [eve], '0x1000': [far_router]}  # fmt: skip

        links = self.client.link_qualities()

        self.assertEqual(links['00000000000000ff'].parent, 0x1000)
        destinations = [p['data'][0]['attributes']['destination'] for p in self.border_router.posted]
        self.assertEqual(destinations, ['b608602c5b5e3fd3', '0xd800', '0x1000'])


class TestJoinedResultIds(_OtbrTest):
    def test_comma_joined_result_ids_are_all_read(self):
        self.border_router.result_ids_joined = True
        self.border_router.diagnostics = {'b608602c5b5e3fd3': [BR_DIAG, EVE_DIAG]}

        self.assertEqual(len(self.client.diagnose('b608602c5b5e3fd3')), 2)


class TestDataset(_OtbrTest):
    def test_active_dataset_is_read_as_text(self):
        self.assertEqual(self.client.active_dataset(), '0e080000000000010000')

    def test_empty_dataset_is_an_error(self):
        self.border_router.dataset = ''

        with self.assertRaises(OtbrError):
            self.client.active_dataset()


class TestUnreachable(unittest.TestCase):
    def test_unreachable_border_router_is_an_otbr_error(self):
        with self.assertRaises(OtbrError):
            OtbrClient('http://127.0.0.1:9', request_timeout=0.5).link_qualities()


if __name__ == '__main__':
    unittest.main()
