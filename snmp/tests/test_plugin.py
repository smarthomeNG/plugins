"""Querying a local SNMP agent through the plugin loaded by the real SmartHomeNG loader."""

from datetime import timedelta
from typing import Any

from puresnmp.types import TimeTicks
from x690.types import OctetString

from plugins.snmp.tests.base import BROTHER_MAINTENANCE, SnmpTestBase
from tests.sdp_harness import PluginNotLoaded

DESCR = '1.3.6.1.2.1.1.1.0'
UPTIME = '1.3.6.1.2.1.1.3.0'
MAC = '1.3.6.1.2.1.2.2.1.6.2'
ERRORS = '1.3.6.1.2.1.25.3.5.1.2.1'
MAINTENANCE = '1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5.8.0'
MISSING = '1.3.6.1.2.1.99.1.0'

ITEMS = f"""
dev:
    reachable:
        type: bool
        snmp_status: reachable
    descr:
        type: str
        snmp_oid: '{DESCR}'
    uptime:
        type: num
        snmp_oid: '{UPTIME}'
    mac:
        type: str
        snmp_oid: '{MAC}'
        snmp_prop: mac-address
    errors:
        type: str
        snmp_oid: '{ERRORS}'
        snmp_prop: error-state
    toner:
        type: num
        snmp_oid: '{MAINTENANCE}'
        snmp_prop: brother
        snmp_brother_code: 6f
    drum:
        type: num
        snmp_oid: '.{MAINTENANCE}'
        snmp_prop: brother
        snmp_brother_code: 41
"""

MISSING_ITEM = f"""
    missing:
        type: num
        snmp_oid: '{MISSING}'
"""

REACHABLE_ONLY = """
dev:
    reachable:
        type: bool
        snmp_status: reachable
"""


class TestPoll(SnmpTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.agent.values = {
            DESCR: OctetString('Drucker Büro'.encode()),
            UPTIME: TimeTicks(timedelta(seconds=3600.5)),
            MAC: OctetString(bytes.fromhex('3c2af4010203')),
            ERRORS: OctetString(b'\x20\x00'),
            MAINTENANCE: OctetString(BROTHER_MAINTENANCE),
        }

    def test_poll_sets_items(self) -> None:
        rig = self.load(ITEMS)

        self.poll(rig)

        self.assertTrue(rig.item('dev.reachable')())
        self.assertEqual('Drucker Büro', rig.item('dev.descr')())
        self.assertEqual(3600.5, rig.item('dev.uptime')())
        self.assertEqual('3c:2a:f4:01:02:03', rig.item('dev.mac')())
        self.assertEqual('lowToner', rig.item('dev.errors')())
        self.assertEqual(9900, rig.item('dev.toner')())
        self.assertEqual(10000, rig.item('dev.drum')())
        self.assertEqual([], self.warnings(rig))

    def test_all_oids_in_one_request_each_once(self) -> None:
        rig = self.load(ITEMS)

        self.poll(rig)

        self.assertEqual([[DESCR, UPTIME, MAC, ERRORS, MAINTENANCE]], self.agent.requests)

    def test_snmp_max_oids_splits_requests(self) -> None:
        rig = self.load(ITEMS, snmp_max_oids=2)

        self.poll(rig)

        self.assertEqual([[DESCR, UPTIME], [MAC, ERRORS], [MAINTENANCE]], self.agent.requests)

    def test_too_big_falls_back_to_single_requests(self) -> None:
        self.agent.max_varbinds = 1
        rig = self.load(ITEMS)

        self.poll(rig)

        self.assertEqual(9900, rig.item('dev.toner')())
        self.assertEqual(6, len(self.agent.requests))

    def test_missing_oid_v2c_warns_once_and_sets_other_items(self) -> None:
        rig = self.load(ITEMS + MISSING_ITEM)

        self.poll(rig)
        self.poll(rig)

        self.assertEqual('Drucker Büro', rig.item('dev.descr')())
        self.assertEqual(0, rig.item('dev.missing')())
        self.assertEqual(1, len(self.warnings(rig, MISSING)))
        self.assertEqual(2, len(self.agent.requests))

    def test_missing_oid_v1_falls_back_to_single_requests(self) -> None:
        rig = self.load(ITEMS + MISSING_ITEM, snmp_version='1')

        self.poll(rig)

        self.assertEqual('Drucker Büro', rig.item('dev.descr')())
        self.assertEqual(9900, rig.item('dev.toner')())
        self.assertEqual(1, len(self.warnings(rig, MISSING)))
        self.assertEqual([DESCR, UPTIME, MAC, ERRORS, MAINTENANCE, MISSING], self.agent.requests[0])
        self.assertEqual(7, len(self.agent.requests))

    def test_value_available_again_is_logged(self) -> None:
        rig = self.load(ITEMS + MISSING_ITEM)
        self.poll(rig)

        self.agent.values[MISSING] = OctetString(b'7')
        self.poll(rig)

        self.assertEqual(7, rig.item('dev.missing')())
        self.assertEqual(1, len(self.infos(rig, 'available again')))

    def test_conversion_error_warns_once_and_keeps_value(self) -> None:
        self.agent.values[MAC] = self.integer(5)
        rig = self.load(ITEMS)

        self.poll(rig)
        self.poll(rig)

        self.assertEqual('', rig.item('dev.mac')())
        self.assertEqual(1, len(self.warnings(rig, 'dev.mac')))

    def test_unreachable_device_is_logged_on_change_only(self) -> None:
        rig = self.load(ITEMS)
        self.poll(rig)

        self.agent.silent = True
        self.poll(rig)
        self.poll(rig)
        reachable_while_silent = rig.item('dev.reachable')()
        self.agent.silent = False
        self.poll(rig)

        self.assertFalse(reachable_while_silent)
        self.assertTrue(rig.item('dev.reachable')())
        self.assertEqual(1, len(self.warnings(rig, 'does not answer')))
        self.assertEqual(9900, rig.item('dev.toner')())
        self.assertEqual(2, len(self.infos(rig, 'answers')))

    def test_reachable_only_queries_sys_uptime(self) -> None:
        rig = self.load(REACHABLE_ONLY)

        self.poll(rig)

        self.assertTrue(rig.item('dev.reachable')())
        self.assertEqual([[UPTIME]], self.agent.requests)

    def test_reachable_only_device_without_sys_uptime_is_reachable(self) -> None:
        self.agent.values = {}
        rig = self.load(REACHABLE_ONLY)

        self.poll(rig)

        self.assertTrue(rig.item('dev.reachable')())

    def test_reachable_only_silent_device_is_unreachable(self) -> None:
        self.agent.silent = True
        rig = self.load(REACHABLE_ONLY)

        self.poll(rig)

        self.assertFalse(rig.item('dev.reachable')())
        self.assertEqual(1, len(self.warnings(rig, 'does not answer')))

    def test_wrong_community_means_unreachable(self) -> None:
        rig = self.load(ITEMS, snmp_community='private')

        self.poll(rig)

        self.assertFalse(rig.item('dev.reachable')())
        self.assertEqual('', rig.item('dev.descr')())

    def test_unresolvable_host_means_unreachable(self) -> None:
        rig = self.load(ITEMS, snmp_host='host.invalid')

        self.poll(rig)

        self.assertFalse(rig.item('dev.reachable')())
        self.assertEqual(1, len(self.warnings(rig, 'does not answer')))

    def test_stop_ends_event_loop_and_poll(self) -> None:
        rig = self.load(ITEMS, run=False)
        rig.plugin.run()
        self.assertTrue(rig.plugin.alive)

        rig.plugin.stop()

        self.assertFalse(rig.plugin.alive)
        self.assertFalse(rig.plugin.pluginThread.is_alive())
        self.assertIsNone(rig.job('poll'))

    def test_restart_after_stop(self) -> None:
        rig = self.load(ITEMS)
        rig.plugin.stop()

        rig.plugin.run()
        self.poll(rig)

        self.assertEqual(9900, rig.item('dev.toner')())

    def test_poll_of_stopped_plugin_does_nothing(self) -> None:
        rig = self.load(ITEMS, run=False)

        rig.plugin.poll_device()

        self.assertEqual([], self.agent.requests)


class TestItems(SnmpTestBase):
    def test_invalid_items_are_not_registered(self) -> None:
        rig = self.load(
            """
dev:
    no_oid:
        type: str
        snmp_oid: 'sysDescr.0'
    brother_without_code:
        type: num
        snmp_oid: '1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5.8.0'
        snmp_prop: brother
""",
            run=False,
        )

        self.assertEqual([], rig.plugin.get_item_list())
        self.assertEqual(1, len(self.warnings(rig, 'no OID')))
        self.assertEqual(1, len(self.warnings(rig, 'snmp_brother_code')))

    def test_default_prop_follows_item_type(self) -> None:
        rig = self.load(
            f"""
dev:
    text:
        type: str
        snmp_oid: '{DESCR}'
    number:
        type: num
        snmp_oid: '{UPTIME}'
""",
            run=False,
        )

        self.assertEqual('string', rig.plugin.get_item_config(rig.item('dev.text'))['prop'])
        self.assertEqual('value', rig.plugin.get_item_config(rig.item('dev.number'))['prop'])

    def test_old_spelling_is_replaced_by_metadata(self) -> None:
        rig = self.load(
            f"""
dev:
    mac:
        type: str
        snmp_oid: '{MAC}'
        snmp_prop: mac-adress
""",
            run=False,
        )

        self.assertEqual('value', rig.plugin.get_item_config(rig.item('dev.mac'))['prop'])
        self.assertTrue(self.warnings(rig, 'mac-adress'))

    def test_structs_bind_to_instance_of_item(self) -> None:
        self.agent.values = {
            '1.3.6.1.2.1.1.5.0': OctetString(b'brn-printer'),
            '1.3.6.1.2.1.43.11.1.1.9.1.1': self.integer(-3),
            MAINTENANCE: OctetString(BROTHER_MAINTENANCE),
            '1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5.11.0': OctetString(bytes.fromhex('82 01 04 00 00 3a 94 ff')),
        }
        other = self.params(snmp_port=1)
        rig = self.load(
            f"""
printer:
    instance: {self.SECTION}
    struct:
      - snmp.system
      - snmp.printer
      - snmp.brother
""",
            other_sections={'snmp_other': other},
        )
        assert rig.sh.plugins is not None
        other_plugin = rig.sh.plugins.return_plugin('snmp_other')
        assert other_plugin is not None

        self.poll(rig)

        self.assertEqual('brn-printer', rig.item('printer.hostname')())
        self.assertTrue(rig.item('printer.reachable')())
        self.assertEqual(-3, rig.item('printer.toner.level')())
        self.assertEqual(
            {'oid': MAINTENANCE, 'prop': 'brother', 'code': '6f', 'error': ''},
            rig.plugin.get_item_config(rig.item('printer.toner_remaining')),
        )
        self.assertEqual(14996, rig.item('printer.drum_remaining_pages')())
        self.assertEqual([], other_plugin.get_item_list())
        self.assertEqual(21, len(rig.plugin.get_item_list()))


class TestQuery(SnmpTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.agent.values = {
            DESCR: OctetString(b'MFC-L2860DWE'),
            UPTIME: TimeTicks(timedelta(seconds=90)),
            MAINTENANCE: OctetString(BROTHER_MAINTENANCE),
        }
        self.rig = self.load(ITEMS)

    def test_get_shows_value_and_conversions(self) -> None:
        result = self.snmp(self.rig).query(f' .{DESCR} ')

        row = result['rows'][0]
        self.assertEqual(DESCR, row['oid'])
        self.assertEqual('OctetString', row['type'])
        self.assertEqual('MFC-L2860DWE', row['value'])
        self.assertEqual('MFC-L2860DWE', row['converted']['string'])
        self.assertTrue(row['converted']['value'].startswith('- ('))

    def test_get_shows_brother_records(self) -> None:
        row = self.snmp(self.rig).query(MAINTENANCE)['rows'][0]

        self.assertEqual('63: 1, 41: 10000, 11: 4, 31: 1, 6f: 9900, 81: 100', row['converted']['brother'])

    def test_walk_lists_subtree(self) -> None:
        result = self.snmp(self.rig).query('1.3.6.1.2.1.1', walk=True)

        self.assertEqual([DESCR, UPTIME], [row['oid'] for row in result['rows']])
        self.assertFalse(result['truncated'])

    def test_walk_is_limited(self) -> None:
        self.agent.values = {f'1.3.6.1.2.1.2.2.1.2.{index}': OctetString(b'eth') for index in range(1, 600)}

        result = self.snmp(self.rig).query('1.3.6.1.2.1.2', walk=True)

        self.assertEqual(500, len(result['rows']))
        self.assertTrue(result['truncated'])

    def test_get_of_missing_oid_gives_error(self) -> None:
        self.assertIn('no value', self.snmp(self.rig).query(MISSING)['error'])

    def test_invalid_oid_gives_error(self) -> None:
        self.assertIn('no OID', self.snmp(self.rig).query('sysDescr.0')['error'])
        self.assertEqual([], self.agent.requests)

    def test_query_of_stopped_plugin_gives_error(self) -> None:
        self.rig.plugin.stop()

        self.assertIn('not running', self.snmp(self.rig).query(DESCR)['error'])


class TestConfiguration(SnmpTestBase):
    def assert_not_loaded(self, message: str, **params: Any) -> None:
        with self.assertRaises(PluginNotLoaded) as raised:
            self.load(ITEMS, run=False, **params)
        self.assertTrue(any(message in m for m in raised.exception.logs.messages()), raised.exception.logs.messages())

    def test_v3_needs_user(self) -> None:
        self.assert_not_loaded('needs snmp_user', snmp_version='3')

    def test_v3_auth_needs_key(self) -> None:
        self.assert_not_loaded('needs snmp_auth_key', snmp_version='3', snmp_user='shng', snmp_auth_protocol='sha1')

    def test_v3_priv_needs_auth(self) -> None:
        self.assert_not_loaded(
            'needs authentication', snmp_version='3', snmp_user='shng', snmp_priv_protocol='aes', snmp_priv_key='x' * 8
        )

    def test_v3_with_auth_and_priv_loads(self) -> None:
        rig = self.load(
            ITEMS,
            run=False,
            snmp_version='3',
            snmp_user='shng',
            snmp_auth_protocol='sha1',
            snmp_auth_key='auth-key',
            snmp_priv_protocol='aes',
            snmp_priv_key='priv-key',
        )

        self.assertEqual('3', self.snmp(rig).version)

    def test_community_must_be_ascii(self) -> None:
        self.assert_not_loaded('ASCII', snmp_community='öffentlich')
