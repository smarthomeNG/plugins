#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2019-     Michael Wenzel               wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.    https://github.com/smarthomeNG//
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#########################################################################
"""
SmartHomeNG plugin querying values of network devices by SNMP.
"""

import asyncio
import concurrent.futures
import importlib.util
import re
import socket
import threading
from collections.abc import Callable, Coroutine
from contextlib import aclosing
from datetime import datetime
from typing import Any, TypeVar

from puresnmp import V1, V2C, V3, Auth, Client, ObjectIdentifier, Priv
from puresnmp.credentials import Credentials
from puresnmp.exc import NoSuchOID, SnmpError, Timeout
from puresnmp.pdu import EndOfMibView, NoSuchInstance, NoSuchObject

from lib.item.item import Item
from lib.model.smartplugin import SmartPlugin

from .converter import PROPS, ConversionError, brother_records, convert, describe, pythonize
from .webif import WebInterface

T = TypeVar('T')

#: mapping of the items showing whether the device answers
REACHABLE = 'reachable'
#: OID queried when only the reachability is wanted
SYS_UPTIME = '1.3.6.1.2.1.1.3.0'

_OID = re.compile(r'^\d+(\.\d+)+$')
_MISSING = (NoSuchObject, NoSuchInstance, EndOfMibView)


class LoopNotRunning(RuntimeError):
    """The asyncio event loop of the plugin is not running."""


class Snmp(SmartPlugin):
    """
    Query values of a network device by SNMP.

    Items with ``snmp_oid`` get the value of that OID every ``cycle`` seconds, converted as ``snmp_prop``
    says. All OIDs of the device are queried with as few requests as possible.
    """

    PLUGIN_VERSION = '2.0.0'
    ALLOW_MULTIINSTANCE = True

    _START_TIMEOUT = 10
    _WALK_LIMIT = 500

    def __init__(self, sh=None, **kwargs: object) -> None:
        """Read the plugin parameters."""
        super().__init__()

        self._host: str = self.get_parameter_value('snmp_host')
        self._port: int = self.get_parameter_value('snmp_port')
        self._cycle: int = self.get_parameter_value('cycle')
        self._timeout: int = self.get_parameter_value('snmp_timeout')
        self._retries: int = self.get_parameter_value('snmp_retries')
        self._max_oids: int = self.get_parameter_value('snmp_max_oids')
        self._version = str(self.get_parameter_value('snmp_version'))
        self._pause_item_path = self.get_parameter_value('pause_item')

        self._client: Client | None = None
        self._loop_ready = threading.Event()
        self._poll_lock = threading.Lock()
        self._reachable: bool | None = None
        self._last_poll: datetime | None = None
        self._last_error = ''

        try:
            self._credentials = self._make_credentials()
        except ValueError as e:
            self.logger.error(f'SNMP configuration invalid: {e}')
            self._init_complete = False
            return

        self.init_webinterface(WebInterface)

    def _make_credentials(self) -> Credentials:
        """
        Return the credentials for the configured SNMP version.

        :raises ValueError: if the parameters do not fit together
        """
        if self._version in ('1', '2c'):
            community = self.get_parameter_value('snmp_community')
            if not community:
                raise ValueError(f'SNMPv{self._version} needs snmp_community')
            try:
                community.encode('ascii')
            except UnicodeEncodeError:
                raise ValueError('snmp_community must only contain ASCII characters') from None
            return V1(community) if self._version == '1' else V2C(community)

        user = self.get_parameter_value('snmp_user')
        if not user:
            raise ValueError('SNMPv3 needs snmp_user')
        auth = self._v3_secret('auth', Auth)
        priv = self._v3_secret('priv', Priv)
        if priv and not auth:
            raise ValueError('SNMPv3 encryption (snmp_priv_protocol) needs authentication (snmp_auth_protocol)')
        if priv and importlib.util.find_spec(f'puresnmp_plugins.priv.{priv.method}') is None:
            raise ValueError(f'SNMPv3 encryption {priv.method} needs the Python package puresnmp-crypto')
        return V3(user, auth=auth, priv=priv)

    def _v3_secret(self, kind: str, secret_class: type[Any]) -> Any:
        """
        Return the SNMPv3 authentication or privacy configuration.

        :param kind: ``auth`` or ``priv``
        :param secret_class: Auth or Priv
        :return: an instance of *secret_class*, None if the protocol is ``none``
        :raises ValueError: if the key is missing
        """
        protocol = self.get_parameter_value(f'snmp_{kind}_protocol')
        if protocol == 'none':
            return None
        key = self.get_parameter_value(f'snmp_{kind}_key')
        if not key:
            raise ValueError(f'snmp_{kind}_protocol {protocol} needs snmp_{kind}_key')
        return secret_class(key.encode('utf-8'), protocol)

    def run(self) -> None:
        """Start the event loop of the plugin and the cyclic query."""
        self.logger.debug('run method called')
        self._loop_ready.clear()
        self.start_asyncio(self._plugin_coro())
        if not self._loop_ready.wait(self._START_TIMEOUT):
            self.logger.error(f'event loop of the plugin did not start within {self._START_TIMEOUT} s')
            return
        self.scheduler_add('poll', self.poll_device, cycle=self._cycle)

    def stop(self) -> None:
        """Stop the cyclic query and the event loop of the plugin."""
        self.logger.debug('stop method called')
        self.scheduler_remove_all()
        if self._asyncio_loop is not None:
            self.stop_asyncio()
        self.alive = False

    async def _plugin_coro(self) -> None:
        """Keep the event loop running until the plugin is stopped."""
        self.alive = True
        self._loop_ready.set()
        await self.wait_for_asyncio_termination()
        self._client = None
        self.alive = False

    def parse_item(self, item: Item) -> Callable[..., None] | None:
        """
        Register an item having ``snmp_oid`` or ``snmp_status``.

        :param item: item to check
        :return: :meth:`update_item` for the pause item, else None
        """
        if item.property.path == self._pause_item_path:
            return super().parse_item(item)

        if self.get_iattr_value(item.conf, 'snmp_status') == REACHABLE:
            self.add_item(item, config_data_dict={'status': REACHABLE}, mapping=REACHABLE)
            if self._reachable is not None:
                item(self._reachable, self.get_fullname())
            return None

        if not self.has_iattr(item.conf, 'snmp_oid'):
            return None
        oid = str(self.get_iattr_value(item.conf, 'snmp_oid')).strip().lstrip('.')
        if not _OID.match(oid):
            self.logger.warning(f'Item {item}: snmp_oid {oid!r} is no OID, item ignored')
            return None

        prop = self.get_iattr_value(item.conf, 'snmp_prop')
        if prop is None:
            prop = 'value' if item.property.type in ('num', 'bool') else 'string'
            self.logger.debug(f'Item {item}: no snmp_prop, using {prop}')
        if prop not in PROPS:
            self.logger.warning(f'Item {item}: snmp_prop {prop!r} unknown, item ignored')
            return None

        code = self.get_iattr_value(item.conf, 'snmp_brother_code')
        if prop == 'brother':
            if code is None:
                self.logger.warning(f'Item {item}: snmp_prop brother needs snmp_brother_code, item ignored')
                return None
            code = str(code).strip().lower().zfill(2)

        self.add_item(item, config_data_dict={'oid': oid, 'prop': prop, 'code': code, 'error': ''}, mapping=oid)
        return None

    def update_item(
        self, item: Item, caller: str | None = None, source: str | None = None, dest: str | None = None
    ) -> None:
        """Handle changes of the pause item; the items of the plugin are read only."""
        if self._handle_pause_item(item, caller) or not self.alive:
            return

    def poll_device(self) -> None:
        """Query all OIDs of the items; called by the scheduler."""
        if not self.alive:
            return
        if not self._poll_lock.acquire(blocking=False):
            self.logger.info('previous query of the device still running, skipping this one')
            return
        try:
            self._run(self._poll(), self._poll_timeout())
        except TimeoutError:
            self._set_reachable(False, f'query not finished within {self._poll_timeout()} s')
        except (LoopNotRunning, concurrent.futures.CancelledError):
            self.logger.debug('query cancelled, plugin is stopping')
        finally:
            self._poll_lock.release()

    def _poll_timeout(self) -> int:
        """Seconds a query of all OIDs may take."""
        return max(self._cycle, 60)

    def _run(self, coro: Coroutine[Any, Any, T], timeout: float) -> T:
        """
        Run *coro* in the event loop of the plugin and wait for its result.

        :raises LoopNotRunning: if the event loop is not running
        :raises TimeoutError: if *coro* did not finish in time; it is cancelled then
        """
        loop = self._asyncio_loop
        if loop is None:
            coro.close()
            raise LoopNotRunning('event loop of the plugin is not running')
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise

    async def _get_client(self) -> Client:
        """
        Return the SNMP client, creating it on first use and after the device did not answer.

        :raises OSError: if the host name cannot be resolved
        """
        if self._client is None:
            infos = await asyncio.get_running_loop().getaddrinfo(self._host, self._port, type=socket.SOCK_DGRAM)
            client = Client(str(infos[0][4][0]), self._credentials, port=self._port)
            client.configure(timeout=self._timeout, retries=self._retries + 1)
            self._client = client
        return self._client

    def _poll_oids(self) -> list[str]:
        """OIDs of all registered items; ``sysUpTime.0`` if there are only items for the reachability."""
        oids = [mapping for mapping in self.get_mappings() if mapping != REACHABLE]
        if not oids and self.get_items_for_mapping(REACHABLE):
            return [SYS_UPTIME]
        return oids

    async def _poll(self) -> None:
        """Query all OIDs and update the items."""
        oids = self._poll_oids()
        if not oids:
            return
        values: dict[str, Any] = {}
        error = ''
        try:
            client = await self._get_client()
            for start in range(0, len(oids), self._max_oids):
                values.update(await self._get_values(client, oids[start : start + self._max_oids]))
        except (Timeout, OSError) as e:
            error = str(e) or type(e).__name__
            self._client = None
        self._last_poll = datetime.now()
        for oid, value in values.items():
            self._update_items(oid, value)
        if error:
            self._set_reachable(False, error)
        else:
            self._set_reachable(True)

    async def _get_values(self, client: Client, oids: list[str]) -> dict[str, Any]:
        """
        Get the values of *oids*, by a single request if the device allows.

        :return: value per OID; an exception or a noSuch... value for an OID the device did not deliver
        :raises Timeout: if the device does not answer
        :raises OSError: if the request cannot be sent
        """
        try:
            return dict(zip(oids, await client.multiget([ObjectIdentifier(oid) for oid in oids]), strict=True))
        except (Timeout, OSError):
            raise
        except SnmpError as e:
            if len(oids) == 1:
                return {oids[0]: e}
            self.logger.debug(f'query of {len(oids)} OIDs failed ({e!r}), querying them one by one')
        values: dict[str, Any] = {}
        for oid in oids:
            values.update(await self._get_values(client, [oid]))
        return values

    def _update_items(self, oid: str, value: Any) -> None:
        """Convert *value* for each item of *oid* and set the item."""
        if isinstance(value, (*_MISSING, NoSuchOID)):
            error = f'device has no value for OID {oid} ({type(value).__name__})'
        elif isinstance(value, Exception):
            error = f'device refused OID {oid} ({value!r})'
        else:
            error = ''
        for item in self.get_items_for_mapping(oid):
            config = self.get_item_config(item)
            if error:
                self._item_error(item, config, error)
                continue
            try:
                new_value = convert(value, config['prop'], item.property.type, config['code'])
            except ConversionError as e:
                self._item_error(item, config, f'value {pythonize(value)!r} of OID {oid}: {e}')
                continue
            if config['error']:
                self.logger.info(f'Item {item}: value of OID {oid} available again')
                config['error'] = ''
            item(new_value, self.get_fullname())

    def _item_error(self, item: Item, config: dict[str, Any], error: str) -> None:
        """Log *error* of *item* as warning the first time, then as debug."""
        if config['error'] != error:
            self.logger.warning(f'Item {item}: {error}')
        else:
            self.logger.debug(f'Item {item}: {error}')
        config['error'] = error

    def _set_reachable(self, reachable: bool, error: str = '') -> None:
        """Store whether the device answers, log changes and update the ``snmp_status: reachable`` items."""
        if reachable and self._reachable is not True:
            self.logger.info(f'device {self._host} answers')
        elif not reachable and self._reachable is not False:
            self.logger.warning(f'device {self._host} does not answer: {error}')
        self._reachable = reachable
        self._last_error = error
        for item in self.get_items_for_mapping(REACHABLE):
            item(reachable, self.get_fullname())

    def query(self, oid: str, walk: bool = False) -> dict[str, Any]:
        """
        Query an OID of the device, for the web interface.

        :param oid: the OID
        :param walk: query all OIDs below *oid* instead of *oid* itself
        :return: dict with ``rows`` (OID, SNMP type, value, hex dump and for a GET the value converted by
            each ``snmp_prop``) and ``truncated``, or with ``error``
        """
        oid = oid.strip().lstrip('.')
        if not _OID.match(oid):
            return {'error': f'{oid!r} is no OID'}
        if not self.alive:
            return {'error': 'plugin is not running'}
        try:
            return self._run(self._query(oid, walk), self._poll_timeout())
        except (LoopNotRunning, concurrent.futures.CancelledError):
            return {'error': 'plugin is not running'}
        except TimeoutError:
            return {'error': f'query not finished within {self._poll_timeout()} s'}
        except NoSuchOID:
            return {'error': f'device has no value for OID {oid}'}
        except (SnmpError, OSError) as e:
            return {'error': str(e) or type(e).__name__}

    async def _query(self, oid: str, walk: bool) -> dict[str, Any]:
        """Query *oid* for :meth:`query`."""
        client = await self._get_client()
        if not walk:
            value = await client.get(ObjectIdentifier(oid))
            return {
                'rows': [{'oid': oid, **describe(value), 'converted': self._conversions(value)}],
                'truncated': False,
            }
        rows = []
        async with aclosing(client.walk(ObjectIdentifier(oid))) as varbinds:
            async for varbind in varbinds:
                if len(rows) == self._WALK_LIMIT:
                    return {'rows': rows, 'truncated': True}
                rows.append({'oid': str(varbind.oid), **describe(varbind.value)})
        return {'rows': rows, 'truncated': False}

    @staticmethod
    def _conversions(value: Any) -> dict[str, str]:
        """The value converted by each ``snmp_prop``, as text."""
        result = {}
        for prop in PROPS:
            try:
                if prop == 'brother':
                    records = brother_records(pythonize(value)) if isinstance(pythonize(value), bytes) else {}
                    if not records:
                        raise ConversionError('no Brother records')
                    result[prop] = ', '.join(f'{code}: {number}' for code, number in records.items())
                else:
                    result[prop] = str(convert(value, prop))
            except ConversionError as e:
                result[prop] = f'- ({e})'
        return result

    def status(self) -> dict[str, Any]:
        """
        State of the device and the items, for the web interface.

        :return: dict with ``reachable``, ``last_poll``, ``last_error`` and ``items``
        """
        items = []
        for item in self.get_item_list():
            config = self.get_item_config(item)
            if 'oid' not in config:
                continue
            items.append(
                {
                    'path': item.property.path,
                    'oid': config['oid'],
                    'prop': config['prop'] + (f' {config["code"]}' if config['code'] else ''),
                    'value': item(),
                    'last_update': item.property.last_update,
                    'error': config['error'],
                }
            )
        return {
            'reachable': self._reachable,
            'last_poll': self._last_poll,
            'last_error': self._last_error,
            'items': items,
        }

    @property
    def host(self) -> str:
        """Host name or IP address of the device."""
        return self._host

    @property
    def port(self) -> int:
        """UDP port of the device."""
        return self._port

    @property
    def cycle(self) -> int:
        """Seconds between two queries."""
        return self._cycle

    @property
    def version(self) -> str:
        """SNMP version: ``1``, ``2c`` or ``3``."""
        return self._version
