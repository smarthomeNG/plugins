#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""
Tests for plugins/matter/sidecar.py (NodeSidecar) with real child
processes - a small Python script stands in for the Node.js entry file -
plus both concrete sidecars' command lines and the bridge identity.
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

import psutil

from plugins.matter.bridge.sidecar import (
    DEFAULT_BRIDGE_UNIQUE_ID,
    MAX_BASIC_INFORMATION_STRING,
    BridgeSidecarSettings,
    MatterBridgeSidecar,
    bridge_unique_id,
)
from plugins.matter.role import Backoff
from plugins.matter.server.sidecar import MatterServerSidecar, ServerSidecarSettings, connect_host
from plugins.matter.sidecar import NodeSidecar, SidecarStartError

SCRIPT = textwrap.dedent(
    """
    import sys, time
    mode = sys.argv[1]
    print('booting', flush=True)
    print('READY now', flush=True)
    if mode == 'crash':
        sys.exit(3)
    time.sleep(60)
    """
)


class ScriptSidecar(NodeSidecar):
    LABEL = 'test sidecar'
    LOG_PREFIX = '[test]'
    READY_MARKER = 'READY'
    PIDFILE_NAME = 'test.pid'
    MISSING_ENTRY_HINT = 'test hint.'

    def __init__(self, entry_path, storage_path, mode='run', node_binary=sys.executable):
        super().__init__(node_binary, entry_path, storage_path)
        self.mode = mode

    def _build_args(self):
        return [self.entry_path, self.mode]


class _SidecarTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.storage = os.path.join(tmp.name, 'storage')
        self.entry = os.path.join(tmp.name, 'entry.py')
        with open(self.entry, 'w') as f:
            f.write(SCRIPT)


class TestStartStop(_SidecarTest):
    async def test_start_waits_for_readiness_and_records_the_pid(self):
        sidecar = ScriptSidecar(self.entry, self.storage)
        await sidecar.start()
        self.addAsyncCleanup(sidecar.stop)

        self.assertTrue(sidecar.running)
        with open(sidecar.pidfile_path) as f:
            self.assertEqual(int(f.read()), sidecar._process.pid)

    async def test_stop_terminates_and_removes_the_pidfile(self):
        sidecar = ScriptSidecar(self.entry, self.storage)
        await sidecar.start()
        pid = sidecar._process.pid

        await sidecar.stop()

        self.assertFalse(sidecar.running)
        self.assertFalse(os.path.exists(sidecar.pidfile_path))
        self.assertFalse(psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE)

    async def test_missing_entry_file_is_a_start_error(self):
        sidecar = ScriptSidecar(self.entry + '.missing', self.storage)

        with self.assertRaises(SidecarStartError) as caught:
            await sidecar.start()

        self.assertIn('test hint.', str(caught.exception))

    async def test_missing_node_binary_is_a_start_error(self):
        sidecar = ScriptSidecar(self.entry, self.storage, node_binary='/nonexistent/node')

        with self.assertRaises(SidecarStartError):
            await sidecar.start()


class TestStaleProcess(_SidecarTest):
    async def test_leftover_process_of_this_entry_is_terminated_before_start(self):
        os.makedirs(self.storage)
        leftover = subprocess.Popen([sys.executable, self.entry, 'run'], stdout=subprocess.DEVNULL)
        self.addCleanup(leftover.kill)
        sidecar = ScriptSidecar(self.entry, self.storage)
        with open(sidecar.pidfile_path, 'w') as f:
            f.write(str(leftover.pid))

        await sidecar.start()
        self.addAsyncCleanup(sidecar.stop)

        self.assertIsNotNone(await asyncio.to_thread(leftover.wait, 15))
        self.assertNotEqual(sidecar._process.pid, leftover.pid)

    async def test_unrelated_process_in_pidfile_is_left_alone(self):
        os.makedirs(self.storage)
        sidecar = ScriptSidecar(self.entry, self.storage)
        with open(sidecar.pidfile_path, 'w') as f:
            f.write(str(os.getpid()))

        await sidecar.start()
        self.addAsyncCleanup(sidecar.stop)

        self.assertTrue(psutil.pid_exists(os.getpid()))


class TestSupervise(_SidecarTest):
    async def test_crashed_process_is_restarted(self):
        sidecar = ScriptSidecar(self.entry, self.storage, mode='crash')
        await sidecar.start()
        first_pid = sidecar._process.pid
        supervisor = asyncio.create_task(sidecar.supervise(Backoff(schedule=(0,))))

        restarted = False
        for _ in range(200):
            if sidecar._process is not None and sidecar._process.pid != first_pid:
                restarted = True
                break
            await asyncio.sleep(0.02)
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        await sidecar.stop()

        self.assertTrue(restarted)

    async def test_requested_restart_replaces_the_process_without_backoff(self):
        sidecar = ScriptSidecar(self.entry, self.storage)
        await sidecar.start()
        first_pid = sidecar.pid
        supervisor = asyncio.create_task(sidecar.supervise(Backoff(schedule=(30,))))
        self.addAsyncCleanup(sidecar.stop)
        self.addAsyncCleanup(asyncio.gather, supervisor, return_exceptions=True)
        self.addCleanup(supervisor.cancel)

        with self.assertNoLogs(sidecar.logger, level='WARNING'):
            await sidecar.restart()
            for _ in range(200):
                if sidecar.running and sidecar.pid != first_pid:
                    break
                await asyncio.sleep(0.02)

        self.assertTrue(sidecar.running)
        self.assertNotEqual(sidecar.pid, first_pid)
        self.assertFalse(psutil.pid_exists(first_pid) and psutil.Process(first_pid).status() != psutil.STATUS_ZOMBIE)

    async def test_failing_restart_keeps_supervising(self):
        sidecar = ScriptSidecar(self.entry, self.storage, mode='crash')
        await sidecar.start()
        os.rename(self.entry, self.entry + '.away')
        supervisor = asyncio.create_task(sidecar.supervise(Backoff(schedule=(0,))))

        await asyncio.sleep(0.5)
        self.assertFalse(supervisor.done())

        os.rename(self.entry + '.away', self.entry)
        sidecar.mode = 'run'
        for _ in range(200):
            if sidecar.running:
                break
            await asyncio.sleep(0.02)
        running = sidecar.running
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        await sidecar.stop()

        self.assertTrue(running)


class TestCommandLines(unittest.TestCase):
    def test_server_args(self):
        sidecar = MatterServerSidecar(
            'node',
            '/p/MatterServer.js',
            '/s',
            ServerSidecarSettings(port=5580, primary_interface='eth0', bluetooth_adapter='0', enable_test_net_dcl=True),
        )

        args = sidecar._build_args()

        self.assertEqual(args[:5], ['/p/MatterServer.js', '--port', '5580', '--storage-path', '/s'])
        self.assertIn('--enable-test-net-dcl', args)
        self.assertEqual(args[args.index('--primary-interface') + 1], 'eth0')
        self.assertEqual(args[args.index('--bluetooth-adapter') + 1], '0')

    def test_server_listens_on_localhost_by_default(self):
        args = MatterServerSidecar('node', '/p/MatterServer.js', '/s', ServerSidecarSettings(port=5580))._build_args()

        self.assertEqual(args[args.index('--listen-address') + 1], '127.0.0.1')

    def test_every_listen_address_is_passed(self):
        settings = ServerSidecarSettings(port=5580, listen_addresses=('127.0.0.1', '192.168.1.5'))

        args = MatterServerSidecar('node', '/p/MatterServer.js', '/s', settings)._build_args()

        self.assertEqual(
            [args[i + 1] for i, arg in enumerate(args) if arg == '--listen-address'], ['127.0.0.1', '192.168.1.5']
        )

    def test_no_listen_address_means_all_interfaces(self):
        settings = ServerSidecarSettings(port=5580, listen_addresses=())

        args = MatterServerSidecar('node', '/p/MatterServer.js', '/s', settings)._build_args()

        self.assertNotIn('--listen-address', args)


class TestConnectHost(unittest.TestCase):
    def test_loopback_in_the_list_is_used(self):
        self.assertEqual(connect_host(('192.168.1.5', '127.0.0.1')), '127.0.0.1')

    def test_ipv6_loopback_is_bracketed(self):
        self.assertEqual(connect_host(('::1',)), '[::1]')

    def test_all_interfaces_is_reached_through_loopback(self):
        self.assertEqual(connect_host(()), '127.0.0.1')
        self.assertEqual(connect_host(('0.0.0.0',)), '127.0.0.1')
        self.assertEqual(connect_host(('::',)), '[::1]')

    def test_without_loopback_the_first_address_is_used(self):
        self.assertEqual(connect_host(('192.168.1.5', 'fd00::5')), '192.168.1.5')

    def test_interface_names_are_skipped(self):
        self.assertEqual(connect_host(('eth0', 'fd00::5')), '[fd00::5]')

    def test_only_interface_names_fall_back_to_loopback(self):
        self.assertEqual(connect_host(('eth0',)), '127.0.0.1')


class TestBridgeCommandLines(unittest.TestCase):
    def test_bridge_args_carry_storage_as_key_value_and_the_unique_id(self):
        sidecar = MatterBridgeSidecar(
            'node',
            '/p/bridge.js',
            '/s',
            BridgeSidecarSettings(
                matter_port=5560,
                control_port=5561,
                passcode=1,
                discriminator=2,
                vendor_id=3,
                product_id=4,
                unique_id='shng-bridge-x',
            ),
        )

        args = sidecar._build_args()

        self.assertIn('--storage-path=/s', args)
        self.assertEqual(args[args.index('--unique-id') + 1], 'shng-bridge-x')
        self.assertNotIn('--primary-interface', args)

    def test_bridge_args_carry_vendor_and_product_id(self):
        sidecar = MatterBridgeSidecar(
            'node',
            '/p/bridge.js',
            '/s',
            BridgeSidecarSettings(
                matter_port=5560, control_port=5561, passcode=1, discriminator=2, vendor_id=65521, product_id=32774
            ),
        )

        args = sidecar._build_args()

        self.assertEqual(args[args.index('--vendor-id') + 1], '65521')
        self.assertEqual(args[args.index('--product-id') + 1], '32774')


class TestBridgeUniqueId(unittest.TestCase):
    def test_default_instance_keeps_the_existing_identity(self):
        self.assertEqual(bridge_unique_id(''), DEFAULT_BRIDGE_UNIQUE_ID)

    def test_named_instance_is_readable(self):
        self.assertEqual(bridge_unique_id('garage'), 'shng-bridge-garage')

    def test_long_instance_names_fit_and_stay_distinct(self):
        first = bridge_unique_id('a_really_long_instance_name_one')
        second = bridge_unique_id('a_really_long_instance_name_two')

        self.assertLessEqual(len(first), MAX_BASIC_INFORMATION_STRING)
        self.assertLessEqual(len(second), MAX_BASIC_INFORMATION_STRING)
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith('shng-bridge-a_really'))


if __name__ == '__main__':
    unittest.main()
