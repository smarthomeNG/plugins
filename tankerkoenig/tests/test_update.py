"""Requests to Tankerkönig and the values written to the items."""

import threading
from unittest.mock import patch

import requests

import plugins.tankerkoenig as tankerkoenig

from .base import API_KEY, CLOSED_ID, OPEN_ID, TankerkoenigTestBase


class TestPrices(TankerkoenigTestBase):
    def test_prices_and_state_are_written(self):
        plugin = self.load()
        plugin.update_status_data()

        self.assertEqual(self.value('first.e10'), 1.389)
        self.assertEqual(self.value('first.diesel'), 1.129)
        self.assertIs(self.value('first.isopen'), True)
        self.assertEqual(self.rig.item('first.e10').property.last_change_by, f'{plugin.get_fullname()}:None')
        self.assertEqual(self.server.requests, [('prices.php', {'ids': f'{OPEN_ID},{CLOSED_ID}', 'apikey': API_KEY})])

    def test_closing_station_resets_open_and_keeps_the_prices(self):
        plugin = self.load()
        plugin.update_status_data()
        self.server.prices[OPEN_ID] = {'status': 'closed'}
        plugin.update_status_data()

        self.assertIs(self.value('first.isopen'), False)
        self.assertEqual(self.value('first.e10'), 1.389)

    def test_fuel_not_sold_keeps_the_item(self):
        plugin = self.load()
        self.rig.item('first.e10')(1.5)
        self.server.prices[OPEN_ID]['e10'] = False
        plugin.update_status_data()

        self.assertEqual(self.value('first.e10'), 1.5)
        self.assertEqual(self.value('first.diesel'), 1.129)

    def test_more_than_ten_stations_are_split(self):
        ids = [f'{number:08}-0000-0000-0000-000000000000' for number in range(23)]
        self.server.prices = {station_id: {'status': 'open', 'e5': 1 + i / 100} for i, station_id in enumerate(ids)}
        items = ''.join(
            f's{i}:\n    type: num\n    tankerkoenig_id: {station_id}\n    tankerkoenig_attr: E5\n'
            for i, station_id in enumerate(ids)
        )
        self.load(items).update_status_data()

        self.assertEqual([len(params['ids'].split(',')) for _, params in self.server.requests], [10, 10, 3])
        self.assertEqual([self.value(f's{i}') for i in range(23)], [1 + i / 100 for i in range(23)])

    def test_outage_is_logged_once_and_keeps_the_values(self):
        plugin = self.load()
        plugin.update_status_data()
        for failure in ((200, {'ok': False, 'message': 'apikey falsch'}), (503, b'<html>'), (200, [])):
            with self.subTest(failure=failure):
                self.rig.logs.records.clear()
                self.server.failure = failure
                plugin.update_status_data()
                plugin.update_status_data()
                self.assertEqual(len(self.messages('WARNING')), 1)
                self.assertEqual(self.value('first.e10'), 1.389)
                self.assertIs(self.value('first.isopen'), True)

                self.server.failure = None
                plugin.update_status_data()
                plugin.update_status_data()
                self.assertEqual(self.messages('NOTICE'), ['Prices: available again'])

    def test_reason_of_tankerkoenig_is_logged(self):
        plugin = self.load()
        self.server.failure = (200, {'ok': False, 'message': 'apikey falsch'})
        plugin.update_status_data()

        self.assertIn("Tankerkönig reports 'apikey falsch'", self.messages('WARNING')[0])

    def test_unknown_station_is_logged_once(self):
        del self.server.prices[CLOSED_ID]
        plugin = self.load()
        plugin.update_status_data()
        plugin.update_status_data()

        self.assertEqual(len(self.messages('WARNING')), 1)
        self.assertIn(CLOSED_ID, self.messages('WARNING')[0])
        self.assertEqual(self.value('first.e10'), 1.389)

    def test_api_key_is_never_logged(self):
        plugin = self.load()
        plugin.update_status_data()
        with patch.object(tankerkoenig, 'BASE_URL', 'http://127.0.0.1:1'):
            plugin.update_status_data()
            plugin.update_detail_data()
            self.assertEqual(plugin.get_petrol_stations(1, 2), [])

        self.assertEqual(len(self.messages('WARNING')), 3)
        for level in ('DEBUG', 'INFO', 'NOTICE', 'WARNING', 'ERROR'):
            self.assertNotIn(API_KEY, '\n'.join(self.messages(level)))

    def test_requests_have_a_timeout(self):
        plugin = self.load()
        with patch.object(requests, 'get', side_effect=requests.Timeout) as get:
            plugin.update_status_data()

        self.assertEqual(get.call_args.kwargs['timeout'], tankerkoenig.REQUEST_TIMEOUT)

    def test_second_update_does_not_wait_for_the_first(self):
        plugin = self.load()
        entered, leave = threading.Event(), threading.Event()
        answer = self.server.answer

        def slow_answer(script, params):
            entered.set()
            leave.wait(10)
            return answer(script, params)

        self.server.answer = slow_answer
        first = threading.Thread(target=plugin.update_status_data)
        first.start()
        try:
            self.assertTrue(entered.wait(10))
            plugin.update_status_data()
            self.assertEqual(len(self.server.requests), 1)
        finally:
            leave.set()
            first.join(10)
        self.assertEqual(self.value('first.e10'), 1.389)

    def test_answer_after_stop_is_not_written(self):
        plugin = self.load()
        answer = self.server.answer

        def stop_first(script, params):
            plugin.stop()
            return answer(script, params)

        self.server.answer = stop_first
        plugin.update_status_data()

        self.assertEqual(self.value('first.e10'), 0)

    def test_no_request_without_stations(self):
        self.load('unused:\n    type: bool\n').update_status_data()

        self.assertEqual(self.server.requests, [])


class TestDetails(TankerkoenigTestBase):
    def test_details_are_written(self):
        self.load().update_detail_data()

        self.assertEqual(self.value('first'), 'Esso Tankstelle')
        self.assertEqual(self.value('first.number'), '7')
        self.assertEqual(self.value('first.postcode'), 84152)
        self.assertEqual(self.value('first.address'), 'HAUPTSTR. 7\n84152 MENGKOFEN')

    def test_missing_house_number(self):
        self.server.details[OPEN_ID]['houseNumber'] = ' '
        self.load().update_detail_data()

        self.assertEqual(self.value('first.address'), 'HAUPTSTR.\n84152 MENGKOFEN')

    def test_failed_details_keep_the_values_and_are_repeated(self):
        plugin = self.load()
        job = self.rig.job('update_detail_data').obj
        self.server.failure = (500, b'')
        job()
        self.assertEqual(self.value('first.address'), '')
        self.assertEqual(self.server.scripts(), ['detail.php'], 'the other stations are not tried')

        self.server.failure = None
        job()
        self.assertEqual(self.value('first'), 'Esso Tankstelle')
        requested = len(self.server.requests)
        job()
        self.assertEqual(len(self.server.requests), requested, 'known details are not requested again')
        self.assertEqual(plugin.station_ids, [OPEN_ID, CLOSED_ID])

    def test_outdated_details_are_requested_again(self):
        plugin = self.load(details_update_cycle='daily')
        job = self.rig.job('update_detail_data').obj
        job()
        plugin._detail_times[OPEN_ID] -= tankerkoenig.DAY + 1
        self.server.requests.clear()
        job()

        self.assertEqual([params['id'] for _, params in self.server.requests], [OPEN_ID])

    def test_unknown_station_does_not_stop_the_others(self):
        del self.server.details[OPEN_ID]
        plugin = self.load()
        plugin.update_detail_data()

        self.assertEqual(list(plugin.station_details), [CLOSED_ID])
        self.assertIn("'keine Tankstelle'", self.messages('WARNING')[0])

    def test_invalid_key_stops_after_the_first_station(self):
        plugin = self.load()
        for message in ('Key existiert nicht oder ist deaktiviert', 'apikey falsch'):
            with self.subTest(message=message):
                self.rig.logs.records.clear()
                self.server.requests.clear()
                self.server.failure = (200, {'ok': False, 'message': message})
                plugin.update_detail_data()
                plugin.update_detail_data()
                self.assertEqual([params['id'] for _, params in self.server.requests], [OPEN_ID, OPEN_ID])
                self.assertEqual(len(self.messages('WARNING')), 1)

                self.server.failure = None
                plugin.update_detail_data()
                self.assertEqual(self.messages('NOTICE'), ['Station details: available again'])

    def test_item_added_later_gets_the_known_details(self):
        plugin = self.load()
        job = self.rig.job('update_detail_data').obj
        job()
        job()
        config = {'type': 'str', 'tankerkoenig_id': OPEN_ID, 'tankerkoenig_attr': 'place'}
        plugin.get_sh().items.create_item('first.place', config, persist=False)
        self.assertIs(plugin.alive, True, 'the core does not stop the plugin for a new item')
        self.server.requests.clear()
        job()

        self.assertEqual(self.value('first.place'), 'MENGKOFEN')
        self.assertEqual(self.server.requests, [])

    def test_restart_uses_known_details(self):
        plugin = self.load()
        self.rig.job('update_detail_data').obj()
        self.server.requests.clear()
        plugin.stop()
        self.rig.item('first')('')
        plugin.run()
        self.rig.job('update_detail_data').obj()

        self.assertEqual(self.value('first'), 'Esso Tankstelle')
        self.assertEqual(self.server.requests, [])


class TestPlugin(TankerkoenigTestBase):
    def test_jobs_follow_the_parameters(self):
        self.load(price_update_cycle=600)
        jobs = self.rig.plugin_jobs()
        self.assertEqual(set(jobs), {'update_status_data', 'update_detail_data'})
        self.assertEqual(jobs['update_status_data'].cycle, 600)
        self.rig.plugin.stop()
        self.assertEqual(self.rig.plugin_jobs(), {})

        self.load(price_update_cycle=0, details_update_cycle='disabled')
        self.assertEqual(self.rig.plugin_jobs(), {})

    def test_short_cycle_gives_a_warning(self):
        for cycle, warnings in ((60, 1), (300, 0), (0, 0)):
            with self.subTest(cycle=cycle):
                self.load(run=False, price_update_cycle=cycle)
                self.assertEqual(len(self.messages('WARNING')), warnings)

    def test_update_item_starts_an_update_and_is_reset(self):
        for cycle in (900, 0):
            with self.subTest(cycle=cycle):
                plugin = self.load(price_update_cycle=cycle)
                with patch.object(plugin, 'scheduler_trigger') as trigger:
                    self.rig.item('update')(True)
                trigger.assert_called_once_with('update_status_data', plugin.update_status_data)
                self.assertIs(self.value('update'), False)

    def test_update_item_of_stopped_plugin_does_nothing(self):
        plugin = self.load(run=False)
        with patch.object(plugin, 'scheduler_trigger') as trigger:
            self.rig.item('update')(True)
        trigger.assert_not_called()

    def test_renamed_and_removed_items(self):
        plugin = self.load()
        self.rig.rename(self.rig.item('first.e10'), 'first.super')
        item = self.rig.item('first.e10')
        plugin.update_status_data()
        self.assertEqual(item(), 1.389)

        plugin.remove_item(self.rig.item('second'))
        self.assertEqual(plugin.station_ids, [OPEN_ID])


class TestFunctions(TankerkoenigTestBase):
    def setUp(self) -> None:
        super().setUp()
        common = {'id': OPEN_ID, 'name': 'A', 'brand': 'B', 'street': 'S', 'houseNumber': '1', 'postCode': 1}
        self.station = {**common, 'place': 'P', 'lat': 1.0, 'lng': 2.0, 'dist': 1.1, 'isOpen': True}

    def test_search_for_one_fuel(self):
        self.server.stations = [{**self.station, 'price': 1.2}]
        plugin = self.load()

        self.assertEqual(plugin.get_petrol_stations(1, 2, 'e10', 'dist', rad='10'), [{**self.station, 'price': 1.2}])
        params = {'lat': '1', 'lng': '2', 'rad': '10', 'sort': 'dist', 'type': 'e10', 'apikey': API_KEY}
        self.assertEqual(self.server.requests, [('list.php', params)])

    def test_search_for_all_fuels(self):
        prices = {'e5': 1.3, 'e10': 1.2, 'diesel': 1.1}
        self.server.stations = [{**self.station, **prices}]
        plugin = self.load()
        plugin.get_sh()._lat, plugin.get_sh()._lon = 49.4, 11.1

        self.assertEqual(plugin.get_petrol_stations(price='all'), [{**self.station, **prices}])
        self.assertEqual(self.server.requests[0][1]['sort'], 'dist')
        self.assertEqual((self.server.requests[0][1]['lat'], self.server.requests[0][1]['lng']), ('49.4', '11.1'))

    def test_search_corrects_invalid_parameters(self):
        self.load().get_petrol_stations(1, 2, price='super', sort='name', rad=99)

        params = self.server.requests[0][1]
        self.assertEqual((params['type'], params['sort'], params['rad']), ('all', 'dist', '25'))

    def test_failed_functions_return_empty_results(self):
        plugin = self.load()
        self.server.failure = (200, {'ok': False, 'message': 'parameter error'})

        self.assertEqual(plugin.get_petrol_stations(1, 2), [])
        self.assertEqual(plugin.get_petrol_station_detail(OPEN_ID), {})
        self.assertEqual(plugin.get_petrol_station_detail_reduced(OPEN_ID), {})
        self.assertEqual(plugin.get_petrol_station_prices([OPEN_ID]), {})
        self.assertEqual(len(self.messages('WARNING')), 4)

    def test_prices_are_empty_if_one_of_several_requests_fails(self):
        ids = [OPEN_ID, *(f'{number:08}-0000-0000-0000-000000000000' for number in range(10))]
        items = ''.join(
            f's{i}:\n    type: num\n    tankerkoenig_id: {station_id}\n    tankerkoenig_attr: E5\n'
            for i, station_id in enumerate(ids)
        )
        plugin = self.load(items)
        answer = self.server.answer
        self.server.answer = lambda script, params: (
            answer(script, params) if OPEN_ID in params['ids'] else (503, b'<html>')
        )

        self.assertEqual(plugin.get_petrol_station_prices(ids), {})
        self.assertEqual(len(self.server.requests), 2)
        plugin.update_status_data()
        self.assertEqual(self.value('s0'), 1.409, 'the items get the prices that were received')

    def test_details_and_prices(self):
        plugin = self.load()

        self.assertEqual(plugin.get_petrol_station_detail(OPEN_ID)['e10'], 1.359)
        reduced = plugin.get_petrol_station_detail_reduced(OPEN_ID)
        self.assertEqual(reduced['address'], 'HAUPTSTR. 7\n84152 MENGKOFEN')
        self.assertFalse({'e5', 'e10', 'diesel', 'isOpen'} & set(reduced))
        prices = plugin.get_petrol_station_prices([OPEN_ID, CLOSED_ID])
        self.assertIs(prices[OPEN_ID]['open'], True)
        self.assertEqual(prices[CLOSED_ID], {'status': 'closed', 'open': False})
