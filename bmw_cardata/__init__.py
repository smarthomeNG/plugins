"""Receive vehicle telemetry through the BMW CarData streaming API."""

import base64
import hashlib
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt
import requests

from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface


_DEVICE_URL = 'https://customer.bmwgroup.com/gcdm/oauth/device/code'
_TOKEN_URL = 'https://customer.bmwgroup.com/gcdm/oauth/token'
_STREAM_HOST = 'customer.streaming-cardata.bmwgroup.com'
_STREAM_PORT = 9000
_TIMEOUT = 15


class CarDataError(Exception):
    """Report a CarData authentication or streaming error."""


class BmwCarData(SmartPlugin):
    """Expose BMW CarData stream descriptors as read-only items."""

    PLUGIN_VERSION = '1.0.1'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh=None, **kwargs):
        """Read configuration without contacting BMW."""
        super().__init__()
        self._client_id = self.get_parameter_value('client_id')
        self._vin = self.get_parameter_value('vin').strip().upper()
        self._stop_event = threading.Event()
        self._thread = None
        self._mqtt = None
        self._tokens = None
        self._web_lock = threading.Lock()
        self._web_status = {'state': 'stopped', 'verification_uri': '', 'user_code': ''}
        if not self._client_id or not re.fullmatch(r'[A-HJ-NPR-Z0-9]{17}', self._vin):
            self.logger.error('A CarData client ID and a valid 17-character VIN are required')
            self._init_complete = False
            return
        self.init_webinterface(WebInterface)

    def get_web_status(self) -> dict[str, str]:
        """Return a snapshot of the connection and pending authorization state."""
        with self._web_lock:
            return self._web_status.copy()

    def _set_web_status(self, state: str, verification_uri: str = '', user_code: str = '') -> None:
        with self._web_lock:
            if self._stop_event.is_set() and state != 'stopped':
                return
            self._web_status = {'state': state, 'verification_uri': verification_uri, 'user_code': user_code}

    def run(self):
        """Start the background authorization and streaming worker."""
        if self._thread is not None and self._thread.is_alive():
            self.logger.error('BMW CarData worker is already running')
            return
        self.alive = True
        self._stop_event.clear()
        self._set_web_status('starting')
        self._thread = threading.Thread(target=self._worker, name='bmw_cardata')
        self._thread.start()

    def stop(self):
        """Stop the worker and any scheduled jobs."""
        self.alive = False
        self._stop_event.set()
        self._set_web_status('stopped')
        self.scheduler_remove_all()
        if self._thread is not None:
            self._thread.join(timeout=_TIMEOUT + 5)
            if self._thread.is_alive():
                self.logger.error('BMW CarData worker did not stop in time')

    def parse_item(self, item):
        """Register an item for its BMW telemetry descriptor."""
        if self.has_iattr(item.conf, 'bmw_cardata'):
            descriptor = self.get_iattr_value(item.conf, 'bmw_cardata')
            if not isinstance(descriptor, str) or not descriptor.startswith('vehicle.'):
                self.logger.error('Invalid BMW CarData descriptor for item %s', item)
                return
            self.add_item(item, mapping=descriptor)

    def _token_path(self):
        return Path(self.get_sh().get_vardir()) / 'plugin_data' / self.get_shortname() / 'tokens.json'

    def _load_tokens(self):
        path = self._token_path()
        try:
            with path.open(encoding='utf-8') as file:
                data = json.load(file)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise CarDataError(f'Cannot read token file: {error}') from error
        if not isinstance(data, dict) or data.get('client_id') != self._client_id:
            raise CarDataError('Token file does not match the configured client ID')
        if not isinstance(data.get('refresh_token'), str) or not data['refresh_token']:
            raise CarDataError('Token file does not contain a refresh token')
        return data

    def _save_tokens(self, tokens):
        path = self._token_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
                name = file.name
                os.chmod(name, 0o600)
                json.dump({'client_id': self._client_id, 'refresh_token': tokens['refresh_token']}, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, path)
        finally:
            if name is not None and os.path.exists(name):
                os.unlink(name)

    def _post(self, url, data):
        try:
            response = requests.post(url, data=data, timeout=_TIMEOUT, allow_redirects=False)
        except requests.RequestException as error:
            raise CarDataError(f'BMW request failed: {type(error).__name__}') from error
        try:
            body = response.json()
        except ValueError as error:
            raise CarDataError(f'BMW returned invalid JSON (HTTP {response.status_code})') from error
        if not isinstance(body, dict):
            raise CarDataError('BMW returned an invalid response')
        return response.status_code, body

    def _validate_tokens(self, data):
        if not all(isinstance(data.get(key), str) and data[key] for key in ('id_token', 'refresh_token', 'gcid')):
            raise CarDataError('BMW returned incomplete authentication tokens')
        expires = data.get('expires_in')
        if (
            not isinstance(expires, (int, float))
            or isinstance(expires, bool)
            or not math.isfinite(expires)
            or expires <= 60
        ):
            raise CarDataError('BMW returned an invalid token lifetime')
        self._save_tokens(data)
        return data, time.monotonic() + expires - 60

    def _authorize(self):
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode()
        status, response = self._post(
            _DEVICE_URL,
            {
                'client_id': self._client_id,
                'response_type': 'device_code',
                'scope': 'authenticate_user openid cardata:streaming:read',
                'code_challenge': challenge,
                'code_challenge_method': 'S256',
            },
        )
        if status != 200:
            raise CarDataError(f'BMW device authorization failed (HTTP {status})')
        try:
            uri = response['verification_uri']
            user_code = response['user_code']
            device_code = response['device_code']
            interval = max(1, int(response.get('interval', 5)))
            deadline = time.monotonic() + int(response['expires_in'])
        except (KeyError, TypeError, ValueError) as error:
            raise CarDataError('BMW returned an invalid device authorization response') from error
        if not all(isinstance(value, str) and value for value in (uri, user_code, device_code)):
            raise CarDataError('BMW returned an invalid device authorization response')
        try:
            parsed_uri = urlsplit(uri)
            host = parsed_uri.hostname or ''
            if (
                parsed_uri.scheme != 'https'
                or parsed_uri.username is not None
                or parsed_uri.password is not None
                or parsed_uri.port not in (None, 443)
                or not any(host == domain or host.endswith('.' + domain) for domain in ('bmwgroup.com', 'bmw.com'))
            ):
                raise CarDataError('BMW returned an invalid authorization URL')
        except ValueError as error:
            raise CarDataError('BMW returned an invalid authorization URL') from error
        self.logger.warning('Authorize BMW CarData at %s using code %s', uri, user_code)
        self._set_web_status('authorization_pending', uri, user_code)
        try:
            while time.monotonic() < deadline and not self._stop_event.wait(interval):
                status, response = self._post(
                    _TOKEN_URL,
                    {
                        'client_id': self._client_id,
                        'grant_type': 'urn:ietf:params:oauth:grant-type:device_code',
                        'device_code': device_code,
                        'code_verifier': verifier,
                    },
                )
                if status == 200:
                    return self._validate_tokens(response)
                if response.get('error') == 'authorization_pending':
                    continue
                if response.get('error') == 'slow_down':
                    interval += 5
                    continue
                raise CarDataError(f'BMW device authorization failed (HTTP {status})')
            raise CarDataError('BMW device authorization stopped or expired')
        finally:
            self._set_web_status('starting')

    def _refresh(self, refresh_token):
        status, response = self._post(
            _TOKEN_URL, {'client_id': self._client_id, 'grant_type': 'refresh_token', 'refresh_token': refresh_token}
        )
        if status != 200:
            if response.get('error') == 'invalid_grant':
                self.logger.warning('BMW authorization expired; a new device authorization is required')
                return self._authorize()
            raise CarDataError(f'BMW token refresh failed (HTTP {status})')
        return self._validate_tokens(response)

    def _on_connect(self, client, userdata, flags, result_code):
        if result_code != 0:
            self.logger.error('BMW MQTT connection refused: %s', result_code)
            client.disconnect()
            return
        client.on_subscribe = self._on_subscribe
        result, _ = client.subscribe(f'{self._tokens["gcid"]}/{self._vin}')
        if result != mqtt.MQTT_ERR_SUCCESS:
            self.logger.error('BMW MQTT subscription failed: %s', result)
            client.disconnect()

    def _on_subscribe(self, client, userdata, mid, granted_qos):
        if not granted_qos or 0x80 in granted_qos:
            self.logger.error('BMW MQTT subscription refused: %s', granted_qos)
            client.disconnect()
            return
        self.logger.info('Connected to BMW CarData stream')
        self._set_web_status('connected')

    def _on_message(self, client, userdata, message):
        if not self.alive:
            return
        try:
            payload = json.loads(message.payload)
        except (ValueError, UnicodeDecodeError):
            self.logger.warning('BMW CarData sent invalid JSON')
            return
        if (
            not isinstance(payload, dict)
            or payload.get('vin') != self._vin
            or not isinstance(payload.get('data'), dict)
        ):
            self.logger.warning('BMW CarData sent an invalid vehicle message')
            return
        for descriptor, entry in payload['data'].items():
            if not isinstance(entry, dict) or 'value' not in entry:
                self.logger.warning('BMW CarData sent an invalid descriptor value for %s', descriptor)
                continue
            if entry['value'] is None:
                continue
            for item in self.get_items_for_mapping(descriptor):
                item(entry['value'], self.get_fullname())

    def _stream(self, tokens, refresh_at):
        self._tokens = tokens
        client = mqtt.Client(protocol=mqtt.MQTTv311)
        self._mqtt = client
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.username_pw_set(tokens['gcid'], tokens['id_token'])
        client.tls_set()
        try:
            # BMW may close an idle connection after 60 seconds.
            client.connect(_STREAM_HOST, _STREAM_PORT, keepalive=30)
            while not self._stop_event.is_set() and time.monotonic() < refresh_at:
                result = client.loop(timeout=1)
                if result != mqtt.MQTT_ERR_SUCCESS:
                    raise CarDataError(f'BMW MQTT connection lost (code {result})')
        finally:
            client.disconnect()
            self._mqtt = None

    def _worker(self):
        try:
            saved = self._load_tokens()
        except CarDataError as error:
            self.logger.error('%s', error)
            self._set_web_status('error')
            return
        tokens = None
        refresh_at = 0
        while not self._stop_event.is_set():
            try:
                if tokens is None or time.monotonic() >= refresh_at:
                    self._set_web_status('starting')
                    tokens, refresh_at = self._refresh(saved['refresh_token']) if saved else self._authorize()
                    saved = tokens
                if self._stop_event.is_set():
                    break
                self._set_web_status('connecting')
                self._stream(tokens, refresh_at)
            except (CarDataError, OSError, requests.RequestException) as error:
                if not self._stop_event.is_set():
                    self.logger.error('BMW CarData: %s', error)
                    self._set_web_status('retrying')
                    self._stop_event.wait(60)
