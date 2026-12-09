#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-  Sebastian Helms                 Morg @ knx-user-forum
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#
#  The vendored matter-server as the server role's child process.
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass

from ..sidecar import NodeSidecar
from .ble import BleEnvironment, BleProbe, BleStatus, probe_ble


@dataclass(frozen=True)
class ServerSidecarSettings:
    """matter-server command line settings (see plugin.yaml's server_* parameters)."""

    port: int
    enable_test_net_dcl: bool = False
    # Interface for mDNS/operational traffic on multi-interface hosts, e.g. 'eth0'.
    primary_interface: str | None = None
    # Only applied when the fabric is first created - persisted in its NOC afterwards.
    fabric_vendor_id: int = 65521
    fabric_label: str = 'SmartHomeNG'
    # HCI id (e.g. '0' for hci0), needed for BLE commissioning of not-yet-networked Thread devices.
    bluetooth_adapter: str | None = None
    # Addresses/interface names the WebSocket API and dashboard bind to; empty = all interfaces.
    listen_addresses: tuple[str, ...] = ('127.0.0.1',)


def connect_host(listen_addresses: tuple[str, ...]) -> str:
    """
    Host part of the URL the plugin reaches matter-server under, given its
    listen addresses: a listed loopback address, loopback for all interfaces
    (empty list or an unspecified address), else the first IP address.
    Interface names are skipped - they only resolve on the sidecar's side.
    """
    addresses = []
    for raw in listen_addresses:
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:
            continue
    for address in addresses:
        if address.is_loopback:
            return _url_host(address)
    for address in addresses:
        if address.is_unspecified:
            return _url_host(ipaddress.ip_address('::1' if address.version == 6 else '127.0.0.1'))
    return _url_host(addresses[0]) if addresses else '127.0.0.1'


def _url_host(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    return f'[{address}]' if address.version == 6 else str(address)


class MatterServerSidecar(NodeSidecar):
    """Owns the matter-server child process."""

    LABEL = 'matter server sidecar'
    LOG_PREFIX = '[matter-server]'
    READY_MARKER = 'Webserver listening on'  # matter-server/src/server/WebServer.ts
    PIDFILE_NAME = 'matter-server.pid'
    MISSING_ENTRY_HINT = "Run 'npm install' in the plugin's sidecar/ directory first - see user_doc.rst."

    def __init__(
        self,
        node_binary: str,
        entry_path: str,
        storage_path: str,
        settings: ServerSidecarSettings,
        logger: logging.Logger | None = None,
        ble_env: BleEnvironment | None = None,
    ):
        super().__init__(node_binary, entry_path, storage_path, logger)
        self.settings = settings
        self.ble_env = ble_env or BleEnvironment()

    def ble_status(self) -> BleStatus | None:
        """BLE commissioning prerequisites of the running process, None while no adapter is configured."""
        adapter = self.settings.bluetooth_adapter
        if not adapter:
            return None
        return probe_ble(BleProbe(adapter, self.pid, self.node_binary, self.ble_env))

    def _on_started(self) -> None:
        status = self.ble_status()
        for check in status.failed if status else ():
            hint = f' - fix: {check.hint}' if check.hint else ''
            self.logger.warning(f'BLE commissioning will not work: {check.name}: {check.detail}{hint}')

    def _build_args(self) -> list[str]:
        settings = self.settings
        args = [
            self.entry_path,
            '--port',
            str(settings.port),
            '--storage-path',
            self.storage_path,
            '--log-level',
            'info',
            '--default-fabric-label',
            settings.fabric_label,
            '--vendorid',
            str(settings.fabric_vendor_id),
        ]
        if settings.enable_test_net_dcl:
            args.append('--enable-test-net-dcl')
        if settings.primary_interface:
            args += ['--primary-interface', settings.primary_interface]
        if settings.bluetooth_adapter:
            args += ['--bluetooth-adapter', settings.bluetooth_adapter]
        for address in settings.listen_addresses:
            args += ['--listen-address', address]
        return args
