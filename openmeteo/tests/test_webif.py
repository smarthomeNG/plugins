"""Data for the automatic update of the web interface."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from plugins.openmeteo.webif import WebInterface


def item(path, value, changed=None):
    return SimpleNamespace(property=SimpleNamespace(path=path, value=value, last_update=changed, last_change=changed))


def make_webif(*items, alive=True):
    webif = WebInterface.__new__(WebInterface)
    webif.plugin = SimpleNamespace(alive=alive)
    webif._get_items = lambda: list(items)
    webif._get_last_fetch = lambda: 'now'
    return webif


def test_items_info_gives_value_and_times_of_each_item():
    webif = make_webif(item('a.number', 1.5, datetime(2026, 1, 2, 3, 4, 5)), item('a.dict', {'x': 1}))

    data = json.loads(webif.get_data_html('items_info'))

    assert data['_status'] == 'alive'
    assert data['_last_fetch'] == 'now'
    assert data['items']['a.number'] == {
        'value': 1.5,
        'last_update': '02.01.2026 03:04:05',
        'last_change': '02.01.2026 03:04:05',
    }
    assert data['items']['a.dict'] == {'value': '{"x": 1}', 'last_update': '-', 'last_change': '-'}


def test_items_info_of_stopped_plugin():
    data = json.loads(make_webif(alive=False).get_data_html('items_info'))

    assert data['_status'] == 'stopped'


@pytest.mark.parametrize('dataset', [None, 'unknown'])
def test_other_datasets_give_no_data(dataset):
    assert make_webif().get_data_html(dataset) == {}
