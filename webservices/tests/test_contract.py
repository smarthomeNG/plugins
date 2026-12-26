from pathlib import Path
from unittest.mock import MagicMock, patch

from lib.item import Items
from lib.module import Modules
from plugins.webservices import WebServices
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestWebServicesContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = WebServices
    PLUGIN_INIT_PARAMS = {'mode': 'all', 'use_service_auth': False}

    def setUp(self):
        http = MagicMock()
        http.gtemplates_dir = str(Path(__file__).resolve().parents[3] / 'modules' / 'http' / 'webif' / 'gtemplates')
        modules = MagicMock()
        modules.get_module.side_effect = lambda name: http if name == 'http' else None
        item_patch = patch.object(Items, 'get_instance', return_value=MagicMock(spec=Items))
        module_patch = patch.object(Modules, 'get_instance', return_value=modules)
        item_patch.start()
        module_patch.start()
        self.addCleanup(item_patch.stop)
        self.addCleanup(module_patch.stop)
        super().setUp()
