#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2023-     Alexander Schwithal
#  Copyright 2026-     Michael Wenzel               wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Requests to the ViCare backend.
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

import time
from collections import deque
from typing import Any

import requests

from .auth import TIMEOUT, ViCareAuth, ViCareError

API_URL = 'https://api.viessmann-climatesolutions.com'
DAY = 24 * 60 * 60
# number of requests which Viessmann allows per account in 24 hours
REQUESTS_PER_DAY = 1450
# pause after a refused request if the backend does not tell the end of the limit
DEFAULT_PAUSE = 10 * 60


class NotFound(ViCareError):
    """The installation, gateway or feature does not exist (any more) or is not accessible."""


class RateLimited(ViCareError):
    """The backend does not accept requests because there were too many."""


class ViCareApi:
    """Sends requests to the backend and keeps its limits."""

    def __init__(self, session: requests.Session, auth: ViCareAuth) -> None:
        """
        :param session: session for the requests
        :param auth: delivers the access tokens
        """
        self.limited_until = 0.0
        self._session = session
        self._auth = auth
        self._requests: deque[float] = deque()

    @property
    def request_count(self) -> int:
        """Return the number of requests of this plugin in the last 24 hours, since its start."""
        while self._requests and self._requests[0] < time.time() - DAY:
            self._requests.popleft()
        return len(self._requests)

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        """
        Send a request, with a second attempt if the access token is refused.

        :param method: HTTP method
        :param url: path or complete url
        :param kwargs: arguments for requests
        :return: content of the element 'data' of the answer
        """
        if not url.startswith('/') and not url.startswith(f'{API_URL}/'):
            raise ViCareError(f'{url} does not belong to the backend')
        url = url if url.startswith(API_URL) else API_URL + url

        token = self._auth.get_access_token()
        response = self._send(method, url, token, **kwargs)
        if response.status_code == 401:
            response = self._send(method, url, self._auth.get_access_token(refused=token), **kwargs)
        return self._evaluate(response)

    def _send(self, method: str, url: str, token: str, **kwargs: Any) -> requests.Response:
        if time.time() < self.limited_until:
            end = time.strftime('%d.%m.%Y %H:%M', time.localtime(self.limited_until))
            raise RateLimited(f'too many requests, pause until {end}')
        self._requests.append(time.time())
        headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}
        try:
            return self._session.request(method, url, headers=headers, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as e:
            raise ViCareError(f'backend not reachable: {type(e).__name__}') from e

    def _evaluate(self, response: requests.Response) -> Any:
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if not isinstance(answer, dict):
            answer = {}
        if response.ok:
            return answer.get('data')

        details = answer.get('extendedPayload') or {}
        texts = (answer.get('errorType') or answer.get('error'), answer.get('message'), details.get('reason'))
        problem = ', '.join(str(text) for text in (*texts, f'HTTP {response.status_code}') if text)
        if response.status_code == 429:
            # limitReset is a time in milliseconds
            reset = details.get('limitReset')
            self.limited_until = reset / 1000 if reset else time.time() + DEFAULT_PAUSE
            raise RateLimited(problem)
        if response.status_code in (403, 404):
            raise NotFound(problem)
        raise ViCareError(problem)

    def get_installations(self) -> list[dict[str, Any]]:
        """Return the installations of the user with their gateways and devices."""
        params = {'includeGateways': 'true', 'limit': 1000}
        return self.request('GET', '/iot/v2/equipment/installations', params=params) or []

    def get_features(self, installation_id: str, gateway_serial: str) -> list[dict[str, Any]]:
        """
        Return the features of all devices at a gateway with a single request.

        :param installation_id: id of the installation
        :param gateway_serial: serial number of the gateway
        """
        url = f'/iot/v2/features/installations/{installation_id}/gateways/{gateway_serial}/features'
        return self.request('GET', url, params={'includeDevicesFeatures': 'true'}) or []
