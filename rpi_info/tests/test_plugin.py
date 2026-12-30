#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Reading of values by the rpi_info plugin, with replaced system commands."""

import subprocess
import tempfile
import unittest
from unittest import mock

import cherrypy

from plugins.rpi_info import RPi_Info
from plugins.rpi_info.webif import WebInterface
from tests.sdp_harness import load_plugin

ITEMS = """
pi:
    clock:
        type: num
        rpiinfo_func: frequency
    under_voltage:
        type: bool
        rpiinfo_func: under_voltage
    was_throttled:
        type: bool
        rpiinfo_func: throttled_last_reboot
    update:
        type: bool
        rpiinfo_sys: update
"""


class TestValues(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, replacement in (('_is_rpi', lambda plugin: True), ('_call', staticmethod(self.call))):
            patcher = mock.patch.object(RPi_Info, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.answers = {'get_throttled': 'throttled=0x20001', 'measure_clock arm': 'frequency(48)=1500398464'}
        self.calls = []
        self.rig = load_plugin(tmp.name, 'plugins.rpi_info', 'RPi_Info', ITEMS)
        self.plugin = self.rig.plugin
        self.plugin.alive = True

    def call(self, cmd, arg):
        self.calls.append(arg)
        answer = self.answers[arg]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def values(self):
        return [self.rig.item(f'pi.{name}')() for name in ('clock', 'under_voltage', 'was_throttled')]

    def test_values_are_read_with_one_query_of_the_flags(self):
        self.plugin.poll_device()
        self.assertEqual([1500, True, True], self.values())
        self.assertEqual(1, self.calls.count('get_throttled'))

    def test_failure_keeps_values_is_logged_once_and_does_not_stop_the_polling(self):
        self.plugin.poll_device()
        self.answers['get_throttled'] = subprocess.TimeoutExpired('vcgencmd', 10)
        self.answers['measure_clock arm'] = 'frequency(48)=600000000'
        with mock.patch.object(self.plugin.logger, 'warning') as warning:
            self.plugin.poll_device()
            self.plugin.poll_device()
        self.assertEqual([600, True, True], self.values())
        self.assertEqual(2, warning.call_count)
        self.answers['get_throttled'] = 'throttled=0x0'
        self.plugin.poll_device()
        self.assertEqual([600, False, False], self.values())

    def test_update_item_reads_the_values_and_is_reset(self):
        self.rig.item('pi.update')(True, 'test')
        self.assertEqual(1500, self.rig.item('pi.clock')())
        self.assertFalse(self.rig.item('pi.update')())
        self.assertEqual(1, self.calls.count('get_throttled'))

    def test_suspended_plugin_reads_nothing(self):
        self.plugin.suspend(True)
        self.plugin.poll_device()
        self.assertEqual([], self.calls)
        self.plugin.suspend(False)
        self.plugin.poll_device()
        self.assertEqual(1500, self.rig.item('pi.clock')())

    def test_removed_item_is_not_set_anymore(self):
        item = self.rig.item('pi.clock')
        self.plugin.remove_item(item)
        self.plugin.poll_device()
        self.assertEqual(0, item())

    def test_web_interface_changes_the_state_by_post_only(self):
        webif = WebInterface.__new__(WebInterface)
        webif.plugin = self.plugin
        request = mock.Mock(method='GET', headers={'X-Requested-With': 'XMLHttpRequest'})
        with mock.patch.object(cherrypy, 'request', request):
            with self.assertRaises(cherrypy.HTTPError):
                webif.suspend()
            self.assertFalse(self.plugin.suspended)
            request.method = 'POST'
            webif.suspend()
        self.assertTrue(self.plugin.suspended)
