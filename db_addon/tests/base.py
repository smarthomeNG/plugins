#!/usr/bin/env python3
"""A db_addon instance on a real database plugin, for tests."""

import os

from lib.item.item import Item
from plugins.db_addon import DatabaseAddOn

ADDON_DEFAULTS = {
    'database_plugin_config': 'database',
    'startup_run_delay': 60,
    'ignore_0': [],
    'value_filter': {},
    'optimize_value_filter': True,
    'use_oldest_entry': False,
    'lock_db_for_query': False,
    'pause_item': '',
}


def addon_for(test, database):
    """db_addon instance on *database*, connected as run() would, without its work loop; closed after *test*."""
    DatabaseAddOn._parameters = dict(ADDON_DEFAULTS)
    addon = DatabaseAddOn.__new__(DatabaseAddOn)
    addon._set_sh(test.sh)
    addon.__init__(test.sh)
    addon._db_plugin = database
    test.assertTrue(addon._get_db_parameter())
    test.assertTrue(addon._open_database())
    addon.last_connect_time = 0  # run() reaches the first query only after startup_run_delay, past the reconnect limit
    test.addCleanup(addon._db.close)
    return addon


def mariadb_plugin(test):
    """Database plugin of *test* on the server of SHNG_TEST_MARIADB_PORT, on localhost with user root without
    password, in the database db_addon_test (dropped!).
    """
    import pymysql

    connect = {'host': '127.0.0.1', 'port': int(os.environ['SHNG_TEST_MARIADB_PORT']), 'user': 'root'}
    with pymysql.connect(**connect) as server, server.cursor() as cursor:
        cursor.execute('DROP DATABASE IF EXISTS db_addon_test')
        cursor.execute('CREATE DATABASE db_addon_test')
    return test.plugin(driver='pymysql', connect={**connect, 'database': 'db_addon_test'})


def get_item(test, path) -> Item:
    """The item at *path* of the test's MockSmartHome."""
    items = test.sh.items
    assert items is not None
    item = items.return_item(path)
    assert item is not None, path
    return item
