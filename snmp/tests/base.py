"""
Shared test setup for the snmp plugin: a local SNMP agent and a plugin loaded by the real SmartHomeNG loader.
"""

import json
import logging
import os
import socket
import tempfile
import threading
import unittest
from typing import Any

from puresnmp.pdu import EndOfMibView, GetNextRequest, GetResponse, NoSuchObject, PDUContent
from puresnmp.varbind import VarBind
from x690 import decode
from x690.types import Integer, ObjectIdentifier, OctetString, Sequence, X690Type

import lib.config
import tests.common as common
from lib.shyaml import yaml_load
from plugins.snmp import Snmp
from tests.sdp_harness import PluginRig, load_plugin

common.register_shng_log_levels()

NO_SUCH_NAME = 2
TOO_BIG = 1

PLUGIN_YAML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'plugin.yaml')

#: Brother maintenance value as read from an MFC-L2860DWE
BROTHER_MAINTENANCE = bytes.fromhex(
    '63 01 04 00 00 00 01 41 01 04 00 00 27 10 11 01 04 00 00 00 04 31 01 04 00 00 00 01 '
    '6f 01 04 00 00 26 ac 81 01 04 00 00 00 64 ff'
)


def _oid_key(oid: str) -> tuple[int, ...]:
    return tuple(int(part) for part in oid.split('.'))


class Agent:
    """
    SNMPv1/SNMPv2c agent on a free local UDP port, answering GET and GETNEXT from :attr:`values`.

    :attr:`requests` records the OIDs of each request. With :attr:`silent` the agent does not answer,
    with :attr:`max_varbinds` it answers larger requests with tooBig.
    """

    def __init__(self, community: str = 'public') -> None:
        self.community = community
        self.values: dict[str, X690Type] = {}
        self.requests: list[list[str]] = []
        self.silent = False
        self.max_varbinds: int | None = None
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(('127.0.0.1', 0))
        self._socket.settimeout(0.05)
        self.port: int = self._socket.getsockname()[1]
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._serve, name='snmp test agent')
        self._thread.start()

    def close(self) -> None:
        """Stop the agent and close its socket."""
        self._stopped.set()
        self._thread.join()
        self._socket.close()

    def _serve(self) -> None:
        while not self._stopped.is_set():
            try:
                data, address = self._socket.recvfrom(65535)
            except TimeoutError:
                continue
            answer = self._answer(data)
            if answer is not None:
                self._socket.sendto(answer, address)

    def _answer(self, data: bytes) -> bytes | None:
        message, _ = decode(data, enforce_type=Sequence)
        version, community, pdu = message
        if community.pythonize() != self.community.encode():
            return None
        requested = [varbind.oid.pythonize() for varbind in pdu.value.varbinds]
        self.requests.append(requested)
        if self.silent:
            return None

        if isinstance(pdu, GetNextRequest):
            varbinds = [self._next(oid) for oid in requested]
        else:
            varbinds = [VarBind(ObjectIdentifier(oid), self.values.get(oid, NoSuchObject(b''))) for oid in requested]

        error_status = error_index = 0
        if self.max_varbinds is not None and len(requested) > self.max_varbinds:
            error_status = TOO_BIG
        elif version.pythonize() == 0:
            for index, varbind in enumerate(varbinds, start=1):
                if isinstance(varbind.value, (NoSuchObject, EndOfMibView)):
                    error_status, error_index = NO_SUCH_NAME, index
                    break
        if error_status:
            varbinds = list(pdu.value.varbinds)

        response = GetResponse(PDUContent(pdu.value.request_id, varbinds, error_status, error_index))
        return bytes(Sequence([version, OctetString(self.community), response]))

    def _next(self, oid: str) -> VarBind:
        following = sorted((key for key in self.values if _oid_key(key) > _oid_key(oid)), key=_oid_key)
        if not following:
            return VarBind(ObjectIdentifier(oid), EndOfMibView(b''))
        return VarBind(ObjectIdentifier(following[0]), self.values[following[0]])


class SnmpTestBase(unittest.TestCase):
    """Base class providing :attr:`agent` and :meth:`load`."""

    SECTION = 'snmp_dev'

    def setUp(self) -> None:
        self.agent = Agent()
        self.addCleanup(self.agent.close)

    def params(self, **params: Any) -> dict[str, Any]:
        """Plugin parameters for :attr:`agent`, updated by *params*."""
        return {'snmp_host': '127.0.0.1', 'snmp_port': self.agent.port, 'snmp_timeout': 1, 'snmp_retries': 0, **params}

    def load(
        self, items: str, run: bool = True, other_sections: dict[str, dict[str, Any]] | None = None, **params: Any
    ) -> PluginRig:
        """
        Load the plugin through ``lib.plugin`` and create the items.

        :param items: item tree as YAML text
        :param run: start the plugin; it is stopped at the end of the test
        :param other_sections: further instances of the plugin with their parameters
        :param params: plugin parameters overriding those of :meth:`params`
        :return: the rig holding the plugin, its scheduler and the captured log records
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        rig = load_plugin(
            directory.name,
            'plugins.snmp',
            'Snmp',
            self.expand_structs(items, directory.name),
            params=self.params(**params),
            section=self.SECTION,
            other_sections=other_sections,
        )
        logger = logging.getLogger('plugins.snmp')
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.DEBUG)
        if run:
            rig.plugin.run()
            self.addCleanup(rig.plugin.stop)
        return rig

    @staticmethod
    def expand_structs(items: str, directory: str) -> str:
        """*items* with the ``snmp.*`` structs of plugin.yaml expanded by SmartHomeNG's config parser."""
        metadata = yaml_load(PLUGIN_YAML, ordered=True)
        assert metadata is not None
        structs = metadata['item_structs']
        source = os.path.join(directory, 'struct_items.yaml')
        with open(source, 'w', encoding='utf-8') as file:
            file.write(items)
        struct_dict = {f'snmp.{name}': definition for name, definition in structs.items()}
        return json.dumps(lib.config.parse(source, parseitems=True, struct_dict=struct_dict))

    @staticmethod
    def snmp(rig: PluginRig) -> Snmp:
        """The plugin of *rig*."""
        assert isinstance(rig.plugin, Snmp)
        return rig.plugin

    @staticmethod
    def poll(rig: PluginRig) -> None:
        """Run the scheduled query once and wait until it is finished."""
        job = rig.job('poll')
        assert job is not None, 'plugin has no poll job'
        job.fire()

    @staticmethod
    def warnings(rig: PluginRig, text: str = '') -> list[str]:
        """Logged warnings and errors containing *text*, without the one about the missing http module."""
        return [m for m in rig.logs.messages() if text in m and "Module 'http' not loaded" not in m]

    @staticmethod
    def infos(rig: PluginRig, text: str) -> list[str]:
        """Logged info messages containing *text*."""
        return [r.getMessage() for r in rig.logs.records if r.levelno == logging.INFO and text in r.getMessage()]

    @staticmethod
    def octets(text: str) -> OctetString:
        """OctetString of *text*."""
        return OctetString(text.encode())

    @staticmethod
    def integer(value: int) -> Integer:
        """Integer of *value*."""
        return Integer(value)
