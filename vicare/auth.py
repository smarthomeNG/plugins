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
#  Login at the ViCare backend and storage of the tokens.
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

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

IAM_URL = 'https://iam.viessmann-climatesolutions.com/idp/v3'
SCOPE = 'IoT User offline_access'
TIMEOUT = 15
# seconds before the end of its validity at which an access token is renewed
RENEW_MARGIN = 60


class ViCareError(Exception):
    """A request to the ViCare backend failed."""


class LoginRequired(ViCareError):
    """The user has to log in (again) with the web interface."""


class ViCareAuth:
    """
    OAuth2 login with PKCE.

    The tokens are kept in an own file, not in etc/plugin.yaml: they change every hour and must not get into logs,
    backups or repositories of the configuration.
    """

    def __init__(
        self,
        session: requests.Session,
        client_id: str,
        redirect_url: str,
        token_file: Path,
        logger: logging.Logger | logging.LoggerAdapter,
        refresh_token: str = '',
    ) -> None:
        """
        Read the stored tokens.

        :param session: session for the requests
        :param client_id: client id of the user from the Viessmann developer portal
        :param redirect_url: redirect url as configured in the developer portal
        :param token_file: file which keeps the tokens
        :param logger: logger of the plugin
        :param refresh_token: token of former plugin versions, used if there is no token file
        """
        self.auth_url = ''
        self._session = session
        self._client_id = client_id
        self._redirect_url = redirect_url
        self._token_file = token_file
        self._logger = logger
        self._lock = threading.Lock()
        self._code_verifier = ''
        self._access_token = ''
        self._refresh_token = refresh_token
        self._expires_at = 0.0
        self._load()

    @property
    def logged_in(self) -> bool:
        """Return whether there is a token which the backend did not refuse."""
        return bool(self._refresh_token)

    def _load(self) -> None:
        try:
            tokens = json.loads(self._token_file.read_text(encoding='utf-8'))
            self._access_token = tokens['access_token']
            self._refresh_token = tokens['refresh_token']
            self._expires_at = tokens['expires_at']
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            self._logger.error(f'Can not read {self._token_file}: {type(e).__name__}')

    def _save(self) -> None:
        tokens = {
            'access_token': self._access_token,
            'refresh_token': self._refresh_token,
            'expires_at': self._expires_at,
        }
        new_file = self._token_file.with_suffix('.new')
        try:
            self._token_file.parent.mkdir(parents=True, exist_ok=True)
            new_file.unlink(missing_ok=True)
            with open(os.open(new_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as file:
                json.dump(tokens, file)
            new_file.replace(self._token_file)
        except OSError as e:
            self._logger.error(f'Can not save the tokens, a new login is needed after a restart: {e}')

    def create_auth_url(self) -> str:
        """
        Start a login.

        :return: url at which the user logs in
        """
        self._code_verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(self._code_verifier.encode()).digest()
        params = {
            'client_id': self._client_id,
            'redirect_uri': self._redirect_url,
            'response_type': 'code',
            'scope': SCOPE,
            'code_challenge_method': 'S256',
            'code_challenge': base64.urlsafe_b64encode(digest).decode().rstrip('='),
        }
        self.auth_url = f'{IAM_URL}/authorize?{urlencode(params)}'
        return self.auth_url

    def login(self, code: str) -> None:
        """
        Finish a login which was started with create_auth_url().

        :param code: the code or the whole address to which the browser was redirected
        """
        code = code.strip()
        if '://' in code:
            code = parse_qs(urlsplit(code).query).get('code', [''])[0]
        if not code:
            raise ViCareError('no code given')
        if not self._code_verifier:
            raise ViCareError('the login was not started or already finished')
        with self._lock:
            self._request_tokens(
                {
                    'grant_type': 'authorization_code',
                    'redirect_uri': self._redirect_url,
                    'code_verifier': self._code_verifier,
                    'code': code,
                }
            )
        self._code_verifier = ''
        self.auth_url = ''

    def get_access_token(self, refused: str = '') -> str:
        """
        Return a valid access token, a new one if needed.

        :param refused: token which the backend did not accept
        :return: access token
        """
        with self._lock:
            if not self.logged_in:
                raise LoginRequired('login required')
            if self._access_token == refused or time.time() > self._expires_at - RENEW_MARGIN:
                self._request_tokens({'grant_type': 'refresh_token', 'refresh_token': self._refresh_token})
            return self._access_token

    def _request_tokens(self, data: dict[str, str]) -> None:
        try:
            response = self._session.post(
                f'{IAM_URL}/token', data={'client_id': self._client_id, **data}, timeout=TIMEOUT
            )
            answer = response.json()
        except (requests.RequestException, ValueError) as e:
            raise ViCareError(f'no token received: {type(e).__name__}') from e
        if not isinstance(answer, dict):
            answer = {}
        if response.status_code != 200 or 'access_token' not in answer:
            problem = f'{answer.get("error", "unknown error")} (HTTP {response.status_code})'
            if data['grant_type'] == 'refresh_token' and answer.get('error') == 'invalid_grant':
                self._refresh_token = ''
                raise LoginRequired(f'the login is no longer valid: {problem}')
            raise ViCareError(f'no token received: {problem}')
        self._access_token = answer['access_token']
        self._refresh_token = answer.get('refresh_token') or self._refresh_token
        self._expires_at = time.time() + float(answer.get('expires_in', 3600))
        self._save()
