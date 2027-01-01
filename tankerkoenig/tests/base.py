"""Shared test setup: a local server in place of Tankerkönig and a plugin loaded by the real plugin loader."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import plugins.tankerkoenig as tankerkoenig
import tests.common as common
from tests.sdp_harness import load_plugin

common.register_shng_log_levels()

API_KEY = 'secret-test-key'
OPEN_ID = '24a381e3-0d72-416d-bfd8-b2f65f6e5802'
CLOSED_ID = '446bdcf5-9f75-47fc-9cfa-2c3d6fda1c3b'

DETAIL = {
    'id': OPEN_ID,
    'name': 'Esso Tankstelle',
    'brand': 'ESSO',
    'street': 'HAUPTSTR.',
    'houseNumber': '7',
    'postCode': 84152,
    'place': 'MENGKOFEN',
    'openingTimes': [{'text': 'Mo-Fr', 'start': '06:00:00', 'end': '22:30:00'}],
    'overrides': [],
    'wholeDay': False,
    'isOpen': True,
    'e5': 1.379,
    'e10': 1.359,
    'diesel': 1.169,
    'lat': 48.7,
    'lng': 12.4,
    'state': None,
}

ITEMS = f"""
update:
    type: bool
    tankerkoenig_admin: update
first:
    type: str
    tankerkoenig_id: {OPEN_ID}
    tankerkoenig_attr: name
    isopen:
        type: bool
        tankerkoenig_id: {OPEN_ID}
        tankerkoenig_attr: Open
    e10:
        type: num
        tankerkoenig_id: {OPEN_ID}
        tankerkoenig_attr: E10
    diesel:
        type: num
        tankerkoenig_id: {OPEN_ID}
        tankerkoenig_attr: Diesel
    number:
        type: str
        tankerkoenig_id: {OPEN_ID}
        tankerkoenig_attr: houseNumber
    postcode:
        type: num
        tankerkoenig_id: {OPEN_ID}
        tankerkoenig_attr: postCode
    address:
        type: str
        tankerkoenig_id: {OPEN_ID}
        tankerkoenig_attr: address
second:
    type: bool
    tankerkoenig_id: {CLOSED_ID}
    tankerkoenig_attr: Open
"""


class _Handler(BaseHTTPRequestHandler):
    server: 'ApiServer'

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        script = url.path.lstrip('/')
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.server.requests.append((script, params))
        status, body = self.server.answer(script, params)
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


class ApiServer(ThreadingHTTPServer):
    """
    Local server with the API of Tankerkönig

    ``prices`` and ``details`` hold the stations, ``failure`` is an answer (status, body) for all requests.
    """

    def __init__(self) -> None:
        super().__init__(('127.0.0.1', 0), _Handler)
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.prices: dict[str, dict] = {
            OPEN_ID: {'status': 'open', 'e5': 1.409, 'e10': 1.389, 'diesel': 1.129},
            CLOSED_ID: {'status': 'closed'},
        }
        self.details: dict[str, dict] = {OPEN_ID: dict(DETAIL), CLOSED_ID: {**DETAIL, 'id': CLOSED_ID}}
        self.stations: list[dict] = []
        self.failure: tuple[int, object] | None = None

    def answer(self, script: str, params: dict[str, str]) -> tuple[int, object]:
        """Return status and body for a request."""
        if self.failure:
            return self.failure
        if script == 'prices.php':
            ids = params['ids'].split(',')
            if len(ids) > 10:
                return 200, {'ok': False, 'message': 'zu viele Tankstellen'}
            return 200, {'ok': True, 'prices': {i: self.prices[i] for i in ids if i in self.prices} or []}
        if script == 'detail.php':
            if params['id'] not in self.details:
                return 200, {'ok': False, 'message': 'keine Tankstelle'}
            return 200, {'ok': True, 'station': self.details[params['id']]}
        return 200, {'ok': True, 'stations': self.stations}

    def scripts(self) -> list[str]:
        """Names of the requested scripts."""
        return [script for script, _ in self.requests]


class TankerkoenigTestBase(unittest.TestCase):
    """Base class providing :attr:`server` and :meth:`load`."""

    def setUp(self) -> None:
        self.server = ApiServer()
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = patch.object(tankerkoenig, 'BASE_URL', f'http://127.0.0.1:{self.server.server_port}')
        url.start()
        self.addCleanup(url.stop)

    def load(self, items: str = ITEMS, run: bool = True, **params):
        """
        Load the plugin with its items

        :param items: item tree as YAML text
        :param run: start the plugin
        :param params: plugin parameters besides the api key
        :return: the plugin; ``self.rig`` holds the SmartHomeNG instance and the captured log records
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.rig = load_plugin(
            directory.name, 'plugins.tankerkoenig', 'TankerKoenig', items, params={'apikey': API_KEY, **params}
        )
        plugin = self.rig.plugin
        if run:
            plugin.run()
            self.addCleanup(plugin.stop)
        return plugin

    def value(self, path: str):
        """Value of an item."""
        return self.rig.item(path)()

    def messages(self, level: str) -> list[str]:
        """Messages the plugin has logged with a level, without the hint that there is no http module."""
        return [
            record.getMessage()
            for record in self.rig.logs.records
            if record.name.startswith('plugins.tankerkoenig')
            and record.levelname == level
            and "Module 'http'" not in record.getMessage()
        ]
