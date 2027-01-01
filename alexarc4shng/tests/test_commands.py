import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest

import plugins.alexarc4shng as alexarc4shng
import plugins.alexarc4shng.alexa_login as alexa_login
from plugins.alexarc4shng import AlexaRc4shNG


@pytest.fixture
def last_alexa_plugin(command_plugin, oauth_session, monkeypatch):
    plugin, legacy_transport = command_plugin
    plugin.login_state = True
    plugin._alexa_session, _instances = oauth_session
    devices = alexarc4shng.EchoDevices()
    device = alexarc4shng.Echo('Kitchen')
    device.serialNumber = 'test-serial'
    devices.put(device)
    plugin.Echos = devices
    monkeypatch.setitem(alexa_login.AlexaAPI.wake_words, 'test@example.com', [])
    response = SimpleNamespace(
        status=200,
        json=AsyncMock(
            return_value={
                'customerHistoryRecords': [
                    {
                        'recordKey': 'prefix#timestamp#test-type#test-serial',
                        'timestamp': 1234,
                        'utteranceType': 'GENERAL',
                        'voiceHistoryRecordItems': [
                            {'recordItemType': 'CUSTOMER_TRANSCRIPT', 'transcriptText': 'Synthetic usable transcript'}
                        ],
                    }
                ]
            }
        ),
        url='https://example.invalid/',
    )
    transport = AsyncMock(return_value=response)
    monkeypatch.setattr(alexa_login.AlexaAPI, '_static_request', transport)
    return plugin, legacy_transport, transport


def test_last_alexa_returns_friendly_device_name_without_legacy_request(last_alexa_plugin):
    plugin, transport, _history_transport = last_alexa_plugin
    assert plugin.get_last_alexa() == 'Kitchen'
    transport.get.assert_not_called()
    transport.post.assert_not_called()


@pytest.mark.parametrize(
    'failure',
    ['missing-session', 'unknown-device', 'empty-history', 'unknown-utterance', 'routine-activity', 'rate-limit'],
)
def test_last_alexa_failure_is_explicit_and_does_not_post(last_alexa_plugin, failure):
    plugin, transport, history_transport = last_alexa_plugin
    if failure == 'missing-session':
        plugin._alexa_session = None
    elif failure == 'unknown-device':
        plugin.Echos.devices.clear()
    elif failure == 'empty-history':
        history_transport.return_value.json.return_value = {'customerHistoryRecords': []}
    elif failure in ('unknown-utterance', 'routine-activity'):
        record = history_transport.return_value.json.return_value['customerHistoryRecords'][0]
        record['utteranceType'] = 'UNKNOWN' if failure == 'unknown-utterance' else 'ROUTINES_3P'
    elif failure == 'rate-limit':
        history_transport.side_effect = alexarc4shng.AlexapyError('Private response text')

    with pytest.raises(RuntimeError) as error:
        plugin.get_last_alexa()
    assert 'Private response text' not in str(error.value)
    plugin.logger.error.assert_called()
    transport.get.assert_not_called()
    transport.post.assert_not_called()


@pytest.mark.parametrize(
    'payload, url',
    [
        ('{"query":"LastAlexa"}', '/alexa-privacy/apd/rvh/customer-history-records-v2'),
        ('{}', '/api/activities?startTime=&size=10&offset=0'),
    ],
)
def test_web_last_alexa_is_a_query_without_target_or_value(last_alexa_plugin, payload, url):
    plugin, transport, history_transport = last_alexa_plugin

    result = json.loads(plugin.test_cmd_let('no Device selected', '', 'Last Alexa', payload, url))

    assert result == [{'Status': 'OK', 'value1': 'Last Alexa: Kitchen'}]
    assert history_transport.await_count == 1
    transport.post.assert_not_called()


def test_web_last_alexa_error_does_not_report_success(last_alexa_plugin):
    plugin, transport, history_transport = last_alexa_plugin
    history_transport.return_value.json.return_value = {'customerHistoryRecords': []}

    result = json.loads(
        plugin.test_cmd_let(
            '', '', 'Last Alexa', '{"query":"LastAlexa"}', '/alexa-privacy/apd/rvh/customer-history-records-v2'
        )
    )

    assert result[0]['Status'] == 'failure'
    assert 'usable recent voice command' in result[0]['value1']
    transport.post.assert_not_called()


def test_last_alexa_cannot_be_sent_as_device_command(command_plugin):
    plugin, transport = command_plugin

    assert plugin.send_cmd('Kitchen', 'LastAlexa', '') is None

    transport.post.assert_not_called()
    assert any('read-only query' in entry for entry in plugin.rotating_log)


@pytest.mark.parametrize('payload', ['[]', 'null', '42'])
def test_web_non_object_payload_still_returns_failure(command_plugin, payload):
    plugin, transport = command_plugin

    result = json.loads(plugin.test_cmd_let('Kitchen', '', 'Invalid command', payload, '/api/np/command'))

    assert result[0]['Status'] == 'failure'
    transport.post.assert_not_called()


@pytest.fixture
def command_plugin(monkeypatch):
    plugin = object.__new__(AlexaRc4shNG)
    plugin.sh = SimpleNamespace(get_basedir=lambda: str(Path(__file__).resolve().parents[3]))
    plugin.host = 'alexa.amazon.de'
    plugin.csrf = 'test-csrf'
    plugin.cookie = {'csrf': plugin.csrf}
    plugin._credentials_lock = RLock()
    plugin._volume_locks_lock = RLock()
    plugin._volume_locks = {}
    plugin.logger = Mock()
    plugin.shtime = Mock(spec=alexarc4shng.Shtime)
    plugin.shtime.now.return_value = datetime.now()
    plugin.rotating_log = []
    device = SimpleNamespace(
        serialNumber='test-serial',
        family='ECHO',
        deviceType='test-type',
        deviceOwnerCustomerId='test-customer',
        playerinfo={},
    )
    plugin.Echos = Mock(spec=alexarc4shng.EchoDevices)
    plugin.Echos.get.side_effect = lambda name: device if name == 'Kitchen' else None
    plugin.items = Mock(spec=alexarc4shng.Items)
    plugin.items.return_item.return_value = None
    session = MagicMock()
    session.__enter__.return_value = session
    session.cookies = {}
    session.post.return_value = SimpleNamespace(status_code=200, headers={}, content=b'')
    monkeypatch.setattr(alexarc4shng.requests, 'Session', Mock(return_value=session))
    return plugin, session


@pytest.fixture
def login_command_state(command_plugin, oauth_session, tmp_path, monkeypatch):
    plugin, _transport = command_plugin
    session, _instances = oauth_session
    plugin._login_lock = RLock()
    plugin._alexa_session = session
    plugin.credentials = 'test@example.com:password'
    plugin.mfa_Secret = ''
    plugin.cookie = {'csrf': 'old-csrf', 'session': 'old'}
    plugin.csrf = 'old-csrf'
    plugin.login_state = True
    plugin.cookiefile = str(tmp_path / 'cookies.txt')
    plugin.update_file = str(tmp_path / 'lastlogin.txt')
    Path(plugin.cookiefile).write_text('old cookie file', encoding='utf-8')
    original_login = alexa_login.AlexaLogin
    hooks = {}
    observed = []
    request_session = alexarc4shng.requests.sessions.Session

    def login_factory(*args, **kwargs):
        login = original_login(*args, **kwargs)
        login_session = login.session
        assert login_session is not None
        monkeypatch.setattr(
            login_session.cookie_jar,
            'filter_cookies',
            lambda _url: {
                'csrf': SimpleNamespace(value='candidate-csrf'),
                'session': SimpleNamespace(value='candidate'),
            },
        )
        return login

    def record(request, headers):
        observed.append((dict(request.cookies), headers['csrf']))

    def get(request, url, *, headers, **_kwargs):
        if '/api/bootstrap?' in url:
            validate = hooks.get('validate')
            authenticated = validate(dict(request.cookies)) if validate else True
            return SimpleNamespace(
                status_code=200,
                headers={},
                content=json.dumps({'authentication': {'authenticated': authenticated}}).encode(),
            )
        record(request, headers)
        return SimpleNamespace(status_code=200, json=lambda: {'playerInfo': {'volume': {'volume': 40}}})

    def post(request, _url, *, headers, **_kwargs):
        record(request, headers)
        return SimpleNamespace(status_code=200, headers={}, content=b'')

    monkeypatch.setattr(alexa_login, 'AlexaLogin', login_factory)
    monkeypatch.setattr(alexarc4shng.requests, 'Session', request_session)
    monkeypatch.setattr(request_session, 'get', get)
    monkeypatch.setattr(request_session, 'post', post)
    try:
        yield plugin, observed, hooks
    finally:
        plugin._close_alexa_session()


@pytest.mark.parametrize('route', ['post', 'get'])
@pytest.mark.parametrize('outcome', ['validation-success', 'validation-rejected', 'persistence-rejected'])
def test_commands_use_committed_credentials_while_login_is_pending(login_command_state, monkeypatch, route, outcome):
    plugin, observed, hooks = login_command_state
    paused = Event()
    release = Event()
    original_replace = alexarc4shng.os.replace
    old = ({'csrf': 'old-csrf', 'session': 'old'}, 'old-csrf')

    def validate(cookies):
        if cookies.get('session') == 'candidate' and outcome.startswith('validation'):
            paused.set()
            assert release.wait(5)
            return outcome != 'validation-rejected'
        return True

    def replace(source, destination):
        if str(destination) == plugin.cookiefile and outcome == 'persistence-rejected':
            paused.set()
            assert release.wait(5)
            raise OSError('Synthetic persistence failure.')
        return original_replace(source, destination)

    def command():
        if route == 'post':
            return plugin.send_cmd('Kitchen', 'Next', '')
        return plugin.receive_info_by_request('Kitchen', 'LoadPlayerInfo', '')[0]

    hooks['validate'] = validate
    monkeypatch.setattr(alexarc4shng.os, 'replace', replace)
    with ThreadPoolExecutor(max_workers=2) as executor:
        login = executor.submit(plugin._login_with_alexapy)
        try:
            assert paused.wait(5)
            assert executor.submit(command).result(timeout=3) == 200
            before_commit = list(observed)
        finally:
            release.set()
        result = login.result(timeout=5)

    assert before_commit == [old]
    expected = ({'csrf': 'candidate-csrf', 'session': 'candidate'}, 'candidate-csrf')
    if outcome != 'validation-success':
        expected = old
        assert result != ['login state : True']
    else:
        assert result == ['login state : True']
    assert command() == 200
    assert observed[-1] == expected


@pytest.mark.parametrize('route', ['post', 'get'])
def test_command_credential_snapshot_cannot_mix_with_login_commit(login_command_state, monkeypatch, route):
    plugin, observed, _hooks = login_command_state
    header_ready = Event()
    release_reader = Event()
    persisted = Event()
    login_finished = Event()
    original_header = plugin.create_request_header
    original_replace = alexarc4shng.os.replace

    def header():
        if route == 'get':
            header_ready.set()
            assert release_reader.wait(5)
            return original_header()
        result = original_header()
        header_ready.set()
        assert release_reader.wait(5)
        return result

    def replace(source, destination):
        result = original_replace(source, destination)
        if str(destination) == plugin.cookiefile:
            persisted.set()
        return result

    def command():
        if route == 'post':
            return plugin.send_cmd('Kitchen', 'Next', '')
        return plugin.receive_info_by_request('Kitchen', 'LoadPlayerInfo', '')[0]

    def refresh():
        try:
            return plugin._login_with_alexapy()
        finally:
            login_finished.set()

    monkeypatch.setattr(plugin, 'create_request_header', header)
    monkeypatch.setattr(alexarc4shng.os, 'replace', replace)
    with ThreadPoolExecutor(max_workers=2) as executor:
        reader = executor.submit(command)
        try:
            assert header_ready.wait(5)
            login = executor.submit(refresh)
            assert persisted.wait(5)
            if login_finished.wait(0.3):
                assert login.result(timeout=5) == ['login state : True']
        finally:
            release_reader.set()
        assert reader.result(timeout=5) == 200
        assert login.result(timeout=5) == ['login state : True']

    assert observed == [({'csrf': 'old-csrf', 'session': 'old'}, 'old-csrf')]


@pytest.mark.parametrize('command', ['Text2Speech', 'SSML'])
@pytest.mark.parametrize('encoded_sequence', [False, True])
def test_speech_payload_escapes_text_and_serializes_only_sequence(command_plugin, command, encoded_sequence, tmp_path):
    plugin, session = command_plugin
    text = '<speak>PV says "3.5 kW"\\today.\nSecond line.</speak>'
    path = None
    if encoded_sequence:
        description, url, payload = plugin.load_command_let(command)
        payload['sequenceJson'] = json.dumps(payload['sequenceJson'])
        plugin.save_cmd_let(command, description, json.dumps(payload), url, str(tmp_path))
        path = str(tmp_path)

    assert plugin.send_cmd('Kitchen', command, text, path) == 200

    payload = json.loads(session.post.call_args.kwargs['data'])
    sequence = json.loads(payload['sequenceJson'])
    operation = sequence['startNode']['operationPayload']
    actual = operation['textToSpeak'] if command == 'Text2Speech' else operation['content'][0]['speak']['value']
    assert actual == text
    assert operation['customerId'] == 'test-customer'
    assert session.post.call_args.kwargs['headers']['Content-Type'].startswith('application/json')
    assert session.post.call_args.kwargs['timeout'] == 30


def test_nested_non_sequence_payload_preserves_structure_and_literal_spaces(command_plugin):
    plugin, _session = command_plugin
    payload = {'parameters': {'text': 'PV production today', 'value': '<mValue>'}, 'values': ['<nValue>', True]}

    result = json.loads(plugin.parse_json(payload, '3.5', 'serial', 'family', 'type', 'customer'))

    assert result == {'parameters': {'text': 'PV production today', 'value': '3.5'}, 'values': [3.5, True]}
    assert payload['values'][0] == '<nValue>'


def test_multi_speech_has_no_fixed_sequence_or_second_device(command_plugin):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', 'MultiText2Speech', 'PV production is 3500 watts.') == 200

    sequence = json.loads(json.loads(session.post.call_args.kwargs['data'])['sequenceJson'])
    assert 'sequenceId' not in sequence
    nodes = sequence['startNode']['nodesToExecute']
    assert len(nodes) == 1
    assert nodes[0]['operationPayload']['deviceSerialNumber'] == 'test-serial'
    assert nodes[0]['operationPayload']['customerId'] == 'test-customer'


def test_speech_substitutes_all_item_references_including_repeated_values(command_plugin):
    plugin, session = command_plugin
    values = {'pv.power': 3500, 'pv.energy_today': 12.5}

    class ItemValue:
        _type = 'num'

        def __init__(self, value):
            self.value = value

        def __call__(self):
            return self.value

    plugin.items.return_item.side_effect = lambda path: ItemValue(values[path])
    text = 'Power #pv.power/# W; today #pv.energy_today/# kWh; again #pv.power/# W.'

    assert plugin.send_cmd('Kitchen', 'Text2Speech', text) == 200

    sequence = json.loads(json.loads(session.post.call_args.kwargs['data'])['sequenceJson'])
    assert sequence['startNode']['operationPayload']['textToSpeak'] == 'Power 3500 W; today 12,5 kWh; again 3500 W.'


def test_missing_item_reference_is_reported_without_sending(command_plugin):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', 'Text2Speech', 'Power #pv.missing/# W.') is None

    session.post.assert_not_called()
    assert any('pv.missing' in entry for entry in plugin.rotating_log)
    plugin.logger.warning.assert_called()


@pytest.mark.parametrize('value', ['not a number', 'NaN', 'true'])
def test_invalid_numeric_command_value_is_reported_without_sending(command_plugin, value):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', 'VolumeSet', value) is None

    session.post.assert_not_called()
    plugin.logger.warning.assert_called()


@pytest.mark.parametrize('status, expected', [(400, 'failure'), (503, 'failure'), (204, 'OK')])
def test_web_command_result_reflects_actual_http_status(command_plugin, status, expected):
    plugin, session = command_plugin
    session.post.return_value.status_code = status
    session.post.return_value.content = b'Rejected command' if status >= 300 else b''

    response = json.loads(plugin.test_cmd_let('Kitchen', '', 'Pause', '{"type":"PauseCommand"}', '/api/np/command'))

    assert response == [{'Status': expected, 'value1': f'HTTP {status}'}]
    assert session.post.call_count == 1
    if status >= 300:
        assert any('Rejected command' in entry for entry in plugin.rotating_log)


def test_failed_network_request_closes_session_and_is_reported(command_plugin):
    plugin, session = command_plugin
    session.post.side_effect = alexarc4shng.requests.Timeout('Request timed out')

    assert plugin.send_cmd('Kitchen', 'Text2Speech', 'PV production') is None

    session.__exit__.assert_called_once()
    assert any('timed out' in entry for entry in plugin.rotating_log)


def test_command_save_load_preserves_pipes_and_closes_file(command_plugin, tmp_path, monkeypatch):
    plugin, _session = command_plugin
    directory = tmp_path / 'plugins' / 'alexarc4shng' / 'cmd'
    directory.mkdir(parents=True)
    monkeypatch.setattr(plugin.sh, 'get_basedir', lambda: str(tmp_path))
    payload = json.dumps({'text': 'PV | battery'})

    assert json.loads(plugin.save_cmd_let('pv', 'Power | today', payload, '/api/test'))[0]['Status'] == 'OK'

    assert plugin.load_command_let('pv') == ('Power | today', '/api/test', {'text': 'PV | battery'})
    result = json.loads(plugin.load_cmd_2_webIf('pv'))[0]
    assert result['Description'] == 'Power | today'
    assert json.loads(result['payload']) == {'text': 'PV | battery'}


def test_missing_command_is_reported_to_web_interface(command_plugin, tmp_path, monkeypatch):
    plugin, session = command_plugin
    monkeypatch.setattr(plugin.sh, 'get_basedir', lambda: str(tmp_path))

    result = json.loads(plugin.load_cmd_2_webIf('missing'))[0]

    assert result['Status'] == 'failure'
    assert 'missing.cmd' in result['value1']
    session.post.assert_not_called()


@pytest.mark.parametrize('command', ['Next', 'Previous', 'Stop'])
def test_additional_playback_commands_use_selected_device(command_plugin, command):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', command, '') == 200

    url = session.post.call_args.args[0]
    payload = json.loads(session.post.call_args.kwargs['data'])
    if command == 'Stop':
        operation = json.loads(payload['sequenceJson'])['startNode']
        assert operation['type'] == 'Alexa.DeviceControls.Stop'
        assert operation['operationPayload']['devices'] == [
            {'deviceSerialNumber': 'test-serial', 'deviceType': 'test-type'}
        ]
    else:
        assert 'deviceSerialNumber=test-serial' in url
        assert payload == {'type': f'{command}Command'}


@pytest.mark.parametrize('station', ['MDR JUMP', 'Radio M\u00fcnchen & "Live"'])
def test_tunein_name_search_matches_real_alexapy_request(command_plugin, monkeypatch, station):
    plugin, session = command_plugin
    api = object.__new__(alexa_login.AlexaAPI)
    api._device = Mock(_device_type='test-type', device_serial_number='test-serial', _locale='de-DE')
    api._login = Mock(email='test@example.com', customer_id='test-customer')
    post_request = AsyncMock(return_value=None)
    monkeypatch.setattr(api, '_post_request', post_request)
    asyncio.run(api.play_music('TUNEIN', station, queue_delay=0))
    expected = dict(post_request.call_args.kwargs['data'])
    expected['sequenceJson'] = json.loads(expected['sequenceJson'])

    assert plugin.send_cmd('Kitchen', 'TuneInNew', station) == 200

    actual = json.loads(session.post.call_args.kwargs['data'])
    actual['sequenceJson'] = json.loads(actual['sequenceJson'])
    assert actual == expected
    assert urlsplit(session.post.call_args.args[0]).path == post_request.call_args.args[0]


@pytest.mark.parametrize('station_id', ['s96141', ' S96141 '])
def test_legacy_tunein_preserves_station_ids_and_selected_device(command_plugin, station_id):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', 'StartTuneInStation', station_id) == 200

    url = urlsplit(session.post.call_args.args[0])
    query = parse_qs(url.query)
    assert url.path == '/api/tunein/queue-and-play'
    assert query['guideId'] == ['s96141']
    assert query['deviceSerialNumber'] == ['test-serial']
    assert query['mediaOwnerCustomerId'] == ['test-customer']
    assert json.loads(session.post.call_args.kwargs['data']) == {}


@pytest.mark.parametrize('station_id', ['', 'station name', 's96141&guideId=s42'])
def test_legacy_tunein_rejects_invalid_station_id_without_sending(command_plugin, station_id):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', 'StartTuneInStation', station_id) is None

    session.post.assert_not_called()
    assert any('station ID' in entry for entry in plugin.rotating_log)


@pytest.mark.parametrize('station', ['', '   '])
def test_tunein_name_search_rejects_empty_input_without_sending(command_plugin, station):
    plugin, session = command_plugin

    assert plugin.send_cmd('Kitchen', 'TuneInNew', station) is None

    session.post.assert_not_called()
    assert any('station name' in entry for entry in plugin.rotating_log)


@pytest.mark.parametrize('status', [200, 429])
def test_tunein_web_test_uses_name_search_and_never_retries(command_plugin, status):
    plugin, session = command_plugin
    session.post.return_value.status_code = status
    description, url, payload = plugin.load_command_let('TuneInNew')
    station = 'Radio M\u00fcnchen & "Live"'

    result = json.loads(plugin.test_cmd_let('Kitchen', station, description, json.dumps(payload), url))[0]

    assert result['Status'] == ('OK' if status == 200 else 'failure')
    assert result['value1'] == f'HTTP {status}'
    assert session.post.call_count == 1
    sequence = json.loads(json.loads(session.post.call_args.kwargs['data'])['sequenceJson'])
    assert sequence['startNode']['operationPayload']['searchPhrase'] == station


def test_url_value_placeholder_is_encoded_as_one_query_parameter(command_plugin):
    plugin, _session = command_plugin
    value = 'Radio M\u00fcnchen & guideId=s42'

    url = plugin.parse_url(
        'https://example.com/api?guideId=<mValue>&other=1', value, 'serial', 'family', 'type', 'owner'
    )

    assert parse_qs(urlsplit(url).query) == {'guideId': [value], 'other': ['1']}


@pytest.fixture
def volume_state(command_plugin):
    plugin, session = command_plugin
    state = {'volume': 40}
    session.get.return_value = SimpleNamespace(
        status_code=200, json=lambda: {'playerInfo': {'volume': {'volume': state['volume'], 'muted': False}}}
    )
    response = session.post.return_value

    def apply_volume(_url, **kwargs):
        if 200 <= response.status_code < 300:
            state['volume'] = json.loads(kwargs['data'])['volumeLevel']
        return response

    session.post.side_effect = apply_volume
    return plugin, session, state


@pytest.mark.parametrize('current, delta, expected', [(40, '+5', 45), (40, '-5', 35), (97, '+5', 100), (2, '-5', 0)])
def test_relative_volume_reads_selected_echo_and_sends_absolute_level(volume_state, current, delta, expected):
    plugin, session, state = volume_state
    state['volume'] = current

    assert plugin.send_cmd('Kitchen', 'VolumeAdj', delta) == 200

    payload = json.loads(session.post.call_args.kwargs['data'])
    assert payload == {'type': 'VolumeLevelCommand', 'volumeLevel': expected}
    query = parse_qs(urlsplit(session.get.call_args.args[0]).query)
    assert query['deviceSerialNumber'] == ['test-serial']
    assert query['deviceType'] == ['test-type']
    assert session.get.call_args.args[0].startswith('https://alexa.amazon.de/api/np/player?')
    assert session.get.call_args.kwargs['timeout'] == 30
    assert plugin.Echos.get('Kitchen').playerinfo['volume']['volume'] == expected


def test_relative_volume_web_test_applies_each_increment_once(volume_state):
    plugin, session, state = volume_state
    description, url, payload = plugin.load_command_let('VolumeAdj')

    for _ in range(2):
        result = json.loads(plugin.test_cmd_let('Kitchen', '+5', description, json.dumps(payload), url))[0]
        assert result == {'Status': 'OK', 'value1': 'HTTP 200'}

    assert state['volume'] == 50
    assert session.get.call_count == session.post.call_count == 2


@pytest.mark.parametrize('pause_at', ['lookup', 'post', 'cache'])
def test_overlapping_relative_volume_commands_keep_both_increments(volume_state, pause_at):
    plugin, session, state = volume_state
    first_paused = Event()
    release_first = Event()
    second_started = Event()
    second_lookup = Event()
    response = session.post.return_value
    description, url, payload = plugin.load_command_let('VolumeAdj')

    def pause_first():
        first_paused.set()
        assert release_first.wait(5)

    def get_volume(_url, **_kwargs):
        current = state['volume']
        if session.get.call_count == 1 and pause_at == 'lookup':
            pause_first()
        elif session.get.call_count == 2:
            second_lookup.set()
        return SimpleNamespace(status_code=200, json=lambda: {'playerInfo': {'volume': {'volume': current}}})

    def post_volume(_url, **kwargs):
        if session.post.call_count == 1 and pause_at == 'post':
            pause_first()
        state['volume'] = json.loads(kwargs['data'])['volumeLevel']
        return response

    def log_success(*_args):
        if plugin.logger.info.call_count == 1 and pause_at == 'cache':
            pause_first()

    def web_increment():
        second_started.set()
        return json.loads(plugin.test_cmd_let('Kitchen', '+5', description, json.dumps(payload), url))[0]

    session.get.side_effect = get_volume
    session.post.side_effect = post_volume
    plugin.logger.info.side_effect = log_success
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(plugin.send_cmd, 'Kitchen', 'VolumeAdj', '+5')
        try:
            assert first_paused.wait(5)
            second = executor.submit(web_increment)
            assert second_started.wait(5)
            overlapped = second_lookup.wait(0.3)
            if overlapped:
                assert second.result(timeout=5) == {'Status': 'OK', 'value1': 'HTTP 200'}
        finally:
            release_first.set()
        assert first.result(timeout=5) == 200
        assert second.result(timeout=5) == {'Status': 'OK', 'value1': 'HTTP 200'}

    assert state['volume'] == 50
    assert plugin.Echos.get('Kitchen').playerinfo['volume']['volume'] == 50
    assert not overlapped


def test_volume_commands_for_different_echos_do_not_block_each_other(volume_state):
    plugin, session, state = volume_state
    kitchen = plugin.Echos.get('Kitchen')
    bedroom = SimpleNamespace(**vars(kitchen))
    bedroom.serialNumber = 'bedroom-serial'
    bedroom.playerinfo = {}
    plugin.Echos.get.side_effect = {'Kitchen': kitchen, 'Bedroom': bedroom}.get
    first_paused = Event()
    release_first = Event()
    response = session.post.return_value

    def post_volume(_url, **kwargs):
        serial = parse_qs(urlsplit(_url).query)['deviceSerialNumber'][0]
        if serial == kitchen.serialNumber:
            first_paused.set()
            assert release_first.wait(5)
            state['volume'] = json.loads(kwargs['data'])['volumeLevel']
        return response

    session.post.side_effect = post_volume
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(plugin.send_cmd, 'Kitchen', 'VolumeAdj', '+5')
        try:
            assert first_paused.wait(5)
            second = executor.submit(plugin.send_cmd, 'Bedroom', 'VolumeAdj', '+5')
            assert second.result(timeout=3) == 200
            assert bedroom.playerinfo['volume']['volume'] == 45
        finally:
            release_first.set()
        assert first.result(timeout=5) == 200


@pytest.mark.parametrize('failure', ['http', 'missing', 'invalid_json'])
def test_relative_volume_does_not_guess_when_current_volume_is_unavailable(volume_state, failure):
    plugin, session, _state = volume_state
    if failure == 'http':
        session.get.return_value.status_code = 429
    elif failure == 'missing':
        session.get.return_value.json = lambda: {'playerInfo': {}}
    else:
        session.get.return_value.json = Mock(side_effect=json.JSONDecodeError('bad JSON', '', 0))

    assert plugin.send_cmd('Kitchen', 'VolumeAdj', '-5') is None

    session.post.assert_not_called()
    assert session.get.call_count == 1
    assert any('volume' in entry.lower() or 'HTTP 429' in entry for entry in plugin.rotating_log)
    plugin.logger.warning.assert_called()


@pytest.mark.parametrize('delta', ['bad', '1.5'])
def test_relative_volume_rejects_invalid_delta_before_network_request(volume_state, delta):
    plugin, session, _state = volume_state

    assert plugin.send_cmd('Kitchen', 'VolumeAdj', delta) is None

    session.get.assert_not_called()
    session.post.assert_not_called()
    plugin.logger.warning.assert_called()


@pytest.fixture
def condition_item(command_plugin):
    from lib.item.item import Item
    from tests.mock.core import MockSmartHome

    plugin, session = command_plugin
    plugin.AlexaEnableItem = ''
    plugin.shngObjects = alexarc4shng.shngObjects()
    plugin.get_fullname = Mock(return_value='alexarc4shng')

    def create(item_type, initial, condition):
        sh = MockSmartHome()
        item = Item(sh, sh, 'command_condition', {'type': item_type, 'value': initial})
        item.property.enforce_updates = True
        item.conf['alexa_cmd_01'] = f'{condition}:Kitchen:Text2Speech:Condition matched'
        plugin.parse_item(item)
        return item

    return plugin, session, create


@pytest.mark.parametrize(
    'condition, values',
    [
        ('<=20', [21, 20, 19]),
        ('>=20', [19, 20, 21]),
        ('=20', [19, 20, 20]),
        ('<20', [20, 19, 18]),
        ('>20', [20, 21, 22]),
    ],
)
def test_numeric_conditions_remain_usable_after_nonmatching_updates(condition_item, condition, values):
    plugin, session, create = condition_item
    item = create('num', 0, condition)

    for value, expected in zip(values, [0, 1, 2]):
        item(value)
        plugin.update_item(item)
        assert session.post.call_count == expected
        assert plugin.shngObjects.get(item._name).Commands[0].ItemValue == condition


@pytest.mark.parametrize('condition', ['<=20.5', '<=20,5'])
def test_numeric_conditions_accept_decimal_thresholds(condition_item, condition):
    plugin, session, create = condition_item
    item = create('num', 0, condition)

    item(20.5)
    plugin.update_item(item)

    assert session.post.call_count == 1


@pytest.mark.parametrize('item_type, initial, value', [('str', 'initial', '25'), ('bool', False, True)])
def test_numeric_conditions_reject_nonnumeric_item_types_without_crashing(condition_item, item_type, initial, value):
    plugin, session, create = condition_item
    item = create(item_type, initial, '<30')

    item(value)
    plugin.update_item(item)

    session.post.assert_not_called()
    plugin.logger.warning.assert_called()


def test_string_condition_keeps_literal_matching(condition_item):
    plugin, session, create = condition_item
    item = create('str', 'waiting', 'ready')

    item('ready')
    plugin.update_item(item)
    item('waiting')
    plugin.update_item(item)

    assert session.post.call_count == 1


def test_invalid_numeric_condition_is_logged_without_sending(condition_item):
    plugin, session, create = condition_item
    item = create('num', 0, '<invalid')

    item(10)
    plugin.update_item(item)

    session.post.assert_not_called()
    plugin.logger.warning.assert_called()


@pytest.mark.parametrize('item_type, command, expected', [('num', 'VolumeAdj', 50), ('bool', 'VolumeAdj', True)])
@pytest.mark.parametrize('post_status', [200, 503])
def test_item_volume_adjustments_are_not_applied_twice_and_keep_item_type(
    volume_state, item_type, command, expected, post_status
):
    from lib.item.item import Item
    from tests.mock.core import MockSmartHome

    plugin, session, state = volume_state
    session.post.return_value.status_code = post_status
    sh = MockSmartHome()
    item = Item(sh, sh, 'volume_control', {'type': item_type, 'value': 20 if item_type == 'num' else False})
    item.property.enforce_updates = True
    item.conf['alexa_cmd_01'] = f'{"30" if item_type == "num" else "True"}:Kitchen:{command}:+5'
    plugin.AlexaEnableItem = ''
    plugin.shngObjects = alexarc4shng.shngObjects()
    plugin.get_fullname = Mock(return_value='alexarc4shng')
    plugin.parse_item(item)

    for _ in range(2):
        item(30 if item_type == 'num' else True)
        plugin.update_item(item)

    assert state['volume'] == (50 if post_status == 200 else 40)
    assert item() == (expected if post_status == 200 else (30 if item_type == 'num' else True))
    if item_type == 'num':
        assert isinstance(item(), (int, float)) and not isinstance(item(), bool)
    else:
        assert type(item()) is bool
    assert session.get.call_count == session.post.call_count == 2


def test_absolute_volume_item_does_not_need_current_volume(volume_state):
    from lib.item.item import Item
    from tests.mock.core import MockSmartHome

    plugin, session, state = volume_state
    sh = MockSmartHome()
    item = Item(sh, sh, 'volume_control', {'type': 'num', 'value': 20})
    item.conf['alexa_cmd_01'] = '30:Kitchen:VolumeSet:45'
    plugin.AlexaEnableItem = ''
    plugin.shngObjects = alexarc4shng.shngObjects()
    plugin.get_fullname = Mock(return_value='alexarc4shng')
    plugin.parse_item(item)
    item(30)

    plugin.update_item(item)

    assert item() == state['volume'] == 45
    session.get.assert_not_called()
    assert session.post.call_count == 1


@pytest.mark.parametrize('value, expected', [('<nValue>', 45), ('<mValue>', 45), (60, 60)])
def test_legacy_custom_volume_command_keeps_dynamic_or_fixed_value_semantics(volume_state, tmp_path, value, expected):
    plugin, session, _state = volume_state
    payload = json.dumps({'type': 'VolumeLevelCommand', 'volumeLevel': value})
    plugin.save_cmd_let('VolumeAdj_custom', 'Volume', payload, '/api/np/command', str(tmp_path))

    assert plugin.send_cmd('Kitchen', 'VolumeAdj_custom', '+5', str(tmp_path)) == 200

    assert json.loads(session.post.call_args.kwargs['data'])['volumeLevel'] == expected
    assert session.get.call_count == (0 if value == 60 else 1)
