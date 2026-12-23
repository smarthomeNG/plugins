#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""The plugin passes the names in smartVISU's config.ini to the websocket module."""

import logging
import tempfile
import types
import unittest
from pathlib import Path

import tests.common as common

common.register_shng_log_levels()

from lib.trustednames import NamePolicy, TrustedNames
from modules.websocket import Websocket
from plugins.smartvisu import SmartVisu


class TestTrustedNames(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.module = Websocket.__new__(Websocket)
        self.module._trusted_names = TrustedNames(
            logging.getLogger('test.smartvisu'), [], lambda: NamePolicy.from_config([], 'reject')
        )

    def _trusts(self, *names):
        return [self.module._trusted_names.trusts_origin(f'https://{name}', None) for name in names]

    def _run(self, config, module=None):
        if config is not None:
            Path(self.dir, 'config.ini').write_text(config)
        plugin = SmartVisu.__new__(SmartVisu)
        plugin.logger = logging.getLogger('test.smartvisu')
        plugin.smartvisu_dir = self.dir
        plugin.mod_websocket = module or self.module
        plugin.trust_smartvisu_names()

    def test_names_from_config_ini_are_trusted(self):
        self._run('pages = "home"\nsv_hostname = "visu.example.org"\ndriver_address2 = "shng.example.org:2425"\n')
        self.assertEqual([True, True, False], self._trusts('visu.example.org', 'shng.example.org', 'evil.example'))

    def test_missing_or_empty_entries_trust_nothing(self):
        for config in ('pages = "home"\nsv_hostname = ""\n', None):
            with self.subTest(config=config):
                self._run(config)
                self.assertEqual([False], self._trusts('evil.example'))

    def test_core_without_name_check(self):
        self._run('sv_hostname = "visu.example.org"\n', types.SimpleNamespace())


if __name__ == '__main__':
    unittest.main()
