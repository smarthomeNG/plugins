import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

from plugins.vacations import Vacations
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest


class TestVacationsContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = Vacations
    PLUGIN_INIT_PARAMS = {'cycle': 21600}

    def setUp(self):
        api = patch('ferien.all_vacations', return_value=[])
        api.start()
        self.addCleanup(api.stop)
        super().setUp()


@pytest.mark.parametrize(
    ('body', 'expected'),
    [('', "ferien-api.de failed with http code = '429'"), ('retry later', "429'\nError: retry later")],
)
def test_api_error_reports_only_available_details(monkeypatch, caplog, body, expected):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')
    plugin._vacation_list = {'BY': ['existing']}
    monkeypatch.setattr(requests, 'get', lambda *args, **kwargs: SimpleNamespace(status_code=429, text=body))

    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        plugin._update_vacations()

    assert len(caplog.records) == 1
    assert expected in caplog.records[0].getMessage()
    if not body:
        assert '\nError:' not in caplog.records[0].getMessage()
    assert plugin._vacation_list == {'BY': ['existing']}


def test_empty_exception_still_reports_error_type(monkeypatch, caplog):
    plugin = Vacations.__new__(Vacations)
    plugin.logger = logging.getLogger('test.vacations')

    def fail():
        raise ValueError()

    monkeypatch.setattr('ferien.all_vacations', fail)
    with caplog.at_level(logging.ERROR, logger='test.vacations'):
        plugin._update_vacations()

    assert caplog.records[0].getMessage().endswith('ValueError')
