"""Real TCP/asyncio regression tests against a loopback-only Modbus simulator."""

import asyncio
import socket
import socketserver
import struct
import threading
import time

import pytest

from tests.sdp_harness import load_plugin


def wait_until(predicate, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate(), 'timed out waiting for async operation'


class Simulator(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port=0):
        super().__init__(('127.0.0.1', port), Handler)
        self.live = set()
        self.accepted = 0
        self.registers = {0: 1234, 1: 0x1234, 2: 0x5678}
        self.coils = {0: True}
        self.requests = []
        self.drop_next = False
        self.hold = False
        self.silent_units = set()
        self.gateway_errors = {}  # unit -> exception code answered to every request
        self.size = 100
        self.write_errors = []
        self.delay = 0.0
        self.busy = self.max_busy = 0
        self.busy_guard = threading.Lock()
        self.release = threading.Event()
        self.thread = threading.Thread(target=self.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.release.set()
        for connection in list(self.live):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class Handler(socketserver.BaseRequestHandler):
    def read_exact(self, count):
        data = b''
        while len(data) < count:
            chunk = self.request.recv(count - len(data))
            if not chunk:
                raise EOFError
            data += chunk
        return data

    def occupy(self, seconds):
        """Take ``seconds`` for a request and record how many requests are being served at once."""
        with self.server.busy_guard:
            self.server.busy += 1
            self.server.max_busy = max(self.server.max_busy, self.server.busy)
        time.sleep(seconds)
        with self.server.busy_guard:
            self.server.busy -= 1

    def handle(self):
        self.server.live.add(self.request)
        self.server.accepted += 1
        try:
            while True:
                header = self.read_exact(7)
                tid, protocol, length, unit = struct.unpack('>HHHB', header)
                pdu = self.read_exact(length - 1)
                function = pdu[0]
                self.server.requests.append((unit, function))
                if self.server.hold:
                    self.server.release.wait()
                    return
                if self.server.drop_next:
                    self.server.drop_next = False
                    self.request.shutdown(socket.SHUT_RDWR)
                    return
                if unit in self.server.silent_units:
                    continue
                if self.server.delay:
                    self.occupy(self.server.delay)
                address, count = struct.unpack('>HH', pdu[1:5])
                if unit in self.server.gateway_errors:
                    reply = bytes([function | 0x80, self.server.gateway_errors[unit]])
                elif address + count > self.server.size:
                    reply = bytes([function | 0x80, 2])
                elif function in (3, 4):
                    values = [self.server.registers.get(address + offset, 0) for offset in range(count)]
                    reply = bytes([function, count * 2]) + struct.pack('>' + 'H' * count, *values)
                elif function in (1, 2):
                    packed = bytearray((count + 7) // 8)
                    for offset in range(count):
                        if self.server.coils.get(address + offset, False):
                            packed[offset // 8] |= 1 << (offset % 8)
                    reply = bytes([function, len(packed)]) + packed
                elif function in (5, 16) and self.server.write_errors:
                    reply = bytes([function | 0x80, self.server.write_errors.pop(0)])
                elif function == 5:
                    self.server.coils[address] = count == 0xFF00
                    reply = pdu
                elif function == 16:
                    values = struct.unpack('>' + 'H' * count, pdu[6:])
                    for offset, value in enumerate(values):
                        self.server.registers[address + offset] = value
                    reply = pdu[:5]
                else:
                    reply = bytes([function | 0x80, 1])
                self.request.sendall(struct.pack('>HHHB', tid, protocol, len(reply) + 1, unit) + reply)
        except (EOFError, OSError):
            return
        finally:
            self.server.live.discard(self.request)


ITEMS = """
dev:
    value:
        type: num
        modBusAddress: 0
        modBusFactor: 0.1
        modBusDirection: read_write
    coil:
        type: bool
        modBusAddress: 0
        modBusObjectType: Coil
        modBusDirection: read_write
    input:
        type: num
        modBusAddress: 1
        modBusObjectType: InputRegister
    discrete:
        type: bool
        modBusAddress: 0
        modBusObjectType: DiscreteInput
    poll:
        type: bool
        modbusPoll: true
"""


@pytest.fixture
def simulator():
    server = Simulator()
    try:
        yield server
    finally:
        server.close()


def rig_for(tmp_path, simulator, cycle=1, items=ITEMS, **params):
    return load_plugin(
        str(tmp_path),
        'plugins.modbus',
        'Modbus',
        items,
        params={'host': '127.0.0.1', 'port': simulator.server_address[1], 'cycle': cycle, 'slaveUnit': 7, **params},
    )


@pytest.mark.parametrize('cycle', [1, 0, -1])
def test_reads_writes_and_clean_shutdown(tmp_path, simulator, cycle):
    rig = rig_for(tmp_path, simulator, cycle=cycle)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        if cycle >= 0:
            time.sleep(0.1)
            assert simulator.requests == []
            if cycle == 0:
                rig.item('dev.poll')(True, 'test')
            else:
                rig.job(plugin._scheduler_name()).fire()
        wait_until(lambda: rig.item('dev.value')() == 123.4)
        wait_until(lambda: rig.item('dev.coil')() is True)
        wait_until(lambda: rig.item('dev.input')() == 0x1234)
        wait_until(lambda: rig.item('dev.discrete')() is True)
        assert all(unit == 7 for unit, _ in simulator.requests)
        # Freeze read acquisition to make external write assertions deterministic.
        plugin.run_asyncio_coro(cancel_reader(plugin))
        rig.item('dev.value')(43.2, 'test')
        wait_until(lambda: simulator.registers[0] == 432)
        rig.item('dev.coil')(False, 'test')
        wait_until(lambda: simulator.coils[0] is False)
        assert not any(function == 6 for _, function in simulator.requests)
    finally:
        plugin.stop()
    assert not plugin.pluginThread.is_alive()
    assert plugin._aclient is None
    assert not plugin._write_tasks
    assert not [msg for msg in rig.logs.messages() if 'exception' in msg.lower() or 'failed' in msg.lower()]


async def cancel_reader(plugin):
    if plugin._reader_task:
        plugin._reader_task.cancel()
        await asyncio.gather(plugin._reader_task, return_exceptions=True)


def test_disabled_reads_do_not_connect(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator, cycle=0, items='dev:\n    value:\n        type: num\n        modBusAddress: 0\n')
    try:
        rig.plugin.run()
        assert rig.plugin._connection_task is None
        assert rig.plugin._reader_task is None
        assert not rig.scheduler.jobs
        assert not rig.plugin.connected
        assert simulator.requests == []
    finally:
        rig.plugin.stop()


def test_reconnect_after_connection_drop(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        plugin._trigger_async_read()
        wait_until(lambda: rig.item('dev.value')() == 123.4)
        wait_until(lambda: plugin._scheduled_read_task.done())
        simulator.drop_next = True
        plugin._trigger_async_read()
        wait_until(lambda: not simulator.drop_next)
        wait_until(lambda: plugin._scheduled_read_task.done())
        wait_until(lambda: plugin.connected and plugin._aclient is not None)
        simulator.registers[0] = 789
        plugin._trigger_async_read()
        wait_until(lambda: rig.item('dev.value')() == 78.9)
    finally:
        plugin.stop()


def test_reconnect_after_outage_keeps_a_single_connection(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator)
    plugin = rig.plugin
    port = simulator.server_address[1]
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        simulator.close()
        wait_until(lambda: not plugin.connected)
        time.sleep(1.5)
        revived = Simulator(port)
        try:
            wait_until(lambda: plugin.connected and revived.live, timeout=10)
            time.sleep(1.5)
            plugin._trigger_async_read()
            wait_until(lambda: plugin._scheduled_read_task.done())
            assert len(revived.live) == 1
            assert revived.accepted == 1
        finally:
            revived.close()
    finally:
        plugin.stop()


def test_crontab_and_restart(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator, cycle=0, crontab='* * * *')
    plugin = rig.plugin
    for expected in (123.4, 56.7):
        simulator.registers[0] = round(expected * 10)
        try:
            plugin.run()
            wait_until(lambda: plugin.connected)
            assert rig.job(plugin._scheduler_name()) is not None
            rig.job(plugin._scheduler_name()).fire()
            wait_until(lambda: rig.item('dev.value')() == expected)
        finally:
            plugin.stop()
        assert not plugin.pluginThread.is_alive()
        assert not rig.scheduler.jobs


def test_write_only_mode_and_self_callback(tmp_path, simulator):
    rig = rig_for(
        tmp_path,
        simulator,
        cycle=0,
        items="""
dev:
    value:
        type: num
        modBusAddress: 0
        modBusDirection: write
""",
    )
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        rig.item('dev.value')(999, plugin.get_fullname())
        time.sleep(0.1)
        assert simulator.requests == []
        rig.item('dev.value')(555, 'test')
        wait_until(lambda: simulator.registers[0] == 555)
        assert all(function == 16 for _, function in simulator.requests)
    finally:
        plugin.stop()


def test_overlapping_read_triggers_are_coalesced(tmp_path, simulator):
    rig = rig_for(tmp_path, simulator)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        plugin._read_inter_request_delay = 0.1
        plugin._trigger_async_read()
        original = plugin._scheduled_read_task
        plugin._trigger_async_read()
        assert plugin._scheduled_read_task is original
        wait_until(lambda: original.done())
        assert len(simulator.requests) == 4
    finally:
        plugin.stop()


def test_cancelling_the_reader_during_a_request_stops_it(tmp_path, simulator):
    simulator.hold = True
    rig = rig_for(tmp_path, simulator, cycle=-1)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: simulator.requests)
        plugin.run_asyncio_coro(cancel_reader(plugin), timeout=3)
        assert plugin._reader_task.done()
    finally:
        plugin.stop()


def test_cancelling_a_write_during_a_request_is_not_an_error(tmp_path, simulator):
    simulator.hold = True
    rig = rig_for(tmp_path, simulator, cycle=1)
    plugin = rig.plugin
    try:
        plugin.run()
        wait_until(lambda: plugin.connected)
        rig.item('dev.coil')(True, 'test')
        wait_until(lambda: simulator.requests)
        wait_until(lambda: plugin._write_tasks)
        write_tasks = list(plugin._write_tasks)
        plugin.run_asyncio_coro(cancel_tasks(write_tasks), timeout=3)
        assert all(task.cancelled() for task in write_tasks)
    finally:
        plugin.stop()
    assert not [msg for msg in rig.logs.messages() if 'exception' in msg.lower() or 'failed' in msg.lower()]


async def cancel_tasks(tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
