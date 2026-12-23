"""Contract tests for the ws4smartvisu plugin."""

import sys
import tempfile
from pathlib import Path

from plugins.ws4smartvisu import WS4SmartVISU
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestWS4SmartVISU(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = WS4SmartVISU

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        Path(directory.name, 'index.php').touch()
        self.PLUGIN_INIT_PARAMS = {
            'ip': '127.0.0.1',
            'port': 0,
            'use_tls': False,
            'tls_port': 0,
            'tls_cert': 'shng.cer',
            'tls_key': 'shng.key',
            'smartvisu_path': directory.name,
            'php_path': sys.executable,
        }
        super().setUp()
