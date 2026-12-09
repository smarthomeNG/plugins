#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-  Sebastian Helms                 Morg @ knx-user-forum
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#
#  Radio link quality of a node (Thread or Wi-Fi), independent of where it
#  was measured: the node's own diagnostics reports (matter_link_quality) or
#  the border router's network diagnostics (otbr_link_qualities). The server
#  role dispatches LinkQuality values to matter_link items and keeps the
#  newest one per node for the web interface.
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

import base64
import binascii
from dataclasses import dataclass
from enum import Enum
from typing import Any

THREAD_NETWORK_DIAGNOSTICS_CLUSTER = 0x35
NEIGHBOR_TABLE_ATTR = 7
WIFI_NETWORK_DIAGNOSTICS_CLUSTER = 0x36
WIFI_RSSI_ATTR = 4

# NeighborTableStruct field IDs (Core Spec, Thread Network Diagnostics cluster).
_NT_AGE = '1'
_NT_RLOC16 = '2'
_NT_LQI = '5'
_NT_AVERAGE_RSSI = '6'
_NT_LAST_RSSI = '7'
_NT_IS_CHILD = '13'

GENERAL_DIAGNOSTICS_NETWORK_INTERFACES_PATH = '0/51/0'
# NetworkInterface struct fields (Core Spec, General Diagnostics cluster).
_NI_HARDWARE_ADDRESS = '4'
_NI_TYPE = '7'
_NI_TYPE_THREAD = 4


class Transport(str, Enum):
    THREAD = 'thread'
    WIFI = 'wifi'


class LinkField(str, Enum):
    """The values a matter_link item can carry; the enum value is the matter_link attribute value."""

    RSSI = 'rssi'
    LQI = 'lqi'
    LAST_HEARD = 'last_heard'
    PARENT = 'parent'


@dataclass(frozen=True)
class LinkQuality:
    """
    One node's link to its upstream neighbor at one point in time.

    For a Thread end device the upstream neighbor is its parent router; for
    a Thread router it is its strongest router neighbor. Wi-Fi devices only
    report RSSI to their access point, so lqi and parent stay None.

    last_heard is an absolute Unix timestamp of the last frame the upstream
    neighbor exchanged with the node, None when the report's reception time
    is unknown (a value from matter-server's cache rather than a live
    report).
    """

    transport: Transport
    rssi: int | None = None  # dBm
    lqi: int | None = None  # OpenThread link quality 0-3
    parent: int | None = None  # RLOC16 of the upstream neighbor
    last_heard: float | None = None

    def value(self, field: LinkField) -> int | float | None:
        """The value a matter_link item for *field* receives."""
        return getattr(self, field.value)


def matter_link_quality(cluster_id: int, attribute_id: int, raw: Any, received_at: float | None) -> LinkQuality | None:
    """
    LinkQuality from a node's own diagnostics report, None for any other
    attribute. Thread: the NeighborTable's non-child entries are the node's
    parent (end device) or its router neighbors (router); the strongest one
    by average RSSI is the upstream link. Wi-Fi: the RSSI attribute.
    """
    if cluster_id == THREAD_NETWORK_DIAGNOSTICS_CLUSTER and attribute_id == NEIGHBOR_TABLE_ATTR:
        return _thread_link(raw, received_at)
    if cluster_id == WIFI_NETWORK_DIAGNOSTICS_CLUSTER and attribute_id == WIFI_RSSI_ATTR:
        return LinkQuality(Transport.WIFI, rssi=_int_or_none(raw), last_heard=received_at)
    return None


def _thread_link(raw: Any, received_at: float | None) -> LinkQuality:
    upstream = [entry for entry in _dicts(raw) if not entry.get(_NT_IS_CHILD)]
    if not upstream:
        return LinkQuality(Transport.THREAD)
    best = max(upstream, key=lambda entry: _rssi(entry) if _rssi(entry) is not None else -1000)
    age = _int_or_none(best.get(_NT_AGE))
    last_heard = received_at - age if received_at is not None and age is not None else None
    return LinkQuality(
        Transport.THREAD,
        rssi=_rssi(best),
        lqi=_int_or_none(best.get(_NT_LQI)),
        parent=_int_or_none(best.get(_NT_RLOC16)),
        last_heard=last_heard,
    )


def _rssi(entry: dict[str, Any]) -> int | None:
    """Average RSSI, or the last one where a device leaves the average unset (it is nullable)."""
    average = _int_or_none(entry.get(_NT_AVERAGE_RSSI))
    return average if average is not None else _int_or_none(entry.get(_NT_LAST_RSSI))


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def thread_ext_address(attributes: dict[str, Any]) -> str | None:
    """
    A node's Thread extended address as 16 lowercase hex digits (the form the
    border router reports), from its Thread interface's HardwareAddress in
    General Diagnostics; None for a node without a Thread interface.
    """
    interfaces = attributes.get(GENERAL_DIAGNOSTICS_NETWORK_INTERFACES_PATH)
    for interface in interfaces if isinstance(interfaces, list) else ():
        if not isinstance(interface, dict) or interface.get(_NI_TYPE) != _NI_TYPE_THREAD:
            continue
        try:
            raw = base64.b64decode(interface.get(_NI_HARDWARE_ADDRESS) or '', validate=True)
        except (binascii.Error, TypeError, ValueError):
            continue
        if len(raw) == 8:
            return raw.hex()
    return None


def otbr_link_qualities(diagnostics: list[Any], now: float) -> dict[str, LinkQuality]:
    """
    Link quality per Thread extended address, from the border router's
    network diagnostics of every router (one item per router, as its REST API
    returns them: 'rloc16' of the router, 'children' and 'routerNeighbors'
    measured by it, 'childTable' for the children's incoming link quality).

    A child's link is measured by its parent; its 'age' (seconds since the
    parent last heard from it) gives last_heard. A router's link is its
    strongest router neighbor's view of it; router neighbor entries carry no
    such age, so last_heard stays None.
    """
    links: dict[str, LinkQuality] = {}
    routers: dict[str, LinkQuality] = {}
    for diagnostic in diagnostics:
        if not isinstance(diagnostic, dict):
            continue
        reporter = _rloc16(diagnostic.get('rloc16'))
        lqi_by_child_id = {
            entry.get('childId'): _int_or_none(entry.get('linkQuality'))
            for entry in _dicts(diagnostic.get('childTable'))
        }
        for child in _dicts(diagnostic.get('children')):
            ext_address = child.get('extAddress')
            if not isinstance(ext_address, str):
                continue
            age = _int_or_none(child.get('age'))
            links[ext_address] = LinkQuality(
                Transport.THREAD,
                rssi=_otbr_rssi(child),
                lqi=lqi_by_child_id.get(child.get('childId')),
                parent=reporter,
                last_heard=now - age if age is not None else None,
            )
        for neighbor in _dicts(diagnostic.get('routerNeighbors')):
            ext_address = neighbor.get('extAddress')
            if not isinstance(ext_address, str):
                continue
            candidate = LinkQuality(Transport.THREAD, rssi=_otbr_rssi(neighbor), parent=reporter)
            known = routers.get(ext_address)
            if known is None or (candidate.rssi or -1000) > (known.rssi or -1000):
                routers[ext_address] = candidate
    return {**routers, **links}


def _otbr_rssi(entry: dict[str, Any]) -> int | None:
    average = _int_or_none(entry.get('averageRssi'))
    return average if average is not None else _int_or_none(entry.get('lastRssi'))


def _rloc16(value: Any) -> int | None:
    """An RLOC16 as the border router writes it ('0x6c00'), as an int."""
    try:
        return int(value, 16) if isinstance(value, str) else None
    except ValueError:
        return None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []
