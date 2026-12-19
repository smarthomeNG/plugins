import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from pathlib import Path
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from wsgiref.util import setup_testing_defaults

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

import pytest
from jinja2 import Environment, FileSystemLoader

import plugins.alexarc4shng as alexarc4shng
import plugins.alexarc4shng.alexa_login as alexa_login
from plugins.alexarc4shng import AlexaRc4shNG, WebInterface
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestAlexaRc4shNGContract(YamlPluginContractTest):
    PLUGIN_CLASS = AlexaRc4shNG
    PLUGIN_INIT_PARAMS = {'alexa_credentials': '', 'item_2_enable_alexa_rc': ''}


def test_saving_mfa_secret_updates_running_plugin(tmp_path):
    config_directory = tmp_path / 'etc'
    config_directory.mkdir()
    (config_directory / 'plugin.yaml').write_text(
        'alexarc4shng:\n    alexa_credentials: old\n    mfa_secret: old\n', encoding='utf-8'
    )
    plugin = SimpleNamespace(
        sh=SimpleNamespace(get_basedir=lambda: tmp_path.as_posix()), credentials='', mfa_Secret='old'
    )
    webif = object.__new__(WebInterface)
    webif.plugin = plugin

    result = webif.store_credentials_html(
        pwd='test-password', user='test@example.com', store_2_config=True, mfa='NEWSECRET'
    )

    assert 'stored new config to filesystem' in json.loads(result)
    assert plugin.mfa_Secret == 'NEWSECRET'
    assert 'mfa_secret: NEWSECRET' in (config_directory / 'plugin.yaml').read_text(encoding='utf-8')


def test_mfa_login_step_reports_failed_authentication():
    plugin = SimpleNamespace(
        login_state=False, _login_with_alexapy=Mock(return_value=['HTTP : 404 - Step 2 - login blank to get referer'])
    )
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    request = json.dumps({'Key': 'Step6', 'data': {'command': 'login'}})

    result = json.loads(webif.handle_mfa_html(data=request))

    assert result['Status'] == 'ERROR'
    assert 'HTTP : 404' in result['data']['Message']


def test_alexapy_mfa_challenge_is_continued(monkeypatch):
    instances = []

    class Login:
        def __init__(self, _domain, _username, _password, _outputpath, *, otp_secret, uuid):
            self.secret = otp_secret
            self.status = {}
            self.calls = 0
            self.closed = False
            self.session = SimpleNamespace(
                cookie_jar=SimpleNamespace(filter_cookies=lambda _url: {'csrf': SimpleNamespace(value='csrf-value')})
            )
            instances.append(self)

        async def login(self):
            self.calls += 1
            self.status = {'securitycode_required': True} if self.calls == 1 else {'login_successful': True}

        async def close(self):
            self.closed = True

    monkeypatch.setattr(alexa_login, 'AlexaLogin', Login)

    cookies = alexa_login.authenticate('alexa.amazon.de', 'test@example.com', 'password', 'TESTSECRET')

    assert cookies == {'csrf': 'csrf-value'}
    assert instances[0].secret == 'TESTSECRET'
    assert instances[0].calls == 2
    assert instances[0].closed


def test_alexapy_failed_login_preserves_existing_cookie(tmp_path, monkeypatch):
    plugin = object.__new__(AlexaRc4shNG)
    plugin._login_lock = RLock()
    plugin._credentials_lock = RLock()
    plugin.credentials = 'test@example.com:test-password'
    plugin.host = 'alexa.amazon.de'
    plugin.mfa_Secret = 'TESTSECRET'
    plugin.cookie = {'session': 'existing'}
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.login_state = True
    plugin.logger = Mock()
    plugin.check_login_state = Mock(return_value=False)
    (tmp_path / 'cookies.txt').write_text('existing cookie', encoding='utf-8')

    def fail_login(*_args):
        raise alexa_login.AlexaLoginError('Amazon requested a CAPTCHA.')

    monkeypatch.setattr(alexarc4shng, 'authenticate', fail_login)

    result = plugin._login_with_alexapy()

    assert plugin.login_state is False
    assert plugin.cookie == {'session': 'existing'}
    assert (tmp_path / 'cookies.txt').read_text(encoding='utf-8') == 'existing cookie'
    assert 'CAPTCHA' in result[0]


def test_failed_login_keeps_devices_accessible_with_valid_existing_session(tmp_path, monkeypatch):
    plugin = object.__new__(AlexaRc4shNG)
    plugin._login_lock = RLock()
    plugin._credentials_lock = RLock()
    plugin.credentials = 'test@example.com:password'
    plugin.host = 'alexa.amazon.de'
    plugin.mfa_Secret = 'TESTSECRET'
    plugin.cookie = {'session': 'existing'}
    plugin.csrf = 'existing-csrf'
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.login_state = True
    plugin.logger = Mock()
    plugin.check_login_state = Mock(return_value=True)
    device = SimpleNamespace(
        id='Living room',
        serialNumber='test-serial',
        family='ECHO',
        deviceType='test-type',
        deviceOwnerCustomerId='test-owner',
    )
    plugin.get_devices_by_request = Mock(return_value=SimpleNamespace(devices={'Living room': device}))
    monkeypatch.setattr(
        alexarc4shng, 'authenticate', Mock(side_effect=alexa_login.AlexaLoginError('Amazon rejected the retry.'))
    )

    result = plugin._login_with_alexapy()
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    devices = webif.get_device_list()

    assert result == ['Amazon rejected the retry.']
    assert plugin.login_state is True
    assert plugin.cookie == {'session': 'existing'}
    assert plugin.csrf == 'existing-csrf'
    plugin.check_login_state.assert_called_once_with()
    assert devices[0]['name'] == 'Living room'


def test_alexapy_success_saves_validated_session(tmp_path, monkeypatch):
    plugin = object.__new__(AlexaRc4shNG)
    plugin._login_lock = RLock()
    plugin._credentials_lock = RLock()
    plugin.credentials = 'test@example.com:test:password'
    plugin.host = 'alexa.amazon.de'
    plugin.mfa_Secret = 'TESTSECRET'
    plugin.cookie = {'session': 'existing'}
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.update_file = str(tmp_path / 'lastlogin.txt')
    plugin.csrf = 'old'
    plugin.login_state = False
    plugin.logger = Mock()
    plugin.check_login_state = Mock(return_value=True)
    plugin._check_cookie_login_state = Mock(return_value=True)
    authenticate = Mock(return_value={'csrf': 'new-csrf', 'session': 'new-session'})
    monkeypatch.setattr(alexarc4shng, 'authenticate', authenticate)

    result = plugin._login_with_alexapy()

    authenticate.assert_called_once_with(
        'alexa.amazon.de', 'test@example.com', 'test:password', 'TESTSECRET', plugin._alexa_session
    )
    assert result == ['login state : True']
    assert plugin.login_state is True
    assert plugin.csrf == 'new-csrf'
    assert plugin.parse_cookie_file(plugin.cookiefile) == 'new-csrf'
    assert plugin.cookie['session'] == 'new-session'


def test_alexapy_rejected_session_does_not_replace_cookie_file(tmp_path, monkeypatch):
    plugin = object.__new__(AlexaRc4shNG)
    plugin._login_lock = RLock()
    plugin._credentials_lock = RLock()
    plugin.credentials = 'test@example.com:password'
    plugin.host = 'alexa.amazon.de'
    plugin.mfa_Secret = 'TESTSECRET'
    plugin.cookie = {'session': 'existing'}
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.login_state = False
    plugin.check_login_state = Mock(return_value=False)
    plugin._check_cookie_login_state = Mock(return_value=False)
    (tmp_path / 'cookies.txt').write_text('existing cookie', encoding='utf-8')
    monkeypatch.setattr(alexarc4shng, 'authenticate', Mock(return_value={'csrf': 'new'}))

    result = plugin._login_with_alexapy()

    assert plugin.login_state is False
    assert plugin.cookie == {'session': 'existing'}
    assert (tmp_path / 'cookies.txt').read_text(encoding='utf-8') == 'existing cookie'
    assert 'did not validate' in result[0]


def test_auto_login_stops_on_failed_signin_without_overwriting_cookie(tmp_path):
    plugin = object.__new__(AlexaRc4shNG)
    plugin._credentials_lock = RLock()
    plugin.credentials = 'test@example.com:test-password'
    plugin.host = 'alexa.amazon.de'
    plugin.cookie = {'session': 'existing'}
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.update_file = str(tmp_path / 'lastlogin.txt')
    plugin.csrf = 'existing-csrf'
    plugin.login_state = True
    plugin.mfa_Secret = 'A' * 52
    plugin.ImportPyOTPError = False
    plugin.logger = Mock()
    plugin.shtime = SimpleNamespace(now=datetime.now)
    plugin._insert_protocoll_entry = Mock()
    plugin.parse_response_cookie_2_txt = Mock(side_effect=lambda _cookie, text: text)
    plugin.parse_response_cookie = Mock(return_value={})
    plugin.collect_postdata = Mock(return_value={})
    plugin.send_get_request = Mock(
        return_value=(200, {}, {'session-id': 'test-session'}, '', 'https://alexa.amazon.de/spa/index.html')
    )
    plugin.send_post_request = Mock(return_value=(404, {}, {}, 'not found'))

    result = plugin.auto_login_by_request()

    assert plugin.login_state is False
    assert plugin.cookie == {'session': 'existing'}
    assert plugin.send_post_request.call_count == 1
    assert not (tmp_path / 'cookies.txt').exists()
    assert not (tmp_path / 'lastlogin.txt').exists()
    assert result[-1].startswith('HTTP : 404')


def test_successful_mfa_login_does_not_log_otp(tmp_path, monkeypatch):
    class FakeTotp:
        def now(self):
            return '654321'

    monkeypatch.setattr(alexarc4shng, 'pyotp', SimpleNamespace(TOTP=lambda _secret: FakeTotp()), raising=False)
    plugin = object.__new__(AlexaRc4shNG)
    plugin._credentials_lock = RLock()
    plugin.credentials = 'test@example.com:test-password'
    plugin.host = 'alexa.amazon.de'
    plugin.cookie = {}
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.update_file = str(tmp_path / 'lastlogin.txt')
    plugin.csrf = 'old-csrf'
    plugin.login_state = False
    plugin.mfa_Secret = 'A' * 52
    plugin.ImportPyOTPError = False
    plugin.logger = Mock()
    plugin.shtime = SimpleNamespace(now=datetime.now)
    plugin.get_fullname = Mock(return_value='alexarc4shng')
    plugin._insert_protocoll_entry = Mock()
    plugin.parse_response_cookie_2_txt = Mock(return_value='cookie-line\n')
    plugin.parse_response_cookie = Mock(return_value={'csrf': 'test-csrf'})
    plugin.collect_postdata = Mock(return_value={'hidden': 'value'})
    plugin.send_get_request = Mock(
        side_effect=[
            (200, {}, {'session-id': 'test-session'}, '', 'https://alexa.amazon.de/spa/index.html'),
            (200, {}, {}, '', 'https://alexa.amazon.de/templates/oobe/d-device-pick.handlebars'),
        ]
    )
    plugin.send_post_request = Mock(return_value=(200, {}, {}, ''))
    plugin.check_login_state = Mock(return_value=True)
    plugin._check_cookie_login_state = Mock(return_value=True)

    result = plugin.auto_login_by_request()

    logged_entries = [call.args[0] for call in plugin._insert_protocoll_entry.call_args_list]
    assert plugin.login_state is True
    assert '654321' not in '\n'.join(result + logged_entries)
    assert (tmp_path / 'cookies.txt').is_file()
    assert (tmp_path / 'lastlogin.txt').is_file()


@pytest.mark.skipif(not hasattr(alexa_login.AlexaAPI, 'get_lists'), reason='AlexaPy build lacks modern list support')
def test_oauth_lists_reuse_login_and_fetch_all_pages(oauth_session, monkeypatch):
    session, instances = oauth_session
    metadata = {'listId': 'shopping', 'listName': 'Shopping & more', 'version': 3}
    first = {'itemId': 'one', 'itemName': 'milk', 'itemStatus': 'ACTIVE'}
    second = {'itemId': 'two', 'itemName': 'tea', 'itemStatus': 'COMPLETE'}

    def response(payload):
        return SimpleNamespace(status=200, json=AsyncMock(return_value=payload), url='https://example.invalid/')

    transport = AsyncMock(
        side_effect=[
            response({'listInfoList': [metadata]}),
            response({'itemInfoList': [first], 'nextToken': 'page-2'}),
            response({'itemInfoList': [second]}),
        ]
        * 2
    )
    monkeypatch.setattr(alexa_login.AlexaAPI, '_lists_request', transport)

    expected = [{'metadata': metadata, 'items': [first, second]}]
    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(session.get_lists).result() == expected
    assert session.get_lists() == expected
    assert len(instances) == 1
    assert instances[0].calls == 1
    assert not instances[0].closed
    assert transport.call_args_list[2].kwargs['data']('amazon.de')['nextToken'] == 'page-2'
    session.close()
    assert instances[0].closed
    with pytest.raises(alexa_login.AlexaLoginError, match='No active'):
        session.get_lists()


def test_oauth_missing_list_api_is_explicit(oauth_session, monkeypatch):
    session, _instances = oauth_session
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_lists', None, raising=False)
    with pytest.raises(alexa_login.AlexaLoginError, match='installed AlexaPy build'):
        session.get_lists()


@pytest.mark.parametrize('invalid_items', [None, [{'itemId': 'bad', 'itemName': None}]])
def test_oauth_incomplete_or_invalid_items_are_not_returned(oauth_session, monkeypatch, invalid_items):
    session, _instances = oauth_session
    monkeypatch.setattr(
        alexa_login.AlexaAPI, 'get_lists', AsyncMock(return_value=[{'listId': 'shopping'}]), raising=False
    )
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_list_items', AsyncMock(return_value=invalid_items), raising=False)
    with pytest.raises(alexa_login.AlexaLoginError):
        session.get_lists()


def test_oauth_failed_login_refresh_preserves_session(oauth_session, monkeypatch):
    session, instances = oauth_session
    original_login = alexa_login.AlexaLogin

    def rejected_login(*args, **kwargs):
        login = original_login(*args, **kwargs)

        async def reject(cookies: dict[str, str] | None = None, data: dict[str, str | None] | None = None) -> None:
            login.status = {'captcha_required': True}

        login.login = reject
        return login

    monkeypatch.setattr(alexa_login, 'AlexaLogin', rejected_login)
    with pytest.raises(alexa_login.AlexaLoginError, match='CAPTCHA'):
        session.authenticate('alexa.amazon.de', 'test@example.com', 'password', '')
    assert not instances[0].closed
    assert instances[1].closed
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_lists', AsyncMock(return_value=[]), raising=False)
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_list_items', AsyncMock(), raising=False)
    assert session.get_lists() == []
    assert instances[0].calls == 1


def test_lists_endpoint_returns_safe_error_without_logging_in():
    plugin = object.__new__(AlexaRc4shNG)
    plugin.login_state = True
    plugin.logger = Mock()
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    result = json.loads(webif.get_lists_html())
    assert result['success'] is False
    assert 'No active Alexa OAuth session' in result['error']
    plugin.logger.error.assert_called_once()


def test_lists_endpoint_returns_oauth_data(oauth_session, monkeypatch):
    session, _instances = oauth_session
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_lists', AsyncMock(return_value=[]), raising=False)
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_list_items', AsyncMock(), raising=False)
    plugin = object.__new__(AlexaRc4shNG)
    plugin.login_state = True
    plugin._alexa_session = session
    plugin.logger = Mock()
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    assert json.loads(webif.get_lists_html()) == {'success': True, 'lists': []}


@pytest.mark.parametrize('action', ['stop', 'log_off'])
def test_stop_and_logout_close_oauth_session(oauth_session, monkeypatch, action):
    session, instances = oauth_session
    plugin = object.__new__(AlexaRc4shNG)
    plugin._login_lock = RLock()
    plugin._credentials_lock = RLock()
    plugin.csrf = 'N/A'
    plugin._alexa_session = session
    plugin.logger = Mock()
    plugin.scheduler_remove = Mock()
    plugin.host = 'alexa.amazon.de'
    plugin.cookie = {'session': 'dummy'}
    monkeypatch.setattr(
        alexarc4shng.requests.Session, 'get', lambda _session, _url, **_kwargs: SimpleNamespace(status_code=200)
    )
    plugin._insert_protocoll_entry = Mock()
    monkeypatch.setattr(plugin, 'shtime', SimpleNamespace(now=datetime.now))
    getattr(plugin, action)()
    assert instances[0].closed
    with pytest.raises(alexa_login.AlexaLoginError, match='No active'):
        session.get_lists()


@pytest.mark.parametrize('authenticated', [False, True])
def test_lists_endpoint_encodes_json_for_cherrypy(oauth_session, monkeypatch, authenticated):
    session, _instances = oauth_session
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_lists', AsyncMock(return_value=[]), raising=False)
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_list_items', AsyncMock(), raising=False)
    plugin = object.__new__(AlexaRc4shNG)
    plugin.login_state = authenticated
    plugin._alexa_session = session if authenticated else None
    plugin.logger = Mock()
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    app = alexarc4shng.cherrypy.Application(webif, config={'/': {'tools.encode.on': True}})
    environ = {}
    setup_testing_defaults(environ)
    environ.update(PATH_INFO='/get_lists_html', **{'wsgi.input': BytesIO()})
    responses = []
    body = b''.join(app(environ, lambda status, headers: responses.append((status, dict(headers)))))

    assert responses[0][0] == '200 OK'
    assert responses[0][1]['Content-Type'].startswith('application/json')
    assert responses[0][1]['Cache-Control'] == 'no-store'
    assert json.loads(body)['success'] is authenticated


@pytest.mark.parametrize('outcome', ['success', 'http-error', 'timeout', 'exception'])
def test_logout_always_closes_local_session(startup_plugin, oauth_session, monkeypatch, outcome):
    plugin = startup_plugin
    session, instances = oauth_session
    plugin._alexa_session = session
    plugin.login_state = True
    requests = []

    def remote(request, url, **kwargs):
        requests.append((dict(request.cookies), kwargs))
        if outcome == 'timeout':
            raise alexarc4shng.requests.Timeout('Synthetic logout timeout.')
        if outcome == 'exception':
            raise RuntimeError('Synthetic logout failure.')
        return SimpleNamespace(
            status_code=200 if outcome == 'success' else 503, headers={}, cookies={}, content=b'', url=url
        )

    monkeypatch.setattr(alexarc4shng.requests.Session, 'get', remote)
    if outcome in ('timeout', 'exception'):
        error = alexarc4shng.requests.Timeout if outcome == 'timeout' else RuntimeError
        with pytest.raises(error, match='Synthetic logout'):
            plugin.log_off()
    else:
        result = plugin.log_off()
        assert result == (
            'HTTP - 200 successfully logged off' if outcome == 'success' else 'HTTP - 503 Error while logging off'
        )

    assert instances[0].closed
    assert plugin._alexa_session is None
    assert plugin.login_state is False
    assert requests[0][0] == {'csrf': 'existing-csrf'}
    assert requests[0][1]['timeout'] == 30


def test_logout_serializes_remote_request_and_cleanup_with_login(startup_plugin, oauth_session, monkeypatch):
    plugin = startup_plugin
    session, instances = oauth_session
    plugin._alexa_session = session
    plugin.login_state = True
    remote_started = Event()
    release_remote = Event()
    login_requested = Event()
    login_entered = Event()
    original_session = alexarc4shng.AlexaSession

    def remote(request, url, **_kwargs):
        assert dict(request.cookies) == {'csrf': 'existing-csrf'}
        remote_started.set()
        assert release_remote.wait(5)
        return SimpleNamespace(status_code=200, headers={}, cookies={}, content=b'', url=url)

    def candidate():
        login_entered.set()
        return original_session()

    def login():
        login_requested.set()
        return plugin._login_with_alexapy()

    monkeypatch.setattr(alexarc4shng.requests.Session, 'get', remote)
    monkeypatch.setattr(alexarc4shng, 'AlexaSession', candidate)
    with ThreadPoolExecutor(max_workers=2) as executor:
        logout = executor.submit(plugin.log_off)
        try:
            assert remote_started.wait(5)
            refresh = executor.submit(login)
            assert login_requested.wait(5)
            overlapped = login_entered.wait(0.3)
            if overlapped:
                assert refresh.result(timeout=5) == ['login state : True']
        finally:
            release_remote.set()
        assert logout.result(timeout=5) == 'HTTP - 200 successfully logged off'
        assert refresh.result(timeout=5) == ['login state : True']

    assert not overlapped, 'Login started while the remote logout transaction was still running.'
    assert instances[0].closed
    assert not instances[-1].closed
    assert plugin._alexa_session is not None
    assert plugin.login_state is True


@pytest.mark.parametrize(
    'logged_in, oauth_available, secret, import_error, expected',
    [
        (True, True, 'DUMMY-MFA-SECRET', False, 'Already logged in with AlexaPy (OAuth).'),
        (True, False, 'DUMMY-MFA-SECRET', False, 'Already logged in with cookies.'),
        (False, False, '', False, 'Not logged in.'),
        (False, False, '   ', True, 'Not logged in.'),
    ],
)
def test_mfa_page_shows_real_session_and_configuration_status(
    oauth_session, monkeypatch, tmp_path, logged_in, oauth_available, secret, import_error, expected
):
    session, _instances = oauth_session
    root = Path(__file__).resolve().parents[3]
    plugin = SimpleNamespace(
        login_state=logged_in,
        _alexa_session=session if oauth_available else None,
        mfa_Secret=secret,
        ImportPyOTPError=import_error,
        rotating_log=[],
        last_update_time='',
        next_update_time='',
        cookiefile='',
        csrf='dummy-csrf',
        sh=SimpleNamespace(get_basedir=lambda: str(tmp_path)),
        get_shortname=lambda: 'alexarc4shng',
        get_fullname=lambda: 'alexarc4shng',
        get_instance_name=lambda: '',
        get_version=lambda: '2.0.0',
        get_info=lambda: '',
        _plgtype='web',
        alive=True,
    )
    webif = object.__new__(WebInterface)
    monkeypatch.setattr(webif, 'plugin', plugin, raising=False)
    webif.tplenv = Environment(
        loader=FileSystemLoader(
            [
                str(root / 'plugins' / 'alexarc4shng' / 'webif' / 'templates'),
                str(root / 'modules' / 'http' / 'webif' / 'gtemplates'),
            ]
        ),
        autoescape=True,
    )
    webif.tplenv.globals.update(_=lambda text: text, isfile=lambda path: False)
    webif.get_device_list = Mock(return_value=[])

    html = webif.index()
    banner = html.split('id="mfaLoginStatus"', 1)[1].split('</div>', 1)[0]
    assert expected in banner
    if secret.strip():
        assert 'An MFA authenticator secret is configured.' in banner
    else:
        assert 'No MFA secret is configured.' in banner
    assert 'DUMMY-MFA-SECRET' not in html
    assert 'dummy-oauth-token' not in html
    show_login = not (logged_in and oauth_available)
    assert ('id="mfaLoginButton"' in html) is show_login
    assert ('id="mfaLoginResult"' in html) is show_login
    tab = html.split('id="tab_2"', 1)[1].split('</li>', 1)[0]
    assert ('fa-exclamation-triangle' if import_error else 'fa-key') in tab
    assert 'fa-check-circle' not in tab


@pytest.fixture
def startup_plugin(tmp_path, monkeypatch):
    plugin = object.__new__(AlexaRc4shNG)
    plugin._login_lock = RLock()
    plugin._credentials_lock = RLock()
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.update_file = str(tmp_path / 'lastlogin.txt')
    Path(plugin.cookiefile).write_text('existing cookie', encoding='utf-8')
    Path(plugin.update_file).write_text(str(alexarc4shng.time.time()), encoding='utf-8')
    plugin.host = 'alexa.amazon.de'
    plugin.credentials = 'test@example.com:password'
    plugin.cookie = {'csrf': 'existing-csrf'}
    plugin.csrf = 'existing-csrf'
    plugin.login_state = False
    plugin._alexa_session = None
    plugin.mfa_Secret = ''
    plugin.LoginUpdateCycle = 3600
    plugin.ImportPyOTPError = False
    plugin.rotating_log = []
    plugin.logger = Mock()
    plugin.get_fullname = Mock(return_value='alexarc4shng')
    plugin.parse_cookie_file = Mock(return_value='existing-csrf')
    plugin.check_login_state = Mock(return_value=True)
    plugin._check_cookie_login_state = Mock(return_value=True)
    plugin.get_devices_by_request = Mock(return_value=SimpleNamespace(devices={}))
    plugin.scheduler_add = Mock()
    monkeypatch.setattr(plugin, 'shtime', SimpleNamespace(now=datetime.now))
    try:
        yield plugin
    finally:
        plugin._close_alexa_session()


@pytest.mark.parametrize('outcome', ['success', 'validation-rejected', 'persistence-rejected'])
def test_manual_cookie_import_keeps_candidates_private(startup_plugin, tmp_path, monkeypatch, outcome):
    plugin = startup_plugin
    plugin.cookie = {'csrf': 'existing-csrf', 'session': 'old'}
    plugin.csrf = 'existing-csrf'
    old = dict(plugin.cookie)
    candidate = {'csrf': 'candidate-csrf', 'session': 'candidate'}
    cookie_text = '\n'.join(f'.amazon.de\tTRUE\t/\tTRUE\t0\t{name}\t{value}' for name, value in candidate.items())
    Path(plugin.cookiefile).write_text('old cookie file', encoding='utf-8')
    original_open = open

    def cookie_open(path, *args, **kwargs):
        if str(path) == '/tmp/cookie.txt':
            path = tmp_path / 'candidate.txt'
        elif str(path) == plugin.cookiefile and args and args[0] == 'w':
            assert plugin.cookie == old
            assert plugin.csrf == 'existing-csrf'
            if outcome == 'persistence-rejected':
                raise OSError('Synthetic persistence failure.')
        return original_open(path, *args, **kwargs)

    def bootstrap(_url, **_kwargs):
        headers, cookies = plugin._get_request_credentials()
        assert cookies == old
        assert headers['csrf'] == 'existing-csrf'
        assert transport.cookies == candidate
        return SimpleNamespace(
            status_code=200,
            headers={},
            content=json.dumps({'authentication': {'authenticated': outcome != 'validation-rejected'}}).encode(),
        )

    transport = SimpleNamespace(cookies={}, get=bootstrap, close=Mock())
    monkeypatch.setattr(alexarc4shng, 'open', cookie_open, raising=False)
    monkeypatch.setattr(alexarc4shng.requests, 'Session', lambda: transport)
    monkeypatch.setattr(plugin, '_check_cookie_login_state', AlexaRc4shNG._check_cookie_login_state.__get__(plugin))
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    webif.set_cookie_pic = Mock()

    if outcome == 'persistence-rejected':
        with pytest.raises(OSError, match='Synthetic persistence failure'):
            webif.storecookie_html(cookie_text)
    else:
        result = json.loads(webif.storecookie_html(cookie_text))
        assert result['data']['Result'] is (outcome == 'success')

    transport.close.assert_called_once_with()
    headers, cookies = plugin._get_request_credentials()
    assert cookies == (candidate if outcome == 'success' else old)
    assert headers['csrf'] == cookies['csrf']
    if outcome == 'success':
        assert 'candidate-csrf' in Path(plugin.cookiefile).read_text(encoding='utf-8')
    else:
        assert Path(plugin.cookiefile).read_text(encoding='utf-8') == 'old cookie file'


@pytest.mark.parametrize('credentials', ['test@example.com:password', '', ':password', 'test@example.com:'])
def test_startup_logs_in_once_despite_fresh_cookies_and_timestamp(startup_plugin, oauth_session, credentials):
    plugin = startup_plugin
    _session, instances = oauth_session
    before = len(instances)
    plugin.credentials = credentials
    plugin.run()
    expected_login = credentials == 'test@example.com:password'
    assert len(instances) == before + int(expected_login)
    if expected_login:
        assert instances[-1].calls == 1
        assert plugin._alexa_session.is_authenticated()
        assert 'dummy-csrf' in Path(plugin.cookiefile).read_text(encoding='utf-8')
    assert plugin.login_state is True
    assert plugin.alive is True
    plugin.get_devices_by_request.assert_called_once()


def test_startup_login_failure_retains_cookie_session_and_reports_oauth_failure(startup_plugin, monkeypatch):
    plugin = startup_plugin
    login = Mock(side_effect=alexa_login.AlexaLoginError('Amazon requested a CAPTCHA.'))
    monkeypatch.setattr(alexarc4shng, 'authenticate', login)
    plugin.run()
    login.assert_called_once()
    assert plugin.login_state is True
    assert Path(plugin.cookiefile).read_text(encoding='utf-8') == 'existing cookie'
    plugin.logger.warning.assert_any_call('Could not refresh Alexa OAuth login')


def test_scheduled_check_keeps_current_oauth_session(startup_plugin, oauth_session):
    plugin = startup_plugin
    session, instances = oauth_session
    plugin._alexa_session = session
    plugin.login_state = True
    before = len(instances)
    plugin.check_refresh_login()
    assert len(instances) == before
    assert instances[-1].calls == 1


@pytest.mark.parametrize('outcome', ['validation-rejected', 'validation-error', 'persistence-failed', 'success'])
def test_login_stages_oauth_session_until_cookie_commit(startup_plugin, oauth_session, monkeypatch, outcome):
    plugin = startup_plugin
    previous_session, instances = oauth_session
    previous_login = instances[0]
    previous_directory = previous_session._directory
    assert previous_directory is not None
    previous_path = Path(previous_directory.name)
    plugin._alexa_session = previous_session
    plugin.cookie = {'csrf': 'dummy-csrf'}
    plugin.csrf = 'dummy-csrf'
    plugin.login_state = True
    previous_cookie = plugin.cookie
    previous_file = Path(plugin.cookiefile).read_text(encoding='utf-8')
    original_login = alexa_login.AlexaLogin
    original_replace = os.replace
    snapshots = []
    candidate_paths = []

    def login_factory(*args, **kwargs):
        login = original_login(*args, **kwargs)
        candidate_paths.append(Path(args[3]('cookies')).parent)
        login_session = login.session
        assert login_session is not None
        monkeypatch.setattr(
            login_session.cookie_jar, 'filter_cookies', lambda _url: {'csrf': SimpleNamespace(value='candidate-csrf')}
        )
        return login

    def record_previous_session():
        snapshots.append(
            plugin._alexa_session is previous_session
            and not previous_login.closed
            and previous_path.is_dir()
            and previous_session.is_authenticated()
        )

    def validate(cookies):
        record_previous_session()
        if outcome == 'validation-error':
            raise RuntimeError('Synthetic bootstrap failure.')
        return outcome != 'validation-rejected' or cookies is previous_cookie

    def replace(source, destination):
        record_previous_session()
        if outcome == 'persistence-failed':
            raise OSError('Synthetic cookie persistence failure.')
        return original_replace(source, destination)

    monkeypatch.setattr(alexa_login, 'AlexaLogin', login_factory)
    monkeypatch.setattr(plugin, '_check_cookie_login_state', validate)
    monkeypatch.setattr(alexarc4shng.os, 'replace', replace)
    lists_request = AsyncMock(return_value=[])
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_lists', lists_request, raising=False)
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_list_items', AsyncMock(), raising=False)

    if outcome == 'validation-error':
        with pytest.raises(RuntimeError, match='Synthetic bootstrap failure'):
            plugin._login_with_alexapy()
        result = None
    else:
        result = plugin._login_with_alexapy()

    assert snapshots and all(snapshots), 'The previous OAuth session was replaced before cookie commit.'
    assert len(instances) == 2
    candidate_login = instances[1]
    if outcome == 'success':
        assert result == ['login state : True']
        assert plugin._alexa_session is not previous_session
        assert previous_login.closed
        assert not previous_path.exists()
        assert not candidate_login.closed
        assert candidate_paths[0].is_dir()
        assert plugin.cookie == {'csrf': 'candidate-csrf'}
        assert plugin.csrf == 'candidate-csrf'
        assert 'candidate-csrf' in Path(plugin.cookiefile).read_text(encoding='utf-8')
        active_login = candidate_login
    else:
        assert result != ['login state : True']
        assert plugin._alexa_session is previous_session
        assert not previous_login.closed
        assert previous_path.is_dir()
        assert candidate_login.closed
        assert not candidate_paths[0].exists()
        assert plugin.cookie is previous_cookie
        assert plugin.csrf == 'dummy-csrf'
        assert plugin.login_state is True
        assert Path(plugin.cookiefile).read_text(encoding='utf-8') == previous_file
        active_login = previous_login
    assert plugin._alexa_session.get_lists() == []
    lists_request.assert_awaited_once_with(active_login)


@pytest.mark.parametrize(
    'phase', ['validation', 'persistence', 'timestamp', 'validation-rollback', 'persistence-rollback']
)
def test_scheduled_and_web_logins_serialize_the_entire_transaction(startup_plugin, oauth_session, monkeypatch, phase):
    plugin = startup_plugin
    plugin.csrf = 'existing-csrf'
    _session, _instances = oauth_session
    webif = object.__new__(WebInterface)
    webif.plugin = plugin
    first_paused = Event()
    release_first = Event()
    second_requested = Event()
    second_authenticating = Event()
    logins = []
    original_login = alexa_login.AlexaLogin
    original_replace = os.replace
    original_open = open
    monkeypatch.setattr(plugin, 'check_login_state', AlexaRc4shNG.check_login_state.__get__(plugin))
    monkeypatch.setattr(plugin, '_check_cookie_login_state', AlexaRc4shNG._check_cookie_login_state.__get__(plugin))

    def pause_first():
        first_paused.set()
        assert release_first.wait(10), 'First login was not released.'

    def login_factory(*args, **kwargs):
        login = original_login(*args, **kwargs)
        label = 'first' if not logins else 'second'
        logins.append(login)
        if label == 'second':
            second_authenticating.set()
        login_session = login.session
        assert login_session is not None
        monkeypatch.setattr(
            login_session.cookie_jar,
            'filter_cookies',
            lambda _url: {'csrf': SimpleNamespace(value=f'csrf-{label}'), 'session': SimpleNamespace(value=label)},
        )
        return login

    def validate(request_session, _url, **_kwargs):
        label = request_session.cookies.get('session')
        if label == 'first' and phase.startswith('validation'):
            pause_first()
        authenticated = not (label == 'first' and phase == 'validation-rollback')
        return SimpleNamespace(
            status_code=200,
            headers={},
            content=json.dumps({'authentication': {'authenticated': authenticated}}).encode('utf-8'),
        )

    def replace(source, destination):
        if str(destination) == plugin.cookiefile:
            text = Path(source).read_text(encoding='utf-8')
            if '\tsession\tfirst\n' in text and phase.startswith('persistence'):
                pause_first()
                if phase == 'persistence-rollback':
                    raise OSError('Synthetic cookie persistence failure.')
        return original_replace(source, destination)

    def open_file(file, mode='r', *args, **kwargs):
        if (
            str(file) == plugin.update_file
            and 'w' in mode
            and phase == 'timestamp'
            and plugin.cookie.get('session') == 'first'
        ):
            pause_first()
        return original_open(file, mode, *args, **kwargs)

    def web_login():
        second_requested.set()
        return webif.log_in_html()

    monkeypatch.setattr(alexa_login, 'AlexaLogin', login_factory)
    monkeypatch.setattr(alexarc4shng.requests.Session, 'get', validate)
    monkeypatch.setattr(alexarc4shng.os, 'replace', replace)
    monkeypatch.setattr('builtins.open', open_file)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(plugin._check_refresh_login, True)
        try:
            assert first_paused.wait(10), 'First login did not reach the selected transaction phase.'
            second = executor.submit(web_login)
            assert second_requested.wait(5)
            overlapped = second_authenticating.wait(0.3)
            if overlapped:
                second.result(timeout=10)
        finally:
            release_first.set()
        first.result(timeout=10)
        assert json.loads(second.result(timeout=10)) == ['login state : True']

    expected = {'csrf': 'csrf-second', 'session': 'second'}
    assert plugin.cookie == expected
    assert plugin.csrf == expected['csrf']
    saved = {}
    for line in Path(plugin.cookiefile).read_text(encoding='utf-8').splitlines():
        if not line.startswith('#'):
            fields = line.split('\t')
            saved[fields[-2]] = fields[-1]
    assert saved == expected
    assert plugin.login_state is True
    assert len(logins) == 2
    assert not overlapped, 'The second authentication started before the first transaction finished.'


def test_oauth_close_waits_for_the_plugin_login_transaction(startup_plugin, oauth_session):
    plugin = startup_plugin
    session, instances = oauth_session
    plugin._alexa_session = session
    started = Event()
    finished = Event()

    def close():
        started.set()
        try:
            plugin._close_alexa_session()
        finally:
            finished.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with plugin._login_lock:
            result = executor.submit(close)
            assert started.wait(5)
            closed_early = finished.wait(0.3)
        result.result(timeout=10)

    assert not closed_early
    assert instances[0].closed
    assert plugin._alexa_session is None


@pytest.mark.skipif(
    not hasattr(alexa_login.AlexaAPI, 'get_customer_history_records'),
    reason='AlexaPy build lacks modern history support',
)
def test_last_device_uses_real_history_pagination_and_returns_only_serial(oauth_session, monkeypatch):
    session, instances = oauth_session
    monkeypatch.setitem(alexa_login.AlexaAPI.wake_words, 'test@example.com', [])

    def record(utterance_type, text):
        return {
            'recordKey': 'prefix#timestamp#test-type#test-serial',
            'timestamp': 1234,
            'utteranceType': utterance_type,
            'voiceHistoryRecordItems': [{'recordItemType': 'CUSTOMER_TRANSCRIPT', 'transcriptText': text}],
        }

    def response(payload):
        return SimpleNamespace(status=200, json=AsyncMock(return_value=payload), url='https://example.invalid/')

    transport = AsyncMock(
        side_effect=[
            response(
                {
                    'customerHistoryRecords': [record('DEVICE_ARBITRATION', 'Synthetic ignored transcript')],
                    'encodedRequestToken': 'page-2',
                }
            ),
            response(
                {
                    'customerHistoryRecords': [
                        record('WAKE_WORD_ONLY', 'Alexa'),
                        record('GENERAL', 'Synthetic usable transcript'),
                    ]
                }
            ),
        ]
    )
    monkeypatch.setattr(alexa_login.AlexaAPI, '_static_request', transport)

    assert session.get_last_device_serial() == 'test-serial'
    assert transport.await_count == 2
    for call in transport.call_args_list:
        assert call.args[0] == 'post'
        assert call.args[2] == '/alexa-privacy/apd/rvh/customer-history-records-v2'
        assert call.kwargs['sub_domain'] == 'www'
        assert call.kwargs['query']['recordType'] == 'VOICE_HISTORY'
    assert transport.call_args_list[1].kwargs['data'] == {'previousRequestToken': 'page-2'}
    assert instances[0].calls == 1


def test_last_device_missing_history_api_is_explicit(oauth_session, monkeypatch):
    session, _instances = oauth_session
    monkeypatch.setattr(alexa_login.AlexaAPI, 'get_customer_history_records', None, raising=False)
    with pytest.raises(alexa_login.AlexaLoginError, match='installed AlexaPy build'):
        session.get_last_device_serial()


@pytest.mark.parametrize('records', [None, [], 'invalid', [{'recordKey': 'prefix#timestamp#test-type#'}]])
def test_last_device_rejects_missing_or_invalid_history(oauth_session, monkeypatch, records):
    session, _instances = oauth_session
    response = SimpleNamespace(
        status=200, json=AsyncMock(return_value={'customerHistoryRecords': records}), url='https://example.invalid/'
    )
    transport = AsyncMock(return_value=response)
    monkeypatch.setattr(alexa_login.AlexaAPI, '_static_request', transport)
    with pytest.raises(alexa_login.AlexaLoginError, match='usable'):
        session.get_last_device_serial()
    assert transport.await_count == 1


def test_last_device_requires_active_oauth_session(oauth_session):
    session, instances = oauth_session
    instances[0].session.closed = True
    with pytest.raises(alexa_login.AlexaLoginError, match='No active'):
        session.get_last_device_serial()


def test_last_device_rate_limit_is_not_retried(oauth_session, monkeypatch):
    from alexapy.errors import AlexapyTooManyRequestsError

    session, _instances = oauth_session
    transport = AsyncMock(side_effect=AlexapyTooManyRequestsError())
    monkeypatch.setattr(alexa_login.AlexaAPI, '_static_request', transport)
    with pytest.raises(AlexapyTooManyRequestsError):
        session.get_last_device_serial()
    assert transport.await_count == 1
