"""
Tests of the web server by HTTP requests over a real socket.

``php-cgi`` is replaced by an executable which follows the CGI protocol and runs the requested file as
Python code. The tests in ``TestRealPhp`` need an installed ``php-cgi``.
"""

import http.client
import json
import os
import shutil
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from plugins.ws4smartvisu import WS4SmartVISU
from plugins.ws4smartvisu.webserver import SmartVisuApp, SmartVisuServer
from tests.mock.core import MockSmartHome
from tests.plugin_contract._mockitem import MockItem
from tests.plugin_contract.base import make_plugin_instance

FAKE_PHP_CGI = f"""#!{sys.executable}
import os, sys
exec(open(os.environ['SCRIPT_FILENAME']).read())
"""

ECHO = r"""
import json
body = sys.stdin.read()
sys.stdout.write('Content-Type: application/json\r\n\r\n' + json.dumps({'env': dict(os.environ), 'body': body}))
"""


class Response:
    """Status, headers and body of a finished request."""

    def __init__(self, response: http.client.HTTPResponse) -> None:
        self.status = response.status
        self.reason = response.reason
        self.headers = response.headers
        self.body = response.read()


Request = Callable[..., Response]


def send(port: int, path: str, method: str = 'GET', body: bytes | None = None, headers: dict | None = None) -> Response:
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
    try:
        connection.request(method, path, body, headers or {})
        return Response(connection.getresponse())
    finally:
        connection.close()


@pytest.fixture
def php_path(tmp_path: Path) -> str:
    path = tmp_path / 'php-cgi'
    path.write_text(FAKE_PHP_CGI)
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / 'smartvisu'
    (path / 'lib').mkdir(parents=True)
    (path / 'index.php').write_text(ECHO)
    return path


@pytest.fixture
def php_timeout() -> float:
    """Seconds a script may run without sending anything; the timeout tests in ``TestPhp`` rely on 1 second."""
    return 1


@pytest.fixture
def server(root: Path, php_path: str, php_timeout: float) -> Iterator[SmartVisuServer]:
    server = SmartVisuServer(SmartVisuApp(root, php_path, php_timeout=php_timeout), '127.0.0.1', 0)
    server.expiration_interval = 0.05  # stop() waits for the end of this interval
    server.start()
    yield server
    server.stop()


@pytest.fixture
def request_(server: SmartVisuServer) -> Request:
    return lambda path, **kwargs: send(server.bind_addr[1], path, **kwargs)


class TestStaticFiles:
    @pytest.mark.parametrize(
        ('name', 'content_type'), [('a.css', 'text/css'), ('a.svg', 'image/svg+xml'), ('A.PNG', 'image/png')]
    )
    def test_known_types_are_sent(self, root, request_, name, content_type):
        (root / 'lib' / name).write_bytes(b'content')
        response = request_(f'/lib/{name}?v=1&self=2&bad=%ff')
        assert (response.status, response.body) == (200, b'content')
        assert response.headers['Content-Type'].startswith(content_type)

    def test_woff2_and_names_with_umlauts(self, root, request_):
        (root / 'Küche 1.woff2').write_bytes(b'font')
        assert request_('/K%C3%BCche%201.woff2').body == b'font'

    def test_unchanged_file_is_not_sent_again(self, root, request_):
        (root / 'a.js').write_bytes(b'content')
        modified = request_('/a.js').headers['Last-Modified']
        assert request_('/a.js', headers={'If-Modified-Since': modified}).status == 304

    def test_range(self, root, request_):
        (root / 'a.mp3').write_bytes(b'0123456789')
        response = request_('/a.mp3', headers={'Range': 'bytes=2-4'})
        assert (response.status, response.body) == (206, b'234')

    def test_post_is_refused(self, root, request_):
        (root / 'a.js').write_bytes(b'content')
        assert request_('/a.js', method='POST', body=b'x').status == 405

    @pytest.mark.parametrize(
        'path',
        [
            '/config.ini',
            '/.git/x.json',
            '/../secret.css',
            '/%2e%2e/secret.css',
            '/lib/..%2f..%2fsecret.css',
            '/..%5csecret.css',
            '/a.css%00.php',
            '/index.php/',
            '/missing.php',
            '/%ff.css',
        ],
    )
    def test_not_found(self, root, request_, path):
        (root / 'config.ini').write_text('password = secret')
        (root / '.git').mkdir()
        (root / '.git' / 'x.json').write_text('{}')
        (root / 'a.css').write_text('')
        (root.parent / 'secret.css').write_text('secret')
        assert request_(path).status == 404


class TestPhp:
    def test_environment(self, root, request_):
        headers = {'Cookie': 'a=b', 'Proxy': 'evil', 'Ld-Preload': 'evil', 'Script-Filename': '/etc/passwd'}
        response = request_('/index.php?page=x&y=%20', headers=headers)
        env = json.loads(response.body)['env']
        assert env['REQUEST_URI'] == '/index.php?page=x&y=%20'
        assert env['QUERY_STRING'] == 'page=x&y=%20'
        assert env['SCRIPT_NAME'] == '/index.php'
        assert env['SCRIPT_FILENAME'] == str(root.resolve() / 'index.php')
        assert env['DOCUMENT_ROOT'] == str(root.resolve())
        assert env['REMOTE_ADDR'] == '127.0.0.1'
        assert env['HTTP_COOKIE'] == 'a=b'
        assert not {'HTTP_PROXY', 'LD_PRELOAD', 'HTTPS'} & set(env)

    def test_post_body(self, request_):
        response = request_('/index.php', method='POST', body=b'a=1', headers={'Content-Type': 'x/y'})
        result = json.loads(response.body)
        assert result['body'] == 'a=1'
        assert (result['env']['CONTENT_LENGTH'], result['env']['CONTENT_TYPE']) == ('3', 'x/y')

    def test_directory(self, root, request_):
        shutil.copy(root / 'index.php', root / 'lib')
        assert json.loads(request_('/').body)['env']['SCRIPT_NAME'] == '/index.php'
        assert json.loads(request_('/lib/').body)['env']['SCRIPT_NAME'] == '/lib/index.php'
        response = request_('/lib?a=b')
        assert (response.status, response.headers['Location']) == (301, '/lib/?a=b')

    def test_status_and_repeated_headers(self, root, request_):
        output = 'Status: 600 smartVISU Error\\r\\nSet-Cookie: a=1\\r\\nSet-Cookie: b=2\\r\\n\\r\\nbody'
        (root / 'x.php').write_text(f"sys.stdout.buffer.write(b'{output}')")
        response = request_('/x.php')
        assert (response.status, response.reason, response.body) == (600, 'smartVISU Error', b'body')
        assert response.headers.get_all('Set-Cookie') == ['a=1', 'b=2']

    def test_large_output(self, root, request_):
        (root / 'x.php').write_text("sys.stdout.write('A: b\\r\\n\\r\\n' + 'x' * 1000000)")
        assert request_('/x.php').body == b'x' * 1000000

    def test_large_request_body(self, request_):
        body = b'x' * 1000000
        assert json.loads(request_('/index.php', method='POST', body=body).body)['body'] == body.decode()

    def test_invalid_output(self, root, request_, caplog):
        (root / 'x.php').write_text("sys.stderr.write('some reason'); print('no headers')")
        assert request_('/x.php').status == 502
        assert 'some reason' in caplog.text

    def test_timeout(self, root, request_):
        (root / 'x.php').write_text('import time; time.sleep(30)')
        started = time.monotonic()
        assert request_('/x.php').status == 504
        assert time.monotonic() - started < 5

    def test_output_is_sent_while_script_runs(self, root, server):
        code = "import time\nfor part in 'A: b\\r\\n\\r\\n1', '2', '3', '4':\n    print(part, end='', flush=True)\n"
        (root / 'x.php').write_text(code + '    time.sleep(0.5)\n')
        connection = http.client.HTTPConnection('127.0.0.1', server.bind_addr[1], timeout=10)
        connection.request('GET', '/x.php')
        response = connection.getresponse()
        started = time.monotonic()
        assert response.read(1) == b'1'
        assert time.monotonic() - started < 0.4
        # runs longer than the timeout of 1 second, but is never silent for that long
        assert response.read() == b'234'
        connection.close()

    def test_php_is_not_executable(self, root):
        server = SmartVisuServer(SmartVisuApp(root, '/missing/php-cgi'), '127.0.0.1', 0)
        server.start()
        try:
            assert send(server.bind_addr[1], '/').status == 502
        finally:
            server.stop()


class TestStop:
    @pytest.mark.parametrize('output', ['', 'A: b\\r\\n\\r\\nstart'], ids=['before headers', 'in body'])
    def test_running_script_is_ended(self, root, php_path, output):
        pid_file = root / 'pid'
        (root / 'x.php').write_text(
            f"import time\nprint('{output}', end='', flush=True)\n"
            f"open({str(pid_file)!r} + 'x', 'w').write(str(os.getpid()))\n"
            f"os.rename({str(pid_file)!r} + 'x', {str(pid_file)!r})\ntime.sleep(60)\n"
        )
        server = SmartVisuServer(SmartVisuApp(root, php_path), '127.0.0.1', 0)
        server.start()
        with socket.create_connection(('127.0.0.1', server.bind_addr[1])) as client:
            client.sendall(b'GET /x.php HTTP/1.1\r\nHost: x\r\n\r\n')
            deadline = time.monotonic() + 10
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            started = time.monotonic()
            server.stop()
        assert time.monotonic() - started < 4
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)


def free_port() -> int:
    with socket.create_server(('127.0.0.1', 0)) as listener:
        return listener.getsockname()[1]


@pytest.fixture
def create_plugin(root: Path, php_path: str, tmp_path: Path, caplog) -> Iterator[Callable[..., WS4SmartVISU]]:
    plugins = []

    def create(**parameters) -> WS4SmartVISU:
        sh = MockSmartHome()
        sh._etc_dir = str(tmp_path)
        defaults = {
            'pause_item': '',
            'ip': '127.0.0.1',
            'port': free_port(),
            'use_tls': False,
            'tls_port': free_port(),
            'tls_cert': 'shng.cer',
            'tls_key': 'shng.key',
            'smartvisu_path': str(root),
            'php_path': php_path,
        }
        plugin = make_plugin_instance(WS4SmartVISU, sh, defaults | parameters)
        plugins.append(plugin)
        # the log configuration of the core tests does not propagate to the root logger
        plugin.logger.addHandler(caplog.handler)
        return plugin

    yield create
    for plugin in plugins:
        plugin.stop()
        plugin.logger.removeHandler(caplog.handler)


class TestPlugin:
    def test_run_and_stop_repeatedly(self, create_plugin):
        plugin = create_plugin()
        port = plugin.get_parameter_value('port')
        threads = threading.active_count()
        for _ in range(2):
            plugin.run()
            assert plugin.alive
            assert send(port, '/').status == 200
            plugin.stop()
            assert not plugin.alive
            with pytest.raises(ConnectionRefusedError):
                send(port, '/')
        assert threading.active_count() <= threads + 1

    def test_pause_item(self, create_plugin):
        plugin = create_plugin(pause_item='visu.pause')
        item = MockItem('visu.pause')
        update_item = plugin.parse_item(item)
        plugin.run()
        item._value = True
        update_item(item, 'test')
        assert not plugin.alive
        item._value = False
        update_item(item, 'test')
        assert plugin.alive
        assert send(plugin.get_parameter_value('port'), '/').status == 200

    def test_port_in_use(self, create_plugin, caplog):
        with socket.create_server(('127.0.0.1', 0)) as listener:
            plugin = create_plugin(port=listener.getsockname()[1])
            plugin.run()
        assert not plugin.alive
        assert 'could not be started' in caplog.text

    @pytest.mark.parametrize('parameter', ['smartvisu_path', 'php_path'])
    def test_wrong_path(self, create_plugin, parameter):
        assert create_plugin(**{parameter: '/missing'})._init_complete is False

    def test_tls(self, create_plugin, tmp_path):
        write_certificate(tmp_path / 'shng.cer', tmp_path / 'shng.key')
        plugin = create_plugin(use_tls=True)
        plugin.run()
        context = ssl.create_default_context(cafile=str(tmp_path / 'shng.cer'))
        connection = http.client.HTTPSConnection(
            'localhost', plugin.get_parameter_value('tls_port'), timeout=10, context=context
        )
        connection.request('GET', '/')
        assert json.loads(connection.getresponse().read())['env']['HTTPS'] == 'on'
        connection.close()

    @pytest.mark.parametrize('content', [None, 'no certificate'])
    def test_tls_with_unusable_certificate(self, create_plugin, tmp_path, caplog, content):
        if content:
            (tmp_path / 'shng.cer').write_text(content)
            (tmp_path / 'shng.key').write_text(content)
        plugin = create_plugin(use_tls=True)
        plugin.run()
        assert send(plugin.get_parameter_value('port'), '/').status == 200
        assert 'TLS not activated' in caplog.text


def write_certificate(certificate: Path, private_key: Path) -> None:
    """Write a self-signed certificate for localhost and its private key."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'localhost')])
    now = datetime.datetime.now(datetime.timezone.utc)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    certificate.write_bytes(signed.public_bytes(serialization.Encoding.PEM))
    private_key.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


@pytest.mark.skipif(not shutil.which('php-cgi'), reason='php-cgi is not installed')
class TestRealPhp:
    @pytest.fixture
    def php_path(self) -> str:
        return shutil.which('php-cgi')

    @pytest.fixture
    def php_timeout(self) -> float:
        """Starting ``php-cgi`` takes several seconds on a loaded machine."""
        return 30

    def test_script(self, root, request_):
        (root / 'x.php').write_text(
            "<?php header('HTTP/1.0 602 smartVISU Template Error'); setcookie('a', 'ä'); echo $_POST['p'], $_GET['g'];"
        )
        headers = {'Content-Type': 'application/x-www-form-urlencoded'}
        response = request_('/x.php?g=2', method='POST', body=b'p=1', headers=headers)
        assert (response.status, response.body) == (602, b'12')
        assert response.headers['Set-Cookie'] == 'a=%C3%A4'

    @pytest.mark.parametrize(('method', 'body'), [('GET', b'content'), ('HEAD', b'')])
    def test_methods(self, root, request_, method, body):
        (root / 'x.php').write_text('content')
        response = request_('/x.php', method=method)
        assert (response.status, response.body) == (200, body)

    def test_not_modified(self, root, request_):
        (root / 'x.php').write_text("<?php header('HTTP/1.1 304 Not Modified');")
        assert request_('/x.php').status == 304
