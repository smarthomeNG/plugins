"""The web interface shows the device state and the items, and queries OIDs."""

import json
import pathlib

import jinja2
from x690.types import OctetString

from plugins.snmp import webif
from plugins.snmp.tests.base import SnmpTestBase

DESCR = '1.3.6.1.2.1.1.1.0'

BASE = jinja2.DictLoader(
    {
        'base_plugin.html': '{% block pluginscripts %}{% endblock %}{% block headtable %}{% endblock %}'
        '{{ tab1title }}{% block bodytab1 %}{% endblock %}'
        '{{ tab2title }}{% block bodytab2 %}{% endblock %}'
    }
)

ITEMS = f"""
dev:
    descr:
        type: str
        snmp_oid: '{DESCR}'
"""


def web(plugin) -> webif.WebInterface:
    """Web interface of ``plugin`` rendering the plugin template into a minimal base page."""
    templates = pathlib.Path(webif.__file__).parent / 'templates'
    env = jinja2.Environment(
        loader=jinja2.ChoiceLoader([BASE, jinja2.FileSystemLoader(templates)]),
        autoescape=lambda name: name == 'index.html',
    )
    env.globals['_'] = lambda text, vars=None: text
    interface = webif.WebInterface.__new__(webif.WebInterface)
    interface.plugin = plugin
    interface.logger = plugin.logger
    interface.tplenv = env
    return interface


class TestWebif(SnmpTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.agent.values = {DESCR: OctetString(b'<b>MFC</b>')}
        self.rig = self.load(ITEMS)

    def test_index_shows_device(self) -> None:
        page = web(self.rig.plugin).index()

        self.assertIn(f'127.0.0.1:{self.agent.port}', page)
        self.assertIn('snmp-items-body', page)
        self.assertIn('snmp-query-oid', page)

    def test_data_lists_items_with_values(self) -> None:
        self.poll(self.rig)

        data = json.loads(web(self.rig.plugin).get_data_html())

        self.assertTrue(data['reachable'])
        self.assertEqual(
            [{'path': 'dev.descr', 'oid': DESCR, 'prop': 'string', 'value': '<b>MFC</b>', 'error': ''}],
            [{key: value for key, value in item.items() if key != 'last_update'} for item in data['items']],
        )

    def test_query_returns_json(self) -> None:
        answer = json.loads(web(self.rig.plugin).query(oid=DESCR))

        self.assertEqual('<b>MFC</b>', answer['rows'][0]['value'])

    def test_walk_mode(self) -> None:
        answer = json.loads(web(self.rig.plugin).query(oid='1.3.6.1.2.1.1', mode='walk'))

        self.assertEqual([DESCR], [row['oid'] for row in answer['rows']])
