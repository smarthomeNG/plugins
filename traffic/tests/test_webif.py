"""The web interface shows the routes, queries them and tests any route."""

import json
import pathlib

import jinja2

from .. import webif
from .base import HOME, NAME, FakeResponse, TrafficTestBase

BASE = jinja2.DictLoader(
    {
        'base_plugin.html': '{% block pluginscripts %}{% endblock %}{% block headtable %}{% endblock %}'
        '{{ tab1title }}{% block bodytab1 %}{% endblock %}'
        '{{ tab2title }}{% block bodytab2 %}{% endblock %}'
    }
)

ITEMS = f"""
verkehr:
    arbeit:
        struct: {NAME}.route
        traffic_destination: '<b>Hauptmarkt</b>'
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


class TestWebif(TrafficTestBase):
    def setUp(self) -> None:
        self.rig = self.load(ITEMS, language='en')
        self.web = web(self.rig.plugin)

    def test_index(self) -> None:
        page = self.web.index()

        self.assertIn('<td class="py-1">en</td>', page)
        self.assertIn('traffic-routes-body', page)
        self.assertIn('traffic-query-destination', page)

    def test_data_lists_routes(self) -> None:
        data = json.loads(self.web.get_data_html())

        self.assertTrue(data['alive'])
        self.assertEqual(['verkehr.arbeit'], [route['path'] for route in data['routes']])
        self.assertEqual('<b>Hauptmarkt</b>', data['routes'][0]['destination'])

    def test_update_queries_route(self) -> None:
        answer = json.loads(self.web.update(route='verkehr.arbeit'))
        self.settle(self.rig)

        self.assertEqual({'queued': True}, answer)
        self.assertEqual(1800, self.rig.item('verkehr.arbeit.travel_time')())
        data = json.loads(self.web.get_data_html())
        self.assertEqual(1800, data['routes'][0]['values']['travel_time'])
        self.assertTrue(data['routes'][0]['last_update'])

    def test_update_of_unknown_route(self) -> None:
        self.assertEqual({'queued': False}, json.loads(self.web.update(route='verkehr')))

    def test_query(self) -> None:
        answer = json.loads(self.web.query(origin='A', destination='B', mode='drive'))

        self.assertEqual(1800, answer['values']['travel_time'])
        self.assertEqual('A3', answer['route']['summary'])
        self.assertEqual([], self.rig.item('verkehr.arbeit.warnings')(), 'items are not set')

    def test_query_without_destination_ends_at_the_location(self) -> None:
        answer = json.loads(self.web.query(origin='A', destination=' '))

        self.assertEqual(1800, answer['values']['travel_time'])
        body = self.session(self.rig).calls[0]['json']
        self.assertEqual({'location': {'latLng': {'latitude': HOME[0], 'longitude': HOME[1]}}}, body['destination'])

    def test_query_without_origin_and_destination(self) -> None:
        self.assertEqual({'error': 'no origin and no destination given'}, json.loads(self.web.query(origin=' ')))
        self.assertEqual([], self.session(self.rig).calls)

    def test_query_error(self) -> None:
        self.session(self.rig).default = FakeResponse(429, {'error': {'message': 'quota exceeded'}})

        answer = json.loads(self.web.query(origin='A', destination='B'))

        self.assertEqual({'error': 'Routes API answered HTTP 429: quota exceeded'}, answer)

    def test_query_of_stopped_plugin(self) -> None:
        self.rig.plugin.stop()

        self.assertEqual({'error': 'plugin is not running'}, json.loads(self.web.query(destination='B')))
