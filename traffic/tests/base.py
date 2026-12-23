"""
Shared test setup for the traffic plugin: a fake HTTP session answering like the Routes API and a plugin
loaded by the real SmartHomeNG loader.
"""

import json
import logging
import os
import tempfile
import time
import unittest
from typing import Any

import lib.config
import tests.common as common
from lib.shyaml import yaml_load
from tests.sdp_harness import PluginRig, load_plugin

from .. import Traffic

common.register_shng_log_levels()

#: module of the plugin, e.g. ``plugins.traffic``
PACKAGE = Traffic.__module__
#: name of the plugin, the prefix of its structs
NAME = PACKAGE.rsplit('.', 1)[-1]
PLUGIN_YAML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'plugin.yaml')
APIKEY = 'secret-test-key'
HOME = (49.45, 11.07)


class FakeResponse:
    """Answer of :class:`FakeSession`, with *payload* as JSON or *text* as body."""

    def __init__(self, status_code: int = 200, payload: Any = None, text: str | None = None, reason: str = 'OK'):
        self.status_code = status_code
        self.reason = reason
        self._payload = payload
        self._text = text

    def json(self) -> Any:
        if self._text is not None:
            return json.loads(self._text)
        return self._payload


class FakeSession:
    """
    Replaces the ``requests.Session`` of the plugin.

    :attr:`calls` records each request; :attr:`responses` are answered in order (an exception is raised), then
    :attr:`default`.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.responses: list[FakeResponse | Exception] = []
        self.default = ok(api_route())

    def post(self, url: str, json: Any = None, headers: Any = None, timeout: Any = None) -> FakeResponse:
        self.calls.append({'url': url, 'json': json, 'headers': headers, 'timeout': timeout})
        response = self.responses.pop(0) if self.responses else self.default
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def bodies(self) -> list[dict[str, Any]]:
        """Bodies of the requests."""
        return [call['json'] for call in self.calls]


def api_route(
    duration: str = '1800s',
    static: str | None = '1500s',
    distance: int = 25000,
    description: str = 'A3',
    warnings: tuple[str, ...] = ('Mautpflichtige Straße',),
    instructions: tuple[str, ...] = ('Links abbiegen', 'Auf <A3> fahren'),
) -> dict[str, Any]:
    """Route as the Routes API answers it with the field mask of the plugin."""
    route: dict[str, Any] = {
        'duration': duration,
        'distanceMeters': distance,
        'description': description,
        'warnings': list(warnings),
        'legs': [
            {
                'startLocation': {'latLng': {'latitude': HOME[0], 'longitude': HOME[1]}},
                'endLocation': {'latLng': {'latitude': 49.4539, 'longitude': 11.0775}},
                'steps': [
                    {'navigationInstruction': {'maneuver': 'TURN_LEFT', 'instructions': text}} for text in instructions
                ]
                + [{'navigationInstruction': {'maneuver': 'DEPART'}}],
            }
        ],
    }
    if static is not None:
        route['staticDuration'] = static
    return route


def ok(*routes: dict[str, Any]) -> FakeResponse:
    """Answer with *routes*."""
    return FakeResponse(200, {'routes': list(routes)})


class TrafficTestBase(unittest.TestCase):
    """Base class providing :meth:`load`."""

    SECTION = 'traffic'

    def load(self, items: str, run: bool = True, home: bool = True, **params: Any) -> PluginRig:
        """
        Load the plugin through ``lib.plugin`` and create the items; the plugin uses a :class:`FakeSession`.

        :param items: item tree as YAML text, structs are named ``<plugin name>.route``
        :param run: start the plugin; it is stopped at the end of the test
        :param home: give SmartHomeNG the location :data:`HOME`
        :param params: plugin parameters overriding the defaults
        :return: the rig holding the plugin, its scheduler and the captured log records
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        rig = load_plugin(
            directory.name,
            PACKAGE,
            'Traffic',
            self.expand_structs(items, directory.name),
            params={'apikey': APIKEY, 'language': 'de', 'timeout': 10, **params},
            section=self.SECTION,
        )
        if home:
            rig.sh.lat, rig.sh.lon = HOME
        rig.plugin._session = FakeSession()
        logger = logging.getLogger(PACKAGE)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.DEBUG)
        if run:
            rig.plugin.run()
            self.addCleanup(rig.plugin.stop)
        return rig

    @staticmethod
    def expand_structs(items: str, directory: str) -> str:
        """*items* with the structs of plugin.yaml expanded by SmartHomeNG's config parser."""
        metadata = yaml_load(PLUGIN_YAML, ordered=True)
        assert metadata is not None
        source = os.path.join(directory, 'struct_items.yaml')
        with open(source, 'w', encoding='utf-8') as file:
            file.write(items)
        struct_dict = {f'{NAME}.{name}': definition for name, definition in metadata['item_structs'].items()}
        return json.dumps(lib.config.parse(source, parseitems=True, struct_dict=struct_dict))

    @staticmethod
    def traffic(rig: PluginRig) -> Traffic:
        """The plugin of *rig*."""
        assert isinstance(rig.plugin, Traffic)
        return rig.plugin

    @staticmethod
    def session(rig: PluginRig) -> FakeSession:
        """The fake session of the plugin of *rig*."""
        session = rig.plugin._session
        assert isinstance(session, FakeSession)
        return session

    @staticmethod
    def settle(rig: PluginRig, timeout: float = 5) -> None:
        """Wait until the plugin has queried all routes put into its queue."""
        deadline = time.monotonic() + timeout
        while rig.plugin._queue.unfinished_tasks:
            if time.monotonic() > deadline:
                raise AssertionError('queries of the plugin did not finish')
            time.sleep(0.005)

    def trigger(self, rig: PluginRig, path: str) -> None:
        """Set the item *path* (``traffic_value: update``) to True and wait for the query."""
        rig.item(path)(True, 'test')
        self.settle(rig)

    @staticmethod
    def warnings(rig: PluginRig, text: str = '') -> list[str]:
        """Logged warnings and errors containing *text*, without the one about the missing http module."""
        return [m for m in rig.logs.messages() if text in m and "Module 'http' not loaded" not in m]

    @staticmethod
    def logged(rig: PluginRig, level: int, text: str) -> list[str]:
        """Messages logged at exactly *level* containing *text*."""
        return [r.getMessage() for r in rig.logs.records if r.levelno == level and text in r.getMessage()]
