#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  Copyright 2016 René Frieß                      rene.friess(a)gmail.com
#  Copyright 2022 Michael Wenzel                  wenzel_michael(a)web.de
#########################################################################
#  This file is part of SmartHomeNG.
#  https://www.smarthomeNG.de
#  https://knx-user-forum.de/forum/supportforen/smarthome-py
#
#  Plugin to get prices from TankerKoenig
#
#  SmartHomeNG is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  SmartHomeNG is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with SmartHomeNG. If not, see <http://www.gnu.org/licenses/>.
#
#########################################################################

import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import requests

from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface

BASE_URL = 'https://creativecommons.tankerkoenig.de/json'
REQUEST_TIMEOUT = (5, 20)  # seconds to connect, seconds to wait for data
MAX_STATIONS_PER_REQUEST = 10  # limit of prices.php
MIN_PRICE_CYCLE = 300  # seconds, requested by the terms of use for home automation systems
MAX_RADIUS = 25  # km, limit of list.php

DAY = 24 * 60 * 60
DETAIL_CYCLES = {'daily': DAY, 'weekly': 7 * DAY, 'monthly': 30 * DAY}
DETAIL_CHECK_CYCLE = 60 * 60  # seconds between two checks for missing or outdated station details

FUELS = ('e5', 'e10', 'diesel')

# tankerkoenig_attr in lower case -> key in the data of a station
STATUS_KEYS = {'e5': 'e5', 'e10': 'e10', 'diesel': 'diesel', 'open': 'open'}
DETAIL_KEYS = {
    key.lower(): key for key in ('street', 'houseNumber', 'postCode', 'place', 'address', 'brand', 'name', 'lng', 'lat')
}


class TankerkoenigError(Exception):
    """
    A request without usable answer

    :param message: reason
    :param station_only: True if the error may concern only the requested station, False if all requests would fail
    """

    def __init__(self, message: str, station_only: bool = False) -> None:
        super().__init__(message)
        self.station_only = station_only


class TankerKoenig(SmartPlugin):
    """Prices, opening state and master data of petrol stations from the free API of Tankerkönig."""

    PLUGIN_VERSION = '4.0.0'
    ALLOW_MULTIINSTANCE = False

    def __init__(self, sh, **kwargs):
        """
        Initializes the plugin

        For accessing the free "Tankerkönig-Spritpreis-API" you need a personal api key. For your own key register to
        https://creativecommons.tankerkoenig.de
        """
        super().__init__()

        self.station_details: dict[str, dict] = {}
        self.station_prices: dict[str, dict] = {}
        self.last_price_update: datetime | None = None  # time of the last answer with prices
        self._detail_times: dict[str, float] = {}  # station id -> time of the last answer with details
        self._write_known_details = False  # items may have been added since the last run
        self._faults: set[str] = set()  # requests that failed last time and have been reported
        self._price_lock = threading.Lock()
        self._detail_lock = threading.Lock()

        self._apikey = self.get_parameter_value('apikey')
        self.price_update_cycle = self.get_parameter_value('price_update_cycle')
        self.details_update_cycle = self.get_parameter_value('details_update_cycle')

        if 0 < self.price_update_cycle < MIN_PRICE_CYCLE:
            self.logger.warning(
                f'price_update_cycle is {self.price_update_cycle} s, but the terms of use of Tankerkönig allow home '
                f'automation systems one request every {MIN_PRICE_CYCLE} s. The API key may get blocked.'
            )

        self.init_webinterface(WebInterface)

    def run(self):
        """Run method for the plugin"""
        self.logger.debug('Run method called')
        self._write_known_details = True
        self.alive = True

        if self.price_update_cycle > 0:
            self.scheduler_add('update_status_data', self.update_status_data, cycle=self.price_update_cycle)
        if self.details_update_cycle != 'disabled':
            self.scheduler_add('update_detail_data', self._update_due_details, cycle=DETAIL_CHECK_CYCLE, offset=20)

    def stop(self):
        """Stop method for the plugin"""
        self.logger.debug('Stop method called')
        self.alive = False
        self.scheduler_remove_all()

    def parse_item(self, item) -> Callable[..., Any] | None:
        """
        Register items with the attributes of the plugin

        :param item: The item to process.
        :return: update_item for items that trigger an update, otherwise None
        """
        station_id = self.get_iattr_value(item.conf, 'tankerkoenig_id')
        attr = (self.get_iattr_value(item.conf, 'tankerkoenig_attr') or '').lower()
        if not (station_id and attr):
            # an id without attribute is allowed, e.g. as reference for the items below
            station_id = None
        elif attr not in STATUS_KEYS and attr not in DETAIL_KEYS:
            self.logger.warning(f"Item {item.property.path}: unknown tankerkoenig_attr '{attr}'")
            station_id = None

        updating = (self.get_iattr_value(item.conf, 'tankerkoenig_admin') or '').lower() == 'update'
        if station_id or updating:
            self.add_item(item, config_data_dict={'attr': attr, 'admin': updating}, mapping=station_id)
        if station_id and attr in DETAIL_KEYS:
            # the details of the station may be known already
            self._write_known_details = True
        return self.update_item if updating else None

    def update_item(self, item, caller=None, source=None, dest=None):
        """
        Start an update of the prices if an item with tankerkoenig_admin: update is set, and reset the item

        :param item: item to be updated towards the plugin
        :param caller: if given it represents the callers name
        :param source: if given it represents the source
        :param dest: if given it represents the dest
        """
        if not self.alive or caller == self.get_fullname():
            return
        if self.get_item_config(item)['admin'] and item():
            self.logger.info(f'Update of the prices started by item {item.property.path}')
            self.trigger_price_update()
            item(False, self.get_fullname())

    def trigger_price_update(self) -> None:
        """Update the prices now, in a thread of the scheduler."""
        self.scheduler_trigger('update_status_data', self.update_status_data)

    @property
    def station_ids(self) -> list[str]:
        """IDs of all petrol stations used by items, each once."""
        mappings = (self.get_item_mapping(item) for item in self.get_item_list())
        return list(dict.fromkeys(station_id for station_id in mappings if station_id))

    ###################################################
    #  Public Functions
    ###################################################

    def get_petrol_stations(
        self,
        lat: float | None = None,
        lon: float | None = None,
        price: str = 'diesel',
        sort: str = 'price',
        rad: float = 4,
    ) -> list[dict]:
        """
        Returns a list of information for petrol stations around a specific location and radius
        Should not be used extensively, due to performance issues on tankerkoenig side.

        :param lat: latitude of center to retrieve petrol station information for, default is the location of shng
        :param lon: longitude of center to retrieve petrol station information for, default is the location of shng
        :param price: price type: 'e5', 'e10', 'diesel' or 'all'
        :param sort: 'price' or 'dist'; price type 'all' is always sorted by distance
        :param rad: radius in kilometers, max. 25
        :return: one dict per station, with the key 'price', or 'e5', 'e10' and 'diesel' for price type 'all'; empty
            list if there is no station or the request failed
        """
        if price not in (*FUELS, 'all'):
            self.logger.warning(f"get_petrol_stations: price '{price}' is not allowed, using 'all'")
            price = 'all'
        if sort not in ('price', 'dist'):
            self.logger.warning(f"get_petrol_stations: sort '{sort}' is not allowed, using 'price'")
            sort = 'price'
        if float(rad) > MAX_RADIUS:
            self.logger.warning(f'get_petrol_stations: radius {rad} km is too large, using {MAX_RADIUS} km')
            rad = MAX_RADIUS

        params = {
            'lat': self.get_sh()._lat if lat is None else lat,
            'lng': self.get_sh()._lon if lon is None else lon,
            'rad': rad,
            'sort': 'dist' if price == 'all' else sort,
            'type': price,
        }
        try:
            stations = self._request('list.php', params).get('stations')
        except TankerkoenigError as e:
            self.logger.warning(f'get_petrol_stations: {e}')
            return []
        if not stations:
            self.logger.info('get_petrol_stations: no station found')
            return []

        keys = ['place', 'brand', 'houseNumber', 'street', 'id', 'lng', 'name', 'lat', 'dist', 'isOpen', 'postCode']
        keys += FUELS if price == 'all' else ['price']
        return [{key: station.get(key) for key in keys} for station in stations]

    def get_petrol_station_detail(self, station_id: str) -> dict:
        """
        Returns detail information for a petrol station id

        Should not be used extensively, due to performance issues on tankerkoenig side.

        :param station_id: Internal ID of petrol station to retrieve information for
        :return: details, empty dict if the request failed
        """
        try:
            return self._fetch_detail(station_id)
        except TankerkoenigError as e:
            self.logger.warning(f'get_petrol_station_detail: station {station_id}: {e}')
            return {}

    def get_petrol_station_detail_reduced(self, station_id: str) -> dict:
        """
        Returns reduced detail information (no prices and "open" status) for a petrol station id

        Should not be used extensively, due to performance issues on tankerkoenig side.

        :param station_id: Internal ID of petrol station to retrieve information for
        :return: details with the additional key 'address', empty dict if the request failed
        """
        details = self.get_petrol_station_detail(station_id)
        return self._reduce_detail(details) if details else {}

    def get_petrol_station_prices(self, station_ids: list[str]) -> dict[str, dict]:
        """
        Returns a dict of prices for an array of petrol station ids

        Recommended to be used by tankerkoenig team due to performance issues!!!

        :param station_ids: Array of tankerkoenig internal petrol station ids to retrieve the prices for
        :return: station id -> dict with 'status', 'open' and, for open stations, the prices ('e5', 'e10', 'diesel',
            False if the station does not sell it); unknown stations are missing; empty dict if a request failed
        """
        prices, error = self._fetch_prices(station_ids)
        if error:
            self.logger.warning(f'get_petrol_station_prices: {error}')
            return {}
        return prices

    ###################################################
    #  Update of the items
    ###################################################

    def update_status_data(self) -> None:
        """
        Get prices and opening state of all stations used by items and write them to the items

        Does nothing if an update is already running. Without an answer the items stay unchanged.
        """
        if not self._price_lock.acquire(blocking=False):
            self.logger.debug('Update of the prices is already running')
            return
        try:
            station_ids = self.station_ids
            if not station_ids:
                return
            prices, error = self._fetch_prices(station_ids)
            self._report('Prices', error)
            if prices:
                self.station_prices.update(prices)
                self.last_price_update = self.now()
            if not error:
                for station_id in station_ids:
                    missing = None if station_id in prices else 'not contained in the answer, please check the id'
                    self._report(f'Prices of station {station_id}', missing)
            self._set_items(prices, STATUS_KEYS)
        finally:
            self._price_lock.release()

    def update_detail_data(self) -> None:
        """Get the master data of all stations used by items and write them to the items"""
        self._update_details(self.station_ids)

    def _update_due_details(self) -> None:
        """Get the master data that are missing or older than details_update_cycle."""
        oldest = time.time() - DETAIL_CYCLES[self.details_update_cycle]
        station_ids = self.station_ids
        current = {
            station_id: self.station_details[station_id]
            for station_id in station_ids
            if self._detail_times.get(station_id, 0) > oldest
        }
        if self._write_known_details:
            self._write_known_details = False
            self._set_items(current, DETAIL_KEYS)
        self._update_details([station_id for station_id in station_ids if station_id not in current])

    def _update_details(self, station_ids: list[str]) -> None:
        """
        Get the master data of stations and write them to the items

        :param station_ids: ids of the stations
        """
        if not self._detail_lock.acquire(blocking=False):
            self.logger.debug('Update of the station details is already running')
            return
        try:
            for station_id in station_ids:
                if not self.alive:
                    return
                try:
                    details = self._reduce_detail(self._fetch_detail(station_id))
                except TankerkoenigError as e:
                    if not e.station_only:
                        # the other stations would fail the same way, the next check tries again
                        self._report('Station details', str(e))
                        return
                    self._report(f'Details of station {station_id}', str(e))
                    continue
                self._report('Station details', None)
                self._report(f'Details of station {station_id}', None)
                self.station_details[station_id] = details
                self._detail_times[station_id] = time.time()
                self._set_items({station_id: details}, DETAIL_KEYS)
        finally:
            self._detail_lock.release()

    def _set_items(self, data: dict[str, dict], keys: dict[str, str]) -> None:
        """
        Write values to the items

        :param data: station id -> values of the station
        :param keys: handled tankerkoenig_attr -> key of its value
        """
        for station_id, values in data.items():
            for item in list(self.get_items_for_mapping(station_id)):
                if not self.alive:
                    return
                attr = self.get_item_config(item)['attr']
                if attr not in keys:
                    continue
                value = values.get(keys[attr])
                if value is None or (attr in FUELS and not value):
                    # closed stations have no prices, and a price of False means the fuel is not sold
                    continue
                item(value, self.get_fullname())

    def _report(self, subject: str, error: str | None) -> None:
        """
        Log the begin and the end of a fault once

        :param subject: what has been requested
        :param error: reason of the fault, None if the request was successful
        """
        if error:
            if subject in self._faults:
                self.logger.debug(f'{subject}: {error}')
            else:
                self._faults.add(subject)
                self.logger.warning(f'{subject}: {error}. Further failures are logged at debug level only.')
        elif subject in self._faults:
            self._faults.discard(subject)
            self.logger.notice(f'{subject}: available again')

    ###################################################
    #  Requests
    ###################################################

    def _request(self, script: str, params: dict[str, Any]) -> dict:
        """
        Send a request to the API, see https://creativecommons.tankerkoenig.de/#techInfo

        :param script: list.php, detail.php or prices.php
        :param params: parameters of the request without the api key
        :return: answer
        :raises TankerkoenigError: if there is no answer or the answer is an error
        """
        try:
            response = requests.get(
                f'{BASE_URL}/{script}', params={**params, 'apikey': self._apikey}, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException as e:
            # the exception text contains the url including the api key
            raise TankerkoenigError(f'no connection to Tankerkönig ({type(e).__name__})') from None

        self.logger.debug(f'{script}: HTTP {response.status_code}, {len(response.content)} bytes')
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise TankerkoenigError(f'invalid answer from Tankerkönig (HTTP {response.status_code})')
        if not answer.get('ok'):
            message = str(answer.get('message', 'unknown error'))
            # there is no error code, only the text tells an invalid api key from an unknown station
            raise TankerkoenigError(f"Tankerkönig reports '{message}'", station_only='key' not in message.lower())
        return answer

    def _fetch_prices(self, station_ids: list[str]) -> tuple[dict[str, dict], str | None]:
        """
        Get the prices of stations, with as many requests as the API needs for their number

        :param station_ids: ids of the stations
        :return: prices per station, and the error if a request failed
        """
        prices: dict[str, dict] = {}
        for start in range(0, len(station_ids), MAX_STATIONS_PER_REQUEST):
            ids = ','.join(station_ids[start : start + MAX_STATIONS_PER_REQUEST])
            try:
                answer = self._request('prices.php', {'ids': ids}).get('prices')
            except TankerkoenigError as e:
                return prices, str(e)
            # without any station the answer contains an empty list
            for station_id, station in answer.items() if isinstance(answer, dict) else ():
                prices[station_id] = {**station, 'open': str(station.get('status')).lower() == 'open'}
        return prices, None

    def _fetch_detail(self, station_id: str) -> dict:
        """
        Get the details of a station

        :param station_id: id of the station
        :return: details
        :raises TankerkoenigError: if there is no answer or the answer is an error
        """
        station = self._request('detail.php', {'id': station_id}).get('station')
        if not isinstance(station, dict):
            raise TankerkoenigError('answer without station', station_only=True)
        keys = ('e5', 'e10', 'diesel', 'street', 'houseNumber', 'postCode', 'place', 'brand', 'id', 'lng', 'name')
        keys += ('lat', 'isOpen', 'openingTimes', 'wholeDay')
        return {key: station.get(key) for key in keys}

    @staticmethod
    def _reduce_detail(details: dict) -> dict:
        """
        Remove prices and opening state from details and add the address

        :param details: details of a station
        :return: reduced details
        """
        reduced = {key: value for key, value in details.items() if key not in (*FUELS, 'isOpen')}
        street = f'{details["street"] or ""} {details["houseNumber"] or ""}'
        place = f'{details["postCode"] or ""} {details["place"] or ""}'
        reduced['address'] = '\n'.join(' '.join(line.split()) for line in (street, place))
        return reduced
