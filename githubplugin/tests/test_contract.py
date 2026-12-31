"""Contract tests for the githubplugin."""

from plugins.githubplugin import GithubPlugin
from tests.mock.core import MockSmartHome
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest

import tempfile


class TestGithubPlugin(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = GithubPlugin

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.sh = MockSmartHome()
        self.sh._base_dir = base.name
        super().setUp()
