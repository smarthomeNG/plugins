"""Contract tests of the executor plugin."""

import unittest
from unittest import mock

from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest

from plugins.executor import Executor


class TestExecutorContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Executor
    PLUGIN_INIT_PARAMS = {'scripts': 'executor_scripts', 'script_entries': 6}

    def setUp(self):
        patcher = mock.patch('os.makedirs')
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()


if __name__ == '__main__':
    unittest.main()
