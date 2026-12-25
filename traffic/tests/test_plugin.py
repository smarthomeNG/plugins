"""Routes at items and get_route_info() of the traffic plugin, against a fake Routes API."""

import logging
import time
from datetime import datetime, timezone

import requests

from .. import API_URL, FIELD_MASK, item_values, parse_route, seconds, waypoint
from .base import APIKEY, HOME, NAME, FakeResponse, TrafficTestBase, api_route, ok

ITEMS = f"""
verkehr:
    arbeit:
        struct: {NAME}.route
        traffic_destination: 'Hauptmarkt 1, Nürnberg'

    oma:
        type: num
        traffic_origin: '49.5, 11.1'
        traffic_destination: '[49.4539, 11.0775]'
        traffic_mode: bicycle
        traffic_value: travel_time

        abfragen:
            type: bool
            traffic_value: update
            enforce_updates: true

        fehler:
            type: str
            traffic_value: error

    maut:
        traffic_destination: 'Wien'
        traffic_avoid:
          - tolls
          - highways

        abfragen:
            type: bool
            traffic_value: update
"""

ARBEIT = 'verkehr.arbeit'


class TestHelpers(TrafficTestBase):
    def test_waypoint_of_address(self) -> None:
        self.assertEqual({'address': 'Hauptmarkt 1, Nürnberg'}, waypoint(' Hauptmarkt 1, Nürnberg '))

    def test_waypoint_of_coordinates(self) -> None:
        expected = {'location': {'latLng': {'latitude': 49.45, 'longitude': -11.07}}}

        self.assertEqual(expected, waypoint('49.45,-11.07'))
        self.assertEqual(expected, waypoint('[49.45, -11.07]'))
        self.assertEqual(expected, waypoint((49.45, -11.07)))

    def test_waypoint_out_of_range_is_address(self) -> None:
        self.assertEqual({'address': '91, 11'}, waypoint('91, 11'))

    def test_empty_waypoint_is_an_error(self) -> None:
        with self.assertRaises(Exception):
            waypoint('  ')

    def test_seconds(self) -> None:
        self.assertEqual(1602, seconds('1602s'))
        self.assertEqual(2, seconds('1.5s'))

    def test_parse_route_with_traffic(self) -> None:
        info = parse_route(api_route(), 'A', 'B', traffic=True)

        self.assertEqual(1500, info['duration'])
        self.assertEqual(1800, info['duration_in_traffic'])
        self.assertEqual(25000, info['distance'])
        self.assertEqual('A3', info['summary'])
        self.assertEqual(['Links abbiegen', 'Auf <A3> fahren'], info['instructions'])
        self.assertEqual('<p>Links abbiegen</p><p>Auf &lt;A3&gt; fahren</p>', info['html_instructions'])
        self.assertEqual('<p>Mautpflichtige Straße</p>', info['html_warnings'])
        self.assertEqual(('A', 'B'), (info['start_address'], info['end_address']))
        self.assertEqual((HOME[0], HOME[1]), (info['start_location_lat'], info['start_location_lon']))
        self.assertEqual((49.4539, 11.0775), (info['end_location_lat'], info['end_location_lon']))

    def test_parse_route_without_traffic(self) -> None:
        info = parse_route(api_route(duration='900s', static=None), 'A', 'B', traffic=False)

        self.assertEqual(900, info['duration'])
        self.assertNotIn('duration_in_traffic', info)

    def test_item_values(self) -> None:
        values = item_values(parse_route(api_route(), 'A', 'B', traffic=True))

        self.assertEqual((1800, 1500, 300), (values['travel_time'], values['travel_time_static'], values['delay']))

    def test_delay_is_never_negative(self) -> None:
        values = item_values(parse_route(api_route(duration='1400s'), 'A', 'B', traffic=True))

        self.assertEqual(0, values['delay'])


class TestRoutes(TrafficTestBase):
    def setUp(self) -> None:
        self.rig = self.load(ITEMS)
        self.plugin = self.traffic(self.rig)
        self.api = self.session(self.rig)

    def test_routes_are_registered(self) -> None:
        self.assertEqual(
            {
                ARBEIT: {'origin': None, 'destination': 'Hauptmarkt 1, Nürnberg', 'mode': 'DRIVE', 'avoid': []},
                'verkehr.oma': {
                    'origin': '49.5, 11.1',
                    'destination': '[49.4539, 11.0775]',
                    'mode': 'BICYCLE',
                    'avoid': [],
                },
                'verkehr.maut': {
                    'origin': None,
                    'destination': 'Wien',
                    'mode': 'DRIVE',
                    'avoid': ['tolls', 'highways'],
                },
            },
            self.plugin.routes(),
        )
        self.assertEqual([], self.warnings(self.rig))

    def test_no_query_on_start(self) -> None:
        self.assertEqual([], self.api.calls)

    def test_update_item_queries_route(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual(1, len(self.api.calls))
        call = self.api.calls[0]
        self.assertEqual(API_URL, call['url'])
        self.assertEqual(10, call['timeout'])
        self.assertEqual(
            {'Content-Type': 'application/json', 'X-Goog-Api-Key': APIKEY, 'X-Goog-FieldMask': FIELD_MASK},
            call['headers'],
        )
        self.assertEqual(
            {
                'origin': {'location': {'latLng': {'latitude': HOME[0], 'longitude': HOME[1]}}},
                'destination': {'address': 'Hauptmarkt 1, Nürnberg'},
                'travelMode': 'DRIVE',
                'languageCode': 'de',
                'computeAlternativeRoutes': False,
                'routingPreference': 'TRAFFIC_AWARE',
            },
            call['json'],
        )

    def test_items_get_the_values_of_the_route(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')

        values = {name: self.rig.item(f'{ARBEIT}.{name}')() for name in ('travel_time', 'travel_time_static', 'delay')}
        self.assertEqual({'travel_time': 1800, 'travel_time_static': 1500, 'delay': 300}, values)
        self.assertEqual(25000, self.rig.item(f'{ARBEIT}.distance')())
        self.assertEqual('A3', self.rig.item(f'{ARBEIT}.summary')())
        self.assertEqual(['Mautpflichtige Straße'], self.rig.item(f'{ARBEIT}.warnings')())
        self.assertEqual(['Links abbiegen', 'Auf <A3> fahren'], self.rig.item(f'{ARBEIT}.instructions')())
        self.assertEqual(
            '<p>Links abbiegen</p><p>Auf &lt;A3&gt; fahren</p>', self.rig.item(f'{ARBEIT}.instructions_html')()
        )
        self.assertEqual('', self.rig.item(f'{ARBEIT}.error')())

    def test_update_item_is_reset(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertFalse(self.rig.item(f'{ARBEIT}.update')())
        self.assertEqual(1, len(self.api.calls))

    def test_update_item_is_reset_after_the_values(self) -> None:
        seen = []
        self.rig.item(f'{ARBEIT}.update').add_method_trigger(
            lambda item, caller, source, dest: seen.append(
                (item(), self.rig.item(f'{ARBEIT}.travel_time')(), self.rig.item(f'{ARBEIT}.error')())
            )
        )

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual((False, 1800, ''), seen[-1])

    def test_update_item_set_to_false_does_not_query(self) -> None:
        self.rig.item(f'{ARBEIT}.update')(False, 'test')
        self.settle(self.rig)

        self.assertEqual([], self.api.calls)

    def test_update_by_the_plugin_itself_does_not_query(self) -> None:
        self.rig.item(f'{ARBEIT}.update')(True, self.plugin.get_fullname())
        self.settle(self.rig)

        self.assertEqual([], self.api.calls)

    def test_route_item_gets_its_value(self) -> None:
        self.api.default = ok(api_route(duration='1200s', static=None))

        self.trigger(self.rig, 'verkehr.oma.abfragen')

        self.assertEqual(1200, self.rig.item('verkehr.oma')())

    def test_route_without_traffic(self) -> None:
        self.trigger(self.rig, 'verkehr.oma.abfragen')

        body = self.api.bodies[0]
        self.assertEqual('BICYCLE', body['travelMode'])
        self.assertNotIn('routingPreference', body)
        self.assertEqual({'location': {'latLng': {'latitude': 49.5, 'longitude': 11.1}}}, body['origin'])
        self.assertEqual({'location': {'latLng': {'latitude': 49.4539, 'longitude': 11.0775}}}, body['destination'])
        self.assertEqual(1500, self.rig.item('verkehr.oma')(), 'travel time without traffic')

    def test_route_modifiers(self) -> None:
        self.trigger(self.rig, 'verkehr.maut.abfragen')

        self.assertEqual({'avoidTolls': True, 'avoidHighways': True}, self.api.bodies[0]['routeModifiers'])

    def test_waiting_route_is_queried_once(self) -> None:
        self.plugin.stop()
        self.plugin.alive = True

        self.assertTrue(self.plugin.request_update(ARBEIT))
        self.assertTrue(self.plugin.request_update(ARBEIT))

        self.assertEqual(1, self.plugin._queue.qsize())
        self.plugin.alive = False

    def test_unknown_route_is_not_queried(self) -> None:
        self.assertFalse(self.plugin.request_update('verkehr.arbeit.travel_time'))

    def test_stopped_plugin_does_not_query(self) -> None:
        self.plugin.stop()

        self.rig.item(f'{ARBEIT}.update')(True, 'test')

        self.assertFalse(self.plugin.request_update(ARBEIT))
        self.assertEqual([], self.api.calls)

    def test_plugin_restarts(self) -> None:
        self.plugin.stop()
        self.plugin.run()

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual(1, len(self.api.calls))

    def test_update_item_set_while_stopped_is_reset_on_start(self) -> None:
        item = self.rig.item('verkehr.maut.abfragen')
        self.plugin.stop()
        item(True, 'test')

        self.plugin.run()

        self.assertFalse(item())
        self.assertEqual([], self.api.calls)
        self.trigger(self.rig, 'verkehr.maut.abfragen')
        self.assertEqual(1, len(self.api.calls))

    def test_requests_are_counted(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')
        self.trigger(self.rig, 'verkehr.oma.abfragen')

        self.assertEqual(2, self.plugin.requests_today)

    def test_status(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')

        status = self.plugin.status()

        self.assertTrue(status['alive'])
        self.assertEqual(1, status['requests_today'])
        self.assertEqual([ARBEIT, 'verkehr.maut', 'verkehr.oma'], [route['path'] for route in status['routes']])
        arbeit = status['routes'][0]
        self.assertEqual(('drive', None, ''), (arbeit['mode'], arbeit['origin'], arbeit['error']))
        self.assertEqual(1800, arbeit['values']['travel_time'])
        self.assertIsInstance(arbeit['last_update'], datetime)
        self.assertFalse(arbeit['pending'])
        self.assertEqual({}, status['routes'][1]['values'])

    def test_removed_route_forgets_its_result(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')

        self.plugin.remove_item(self.rig.item(ARBEIT))

        self.assertNotIn(ARBEIT, self.plugin._results)
        self.assertNotIn(ARBEIT, self.plugin.routes())


class TestErrors(TrafficTestBase):
    def setUp(self) -> None:
        self.rig = self.load(ITEMS)
        self.api = self.session(self.rig)

    def error(self) -> str:
        return self.rig.item(f'{ARBEIT}.error')()

    def test_http_error(self) -> None:
        self.api.default = FakeResponse(
            403, {'error': {'code': 403, 'message': 'API key not valid.', 'status': 'PERMISSION_DENIED'}}
        )

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual('Routes API answered HTTP 403: API key not valid.', self.error())
        self.assertEqual([f'route {ARBEIT}: Routes API answered HTTP 403: API key not valid.'], self.warnings(self.rig))

    def test_http_error_without_json(self) -> None:
        self.api.default = FakeResponse(502, text='<html>', reason='Bad Gateway')

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual('Routes API answered HTTP 502: Bad Gateway', self.error())

    def test_key_is_never_logged(self) -> None:
        self.api.default = FakeResponse(403, {'error': {'message': 'denied'}})

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual([], [r for r in self.rig.logs.messages(logging.DEBUG) if APIKEY in r])

    def test_connection_error(self) -> None:
        self.api.default = requests.ConnectionError('no network')  # type: ignore[assignment]

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual('request to the Routes API failed: no network', self.error())

    def test_no_route(self) -> None:
        self.api.default = FakeResponse(200, {})

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual('Routes API found no route', self.error())

    def test_answer_no_json(self) -> None:
        self.api.default = FakeResponse(200, text='oops')

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual('answer of the Routes API is no JSON object', self.error())

    def test_answer_not_understood(self) -> None:
        self.api.default = ok({'duration': 'soon'})

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertTrue(self.error().startswith('answer of the Routes API not understood'), self.error())

    def test_values_are_kept_on_errors(self) -> None:
        self.trigger(self.rig, f'{ARBEIT}.update')
        self.api.default = FakeResponse(200, {})

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual(1800, self.rig.item(f'{ARBEIT}.travel_time')())
        self.assertEqual('Routes API found no route', self.error())
        self.assertEqual('Routes API found no route', self.traffic(self.rig).status()['routes'][0]['values']['error'])

    def test_repeated_error_is_warned_once(self) -> None:
        self.api.default = FakeResponse(200, {})

        self.trigger(self.rig, f'{ARBEIT}.update')
        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual(1, len(self.warnings(self.rig, 'no route')))
        self.assertEqual(1, len(self.logged(self.rig, logging.DEBUG, f'route {ARBEIT}: Routes API found no route')))

    def test_recovery_is_logged(self) -> None:
        self.api.responses = [FakeResponse(200, {})]
        self.trigger(self.rig, f'{ARBEIT}.update')

        self.trigger(self.rig, f'{ARBEIT}.update')

        self.assertEqual('', self.error())
        self.assertEqual([f'route {ARBEIT}: query works again'], self.logged(self.rig, logging.INFO, 'works again'))


class TestConfiguration(TrafficTestBase):
    def test_route_without_location(self) -> None:
        rig = self.load(ITEMS, home=False)

        self.trigger(rig, f'{ARBEIT}.update')

        self.assertEqual([], self.session(rig).calls)
        self.assertEqual(
            'origin or destination missing and no location (lat, lon) in smarthome.yaml', rig.item(f'{ARBEIT}.error')()
        )

    def test_route_without_destination_ends_at_the_location(self) -> None:
        rig = self.load(f"heim:\n    struct: {NAME}.route\n    traffic_origin: 'Hauptmarkt 1, Nürnberg'\n")

        self.assertEqual(
            {'heim': {'origin': 'Hauptmarkt 1, Nürnberg', 'destination': None, 'mode': 'DRIVE', 'avoid': []}},
            self.traffic(rig).routes(),
        )
        self.assertEqual([], self.warnings(rig))

        self.trigger(rig, 'heim.update')

        body = self.session(rig).calls[0]['json']
        self.assertEqual({'address': 'Hauptmarkt 1, Nürnberg'}, body['origin'])
        self.assertEqual({'location': {'latLng': {'latitude': HOME[0], 'longitude': HOME[1]}}}, body['destination'])
        self.assertEqual(1800, rig.item('heim.travel_time')())
        self.assertEqual('', rig.item('heim.error')())

    def test_values_below_a_route_without_destination(self) -> None:
        rig = self.load(
            'heim:\n    traffic_origin: Wien\n    zeit:\n        type: num\n        traffic_value: travel_time\n'
        )

        self.assertEqual([], self.warnings(rig))
        self.assertEqual(
            ['heim', 'heim.zeit'], sorted(item.property.path for item in self.traffic(rig).get_item_list())
        )

    def test_value_without_route(self) -> None:
        rig = self.load('lose:\n    type: num\n    traffic_value: travel_time\n')

        self.assertEqual(
            ['Item lose: no traffic_origin or traffic_destination at this item or above, item ignored'],
            self.warnings(rig),
        )
        self.assertEqual([], self.traffic(rig).get_item_list())

    def test_empty_destination(self) -> None:
        rig = self.load("leer:\n    traffic_destination: ' '\n")

        self.assertEqual(
            ['Item leer: traffic_origin and traffic_destination are empty, route ignored'], self.warnings(rig)
        )
        self.assertEqual({}, self.traffic(rig).routes())

    def test_empty_destination_with_origin_ends_at_the_location(self) -> None:
        rig = self.load("r:\n    traffic_origin: Wien\n    traffic_destination: ' '\n")

        self.assertEqual([], self.warnings(rig))
        self.assertIsNone(self.traffic(rig).routes()['r']['destination'])

    def test_unknown_avoid(self) -> None:
        rig = self.load('r:\n    traffic_destination: Wien\n    traffic_avoid: [tolls, tunnels]\n')

        self.assertEqual(['Item r: traffic_avoid tunnels unknown, route ignored'], self.warnings(rig))
        self.assertEqual({}, self.traffic(rig).routes())

    def test_avoid_ignored_without_traffic(self) -> None:
        rig = self.load('r:\n    traffic_destination: Wien\n    traffic_mode: walk\n    traffic_avoid: [ferries]\n')

        self.assertEqual(['Item r: traffic_avoid only applies to drive and two_wheeler, ignored'], self.warnings(rig))
        self.assertEqual([], self.traffic(rig).routes()['r']['avoid'])

    def test_value_below_nested_items(self) -> None:
        rig = self.load(
            'r:\n    traffic_destination: Wien\n    gruppe:\n        zeit:\n            type: num\n'
            '            traffic_value: travel_time\n'
        )

        self.assertEqual('r', self.traffic(rig).get_item_mapping('r.gruppe.zeit'))

    def test_two_wheeler(self) -> None:
        rig = self.load('r:\n    traffic_destination: Wien\n    traffic_mode: two_wheeler\n')

        self.assertEqual('TWO_WHEELER', self.traffic(rig).routes()['r']['mode'])


class TestGetRouteInfo(TrafficTestBase):
    def setUp(self) -> None:
        self.rig = self.load('')
        self.plugin = self.traffic(self.rig)
        self.api = self.session(self.rig)

    def test_keys_of_version_1(self) -> None:
        info = self.plugin.get_route_info((49.45, 11.07), 'Hauptmarkt 1, Nürnberg', False, 'now', 'driving')

        assert isinstance(info, dict)
        self.assertEqual(
            {
                'distance',
                'duration',
                'duration_in_traffic',
                'start_address',
                'start_location_lat',
                'start_location_lon',
                'end_address',
                'end_location_lat',
                'end_location_lon',
                'html_instructions',
                'instructions',
                'summary',
                'html_warnings',
                'warnings',
                'copyrights',
            },
            set(info),
        )
        self.assertEqual((1500, 1800), (info['duration'], info['duration_in_traffic']))
        self.assertEqual('(49.45, 11.07)', info['start_address'])
        body = self.api.bodies[0]
        self.assertEqual({'location': {'latLng': {'latitude': 49.45, 'longitude': 11.07}}}, body['origin'])
        self.assertNotIn('departureTime', body)

    def test_missing_origin_or_destination_is_the_location(self) -> None:
        self.plugin.get_route_info(None, 'B')
        self.plugin.get_route_info('A', '')

        home = {'location': {'latLng': {'latitude': HOME[0], 'longitude': HOME[1]}}}
        self.assertEqual((home, {'address': 'B'}), (self.api.bodies[0]['origin'], self.api.bodies[0]['destination']))
        self.assertEqual(({'address': 'A'}, home), (self.api.bodies[1]['origin'], self.api.bodies[1]['destination']))

    def test_no_origin_and_no_destination(self) -> None:
        self.assertIsNone(self.plugin.get_route_info('', None))
        self.assertEqual([], self.api.calls)
        self.assertEqual(
            ['get_route_info: no origin and no destination given'], self.warnings(self.rig, 'get_route_info')
        )

    def test_mode_names_of_version_1(self) -> None:
        for mode, travel_mode in (('walking', 'WALK'), ('bicycling', 'BICYCLE'), ('transit', 'TRANSIT')):
            info = self.plugin.get_route_info('A', 'B', mode=mode)

            assert isinstance(info, dict)
            self.assertEqual(travel_mode, self.api.bodies[-1]['travelMode'])
            self.assertNotIn('routingPreference', self.api.bodies[-1])
            self.assertNotIn('duration_in_traffic', info)

    def test_alternatives(self) -> None:
        self.api.default = ok(api_route(), api_route(description='B2'))

        routes = self.plugin.get_route_info('A', 'B', alternatives=True)

        assert isinstance(routes, list)
        self.assertEqual(['A3', 'B2'], [route['summary'] for route in routes])
        self.assertTrue(self.api.bodies[0]['computeAlternativeRoutes'])

    def test_departure_time_in_the_future(self) -> None:
        departure = int(time.time()) + 3600

        self.plugin.get_route_info('A', 'B', departure_time=departure)

        expected = datetime.fromtimestamp(departure, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.assertEqual(expected, self.api.bodies[0]['departureTime'])

    def test_departure_time_in_the_past_means_now(self) -> None:
        self.plugin.get_route_info('A', 'B', departure_time=str(int(time.time()) - 60))

        self.assertNotIn('departureTime', self.api.bodies[0])

    def test_invalid_departure_time(self) -> None:
        self.assertIsNone(self.plugin.get_route_info('A', 'B', departure_time='tomorrow'))
        self.assertEqual([], self.api.calls)
        self.assertEqual(["get_route_info: departure_time 'tomorrow' is no time"], self.warnings(self.rig))

    def test_no_route(self) -> None:
        self.api.default = FakeResponse(200, {})

        self.assertEqual({}, self.plugin.get_route_info('A', 'B'))
        self.assertEqual([], self.plugin.get_route_info('A', 'B', alternatives=True))
        self.assertEqual([], self.warnings(self.rig))

    def test_error(self) -> None:
        self.api.default = FakeResponse(500, {'error': {'message': 'internal'}})

        self.assertIsNone(self.plugin.get_route_info('A', 'B'))
        self.assertEqual(['get_route_info: Routes API answered HTTP 500: internal'], self.warnings(self.rig))

    def test_unknown_mode(self) -> None:
        self.assertIsNone(self.plugin.get_route_info('A', 'B', mode='flying'))
        self.assertEqual([], self.api.calls)

    def test_stopped_plugin(self) -> None:
        self.plugin.stop()

        self.assertIsNone(self.plugin.get_route_info('A', 'B'))
        self.assertEqual([], self.api.calls)

    def test_query_of_the_web_interface(self) -> None:
        answer = self.plugin.query('', 'B', 'walk')

        self.assertEqual(1500, answer['values']['travel_time'], 'walk ignores the traffic')
        self.assertEqual(
            {'location': {'latLng': {'latitude': HOME[0], 'longitude': HOME[1]}}}, self.api.bodies[0]['origin']
        )
        self.assertEqual({'error': "traffic_mode 'fly' unknown"}, self.plugin.query('A', 'B', 'fly'))
