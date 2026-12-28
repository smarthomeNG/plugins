#!/usr/bin/env python3
"""db_addon's handle_onchange, execute_items, admin items and the pickle it writes."""

import datetime
import json
import os
import queue
import tempfile
import threading
import time
from unittest import mock

from plugins.database.tests.base import TestDatabaseBase
from plugins.db_addon.tests.base import addon_for, get_item
from plugins.db_addon.webif import WebInterface


class TestHandleOnchange(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def onchange(self, value, cached):
        """The item mock after a change to *value* of a day maximum which is *cached* so far."""
        database_item = get_item(self, 'main.num')
        config = {
            'cat': 'wertehistorie',
            'sub_cat': 'onchange',
            'database_item': database_item,
            'query_params': {'timeframe': 'day', 'func': 'max'},
        }
        self.addon.current_values['day'] = {database_item: {'max': cached}}
        item = mock.MagicMock()
        with (
            mock.patch.object(self.addon, 'get_item_config', return_value=config),
            mock.patch.object(self.addon, 'get_item_list', return_value=[item]),
        ):
            self.addon.handle_onchange(database_item, value)
        return item

    def test_item_gets_a_new_maximum(self):
        item = self.onchange(12.0, 10.0)
        item.assert_called_once_with(12.0, self.addon.get_fullname())

    def test_item_is_left_alone_without_a_new_maximum(self):
        item = self.onchange(8.0, 10.0)
        item.assert_not_called()

    def test_daily_mean_item_gets_the_mean_of_the_day_so_far(self):
        database_item = get_item(self, 'main.num')
        config = {
            'cat': 'tagesmittel',
            'sub_cat': 'onchange',
            'database_item': database_item,
            'query_params': {'timeframe': 'day', 'start': 0, 'end': 0},
        }
        today = self.addon.shtime.now().replace(second=0, microsecond=0)
        # as for the past days: the first value of each hour counts, the mean of those is the value
        log = [
            (int(today.replace(hour=hour, minute=minute).timestamp() * 1000), minutes * 60_000, value)
            for hour, minute, minutes, value in ((0, 0, 60, 10), (1, 0, 30, 14), (1, 30, 30, 40), (2, 0, 60, 18))
        ]
        item = mock.MagicMock()
        with (
            mock.patch.object(self.addon, 'get_item_config', return_value=config),
            mock.patch.object(self.addon, 'get_item_list', return_value=[item]),
            mock.patch.object(self.addon, '_query_item', return_value=log),
        ):
            self.addon.handle_onchange(database_item, 18)

        item.assert_called_once_with(14.0, self.addon.get_fullname())


class TestPeriodChange(TestDatabaseBase):
    """Onchange items at the end of a period; a period is ended by moving its first day back by one day."""

    def setUp(self):
        self.database = self.plugin()
        self.addon = addon_for(self, self.database)
        self.source = get_item(self, 'main.num')
        self.source_id = self.create_item(self.database, 'main.num')
        self.noon = self.addon.shtime.now().replace(hour=12, minute=0, second=0, microsecond=0)

    def item(self, path, fct, value=0, **conf):
        """The item at *path* as *fct* of main.num, holding *value*."""
        item = get_item(self, path)
        item.conf.update({'db_addon_fct': fct, 'db_addon_database_item': 'main.num', **conf})
        self.addon.parse_item(item)
        self.addon._update_database_items()
        item(value, 'test')
        return item

    def log(self, days_ago, value):
        time = int((self.noon - datetime.timedelta(days=days_ago)).timestamp() * 1000)
        self.database.insertLog(self.source_id, time=time, val=value, it='num')

    def end(self, timeframe):
        self.addon.periods[timeframe] -= datetime.timedelta(days=1)

    def change(self, value, changed=None):
        self.source(value, 'test')
        self.addon.handle_onchange(self.source, value, changed)

    def test_items_get_the_value_at_the_start_of_a_new_day(self):
        consumption = self.item('main.maxage', 'verbrauch_heute', 30)
        minimum = self.item('main.maxage_empty', 'minmax_heute_min', -3)
        maximum = self.item('main.maxage_sum', 'minmax_heute_max', 40)
        average = self.item('main.maxage_avg', 'minmax_heute_avg', 7)
        self.source(12, 'test')

        self.end('day')
        self.addon._start_new_periods()

        self.assertEqual([0, 12, 12, 12], [consumption(), minimum(), maximum(), average()])

    def test_minimum_and_maximum_include_the_value_held_at_the_start_of_the_day(self):
        minimum = self.item('main.maxage', 'minmax_heute_min')
        maximum = self.item('main.maxage_sum', 'minmax_heute_max')
        self.source(12, 'test')
        self.end('day')
        self.addon._start_new_periods()

        self.log(0, 15)
        self.change(15)

        self.assertEqual([12, 15], [minimum(), maximum()])

    def test_consumption_of_a_new_day_counts_from_its_own_start_value(self):
        consumption = self.item('main.maxage', 'verbrauch_heute')
        self.addon.previous_values['day'] = {self.source: {'': 100}}
        self.log(1, 150)
        self.end('day')

        self.change(151)

        self.assertEqual(1, consumption())

    def test_a_failed_query_for_the_start_value_is_not_kept(self):
        consumption = self.item('main.maxage', 'verbrauch_heute', 2)
        self.log(1, 1000)

        with mock.patch.object(self.addon, '_query_log_timestamp', return_value=None):
            self.change(1005)
        self.assertEqual(2, consumption())
        self.change(1007)

        self.assertEqual(7, consumption())

    def test_a_longer_period_keeps_its_values(self):
        maximum = self.item('main.maxage', 'minmax_woche_max', 50)
        self.addon.current_values['week'] = {self.source: {'max': 50}}

        self.end('day')
        self.change(20)

        self.assertEqual(50, maximum())
        self.assertEqual({'max': 50}, self.addon.current_values['week'][self.source])

    def test_a_change_of_the_ended_day_counts_for_the_week_only(self):
        of_day = self.item('main.maxage', 'minmax_heute_min', 10)
        of_week = self.item('main.maxage_sum', 'minmax_woche_min', 10)
        for timeframe in ('day', 'week'):
            self.addon.current_values[timeframe] = {self.source: {'min': 10}}
        # a fixed Wednesday: on a Monday the day before would belong to the week before, too
        wednesday = self.noon.replace(year=2026, month=12, day=23)
        self.addon.periods = self.addon._period_starts(wednesday.date())
        yesterday = int((wednesday - datetime.timedelta(days=1)).timestamp())

        # the periods of the running day would end those of that Wednesday
        with mock.patch.object(self.addon, '_start_new_periods'):
            self.change(3, changed=yesterday)

        self.assertEqual([10, 3], [of_day(), of_week()])

    def test_an_ignored_value_changes_no_item(self):
        minimum = self.item('main.maxage', 'minmax_heute_min', 5, db_addon_ignore_value=0)
        maximum = self.item('main.maxage_sum', 'minmax_heute_max', 9, db_addon_ignore_value_list=['> -10', '< 50'])
        consumption = self.item('main.maxage_avg', 'verbrauch_heute', 7, db_addon_ignore_value=0)
        ignored = [self.addon.get_item_config(item)['query_params']['ignore_value_list'] for item in (minimum, maximum)]
        self.addon.current_values['day'] = {
            self.source: {
                self.addon._extreme_cache_key('min', ignored[0]): 5,
                self.addon._extreme_cache_key('max', ignored[1]): 9,
            }
        }
        self.addon.previous_values['day'] = {self.source: {str(ignored[0]): 1}}  # the consumption ignores 0, too

        self.change(0)
        self.assertEqual([5, 9, 7], [minimum(), maximum(), consumption()])
        self.change(80)

        self.assertEqual([5, 9, 79], [minimum(), maximum(), consumption()])

    def test_an_ignored_first_value_is_no_minimum(self):
        minimum = self.item('main.maxage', 'minmax_heute_min', 8, db_addon_ignore_value=0)

        self.log(0.1, 0)
        self.change(0)
        self.assertEqual(8, minimum())
        self.log(0, 4)
        self.change(4)

        self.assertEqual(4, minimum())

    def test_an_ignored_value_does_not_start_a_period(self):
        minimum = self.item('main.maxage', 'minmax_heute_min', 8, db_addon_ignore_value=0)
        self.source(0, 'test')

        self.end('day')
        self.addon._start_new_periods()
        self.assertEqual(8, minimum())
        self.log(0, 6)
        self.change(6)

        self.assertEqual(6, minimum())

    def test_the_mean_follows_every_change(self):
        average = self.item('main.maxage_avg', 'minmax_heute_avg')
        midnight = int(self.noon.replace(hour=0).timestamp() * 1000)
        hour = 3_600_000
        means = []
        for n, value in enumerate((10, 20, 60)):
            self.database.insertLog(self.source_id, time=midnight + n * hour, duration=hour, val=value, it='num')
            self.change(value)
            means.append(average())

        self.assertEqual([10, 15, 30], means)

    def test_two_items_for_the_same_value_are_both_updated(self):
        first = self.item('main.maxage', 'minmax_heute_max')
        second = self.item('main.maxage_sum', 'minmax_heute_max')
        values = []
        for days_ago, value in ((0.3, 10), (0.2, 12), (0.1, 15)):
            self.log(days_ago, value)
            self.change(value)
            values.append((first(), second()))

        self.assertEqual([(10, 10), (12, 12), (15, 15)], values)

    def test_items_with_their_own_ignore_list_have_their_own_maximum(self):
        of_all = self.item('main.maxage', 'minmax_heute_max')
        up_to_50 = self.item('main.maxage_sum', 'minmax_heute_max', db_addon_ignore_value_list=['< 50'])
        self.log(0.3, 80)
        values = []
        for days_ago, value in ((0.2, 10), (0.1, 20)):
            self.log(days_ago, value)
            self.change(value)
            values.append((of_all(), up_to_50()))

        self.assertEqual([(80, 10), (80, 20)], values)

    def test_items_with_their_own_ignore_list_have_their_own_start_value(self):
        of_all = self.item('main.maxage', 'verbrauch_heute')
        without_0 = self.item('main.maxage_sum', 'verbrauch_heute', db_addon_ignore_value=0)
        self.log(1.2, 100)
        self.log(1.1, 0)

        self.log(0.1, 110)
        self.change(110)

        self.assertEqual([110, 10], [of_all(), without_0()])

    def test_an_item_added_while_the_plugin_runs_gets_the_value_of_its_like(self):
        self.item('main.maxage', 'minmax_heute_max')
        self.log(0.2, 15)
        self.change(15)
        self.addon.alive = True
        added = self.item('main.maxage_sum', 'minmax_heute_max')

        self.log(0.1, 12)
        self.change(12)

        self.assertEqual(15, added())

    def test_daily_mean_items_get_a_value_at_startup_and_on_recalculation(self):
        yesterday = int((self.noon - datetime.timedelta(days=1)).timestamp() * 1000)
        self.database.insertLog(self.source_id, time=yesterday, duration=None, val=10, it='num')  # still held
        items = [
            self.item(path, fct, db_addon_startup=True)
            for path, fct in (
                ('main.maxage', 'tagesmitteltemperatur_heute'),
                ('main.maxage_empty', 'tagesmitteltemperatur_tag'),
                ('main.maxage_sum', 'tagesmittelwert_tag'),
            )
        ]

        for option in ('startup', 'all'):
            with self.subTest(option=option):
                for item in items:
                    item(0, 'test')
                self.addon.execute_items(option=option)
                while not self.addon.item_queue.empty():
                    self.addon.handle_ondemand(self.addon.item_queue.get())

                self.assertEqual([10, 10, 10], [item() for item in items])

    def test_items_of_the_oldest_entry_are_recalculated_daily_and_leave_changes_alone(self):
        maximum = self.item('main.maxage', 'minmax_heute_max')
        oldest = [
            self.item('main.maxage_sum', 'general_oldest_value'),
            self.item('main.maxage_avg', 'general_oldest_log'),
        ]

        self.log(0.2, 80)
        self.change(80)  # an item without a timeframe among those updated on change raised a KeyError

        self.assertEqual(80, maximum())
        for item in oldest:
            self.assertIn(item, self.addon._ondemand_daily_items())

    def test_changes_leave_a_suspended_item_alone(self):
        maximum = self.item('main.maxage', 'minmax_heute_max', 9)
        consumption = self.item('main.maxage_sum', 'verbrauch_heute', 30)
        self.addon.current_values['day'] = {self.source: {'max': 9}}
        self.addon.previous_values['day'] = {self.source: {'': 1}}
        for item in (maximum, consumption):
            self.addon._suspend_item_calculation(item, True)

        self.log(0.2, 80)
        self.change(80)
        self.assertEqual([9, 30], [maximum(), consumption()])

        for item in (maximum, consumption):
            self.addon._suspend_item_calculation(item, False)
        self.log(1, 1)
        self.log(0.1, 3)
        self.change(3)
        self.assertEqual([80, 2], [maximum(), consumption()])  # the maximum reached meanwhile counts

    def test_a_suspended_plugin_changes_no_item(self):
        maximum = self.item('main.maxage', 'minmax_heute_max', 9)
        consumption = self.item('main.maxage_sum', 'verbrauch_heute', 30)
        self.addon.current_values['day'] = {self.source: {'max': 9}}
        self.addon.previous_values['day'] = {self.source: {'': 1}}
        self.addon.suspend(True)

        self.log(0.2, 80)
        self.change(80)
        self.end('day')
        self.addon._start_new_periods()
        self.assertEqual([9, 30], [maximum(), consumption()])

        self.addon.suspend(False)
        self.log(1, 1)
        self.log(0.1, 3)
        self.change(3)
        self.assertEqual([80, 2], [maximum(), consumption()])

    def test_a_suspended_item_is_left_alone(self):
        consumption = self.item('main.maxage', 'verbrauch_heute', 30)
        self.addon._suspend_item_calculation(consumption, True)

        self.end('day')
        self.addon._start_new_periods()

        self.assertEqual(30, consumption())

    def test_an_item_with_an_unresolved_database_item_is_left_alone(self):
        # parsed at runtime: db_addon_database_item is only resolved by run()
        item = get_item(self, 'main.maxage')
        item.conf.update({'db_addon_fct': 'minmax_heute_min', 'db_addon_database_item': 'main.num'})
        self.addon.parse_item(item)
        item(3, 'test')

        self.end('day')
        self.addon._start_new_periods()

        self.assertEqual(3, item())

    def test_work_loop_starts_a_new_period_without_a_change(self):
        consumption = self.item('main.maxage', 'verbrauch_heute', 30)
        self.end('day')
        self.addon.alive = True

        def stop(*_args):
            self.addon.alive = False
            raise queue.Empty

        with mock.patch.object(self.addon.item_queue, 'get', side_effect=stop):
            self.addon.work_item_queue()

        self.assertEqual(0, consumption())

    def test_a_queued_change_keeps_its_time(self):
        self.addon.alive = True
        self.addon.database_item_list = [self.source]
        self.addon.onchange_delay_time = 0
        before = int(time.time())

        self.addon.update_item(self.source, caller='test')
        self.addon.work_update_item_delay_deque()

        _item, _value, changed = self.addon.item_queue.get_nowait()
        self.assertTrue(before <= changed <= time.time())

    def test_restored_values_belong_to_the_day_they_were_saved(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addon.data_storage_path = os.path.join(directory.name, 'data.pkl')
        yesterday = self.noon - datetime.timedelta(days=1)
        self.addon._save_pickle({'stop_time': int(yesterday.timestamp())})

        self.addon.init_cache_data()

        self.assertEqual(yesterday.date(), self.addon.periods['day'])


class TestWorkLoop(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.alive = True

    def work(self, *entries):
        """Run the work loop over *entries*; it is stopped once the queue is empty."""
        for entry in entries:
            self.addon.item_queue.put(entry)
        queued_get = self.addon.item_queue.get

        def get(*_args):
            if self.addon.item_queue.empty():
                self.addon.alive = False
                raise queue.Empty
            return queued_get()

        with (
            mock.patch.object(self.addon.item_queue, 'get', side_effect=get),
            mock.patch.object(self.addon.logger, 'exception') as logged,
        ):
            self.addon.work_item_queue()
        return logged

    def test_a_failing_item_does_not_end_the_loop(self):
        first, second = get_item(self, 'main.num'), get_item(self, 'main.str')
        for handler, entries in (
            ('handle_ondemand', (first, second)),
            ('handle_onchange', ((first, 1, None), (second, 2, None))),
        ):
            with self.subTest(handler=handler):
                self.addon.alive = True
                with mock.patch.object(self.addon, handler, side_effect=[IndexError('no data'), None]) as handle:
                    logged = self.work(*entries)
                self.assertEqual(2, handle.call_count)
                logged.assert_called_once()
                self.assertIn('main.num', logged.call_args.args[0])

    def test_value_lists_are_shared_by_one_calculation_run_only(self):
        first, second = get_item(self, 'main.num'), get_item(self, 'main.str')
        seen = []

        def handle(item):
            seen.append(list(self.addon.value_list_raw_data))
            self.addon.value_list_raw_data[item.property.path] = []

        with mock.patch.object(self.addon, 'handle_ondemand', side_effect=handle):
            self.work(first, second)

        self.assertEqual([[], ['main.num']], seen)
        self.assertEqual({}, self.addon.value_list_raw_data)

    def test_a_failing_period_change_does_not_end_the_loop(self):
        item = get_item(self, 'main.num')
        with (
            mock.patch.object(self.addon, '_start_new_periods', side_effect=[ValueError('broken'), None, None]),
            mock.patch.object(self.addon, 'handle_ondemand') as handle,
        ):
            logged = self.work(item)
        handle.assert_called_once_with(item)
        logged.assert_called_once()


class TestQueryLock(TestDatabaseBase):
    """The lock of the database, with lock_db_for_query, after a query which fails."""

    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.lock_db_for_query = True
        self.addCleanup(self.release)

    def release(self):
        """Release a lock left behind, else closing the database after the test fails."""
        if self.addon._db._fdb_lock.locked():
            self.addon._db.release()

    def test_the_lock_is_released_after_a_failure(self):
        lost = OSError('connection lost')
        for case, method, broken in (
            ('commit fails', 'commit', mock.Mock(side_effect=lost)),
            ('cursor fails', 'cursor', mock.Mock(side_effect=lost)),
            ('no cursor, the connection was lost just before', 'cursor', mock.Mock(return_value=None)),
        ):
            with self.subTest(case):
                with (
                    mock.patch.object(self.addon._db, 'verify', return_value=1),
                    mock.patch.object(self.addon._db, method, broken),
                ):
                    self.assertIsNone(self.addon._fetchall('SELECT 1'))
                self.assertFalse(self.addon._db._fdb_lock.locked())
                self.assertEqual([(1,)], [tuple(row) for row in self.addon._fetchall('SELECT 1')])


class TestExecuteItems(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())

    def test_unknown_option_is_refused_with_a_warning(self):
        with mock.patch.object(self.addon.logger, 'warning') as warning:
            self.assertFalse(self.addon.execute_items(option='alle'))
        warning.assert_called_once()
        self.assertIn('alle', warning.call_args.args[0])
        self.assertTrue(self.addon.item_queue.empty())

    def test_known_option_is_accepted(self):
        with mock.patch.object(self.addon.logger, 'warning') as warning:
            self.assertTrue(self.addon.execute_items(option='all'))
        warning.assert_not_called()


class TestAdminItem(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.alive = True

    def test_recalc_all_queues_all_items_and_resets_the_admin_item(self):
        item = mock.MagicMock(return_value=True)
        item.conf = {'db_addon_admin': 'recalc_all'}
        due = get_item(self, 'main.num')
        with mock.patch.object(self.addon, '_all_items', return_value=[due]):
            self.addon.update_item(item, caller='test')
        self.assertIs(due, self.addon.item_queue.get_nowait())
        # read once, then set back once
        self.assertEqual([mock.call(), mock.call(False, self.addon.get_fullname())], item.call_args_list)

    def test_setting_an_admin_item_to_false_does_nothing(self):
        due = get_item(self, 'main.num')
        self.addon.current_values['day'] = {due: {'max': 1}}
        with mock.patch.object(self.addon, '_all_items', return_value=[due]):
            for function in ('recalc_all', 'clean_cache_values'):
                item = mock.MagicMock(return_value=False)
                item.conf = {'db_addon_admin': function}
                self.addon.update_item(item, caller='test')

        self.assertTrue(self.addon.item_queue.empty())
        self.assertEqual({due: {'max': 1}}, self.addon.current_values['day'])


class TestSuspend(TestDatabaseBase):
    """The admin item suspend and the plugin button of the web interface."""

    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        self.addon.alive = True
        self.switch = get_item(self, 'main.bool')
        self.switch.conf.update({'db_addon_admin': 'suspend'})
        self.addon.parse_item(self.switch)

    def set_switch(self, value):
        self.switch(value, 'test')
        self.addon.update_item(self.switch, caller='test')

    def test_nothing_is_calculated_while_suspended(self):
        due = get_item(self, 'main.num')
        self.addon.item_queue.put(due)

        self.set_switch(True)
        self.assertTrue(self.addon.item_queue.empty())
        with mock.patch.object(self.addon, '_all_items', return_value=[due]):
            self.assertFalse(self.addon.execute_items(option='all'))
            self.assertTrue(self.addon.item_queue.empty())

            self.set_switch(False)
            self.assertTrue(self.addon.execute_items(option='all'))

        self.assertIs(due, self.addon.item_queue.get_nowait())

    def test_the_admin_item_shows_the_state(self):
        self.addon.suspend(True)
        self.assertTrue(self.switch())
        self.addon.suspend(False)
        self.assertFalse(self.switch())

    def test_a_suspend_item_which_is_set_at_start_suspends(self):
        self.switch(True, 'cache')
        with (
            mock.patch.object(self.addon, '_check_db_existence', return_value=True),
            mock.patch.object(self.addon, '_open_database', return_value=True),
            mock.patch.object(self.addon, 'scheduler_add'),
            mock.patch.object(self.addon, 'work_item_queue'),
            mock.patch.object(self.addon, 'translate', return_value=''),
        ):
            self.addon.run()

        self.assertTrue(self.addon.suspended)

    def test_the_plugin_button_of_the_web_interface_suspends_and_resumes(self):
        webif = WebInterface.__new__(WebInterface)
        webif.plugin, webif.logger = self.addon, self.addon.logger

        for button, state in (('True', True), ('False', False)):
            self.assertEqual(json.dumps(state).encode(), webif.submit(f'plugin_button:pause_plugin,{button}'))
            self.assertEqual(state, json.loads(webif.get_data_html() or '{}')['plugin_suspended'])
            self.assertEqual(state, self.switch())
            self.assertTrue(self.addon.alive)


class TestRunAndStop(TestDatabaseBase):
    """run() and stop() as the pause item calls them."""

    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        for name, result in (
            ('_check_db_existence', True),
            ('_open_database', True),
            ('scheduler_add', None),
            ('scheduler_remove_all', None),
            ('save_cache_data', None),
            ('translate', ''),
        ):
            patcher = mock.patch.object(self.addon, name, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_plugin(self):
        """run() as another thread calls it, which gets it back."""
        caller = threading.Thread(target=self.addon.run, daemon=True)
        caller.start()
        caller.join(5)
        self.addCleanup(setattr, self.addon, 'alive', False)
        self.assertFalse(caller.is_alive(), 'run() does not return')

    def work_loops(self):
        name = f'{self.addon.get_fullname()}.work'
        return [thread for thread in threading.enumerate() if thread.name == name]

    def test_run_returns_and_one_work_loop_processes_the_queue(self):
        processed = threading.Event()
        with mock.patch.object(self.addon, 'handle_ondemand', side_effect=lambda item: processed.set()):
            self.run_plugin()
            self.addon.stop()
            self.assertEqual([], self.work_loops())
            self.run_plugin()
            self.addon.item_queue.put(get_item(self, 'main.num'))
            self.assertTrue(processed.wait(5))

        self.assertEqual(1, len(self.work_loops()))
        self.addon.stop()
        self.assertEqual([], self.work_loops())

    def test_a_start_restores_the_saved_values_and_a_resume_drops_them(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addon.data_storage_path = os.path.join(directory.name, 'data.pkl')
        saved = {'previous_values': {'day': {'main.num': {'': 100}}}, 'stop_time': int(time.time())}
        self.addon._save_pickle(saved)  # read by run(), the items are not loaded yet when the plugin is initialized

        self.run_plugin()
        self.assertEqual({get_item(self, 'main.num'): {'': 100}}, self.addon.previous_values['day'])

        self.addon.stop()
        self.run_plugin()

        self.assertEqual({}, self.addon.previous_values['day'])
        self.addon.stop()


class TestOldestValue(TestDatabaseBase):
    def test_an_item_with_an_empty_log_keeps_its_value(self):
        database = self.plugin()
        addon = addon_for(self, database)
        source_id = self.create_item(database, 'main.num')
        item = get_item(self, 'main.maxage')
        item.conf.update({'db_addon_fct': 'general_oldest_value', 'db_addon_database_item': 'main.num'})
        addon.parse_item(item)
        addon._update_database_items()
        item(5, 'test')

        addon.handle_ondemand(item)
        self.assertEqual(5, item())

        database.insertLog(source_id, time=1000, val=3, it='num')
        addon.handle_ondemand(item)
        self.assertEqual(3, item())

    def test_entries_deleted_by_the_database_are_noticed_at_the_next_day(self):
        database = self.plugin()
        addon = addon_for(self, database)
        source_id = self.create_item(database, 'main.num')
        database.insertLog(source_id, time=1000, val=3, it='num')
        database.insertLog(source_id, time=2000, val=4, it='num')
        item = get_item(self, 'main.maxage')
        item.conf.update({'db_addon_fct': 'general_oldest_value', 'db_addon_database_item': 'main.num'})
        addon.parse_item(item)
        addon._update_database_items()
        addon.handle_ondemand(item)
        self.assertEqual(3, item())

        database.deleteLog(source_id, time_end=1500)  # what database_maxage does
        addon.periods['day'] -= datetime.timedelta(days=1)
        addon._start_new_periods()
        addon.handle_ondemand(item)

        self.assertEqual(4, item())


class TestSavePickle(TestDatabaseBase):
    def setUp(self):
        self.addon = addon_for(self, self.plugin())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def test_data_is_written_and_read_back(self):
        self.addon.data_storage_path = os.path.join(self.directory, 'sub', 'data.pkl')
        self.addon._save_pickle({'a': 1})
        self.assertEqual({'a': 1}, self.addon._read_pickle())

    def test_only_the_start_values_survive_a_restart(self):
        self.addon.data_storage_path = os.path.join(self.directory, 'data.pkl')
        source = get_item(self, 'main.num')
        self.addon.previous_values['day'] = {source: {'': 1}}
        self.addon.current_values['day'] = {source: {'max': 9}}  # misses what changes until run() is done
        self.addon.item_cache = {source: {'id': 7}}  # another item in a database which was changed meanwhile

        self.addon.save_cache_data()
        self.addon.init_cache_data()

        self.assertEqual({source: {'': 1}}, self.addon.previous_values['day'])
        self.assertEqual({}, self.addon.current_values['day'])
        self.assertEqual({}, self.addon.item_cache)

    def test_directory_which_cannot_be_created_is_not_an_error(self):
        blocker = os.path.join(self.directory, 'file')
        with open(blocker, 'w') as f:
            f.write('x')
        self.addon.data_storage_path = os.path.join(blocker, 'data.pkl')
        self.addon._save_pickle({'a': 1})
        self.assertFalse(os.path.exists(self.addon.data_storage_path))
