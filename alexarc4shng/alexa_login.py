import asyncio
import os
import tempfile
import uuid
from collections.abc import Awaitable
from threading import Lock
from typing import TypeVar

from alexapy import AlexaAPI, AlexaLogin
from yarl import URL

T = TypeVar('T')


class AlexaLoginError(Exception):
    """Report a login failure that can be shown without exposing credentials."""


class AlexaSession:
    """Serialize synchronous calls to a retained, in-memory AlexaPy OAuth session."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._login: AlexaLogin | None = None
        self._directory: tempfile.TemporaryDirectory | None = None
        self._lock = Lock()
        self._closed = False

    def _run(self, request: Awaitable[T], timeout: int) -> T:
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(asyncio.wait_for(request, timeout=timeout))

    def authenticate(self, host: str, username: str, password: str, secret: str) -> dict[str, str]:
        """Log in and return regional cookies, retaining OAuth state until close()."""
        with self._lock:
            if self._closed:
                raise AlexaLoginError('The Alexa OAuth session has been closed.')
            return self._run(self._authenticate(host, username, password, secret), 90)

    async def _authenticate(self, host: str, username: str, password: str, secret: str) -> dict[str, str]:
        domain = host.removeprefix('alexa.')
        device_id = uuid.uuid5(uuid.NAMESPACE_URL, f'{domain}:{username}').hex.upper()
        directory = tempfile.TemporaryDirectory(prefix='shng-alexa-')
        login = None
        retained = False
        try:
            login = AlexaLogin(
                domain,
                username,
                password,
                lambda path: os.path.join(directory.name, os.path.basename(path)),
                otp_secret=secret,
                uuid=device_id,
            )
            result = await self._complete_login(login, host, secret)
            if self._login is not None:
                await self._login.close()
            if self._directory is not None:
                self._directory.cleanup()
            self._login = login
            self._directory = directory
            retained = True
            return result
        finally:
            if not retained:
                try:
                    if login is not None:
                        await login.close()
                finally:
                    directory.cleanup()

    async def _complete_login(self, login: AlexaLogin, host: str, secret: str) -> dict[str, str]:
        status = {}
        mfa_attempted = False
        for _ in range(3):
            await login.login()
            status = login.status or {}
            if status.get('login_successful'):
                break
            if status.get('securitycode_required') and secret and not mfa_attempted:
                mfa_attempted = True
                continue
            if status:
                break
        if not status.get('login_successful'):
            if status.get('captcha_required'):
                raise AlexaLoginError('Amazon requested a CAPTCHA; automatic login cannot continue.')
            if status.get('securitycode_required'):
                raise AlexaLoginError('Amazon requested an MFA code; check the authenticator secret.')
            if status.get('claimspicker_required') or status.get('authselect_required'):
                raise AlexaLoginError('Amazon requested an interactive verification method.')
            if status.get('action_required') or status.get('verificationcode_required'):
                raise AlexaLoginError('Amazon requested interactive account verification.')
            raise AlexaLoginError('Amazon did not accept the login; check the account and verification settings.')
        session = login.session
        if session is None:
            raise AlexaLoginError('AlexaPy did not return an authenticated session.')
        cookies = session.cookie_jar.filter_cookies(URL(f'https://{host}/'))
        result = {name: cookie.value for name, cookie in cookies.items()}
        if not result.get('csrf'):
            raise AlexaLoginError('Amazon did not return an Alexa CSRF cookie.')
        return result

    def get_lists(self) -> list[dict]:
        """Retrieve every list and all its items, rejecting incomplete responses."""
        with self._lock:
            if self._closed or self._login is None:
                raise AlexaLoginError(
                    'No active Alexa OAuth session. Log in through the plugin; cookies alone are insufficient.'
                )
            return self._run(self._get_lists(self._login), 120)

    def get_last_device_serial(self) -> str:
        """Return only the serial of the latest usable voice-command device."""
        with self._lock:
            login = self._login
            if login is None or not self.is_authenticated():
                raise AlexaLoginError(
                    'No active Alexa OAuth session. Log in through the plugin; cookies alone are insufficient.'
                )
            return self._run(self._get_last_device_serial(login), 30)

    async def _get_last_device_serial(self, login: AlexaLogin) -> str:
        if not callable(getattr(AlexaAPI, 'get_customer_history_records', None)) or not callable(
            getattr(AlexaAPI, 'get_last_device_serial', None)
        ):
            raise AlexaLoginError('The installed AlexaPy build does not provide the modern voice-history API.')
        result = await AlexaAPI.get_last_device_serial(login)
        serial = result.get('serialNumber') if isinstance(result, dict) else None
        if not isinstance(serial, str) or not serial.strip():
            raise AlexaLoginError(
                'Amazon did not return a usable recent voice command. Voice history may be empty or unavailable.'
            )
        return serial.strip()

    def is_authenticated(self) -> bool:
        """Return a snapshot of whether this session has an authenticated OAuth login."""
        login = self._login
        if self._closed or login is None:
            return False
        session = login.session
        status = login.status or {}
        return bool(
            session is not None and not session.closed and status.get('login_successful') and login.access_token
        )

    async def _get_lists(self, login: AlexaLogin) -> list[dict]:
        if not callable(getattr(AlexaAPI, 'get_lists', None)) or not callable(
            getattr(AlexaAPI, 'get_list_items', None)
        ):
            raise AlexaLoginError('The installed AlexaPy build does not provide the modern OAuth list API.')
        descriptions = await AlexaAPI.get_lists(login)
        if descriptions is None:
            raise AlexaLoginError(
                'Amazon did not return valid OAuth list data. Check the session and service availability.'
            )
        result = []
        for description in descriptions:
            list_id = description.get('listId')
            if not isinstance(list_id, str) or not list_id:
                raise AlexaLoginError('Amazon returned a list without a valid listId.')
            items = await AlexaAPI.get_list_items(login, list_id)
            if items is None:
                raise AlexaLoginError('Amazon did not return a complete list. Previously displayed data is unchanged.')
            if not all(isinstance(item.get('itemName'), str) for item in items):
                raise AlexaLoginError('Amazon returned a list item without a valid itemName.')
            result.append({'metadata': description, 'items': items})
        return result

    def close(self) -> None:
        """Close the OAuth session and event loop and remove temporary login files."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._login is not None:
                    self._run(self._login.close(), 10)
            finally:
                try:
                    if self._loop is not None:
                        try:
                            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
                            self._loop.run_until_complete(self._loop.shutdown_default_executor())
                        finally:
                            self._loop.close()
                finally:
                    self._login = None
                    if self._directory is not None:
                        self._directory.cleanup()
                        self._directory = None


def authenticate(
    host: str, username: str, password: str, secret: str, session: AlexaSession | None = None
) -> dict[str, str]:
    """Authenticate and return regional cookies; optionally retain the given OAuth session."""
    if session is not None:
        return session.authenticate(host, username, password, secret)
    session = AlexaSession()
    try:
        return session.authenticate(host, username, password, secret)
    finally:
        session.close()
