#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Link quality derived from a node's own Thread/Wi-Fi diagnostics reports."""

import unittest

from plugins.matter.linkquality import (
    LinkField,
    LinkQuality,
    Transport,
    matter_link_quality,
    otbr_link_qualities,
    thread_ext_address,
)

# Real NeighborTable entries from commissioned devices (field IDs as matter-server sends them).
SED_PARENT = {
    '0': 13116839658344300499, '1': 10338, '2': 27648, '3': 2408707, '4': 188936, '5': 1, '6': -90, '7': -91,
    '8': 7, '9': 0, '10': True, '11': True, '12': True, '13': False,
}  # fmt: skip
ROUTER_CHILD = {
    '0': 14563731778579088333, '1': 0, '2': 55308, '3': 98426, '4': 40, '5': 3, '6': -73, '7': -74,
    '8': 9, '9': 0, '10': False, '11': False, '12': False, '13': True,
}  # fmt: skip
ROUTER_NEIGHBOR = {
    '0': 13116839658344300499, '1': 3, '2': 27648, '3': 438580, '4': 95400, '5': 2, '6': -81, '7': -80,
    '8': 21, '9': 0, '10': True, '11': True, '12': True, '13': False,
}  # fmt: skip


class TestThread(unittest.TestCase):
    def test_end_device_reports_its_parent_link(self):
        link = matter_link_quality(53, 7, [SED_PARENT], received_at=1000.0)

        self.assertEqual(link, LinkQuality(Transport.THREAD, rssi=-90, lqi=1, parent=0x6C00, last_heard=1000.0 - 10338))

    def test_router_ignores_its_children_and_reports_its_router_neighbor(self):
        link = matter_link_quality(53, 7, [ROUTER_CHILD, ROUTER_NEIGHBOR], received_at=500.0)

        self.assertEqual((link.rssi, link.lqi, link.parent, link.last_heard), (-81, 2, 0x6C00, 497.0))

    def test_strongest_router_neighbor_wins(self):
        weak = {**ROUTER_NEIGHBOR, '2': 1024, '6': -95}

        link = matter_link_quality(53, 7, [weak, ROUTER_NEIGHBOR], received_at=None)

        self.assertEqual(link.parent, 0x6C00)

    def test_last_rssi_stands_in_for_an_unset_average(self):
        link = matter_link_quality(53, 7, [{**SED_PARENT, '6': None}], received_at=None)

        self.assertEqual(link.rssi, -91)

    def test_cached_report_has_no_last_heard(self):
        link = matter_link_quality(53, 7, [SED_PARENT], received_at=None)

        self.assertIsNone(link.last_heard)
        self.assertEqual(link.rssi, -90)

    def test_detached_device_has_an_empty_link(self):
        self.assertEqual(matter_link_quality(53, 7, [], received_at=1.0), LinkQuality(Transport.THREAD))


class TestWifi(unittest.TestCase):
    def test_rssi_report_is_heard_when_received(self):
        self.assertEqual(
            matter_link_quality(54, 4, -69, received_at=42.0), LinkQuality(Transport.WIFI, rssi=-69, last_heard=42.0)
        )

    def test_null_rssi_stays_unset(self):
        self.assertIsNone(matter_link_quality(54, 4, None, received_at=42.0).rssi)


class TestOtherAttributes(unittest.TestCase):
    def test_unrelated_attribute_has_no_link_quality(self):
        self.assertIsNone(matter_link_quality(53, 1, 2, received_at=1.0))
        self.assertIsNone(matter_link_quality(1026, 0, 2150, received_at=1.0))


class TestFieldAccess(unittest.TestCase):
    def test_every_field_is_readable(self):
        link = LinkQuality(Transport.THREAD, rssi=-1, lqi=2, parent=3, last_heard=4.0)

        self.assertEqual([link.value(field) for field in LinkField], [-1, 2, 4.0, 3])


# Shaped like ot-br-posix's REST serializer (src/rest/json.cpp): one diagnostics item per router.
BR_DIAG = {
    'extAddress': 'b608602c5b5e3fd3',
    'rloc16': '0x6c00',
    'routerId': 27,
    'children': [
        {'rloc16': '0x6c47', 'childId': 71, 'extAddress': 'ca1cc4e4024643cd', 'age': 12, 'linkAge': 15200,
         'linkMargin': 1, 'averageRssi': -99, 'lastRssi': -98, 'supportsErrorRate': True, 'frameErrorRate': 0.1025},
    ],
    'childTable': [{'childId': 71, 'timeout': 240, 'linkQuality': 0, 'mode': {}}],
    'routerNeighbors': [
        {'rloc16': '0xd800', 'extAddress': 'ca3709c0f2d0c3fd', 'linkAge': 600, 'linkMargin': 12, 'averageRssi': -88,
         'lastRssi': -88, 'supportsErrorRate': False},
    ],
}  # fmt: skip
EVE_DIAG = {
    'extAddress': 'ca3709c0f2d0c3fd',
    'rloc16': '0xd800',
    'routerId': 54,
    'children': [
        {'rloc16': '0xd812', 'childId': 18, 'extAddress': '3aec41fc9dbd8ff5', 'age': 7, 'averageRssi': -75,
         'lastRssi': -76, 'linkMargin': 25},
    ],
    'routerNeighbors': [
        {'rloc16': '0x6c00', 'extAddress': 'b608602c5b5e3fd3', 'averageRssi': -86, 'lastRssi': -87},
    ],
}  # fmt: skip


class TestBorderRouterDiagnostics(unittest.TestCase):
    def setUp(self):
        self.links = otbr_link_qualities([BR_DIAG, EVE_DIAG], now=10_000.0)

    def test_child_link_is_measured_by_its_parent(self):
        self.assertEqual(
            self.links['ca1cc4e4024643cd'],
            LinkQuality(Transport.THREAD, rssi=-99, lqi=0, parent=0x6C00, last_heard=10_000.0 - 12),
        )

    def test_child_without_a_child_table_entry_has_no_lqi(self):
        self.assertEqual(self.links['3aec41fc9dbd8ff5'].parent, 0xD800)
        self.assertIsNone(self.links['3aec41fc9dbd8ff5'].lqi)

    def test_router_link_is_its_strongest_router_neighbor_as_seen_by_that_neighbor(self):
        link = self.links['ca3709c0f2d0c3fd']

        self.assertEqual((link.rssi, link.parent, link.last_heard), (-88, 0x6C00, None))

    def test_router_strongest_neighbor_wins_across_reporters(self):
        weak = {**BR_DIAG, 'extAddress': '00000000000000aa', 'rloc16': '0x0400',
                'children': [], 'routerNeighbors': [{**BR_DIAG['routerNeighbors'][0], 'averageRssi': -97}]}  # fmt: skip

        links = otbr_link_qualities([weak, BR_DIAG], now=1.0)

        self.assertEqual(links['ca3709c0f2d0c3fd'].parent, 0x6C00)

    def test_malformed_entries_are_skipped(self):
        self.assertEqual(otbr_link_qualities([{'children': [{'age': 1}, 'x']}, 'y'], now=1.0), {})


class TestThreadAddress(unittest.TestCase):
    def test_thread_interface_hardware_address_is_the_extended_address(self):
        attrs = {'0/51/0': [{'0': 'wlan', '4': 'cK8J47x4', '7': 1}, {'0': 'OpenThread', '4': 'OuxB/J29j/U=', '7': 4}]}

        self.assertEqual(thread_ext_address(attrs), '3aec41fc9dbd8ff5')

    def test_node_without_a_thread_interface_has_none(self):
        self.assertIsNone(thread_ext_address({'0/51/0': [{'4': 'cK8J47x4', '7': 1}]}))
        self.assertIsNone(thread_ext_address({}))


if __name__ == '__main__':
    unittest.main()
