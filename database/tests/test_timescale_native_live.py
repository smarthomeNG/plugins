#!/usr/bin/env python3
"""Native-mode retention and aggregation against a real TimescaleDB server.

Run only when ``SHNG_TEST_TIMESCALE_DSN`` holds a libpq connection string of a
server with the TimescaleDB extension and a role that may create databases,
e.g. ``host=127.0.0.1 port=55432 user=postgres password=secret``. Every test
works in its own, freshly created database and drops it afterwards. The policy
jobs are run on demand via ``run_job()``; the server must run without background
workers (``timescaledb.max_background_workers=0``), so no job runs on its own
schedule in between - the tests are skipped otherwise.

A throwaway server for this::

    docker run -d --name shng-timescale-test -e POSTGRES_PASSWORD=secret \\
        -p 127.0.0.1:55432:5432 timescale/timescaledb:latest-pg17 \\
        postgres -c timescaledb.max_background_workers=0
"""

import datetime
import os
import unittest
import uuid

from plugins.database.tests.base import TestDatabaseBase

try:
    import psycopg2
    import psycopg2.extensions
except ImportError:  # pragma: no cover - depends on the test environment
    psycopg2 = None

DSN_ENV = 'SHNG_TEST_TIMESCALE_DSN'
DAY_MS = 86400000


@unittest.skipUnless(psycopg2 is not None and os.environ.get(DSN_ENV), f'{DSN_ENV} not set')
class TimescaleLiveTestBase(TestDatabaseBase):
    """Creates a scratch database per test and offers helpers to fill and inspect it."""

    def setUp(self):
        self._server = psycopg2.extensions.parse_dsn(os.environ[DSN_ENV])
        self._dbname = f'shng_test_{uuid.uuid4().hex[:12]}'
        admin = self._admin_connection('postgres')
        with admin.cursor() as cur:
            cur.execute('SHOW timescaledb.max_background_workers;')
            workers = int(cur.fetchone()[0])
            if workers == 0:
                cur.execute(f'CREATE DATABASE {self._dbname};')
        admin.close()
        if workers:
            self.skipTest('server runs TimescaleDB background workers (timescaledb.max_background_workers > 0)')
        self.addCleanup(self._drop_database)

    def _admin_connection(self, dbname):
        """Autocommit connection outside the plugin, needed for CALL run_job() and DDL."""
        conn = psycopg2.connect(**{**self._server, 'dbname': dbname})
        conn.autocommit = True
        return conn

    def _drop_database(self):
        admin = self._admin_connection('postgres')
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS {self._dbname} WITH (FORCE);')
        admin.close()

    def native_plugin(self, **overrides):
        """Database plugin on the scratch database, native aggregation and retention on.

        Items with database_maxage in test_items.yaml: main.maxage (30 days, here 'avg' per
        24h via the defaults below) and several 1-day items with 1h intervals.
        """
        connect = {
            'host': self._server.get('host', '127.0.0.1'),
            'port': int(self._server.get('port', 5432)),
            'user': self._server['user'],
            'password': self._server.get('password', ''),
            'database': self._dbname,
        }
        params = {
            'driver': 'psycopg2',
            'connect': connect,
            'timescale_hypertable': True,
            'timescale_compress': False,
            'timescale_native_aggregation': True,
            'timescale_native_retention': True,
            'default_maxage_action': 'avg',
            'default_maxage_interval': '24h',
        }
        params.update(overrides)
        return self.plugin(**params)

    def log_daily(self, plugin, item_name, days):
        """One row per day at UTC midnight for the last *days* days (today included), value = age in days."""
        today = datetime.datetime.now(datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        midnight_s = int(today.timestamp())
        self.create_log(plugin, item_name, [(midnight_s - age * 86400, None, age) for age in range(days)])
        return midnight_s * 1000

    def run_jobs(self, proc_name):
        """Run every policy job of *proc_name* once, synchronously."""
        conn = self._admin_connection(self._dbname)
        with conn.cursor() as cur:
            cur.execute('SELECT job_id FROM timescaledb_information.jobs WHERE proc_name = %s;', (proc_name,))
            for (job_id,) in cur.fetchall():
                cur.execute('CALL run_job(%s);', (job_id,))
        conn.close()

    def refresh(self):
        self.run_jobs('policy_refresh_continuous_aggregate')

    def retain(self):
        self.run_jobs('policy_retention')


class TestAggregatesOutliveRawRetention(TimescaleLiveTestBase):
    def test_daily_aggregates_remain_after_raw_chunks_are_dropped(self):
        plugin = self.native_plugin()
        today_ms = self.log_daily(plugin, 'main.maxage', 61)
        plugin._setup_timescale_native()

        self.refresh()
        self.retain()
        self.refresh()

        # 30 days maxage + 7 days chunk: raw rows older than 44 days are gone for sure
        start, end = today_ms - 60 * DAY_MS, today_ms - 45 * DAY_MS
        self.assertEqual(sum(range(46, 61)), plugin._single('sum', start, end, item='main.maxage'))

    def test_retention_running_before_any_refresh_keeps_aggregates(self):
        plugin = self.native_plugin()
        today_ms = self.log_daily(plugin, 'main.maxage', 61)
        plugin._setup_timescale_native()

        self.retain()
        self.refresh()

        start, end = today_ms - 60 * DAY_MS, today_ms - 45 * DAY_MS
        self.assertEqual(sum(range(46, 61)), plugin._single('sum', start, end, item='main.maxage'))


class TestExistingPoliciesFollowConfiguration(TimescaleLiveTestBase):
    def test_enabling_retention_later_keeps_aggregates(self):
        before = self.native_plugin(timescale_native_retention=False)
        today_ms = self.log_daily(before, 'main.maxage', 61)
        before._setup_timescale_native()
        self.refresh()

        after = self.native_plugin()
        after._setup_timescale_native()
        self.retain()
        self.refresh()

        start, end = today_ms - 60 * DAY_MS, today_ms - 45 * DAY_MS
        self.assertEqual(sum(range(46, 61)), after._single('sum', start, end, item='main.maxage'))

    def test_switching_retention_off_after_drops_keeps_aggregates(self):
        before = self.native_plugin()
        today_ms = self.log_daily(before, 'main.maxage', 61)
        before._setup_timescale_native()
        self.refresh()
        self.retain()

        after = self.native_plugin(timescale_native_retention=False)
        after._setup_timescale_native()
        self.refresh()

        start, end = today_ms - 60 * DAY_MS, today_ms - 45 * DAY_MS
        self.assertEqual(sum(range(46, 61)), after._single('sum', start, end, item='main.maxage'))

    def test_restart_after_drops_keeps_aggregates(self):
        first = self.native_plugin()
        today_ms = self.log_daily(first, 'main.maxage', 61)
        first._setup_timescale_native()
        self.refresh()
        self.retain()

        second = self.native_plugin()
        second._setup_timescale_native()
        self.refresh()

        start, end = today_ms - 60 * DAY_MS, today_ms - 45 * DAY_MS
        self.assertEqual(sum(range(46, 61)), second._single('sum', start, end, item='main.maxage'))

    def test_raising_maxage_keeps_raw_data_longer(self):
        before = self.native_plugin()
        self.log_daily(before, 'main.maxage', 61)
        before._setup_timescale_native()

        after = self.native_plugin(default_maxage=60)
        after._setup_timescale_native()
        self.retain()

        item_id = after.id(self.sh.items.return_item('main.maxage'), False)
        self.assertEqual(61, len(after.readLogs(item_id)))
