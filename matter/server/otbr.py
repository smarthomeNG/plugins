#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2026-  Sebastian Helms                 Morg @ knx-user-forum
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#
#  Blocking client for the OpenThread Border Router's REST API: the active
#  dataset (v1 API) and network diagnostics of the border router and its
#  routers (v2 JSON:API actions), turned into link quality per Thread
#  extended address. Call it off the event loop (asyncio.to_thread).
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

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from ..linkquality import LinkQuality, otbr_link_qualities

JSON_API = 'application/vnd.api+json'
DIAGNOSTIC_TYPES = ('extAddress', 'rloc16', 'children', 'childTable', 'routerNeighbors')
# Action states after which the border router does no more work on it.
FINAL_ACTION_STATES = frozenset({'completed', 'stopped', 'failed'})


class OtbrError(Exception):
    """The border router could not be reached or answered something unusable."""


class OtbrClient:
    """
    One border router's REST API at *base_url* (e.g. http://localhost:8081).
    *request_timeout* bounds each HTTP request, *diagnostic_timeout* the
    border router's own wait for a router's answer.
    """

    def __init__(
        self, base_url: str, request_timeout: float = 5.0, diagnostic_timeout: int = 30, poll_interval: float = 1.0
    ):
        self.base_url = base_url.rstrip('/')
        self.request_timeout = request_timeout
        self.diagnostic_timeout = diagnostic_timeout
        self.poll_interval = poll_interval
        self._wait = threading.Event()

    def active_dataset(self) -> str:
        """The active operational dataset as hex TLV (GET /node/dataset/active, text/plain)."""
        dataset = self._request('GET', '/node/dataset/active', accept='text/plain').decode('utf-8').strip()
        if not dataset:
            raise OtbrError(f'no active Thread dataset set on the border router at {self.base_url}')
        return dataset

    def link_qualities(self) -> dict[str, LinkQuality]:
        """
        Link quality per Thread extended address of every child and router:
        diagnostics of the border router itself, then of every router it
        reaches through router neighbors (each router measures its own children).
        """
        diagnostics = self.diagnose(self._border_router_ext_address())
        visited = {diagnostic.get('rloc16') for diagnostic in diagnostics}
        pending = _router_neighbors(diagnostics) - visited
        while pending:
            rloc16 = min(pending)
            pending.discard(rloc16)
            visited.add(rloc16)
            answers = self.diagnose(rloc16, destination_type='rloc')
            diagnostics += answers
            pending |= _router_neighbors(answers) - visited
        return otbr_link_qualities(diagnostics, now=time.time())

    def diagnose(self, destination: str, destination_type: str = 'extended') -> list[dict[str, Any]]:
        """
        Run one getNetworkDiagnosticTask for *destination* and return the
        attributes of every diagnostics item it produced; an action that ends
        stopped (timeout) or failed yields none.
        """
        task = {
            'type': 'getNetworkDiagnosticTask',
            'attributes': {
                'destination': destination,
                'destinationType': destination_type,
                'types': list(DIAGNOSTIC_TYPES),
                'timeout': self.diagnostic_timeout,
            },
        }
        created = self._json('POST', '/api/actions', {'data': [task]})
        action_id = _first_item(created).get('id')
        if not isinstance(action_id, str):
            raise OtbrError(f'border router returned no action id: {created}')
        action = self._await_action(action_id)
        if action.get('attributes', {}).get('status') != 'completed':
            return []
        return [self._diagnostic(result_id) for result_id in _result_ids(action)]

    def close(self) -> None:
        """Abort a running wait for an action, e.g. on shutdown."""
        self._wait.set()

    def _border_router_ext_address(self) -> str:
        devices = self._json('GET', '/api/devices').get('data') or []
        for device in devices:
            if isinstance(device, dict) and device.get('type') == 'threadBorderRouter':
                ext_address = (device.get('attributes') or {}).get('extAddress') or device.get('id')
                if isinstance(ext_address, str):
                    return ext_address
        raise OtbrError(f'border router at {self.base_url} lists no threadBorderRouter device')

    def _await_action(self, action_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.diagnostic_timeout + 2 * self.request_timeout
        while True:
            action = _first_item(self._json('GET', f'/api/actions/{action_id}'))
            if action.get('attributes', {}).get('status') in FINAL_ACTION_STATES:
                return action
            if time.monotonic() >= deadline or self._wait.wait(self.poll_interval):
                raise OtbrError(f'action {action_id} did not finish')

    def _diagnostic(self, result_id: str) -> dict[str, Any]:
        item = _first_item(self._json('GET', f'/api/diagnostics/{result_id}'))
        attributes = item.get('attributes')
        return attributes if isinstance(attributes, dict) else {}

    def _json(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        raw = self._request(method, path, accept=JSON_API, body=body)
        try:
            parsed = json.loads(raw)
        except ValueError as ex:
            raise OtbrError(f'{method} {path}: no JSON in the answer') from ex
        if not isinstance(parsed, dict):
            raise OtbrError(f'{method} {path}: unexpected answer {parsed!r}')
        return parsed

    def _request(self, method: str, path: str, accept: str, body: Any = None) -> bytes:
        url = self.base_url + path
        data = json.dumps(body).encode('utf-8') if body is not None else None
        headers = {'Accept': accept}
        if data is not None:
            headers['Content-Type'] = JSON_API
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.request_timeout) as response:
                return response.read()
        except (urllib.error.URLError, OSError, ValueError) as ex:
            raise OtbrError(f"could not reach the border router's REST API at {url}: {ex}") from ex


def _router_neighbors(diagnostics: list[dict[str, Any]]) -> set[str]:
    """RLOC16s ('0xd800') of every router listed as a neighbor in *diagnostics*."""
    return {
        neighbor['rloc16']
        for diagnostic in diagnostics
        for neighbor in diagnostic.get('routerNeighbors') or ()
        if isinstance(neighbor, dict) and isinstance(neighbor.get('rloc16'), str)
    }


def _first_item(document: dict[str, Any]) -> dict[str, Any]:
    """The JSON:API item of *document*: its 'data' object, the first of a 'data' list, or the document itself."""
    data = document.get('data', document)
    if isinstance(data, list):
        data = data[0] if data else {}
    return data if isinstance(data, dict) else {}


def _result_ids(action: dict[str, Any]) -> list[str]:
    """Diagnostics item ids a finished action links to; one id or several joined by commas."""
    result = (action.get('relationships') or {}).get('result') or {}
    data = result.get('data')
    entries = data if isinstance(data, list) else [data]
    ids: list[str] = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get('id'), str):
            ids += [part.strip() for part in entry['id'].split(',') if part.strip()]
    return ids
