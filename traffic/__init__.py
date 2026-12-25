#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2017-      René Frieß                  rene.friess(a)gmail.com
#  Copyright 2026-      Michael Wenzel              wenzel_michael@web.de
#########################################################################
#  This file is part of SmartHomeNG.    https://github.com/smarthomeNG//
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#########################################################################
"""
SmartHomeNG plugin querying travel times with the current traffic and routes from the Google Routes API.
"""

import html
import queue
import re
import threading
from collections.abc import Callable, Iterable
from datetime import date, datetime, timezone
from typing import Any

import requests

from lib.item.item import Item
from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface

API_URL = 'https://routes.googleapis.com/directions/v2:computeRoutes'

#: fields of the answer the Routes API is asked for
FIELD_MASK = ','.join(
    (
        'routes.duration',
        'routes.staticDuration',
        'routes.distanceMeters',
        'routes.description',
        'routes.warnings',
        'routes.legs.startLocation',
        'routes.legs.endLocation',
        'routes.legs.steps.navigationInstruction',
    )
)

#: travel modes of traffic_mode and get_route_info(), including the names of version 1
MODES = {
    'drive': 'DRIVE',
    'two_wheeler': 'TWO_WHEELER',
    'bicycle': 'BICYCLE',
    'walk': 'WALK',
    'transit': 'TRANSIT',
    'driving': 'DRIVE',
    'bicycling': 'BICYCLE',
    'walking': 'WALK',
}
#: travel modes taking the traffic into account; only these allow route modifiers
TRAFFIC_MODES = ('DRIVE', 'TWO_WHEELER')
#: values of traffic_avoid and their route modifier
AVOID = {'tolls': 'avoidTolls', 'highways': 'avoidHighways', 'ferries': 'avoidFerries'}

#: value of traffic_value for the item that starts a query
UPDATE = 'update'
#: values of traffic_value
VALUES = (
    'travel_time',
    'travel_time_static',
    'delay',
    'distance',
    'summary',
    'warnings',
    'instructions',
    'instructions_html',
    'error',
    UPDATE,
)

# applied to stripped text; no two adjacent \s*, which would backtrack
_COORDINATES = re.compile(r'^(?:\[\s*)?([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)(?:\s*\])?$')


class RouteError(Exception):
    """The route cannot be queried; the message says why."""


class NoRoute(RouteError):
    """The Routes API found no route."""


def waypoint(location: Any) -> dict[str, Any]:
    """
    Return the waypoint of the Routes API for a location.

    :param location: address, ``'lat,lon'`` (also in brackets) or a pair of numbers
    :return: waypoint with ``location`` for coordinates, else with ``address``
    :raises RouteError: if the location is empty
    """
    if isinstance(location, (list, tuple)) and len(location) == 2:
        location = f'{location[0]},{location[1]}'
    text = '' if location is None else str(location).strip()
    if not text:
        raise RouteError('no location given')
    match = _COORDINATES.match(text)
    if match:
        lat, lon = float(match.group(1)), float(match.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return {'location': {'latLng': {'latitude': lat, 'longitude': lon}}}
    return {'address': text}


def seconds(duration: Any) -> int:
    """
    Return the seconds of a duration of the Routes API.

    :param duration: duration like ``'1602s'``
    :raises ValueError: if the duration is no number of seconds
    """
    text = str(duration).strip()
    return round(float(text[:-1] if text.endswith('s') else text))


def parse_route(route: dict[str, Any], origin: Any, destination: Any, traffic: bool) -> dict[str, Any]:
    """
    Return the information of a route of the Routes API with the keys of version 1 of the plugin.

    :param route: route of the answer
    :param origin: origin of the request, for ``start_address``
    :param destination: destination of the request, for ``end_address``
    :param traffic: whether the duration of the route takes the traffic into account
    :return: ``duration`` without traffic, ``duration_in_traffic`` (only if *traffic*), ``distance`` and more
    :raises KeyError, TypeError, ValueError: if the route is not as documented
    """
    duration = seconds(route.get('duration', '0s'))
    static = seconds(route['staticDuration']) if 'staticDuration' in route else duration
    legs = route.get('legs') or [{}]
    start = legs[0].get('startLocation', {}).get('latLng', {})
    end = legs[-1].get('endLocation', {}).get('latLng', {})
    instructions = [
        step['navigationInstruction']['instructions']
        for leg in legs
        for step in leg.get('steps', [])
        if step.get('navigationInstruction', {}).get('instructions')
    ]
    warnings = [str(warning) for warning in route.get('warnings', [])]
    info: dict[str, Any] = {
        'distance': int(route.get('distanceMeters', 0)),
        'duration': static,
        'start_address': str(origin),
        'start_location_lat': start.get('latitude'),
        'start_location_lon': start.get('longitude'),
        'end_address': str(destination),
        'end_location_lat': end.get('latitude'),
        'end_location_lon': end.get('longitude'),
        'html_instructions': ''.join(f'<p>{html.escape(text)}</p>' for text in instructions),
        'instructions': instructions,
        'summary': str(route.get('description', '')),
        'html_warnings': ''.join(f'<p>{html.escape(text)}</p>' for text in warnings),
        'warnings': warnings,
        'copyrights': 'Google',
    }
    if traffic:
        info['duration_in_traffic'] = duration
    return info


def item_values(info: dict[str, Any]) -> dict[str, Any]:
    """Return the values for the items of a route from its information as :func:`parse_route` returns it."""
    travel_time = info.get('duration_in_traffic', info['duration'])
    return {
        'travel_time': travel_time,
        'travel_time_static': info['duration'],
        'delay': max(0, travel_time - info['duration']),
        'distance': info['distance'],
        'summary': info['summary'],
        'warnings': info['warnings'],
        'instructions': info['instructions'],
        'instructions_html': info['html_instructions'],
        'error': '',
    }


class Traffic(SmartPlugin):
    """
    Query travel times and routes from the Google Routes API.

    An item with ``traffic_origin`` or ``traffic_destination`` defines a route; the one not given is the location
    of SmartHomeNG. The item itself and the items below it with ``traffic_value`` get the values of the route; setting the item with ``traffic_value: update`` queries it.
    Logics can query any route with :meth:`get_route_info`.
    """

    PLUGIN_VERSION = '2.0.1'
    ALLOW_MULTIINSTANCE = False

    _STOP_TIMEOUT = 15

    def __init__(self, sh=None, **kwargs: object) -> None:
        """Read the plugin parameters."""
        super().__init__()

        self._apikey: str = self.get_parameter_value('apikey')
        self._language: str = self.get_parameter_value('language')
        self._timeout: float = self.get_parameter_value('timeout')
        self._pause_item_path = self.get_parameter_value('pause_item')

        self._session = requests.Session()
        self._session_lock = threading.Lock()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._pending: set[str] = set()
        self._pending_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._results: dict[str, dict[str, Any]] = {}
        self._requests_day: date | None = None
        self._requests_today = 0

        self.init_webinterface(WebInterface)

    def run(self) -> None:
        """Reset the items starting a query and start the thread querying the routes."""
        self.logger.debug('run method called')
        self.alive = True
        self._reset_update_items(self.get_item_list())
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._work, name=f'plugins.{self.get_fullname()}', daemon=True)
            self._worker.start()

    def stop(self) -> None:
        """Stop the thread querying the routes; a query already running is finished."""
        self.logger.debug('stop method called')
        self.alive = False
        self.scheduler_remove_all()
        worker, self._worker = self._worker, None
        if worker is not None:
            self._queue.put(None)
            if worker is not threading.current_thread():
                worker.join(self._STOP_TIMEOUT)

    def parse_item(self, item: Item) -> Callable[..., None] | None:
        """
        Register a route (item with ``traffic_origin`` or ``traffic_destination``) and the items with ``traffic_value``.

        :param item: item to check
        :return: :meth:`update_item` for the pause item and the items starting a query, else None
        """
        if item.property.path == self._pause_item_path:
            return super().parse_item(item)

        value = self.get_iattr_value(item.conf, 'traffic_value')
        if value is not None and value not in VALUES:
            self.logger.warning(f'Item {item}: traffic_value {value!r} unknown, item ignored')
            return None

        config: dict[str, Any] = {}
        if self._defines_route(item):
            route = self._parse_route(item)
            if route is None:
                return None
            config['route'] = route
            mapping = item.property.path
        elif value is not None:
            route_item = self._route_item(item)
            if route_item is None:
                self.logger.warning(
                    f'Item {item}: no traffic_origin or traffic_destination at this item or above, item ignored'
                )
                return None
            mapping = route_item.property.path
        else:
            return None

        if value is not None:
            config['value'] = value
        self.add_item(item, config_data_dict=config, mapping=mapping, updating=value == UPDATE)
        result = self._results.get(mapping)
        if result and value in result['values']:
            item(result['values'][value], self.get_fullname())
        return self.update_item if value == UPDATE else None

    def _parse_route(self, item: Item) -> dict[str, Any] | None:
        """
        Return the route defined by the attributes of an item.

        :return: origin and destination (None for the location of SmartHomeNG), travel mode and route modifiers;
            None if the attributes are invalid
        """
        origin = self._location_attr(item, 'traffic_origin')
        destination = self._location_attr(item, 'traffic_destination')
        if origin is None and destination is None:
            self.logger.warning(f'Item {item}: traffic_origin and traffic_destination are empty, route ignored')
            return None

        mode_name = str(self.get_iattr_value(item.conf, 'traffic_mode', 'drive')).strip().lower()
        mode = MODES.get(mode_name)
        if mode is None:
            self.logger.warning(f'Item {item}: traffic_mode {mode_name!r} unknown, route ignored')
            return None

        avoid = self.get_iattr_value(item.conf, 'traffic_avoid') or []
        if isinstance(avoid, str):
            avoid = re.split(r'[\s,]+', avoid)
        avoid = [str(entry).strip().lower() for entry in avoid if str(entry).strip()]
        unknown = [entry for entry in avoid if entry not in AVOID]
        if unknown:
            self.logger.warning(f'Item {item}: traffic_avoid {", ".join(unknown)} unknown, route ignored')
            return None
        if avoid and mode not in TRAFFIC_MODES:
            self.logger.warning(f'Item {item}: traffic_avoid only applies to drive and two_wheeler, ignored')
            avoid = []
        return {'origin': origin, 'destination': destination, 'mode': mode, 'avoid': avoid}

    def _defines_route(self, item: Item) -> bool:
        """Return True if *item* defines a route, i.e. has traffic_origin or traffic_destination."""
        return self.has_iattr(item.conf, 'traffic_origin') or self.has_iattr(item.conf, 'traffic_destination')

    def _location_attr(self, item: Item, attr: str) -> str | None:
        """Return the location in the attribute *attr* of *item*, None if it is missing or empty."""
        value = self.get_iattr_value(item.conf, attr)
        text = '' if value is None else str(value).strip()
        return text or None

    def _route_item(self, item: Item) -> Item | None:
        """Return the nearest item above *item* defining a route, None if there is none."""
        parent = item.return_parent()
        while isinstance(parent, Item):
            if self._defines_route(parent):
                return parent
            parent = parent.return_parent()
        return None

    def unparse_item(self, item: Item) -> None:
        """Forget the result of a route whose item is removed."""
        self._results.pop(item.property.path, None)
        super().unparse_item(item)

    def update_item(
        self, item: Item, caller: str | None = None, source: str | None = None, dest: str | None = None
    ) -> None:
        """Query the route when an item with ``traffic_value: update`` is set to True."""
        if self._handle_pause_item(item, caller):
            return
        if not self.alive or caller == self.get_fullname():
            return
        path = self.get_item_mapping(item)
        if path and self.get_item_config(item).get('value') == UPDATE and item():
            if not self.request_update(path):
                self.logger.debug(f'route {path}: query not started')

    def request_update(self, path: str) -> bool:
        """
        Query a route in the background; a query of the route that is waiting already is not repeated.

        :param path: path of the item defining the route
        :return: False if the plugin is not running or *path* is no route
        """
        if not self.alive or self._route(path) is None:
            return False
        with self._pending_lock:
            if path in self._pending:
                return True
            self._pending.add(path)
        self._queue.put(path)
        return True

    def _work(self) -> None:
        """Query the routes put into the queue until None is put into it."""
        while True:
            path = self._queue.get()
            try:
                if path is None:
                    return
                with self._pending_lock:
                    self._pending.discard(path)
                if self.alive:
                    self._update_route(path)
            except Exception:
                self.logger.exception(f'route {path}: query failed')
            finally:
                self._queue.task_done()

    def _route(self, path: str) -> dict[str, Any] | None:
        """Return the route defined at *path*, None if there is none."""
        for item in self.get_items_for_mapping(path):
            route = self.get_item_config(item).get('route')
            if route is not None:
                return route
        return None

    def routes(self) -> dict[str, dict[str, Any]]:
        """Return the routes by the path of the item defining them."""
        routes = {}
        for item in self.get_item_list():
            route = self.get_item_config(item).get('route')
            if route is not None:
                routes[item.property.path] = route
        return routes

    def _update_route(self, path: str) -> None:
        """Query the route at *path* and set its items."""
        route = self._route(path)
        if route is None:
            return
        previous = self._results.get(path, {})
        try:
            origin, destination = self._locations(route['origin'], route['destination'])
            info = self._query(origin, destination, route['mode'], route['avoid'])[0]
        except RouteError as e:
            error = str(e)
            if previous.get('error') != error:
                self.logger.warning(f'route {path}: {error}')
            else:
                self.logger.debug(f'route {path}: {error}')
            values = {**previous.get('values', {}), 'error': error}
            self._results[path] = {'values': values, 'last_update': previous.get('last_update'), 'error': error}
            self._set_items(path, {'error': error})
            return

        if previous.get('error'):
            self.logger.info(f'route {path}: query works again')
        values = item_values(info)
        self.logger.debug(f'route {path}: {values["travel_time"]} s, {values["distance"]} m')
        self._results[path] = {'values': values, 'last_update': datetime.now(), 'error': ''}
        self._set_items(path, values)

    def _set_items(self, path: str, values: dict[str, Any]) -> None:
        """
        Set the items of the route at *path* to *values*, then reset the items starting a query.

        Resetting last lets logics wait for the reset and read all values of the query.
        """
        items = list(self.get_items_for_mapping(path))
        for item in items:
            value = self.get_item_config(item).get('value')
            if value in values:
                item(values[value], self.get_fullname())
        self._reset_update_items(items)

    def _reset_update_items(self, items: Iterable[Item]) -> None:
        """Set those of *items* that start a query and are True to False."""
        for item in items:
            if self.get_item_config(item).get('value') == UPDATE and item():
                item(False, self.get_fullname())

    def _home(self) -> str:
        """
        Return the location of SmartHomeNG as ``'lat,lon'``.

        :raises RouteError: if smarthome.yaml has no location
        """
        sh = self.get_sh()
        try:
            return f'{float(sh.lat)},{float(sh.lon)}'
        except (AttributeError, TypeError, ValueError):
            raise RouteError('origin or destination missing and no location (lat, lon) in smarthome.yaml') from None

    def _locations(self, origin: Any, destination: Any) -> tuple[Any, Any]:
        """
        Return origin and destination, the location of SmartHomeNG for the one that is missing.

        :raises RouteError: if both are missing, or one is and smarthome.yaml has no location
        """
        missing = [value is None or (isinstance(value, str) and not value.strip()) for value in (origin, destination)]
        if all(missing):
            raise RouteError('no origin and no destination given')
        if any(missing):
            home = self._home()
            origin, destination = (home if gone else value for gone, value in zip(missing, (origin, destination)))
        return origin, destination

    def _count_request(self) -> None:
        """Count a request to the Routes API."""
        today = date.today()
        if self._requests_day != today:
            self._requests_day = today
            self._requests_today = 0
        self._requests_today += 1

    @property
    def requests_today(self) -> int:
        """Number of requests to the Routes API today."""
        return self._requests_today if self._requests_day == date.today() else 0

    def _query(
        self,
        origin: Any,
        destination: Any,
        mode: str,
        avoid: list[str],
        alternatives: bool = False,
        departure: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """
        Ask the Routes API for routes.

        :param origin: start of the route, see :func:`waypoint`
        :param destination: end of the route, see :func:`waypoint`
        :param mode: travel mode of the Routes API, e.g. ``DRIVE``
        :param avoid: values of :data:`AVOID`
        :param alternatives: ask for alternative routes too
        :param departure: time of departure in the future, None for now
        :return: information of each route, see :func:`parse_route`
        :raises NoRoute: if the Routes API found no route
        :raises RouteError: if the request failed
        """
        traffic = mode in TRAFFIC_MODES
        body: dict[str, Any] = {
            'origin': waypoint(origin),
            'destination': waypoint(destination),
            'travelMode': mode,
            'languageCode': self._language,
            'computeAlternativeRoutes': alternatives,
        }
        if traffic:
            body['routingPreference'] = 'TRAFFIC_AWARE'
            if avoid:
                body['routeModifiers'] = {AVOID[entry]: True for entry in avoid}
        if departure is not None:
            body['departureTime'] = departure.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        headers = {'Content-Type': 'application/json', 'X-Goog-Api-Key': self._apikey, 'X-Goog-FieldMask': FIELD_MASK}

        self._count_request()
        try:
            with self._session_lock:
                response = self._session.post(API_URL, json=body, headers=headers, timeout=self._timeout)
        except requests.RequestException as e:
            raise RouteError(f'request to the Routes API failed: {e}') from None
        routes = self._routes(response)
        try:
            return [parse_route(route, origin, destination, traffic) for route in routes]
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise RouteError(f'answer of the Routes API not understood: {e!r}') from None

    @staticmethod
    def _routes(response: requests.Response) -> list[dict[str, Any]]:
        """
        Return the routes of a response of the Routes API.

        :param response: response to the request of :meth:`_query`
        :return: the routes as the API sent them, at least one
        :raises NoRoute: if the Routes API found no route
        :raises RouteError: if the response reports an error or is no JSON object
        """
        try:
            answer = response.json()
        except ValueError:
            answer = None

        if response.status_code != 200:
            error = answer.get('error') if isinstance(answer, dict) else None
            message = error.get('message') if isinstance(error, dict) else None
            raise RouteError(f'Routes API answered HTTP {response.status_code}: {message or response.reason}')
        if not isinstance(answer, dict):
            raise RouteError('answer of the Routes API is no JSON object')
        routes = answer.get('routes') or []
        if not routes:
            raise NoRoute('Routes API found no route')
        return routes

    @staticmethod
    def _departure(departure_time: Any) -> datetime | None:
        """
        Return the time of departure of :meth:`get_route_info`.

        :param departure_time: ``'now'``, seconds since 1970 (UTC) or a datetime
        :return: the time if it is in the future, else None (departure now)
        :raises RouteError: if *departure_time* is no time
        """
        if departure_time in (None, '', 'now'):
            return None
        if isinstance(departure_time, datetime):
            departure = departure_time if departure_time.tzinfo else departure_time.astimezone()
        else:
            try:
                departure = datetime.fromtimestamp(float(departure_time), timezone.utc)
            except (TypeError, ValueError, OverflowError, OSError):
                raise RouteError(f'departure_time {departure_time!r} is no time') from None
        return departure if departure > datetime.now(timezone.utc) else None

    def get_route_info(
        self,
        origin: Any,
        destination: Any,
        alternatives: bool = False,
        departure_time: Any = 'now',
        mode: str = 'driving',
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """
        Return information on a route, as version 1 of the plugin did.

        :param origin: start of the route: address, ``'lat,lon'`` or a pair of numbers; None or empty for the
            location of SmartHomeNG
        :param destination: end of the route, like *origin*
        :param alternatives: return a list with the alternative routes too
        :param departure_time: ``'now'`` or the time of departure in seconds since 1970 (UTC)
        :param mode: ``driving``, ``walking``, ``bicycling``, ``transit`` or a value of traffic_mode
        :return: the route (a list of routes with *alternatives*); empty if there is no route, None on errors
        """
        if not self.alive:
            self.logger.warning('get_route_info: plugin is not running')
            return None
        travel_mode = MODES.get(str(mode).strip().lower())
        if travel_mode is None:
            self.logger.warning(f'get_route_info: mode {mode!r} unknown')
            return None
        try:
            origin, destination = self._locations(origin, destination)
            routes = self._query(
                origin, destination, travel_mode, [], bool(alternatives), self._departure(departure_time)
            )
        except NoRoute:
            return [] if alternatives else {}
        except RouteError as e:
            self.logger.warning(f'get_route_info: {e}')
            return None
        return routes if alternatives else routes[0]

    def query(self, origin: str, destination: str, mode: str = 'drive') -> dict[str, Any]:
        """
        Query a route for the web interface.

        :param origin: start of the route, empty for the location of SmartHomeNG
        :param destination: end of the route, like *origin*
        :param mode: value of traffic_mode
        :return: ``route`` with the information and ``values`` for the items, or ``error``
        """
        if not self.alive:
            return {'error': 'plugin is not running'}
        travel_mode = MODES.get(mode.strip().lower())
        if travel_mode is None:
            return {'error': f'traffic_mode {mode!r} unknown'}
        try:
            start, end = self._locations(origin, destination)
            info = self._query(start, end, travel_mode, [])[0]
        except RouteError as e:
            return {'error': str(e)}
        return {'route': info, 'values': item_values(info)}

    def status(self) -> dict[str, Any]:
        """Return the routes with their last result for the web interface."""
        routes = []
        for path, route in sorted(self.routes().items()):
            result = self._results.get(path, {})
            routes.append(
                {
                    'path': path,
                    'origin': route['origin'],
                    'destination': route['destination'],
                    'mode': route['mode'].lower(),
                    'avoid': route['avoid'],
                    'values': result.get('values', {}),
                    'last_update': result.get('last_update'),
                    'error': result.get('error', ''),
                    'pending': path in self._pending,
                }
            )
        return {'alive': self.alive, 'requests_today': self.requests_today, 'routes': routes}

    @property
    def language(self) -> str:
        """Language of the instructions and warnings."""
        return self._language

    @property
    def timeout(self) -> float:
        """Seconds to wait for an answer of the Routes API."""
        return self._timeout
