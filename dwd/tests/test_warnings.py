import io
import json
import logging
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from html import unescape
from html.parser import HTMLParser
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

import requests
from dateutil import tz

import lib.config
import lib.shyaml
import lib.translation
from plugins.dwd import DWD
from tests.plugin_contract.base import BasePluginContractTest
from tests.plugin_contract.with_yaml import YamlPluginContractTest
from tests.sdp_harness import PluginNotLoaded, load_plugin


CAP = '{urn:oasis:names:tc:emergency:cap:1.2}'
AREA = '51,12 51,14 53,14 53,12 51,12'
HOLE = '51.5,12.5 51.5,13.5 52.5,13.5 52.5,12.5 51.5,12.5'


def alert(groups=('WIND',), severity='Minor', polygon=AREA, exclusion=None, onset=None, expires=None, text='Warning'):
    root = ElementTree.Element(f'{CAP}alert')
    ElementTree.SubElement(root, f'{CAP}status').text = 'Actual'
    ElementTree.SubElement(root, f'{CAP}msgType').text = 'Alert'
    info = ElementTree.SubElement(root, f'{CAP}info')
    ElementTree.SubElement(info, f'{CAP}severity').text = severity
    ElementTree.SubElement(info, f'{CAP}description').text = text
    now = datetime.now(timezone.utc)
    ElementTree.SubElement(info, f'{CAP}onset').text = (onset or now - timedelta(minutes=5)).isoformat()
    ElementTree.SubElement(info, f'{CAP}expires').text = (expires or now + timedelta(hours=1)).isoformat()
    for group in groups:
        code = ElementTree.SubElement(info, f'{CAP}eventCode')
        ElementTree.SubElement(code, f'{CAP}valueName').text = 'GROUP'
        ElementTree.SubElement(code, f'{CAP}value').text = group
    area = ElementTree.SubElement(info, f'{CAP}area')
    if polygon is not None:
        ElementTree.SubElement(area, f'{CAP}polygon').text = polygon
    if exclusion is not None:
        geocode = ElementTree.SubElement(area, f'{CAP}geocode')
        ElementTree.SubElement(geocode, f'{CAP}valueName').text = 'EXCLUDE_POLYGON'
        ElementTree.SubElement(geocode, f'{CAP}value').text = exclusion
    return ElementTree.tostring(root, encoding='utf-8')


def archive(*alerts):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as result:
        for index, content in enumerate(alerts):
            result.writestr(f'{index}.xml', content)
    return buffer.getvalue()


def cell_alert(cell_id, **kwargs):
    root = ElementTree.fromstring(alert(polygon=None, **kwargs))
    area = root.find(f'{CAP}info/{CAP}area')
    geocode = ElementTree.SubElement(area, f'{CAP}geocode')
    ElementTree.SubElement(geocode, f'{CAP}valueName').text = 'WARNCELLID'
    ElementTree.SubElement(geocode, f'{CAP}value').text = cell_id
    return ElementTree.tostring(root)


def boundary_feature(cell_id, coordinates):
    return {
        'type': 'Feature',
        'properties': {'WARNCELLID': cell_id},
        'geometry': {'type': 'MultiPolygon', 'coordinates': coordinates},
    }


class TestDwdWarnings(unittest.TestCase):
    def setUp(self):
        self.plugin = object.__new__(DWD)
        self.plugin._sh = SimpleNamespace(lat=52.0, lon=13.0)
        self.plugin._coordinates = None
        self.plugin._boundary_lock = threading.Lock()
        self.plugin._boundary_cache = None
        self.plugin._unreachable = set()
        self.plugin.logger = logging.getLogger('test.dwd')
        self.get = self.enterContext(mock.patch('plugins.dwd.requests.get'))
        self.response = self.get.return_value
        self.response.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}

    def respond(self, *alerts):
        self.response.content = archive(*alerts)

    def test_strongest_warning_and_multiple_groups(self):
        self.respond(
            alert(text='Minor wind'),
            alert(groups=('WIND', 'THUNDERSTORM'), severity='Moderate', text='Storm'),
            alert(severity='Minor', text='Weaker wind'),
        )
        self.assertEqual(
            self.plugin.get_warnings(),
            {'sturm': {'level': 2, 'text': 'Storm'}, 'gewitter': {'level': 2, 'text': 'Storm'}},
        )
        self.get.assert_called_once_with(self.plugin._url, timeout=(10, 30))
        self.response.raise_for_status.assert_called_once()

    def test_filters_outside_holes_and_inactive_warnings(self):
        now = datetime.now(timezone.utc)
        self.respond(
            alert(polygon='48,8 48,9 49,9 49,8 48,8'),
            alert(exclusion=HOLE),
            alert(onset=now + timedelta(hours=1)),
            alert(expires=now - timedelta(seconds=1)),
        )
        self.assertEqual(self.plugin.get_warnings(), {})

    def test_polygon_boundaries_count_as_inside_and_excluded(self):
        self.plugin._sh = SimpleNamespace(lat=51.0, lon=13.0)
        self.respond(alert())
        self.assertEqual(self.plugin.get_warnings()['sturm']['level'], 1)
        self.respond(alert(exclusion='51,12 51,14 52,14 52,12 51,12'))
        self.assertEqual(self.plugin.get_warnings(), {})

    def test_reports_unmatchable_and_unsupported_warnings(self):
        self.respond(alert(polygon=None), alert(groups=('FOG',)))
        with self.assertLogs('test.dwd', level='WARNING') as logs:
            self.assertEqual(self.plugin.get_warnings(), {})
        self.assertTrue(any('without a polygon' in line for line in logs.output))
        self.assertTrue(any('FOG' in line for line in logs.output))

    def test_warning_cells_match_locally_with_holes_and_cached_boundaries(self):
        outside = [[8, 48], [9, 48], [9, 49], [8, 49], [8, 48]]
        shell = [[12, 51], [14, 51], [14, 53], [12, 53], [12, 51]]
        hole = [[12.5, 51.5], [13.5, 51.5], [13.5, 52.5], [12.5, 52.5], [12.5, 51.5]]
        lake = mock.Mock()
        lake.json.return_value = {
            'type': 'FeatureCollection',
            'features': [boundary_feature(123, [[outside], [shell, hole]])],
        }
        coast = mock.Mock()
        coast.json.return_value = {'type': 'FeatureCollection', 'features': [boundary_feature(456, [[outside]])]}
        self.respond(
            cell_alert('123', text='Lake'),
            cell_alert('456', text='Coast'),
            cell_alert('123', text='Upcoming lake', onset=datetime.now(timezone.utc) + timedelta(hours=1)),
        )

        def response(url, **kwargs):
            if url == self.plugin._url:
                return self.response
            layer = kwargs['params']['typeNames']
            return lake if layer.endswith('Binnenseen') else coast

        self.get.side_effect = response
        self.assertEqual(self.plugin.get_warnings(), {})
        self.plugin._sh.lon = 12.25
        warnings, details, upcoming = self.plugin._get_warning_data()
        self.assertEqual(warnings, {'sturm': {'level': 1, 'text': 'Lake'}})
        self.assertEqual([detail['description'] for detail in details], ['Lake', 'Upcoming lake'])
        self.assertEqual(details[1]['status'], 'upcoming')
        self.assertEqual(upcoming, {'sturm': {'level': 1, 'text': 'Upcoming lake'}})
        self.assertEqual(lake.json.call_count, 1)
        self.assertEqual(coast.json.call_count, 1)
        self.assertEqual(self.get.call_count, 4)
        for call in self.get.call_args_list:
            self.assertNotIn('52', str(call.kwargs))
            self.assertNotIn('12.25', str(call.kwargs))

    def test_unknown_warning_cell_is_reported(self):
        response = mock.Mock()
        response.json.return_value = {
            'type': 'FeatureCollection',
            'features': [boundary_feature(123, [[[[12, 51], [14, 51], [14, 53], [12, 51]]]])],
        }
        other = mock.Mock()
        other.json.return_value = {
            'type': 'FeatureCollection',
            'features': [boundary_feature(456, [[[[8, 48], [9, 48], [9, 49], [8, 48]]]])],
        }
        mixed = ElementTree.fromstring(cell_alert('123'))
        area = mixed.find(f'{CAP}info/{CAP}area')
        geocode = ElementTree.SubElement(area, f'{CAP}geocode')
        ElementTree.SubElement(geocode, f'{CAP}valueName').text = 'WARNCELLID'
        ElementTree.SubElement(geocode, f'{CAP}value').text = '999'
        self.respond(cell_alert('999'), ElementTree.tostring(mixed))
        self.get.side_effect = [self.response, response, other]
        with self.assertLogs('test.dwd', level='WARNING') as logs:
            self.assertEqual(self.plugin.get_warnings(), {'sturm': {'level': 1, 'text': 'Warning'}})
        self.assertTrue(any('without a polygon' in line for line in logs.output))

    def test_polygon_warning_does_not_fetch_supplementary_cell_boundaries(self):
        root = ElementTree.fromstring(alert())
        area = ElementTree.SubElement(root.find(f'{CAP}info'), f'{CAP}area')
        geocode = ElementTree.SubElement(area, f'{CAP}geocode')
        ElementTree.SubElement(geocode, f'{CAP}valueName').text = 'WARNCELLID'
        ElementTree.SubElement(geocode, f'{CAP}value').text = '999'
        self.respond(ElementTree.tostring(root))
        self.assertEqual(self.plugin.get_warnings(), {'sturm': {'level': 1, 'text': 'Warning'}})
        self.get.assert_called_once_with(self.plugin._url, timeout=(10, 30))

    def test_invalid_boundary_data_fails_without_replacing_cache(self):
        self.respond(cell_alert('123'))
        invalid = mock.Mock()
        invalid.json.return_value = {'type': 'FeatureCollection', 'features': []}
        self.get.side_effect = [self.response, invalid]
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(ValueError):
            self.plugin.get_warnings()
        self.assertIsNone(self.plugin._boundary_cache)

    def test_invalid_second_boundary_layer_preserves_stale_cache(self):
        ring = [[12, 51], [14, 51], [14, 53], [12, 51]]
        invalid_coordinate = [[True, 51], *ring[1:]]
        for feature, message in (
            (boundary_feature(456, [[invalid_coordinate]]), 'Invalid DWD warning boundary coordinate'),
            (boundary_feature(456, [[ring[:-1] + [[13, 51]]]]), 'Unclosed DWD warning boundary ring'),
            (boundary_feature(123, [[ring]]), 'Invalid DWD warning cell identifier or multipolygon'),
        ):
            with self.subTest(message=message):
                first, second = mock.Mock(), mock.Mock()
                first.json.return_value = {'type': 'FeatureCollection', 'features': [boundary_feature(123, [[ring]])]}
                second.json.return_value = {'type': 'FeatureCollection', 'features': [feature]}
                self.get.side_effect = [first, second]
                old_cache = (0.0, {'old': [[[(1.0, 2.0)]]]})
                self.plugin._boundary_cache = old_cache
                with mock.patch('plugins.dwd.time.monotonic', return_value=86400):
                    with self.assertRaisesRegex(ValueError, message):
                        self.plugin._warning_cells()
                self.assertIs(self.plugin._boundary_cache, old_cache)

    def test_invalid_or_stale_response_raises_instead_of_clearing_warnings(self):
        self.respond(alert())
        self.response.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc) - timedelta(hours=2))}
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(ValueError):
            self.plugin.get_warnings()
        self.response.headers = {}
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(ValueError):
            self.plugin.get_warnings()
        self.response.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}
        self.response.content = b'invalid archive'
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(zipfile.BadZipFile):
            self.plugin.get_warnings()

    def test_unreachable_server_is_logged_once_and_keeps_items(self):
        item = mock.Mock()
        self.plugin.alive = True
        self.plugin.get_item_list = mock.Mock(return_value=[item])
        self.plugin.get_item_config = mock.Mock(return_value={'data': 'warning_details'})
        self.plugin.get_fullname = mock.Mock(return_value='plugins.dwd')
        self.respond()
        self.response.content = archive(alert())
        self.get.side_effect = requests.ReadTimeout('handshake timed out')
        with self.assertLogs('test.dwd', level='DEBUG') as logs:
            self.plugin._update_items()
            self.plugin._update_items()
        self.assertEqual([record.levelname for record in logs.records], ['ERROR', 'DEBUG'])
        self.assertTrue(all(record.exc_info is None for record in logs.records))
        item.assert_not_called()
        self.get.side_effect = None
        with self.assertLogs('test.dwd', level='INFO') as logs:
            self.plugin._update_items()
        self.assertIn('reachable again', logs.output[0])
        item.assert_called_once()

    def test_http_failure_and_unknown_severity_are_explicit(self):
        self.response.raise_for_status.side_effect = requests.HTTPError('HTTP error')
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(requests.HTTPError):
            self.plugin.get_warnings()
        self.response.raise_for_status.side_effect = None
        self.respond(alert(severity='Unknown'))
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(ValueError):
            self.plugin.get_warnings()

    def test_bad_polygon_and_coordinates_are_explicit(self):
        self.respond(alert(polygon='not-a-polygon'))
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(ValueError):
            self.plugin.get_warnings()
        self.plugin._sh = SimpleNamespace(lat=float('nan'), lon=13.0)
        with self.assertLogs('test.dwd', level='ERROR'), self.assertRaises(ValueError):
            self.plugin.get_warnings()

    def test_details_include_multiple_and_upcoming_warnings_in_selected_language(self):
        now = datetime.now(timezone.utc)
        current = ElementTree.fromstring(alert(text='Current'))
        info = current.find(f'{CAP}info')
        ElementTree.SubElement(info, f'{CAP}headline').text = 'Wind warning'
        ElementTree.SubElement(info, f'{CAP}instruction').text = 'Take care'
        ElementTree.SubElement(info, f'{CAP}urgency').text = 'Immediate'
        self.respond(
            ElementTree.tostring(current),
            alert(text='Another warning'),
            alert(onset=now + timedelta(hours=1), text='Upcoming'),
            alert(expires=now - timedelta(seconds=1), text='Expired'),
        )
        self.plugin._warning_language = 'fr'
        details = self.plugin.get_warning_details()
        self.assertEqual(len(details), 3)
        self.assertEqual(details[0]['headline'], 'Wind warning')
        self.assertEqual(details[0]['instruction'], 'Take care')
        self.assertEqual(details[0]['urgency'], 'Immediate')
        self.assertEqual(details[2]['status'], 'upcoming')
        self.assertTrue(self.get.call_args.args[0].endswith('_FR.zip'))


class TestPluginContract(BasePluginContractTest, YamlPluginContractTest):
    PLUGIN_CLASS = DWD
    PLUGIN_INIT_PARAMS = {'latitude': '', 'longitude': '', 'cycle': 600}
    ITEM_ATTR_SETS = [{'dwd_warning': 'sturm.level'}]


class TestInstanceItems(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        metadata = lib.shyaml.yaml_load(str(Path(__file__).resolve().parents[1] / 'plugin.yaml'), ordered=True)
        structures = {f'dwd.{name}': metadata['item_structs'][name] for name in ('warnings', 'images')}
        parse = lib.config.parse
        parse_patch = mock.patch.object(
            lib.config,
            'parse',
            side_effect=lambda filename, config=None: parse(filename, config, parseitems=True, struct_dict=structures),
        )
        try:
            self.rig = load_plugin(
                self.tmp,
                'plugins.dwd',
                'DWD',
                'weather:\n  home:\n    struct: dwd.warnings@home\n  away:\n    struct: dwd.warnings@away\n'
                '  home_images:\n    struct: dwd.images@home\n  away_images:\n    struct: dwd.images@away\n',
                section='home',
                params={'instance': 'home', 'latitude': '52', 'longitude': '13', 'cycle': 600},
                other_sections={'away': {'instance': 'away', 'latitude': '48', 'longitude': '9', 'cycle': 600}},
                before_items=lambda plugin: parse_patch.start(),
            )
        finally:
            parse_patch.stop()
        self.home = self.rig.plugin
        self.away = self.rig.sh.plugins.return_plugin('away')
        self.assertIsNotNone(self.away)
        self.get = self.enterContext(mock.patch('plugins.dwd.requests.get'))
        self.home.run()
        self.away.run()
        self.addCleanup(self.home.stop)
        self.addCleanup(self.away.stop)
        response = self.get.return_value
        response.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}
        response.content = archive(alert(text='Wind at home'))

    def test_struct_updates_only_its_instance_and_clears_expired_warnings(self):
        home_level = self.rig.item('weather.home.sturm')
        home_text = self.rig.item('weather.home.sturm.str')
        away_level = self.rig.item('weather.away.sturm')
        away_level(2, 'test')

        self.rig.job('update_warnings').fire()
        self.assertEqual(home_level(), 1)
        self.assertEqual(home_text(), 'Wind at home')
        self.assertEqual(away_level(), 2)

        self.away._update_items()
        self.assertEqual(away_level(), 0)
        self.assertEqual(home_level(), 1)

    def test_failed_fetch_preserves_struct_items(self):
        home_level = self.rig.item('weather.home.sturm')
        home_level(2, 'test')
        self.get.side_effect = requests.ConnectionError('unavailable')
        job = self.rig.job('update_warnings')
        with self.assertLogs(self.home.logger.logger, level='ERROR'):
            job.fire()
        self.assertEqual(home_level(), 2)

    def test_boundary_fetch_failure_preserves_warnings(self):
        home_level = self.rig.item('weather.home.sturm')
        home_level(2, 'test')
        self.get.return_value.content = archive(cell_alert('123'))
        self.get.side_effect = [self.get.return_value, requests.ConnectionError('boundary unavailable')]
        job = self.rig.job('update_warnings')
        with self.assertLogs(self.home.logger.logger, level='ERROR'):
            job.fire()
        self.assertEqual(home_level(), 2)

    def test_details_item_keeps_multiple_active_and_upcoming_warnings(self):
        now = datetime.now(timezone.utc)
        self.get.return_value.content = archive(
            alert(text='First'), alert(text='Second'), alert(text='Later', onset=now + timedelta(hours=1))
        )
        self.rig.job('update_warnings').fire()
        details = self.rig.item('weather.home.details')()
        self.assertEqual([detail['description'] for detail in details], ['First', 'Second', 'Later'])
        self.assertEqual(details[-1]['status'], 'upcoming')
        self.assertEqual(self.rig.item('weather.home.sturm')(), 1)

    def test_category_detail_lists_filter_location_category_and_status(self):
        now = datetime.now(timezone.utc)
        self.get.return_value.content = archive(
            alert(text='First wind'),
            alert(groups=('WIND', 'TORNADO', 'THUNDERSTORM'), severity='Severe', text='Storm'),
            alert(groups=('RAIN',), text='Rain'),
            alert(text='Upcoming wind', onset=now + timedelta(hours=1)),
            alert(polygon='47,8 47,10 49,10 49,8 47,8', text='Away wind'),
        )
        self.rig.job('update_warnings').fire()
        self.away._update_items()

        def descriptions(path):
            return [detail['description'] for detail in self.rig.item(path)()]

        self.assertEqual(descriptions('weather.home.sturm.details'), ['First wind', 'Storm'])
        self.assertEqual(descriptions('weather.home.upcoming.sturm.details'), ['Upcoming wind'])
        self.assertEqual(descriptions('weather.home.gewitter.details'), ['Storm'])
        self.assertEqual(descriptions('weather.home.regen.details'), ['Rain'])
        self.assertEqual(descriptions('weather.home.upcoming.regen.details'), [])
        self.assertEqual(descriptions('weather.away.sturm.details'), ['Away wind'])
        self.assertEqual(descriptions('weather.away.upcoming.sturm.details'), [])
        self.assertEqual(
            self.rig.item('weather.home.sturm.details')(),
            [
                detail
                for detail in self.rig.item('weather.home.details')()
                if detail['description'] in ('First wind', 'Storm')
            ],
        )

        self.get.return_value.content = archive(alert(text='Upcoming wind'))
        self.rig.job('update_warnings').fire()
        self.assertEqual(descriptions('weather.home.sturm.details'), ['Upcoming wind'])
        self.assertEqual(descriptions('weather.home.upcoming.sturm.details'), [])
        self.assertEqual(descriptions('weather.home.gewitter.details'), [])
        self.assertEqual(descriptions('weather.away.sturm.details'), ['Away wind'])

        self.get.side_effect = requests.ConnectionError('unavailable')
        with self.assertLogs(self.home.logger.logger, level='ERROR'):
            self.rig.job('update_warnings').fire()
        self.assertEqual(descriptions('weather.home.sturm.details'), ['Upcoming wind'])

    def test_category_detail_list_can_be_registered_independently(self):
        late = self.rig.sh.items.create_item(
            'weather.home.late_details', {'type': 'list', 'dwd_warning@home': 'sturm.details'}, persist=False
        )
        self.rig.job('update_warnings').fire()
        self.assertEqual([detail['description'] for detail in late()], ['Wind at home'])

    def test_all_category_detail_lists_are_registered(self):
        groups = {
            'THUNDERSTORM': 'gewitter',
            'GLAZE': 'glatteisregen',
            'RAIN': 'regen',
            'SNOWFALL': 'schnee',
            'WIND': 'sturm',
            'FROST': 'temperatur',
            'ICE': 'strassenglaette',
        }
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        self.get.return_value.content = archive(
            *(alert(groups=(group,), text=f'active {group}') for group in groups),
            *(alert(groups=(group,), text=f'upcoming {group}', onset=future) for group in groups),
        )
        self.rig.job('update_warnings').fire()
        for group, category in groups.items():
            for status, prefix in (('active', ''), ('upcoming', 'upcoming.')):
                with self.subTest(category=category, status=status):
                    details = self.rig.item(f'weather.home.{prefix}{category}.details')()
                    self.assertEqual([detail['description'] for detail in details], [f'{status} {group}'])

    def test_upcoming_categories_are_separate_and_transition_to_active(self):
        now = datetime.now(timezone.utc)
        future = now + timedelta(hours=1)
        self.get.return_value.content = archive(
            alert(severity='Moderate', text='Active wind'),
            alert(severity='Minor', onset=future, text='Weaker upcoming wind'),
            alert(groups=('WIND', 'THUNDERSTORM'), severity='Severe', onset=future, text='Upcoming storm'),
            alert(groups=('RAIN',), onset=future, text='Outside', polygon='48,8 48,9 49,9 49,8 48,8'),
        )
        self.rig.item('weather.away.upcoming.sturm')(4, 'test')
        self.rig.job('update_warnings').fire()
        self.assertEqual(self.rig.item('weather.home.sturm')(), 2)
        self.assertEqual(self.rig.item('weather.home.sturm.str')(), 'Active wind')
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm')(), 3)
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm.str')(), 'Upcoming storm')
        self.assertEqual(self.rig.item('weather.home.upcoming.gewitter')(), 3)
        self.assertEqual(self.rig.item('weather.home.upcoming.regen')(), 0)
        self.assertEqual(self.rig.item('weather.away.upcoming.sturm')(), 4)

        self.get.return_value.content = archive(
            alert(groups=('WIND', 'THUNDERSTORM'), severity='Severe', text='Upcoming storm'),
            alert(severity='Minor', onset=future, text='Weaker upcoming wind'),
        )
        self.rig.job('update_warnings').fire()
        self.assertEqual(self.rig.item('weather.home.sturm')(), 3)
        self.assertEqual(self.rig.item('weather.home.sturm.str')(), 'Upcoming storm')
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm')(), 1)
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm.str')(), 'Weaker upcoming wind')
        self.assertEqual(self.rig.item('weather.home.upcoming.gewitter')(), 0)
        self.assertEqual(self.rig.item('weather.home.upcoming.gewitter.str')(), '')

        self.get.return_value.content = archive(alert(text='Active wind'))
        self.rig.job('update_warnings').fire()
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm')(), 0)
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm.str')(), '')

    def test_upcoming_items_preserved_on_fetch_failure_and_support_late_registration(self):
        now = datetime.now(timezone.utc)
        self.get.return_value.content = archive(alert(onset=now + timedelta(hours=1), text='Upcoming wind'))
        late = self.rig.sh.items.create_item(
            'weather.home.late_upcoming', {'type': 'num', 'dwd_warning@home': 'sturm.upcoming_level'}, persist=False
        )
        self.rig.job('update_warnings').fire()
        self.assertEqual(late(), 1)
        self.assertEqual(self.rig.item('weather.home.sturm')(), 0)
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm.str')(), 'Upcoming wind')

        self.get.side_effect = requests.ConnectionError('unavailable')
        job = self.rig.job('update_warnings')
        with self.assertLogs(self.home.logger.logger, level='ERROR'):
            job.fire()
        self.assertEqual(late(), 1)
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm')(), 1)
        self.assertEqual(self.rig.item('weather.home.upcoming.sturm.str')(), 'Upcoming wind')

    def test_warning_time_ranges_match_selected_warnings_and_local_daylight_saving(self):
        now = datetime(2099, 3, 29, 1, tzinfo=timezone.utc)
        start = now - timedelta(minutes=30)
        end = now + timedelta(minutes=30)
        future = now + timedelta(hours=1)
        self.get.return_value.headers = {'Last-Modified': format_datetime(now, usegmt=True)}
        self.get.return_value.content = archive(
            alert(onset=now - timedelta(hours=1), expires=now + timedelta(hours=8), text='Weaker wind'),
            alert(severity='Severe', onset=start, expires=end, text='Strong wind'),
            alert(severity='Severe', onset=now - timedelta(minutes=15), expires=end, text='Tied wind'),
            alert(onset=future, expires=future + timedelta(hours=8), text='Weaker upcoming wind'),
            alert(
                groups=('WIND', 'THUNDERSTORM'),
                severity='Extreme',
                onset=future,
                expires=future + timedelta(hours=1),
                text='Strong upcoming storm',
            ),
        )
        self.rig.item('weather.away.sturm.time_range')('unchanged', 'test')
        job = self.rig.job('update_warnings')
        assert job is not None
        shtime = self.home.shtime
        assert shtime is not None
        with (
            mock.patch('plugins.dwd.datetime', wraps=datetime) as clock,
            mock.patch.object(shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')),
        ):
            clock.now.return_value = now
            job.fire()

        self.assertEqual(self.rig.item('weather.home.sturm')(), 3)
        self.assertEqual(self.rig.item('weather.home.sturm.str')(), 'Strong wind')
        self.assertEqual(self.rig.item('weather.home.sturm.time_range')(), '29.03.2099 01:30 - 29.03.2099 03:30')
        for category in ('sturm', 'gewitter'):
            self.assertEqual(self.rig.item(f'weather.home.upcoming.{category}')(), 4)
            self.assertEqual(
                self.rig.item(f'weather.home.upcoming.{category}.time_range')(), '29.03.2099 04:00 - 29.03.2099 05:00'
            )
        self.assertEqual(self.rig.item('weather.home.regen.time_range')(), '')
        self.assertEqual(self.rig.item('weather.away.sturm.time_range')(), 'unchanged')

    def test_warning_time_range_omits_dates_only_when_both_times_are_today_locally(self):
        now = datetime(2099, 1, 1, 23, 30, tzinfo=timezone.utc)
        self.get.return_value.headers = {'Last-Modified': format_datetime(now, usegmt=True)}
        job = self.rig.job('update_warnings')
        assert job is not None
        shtime = self.home.shtime
        assert shtime is not None
        cases = (
            (timedelta(minutes=15), timedelta(minutes=90), '00:45 - 02:00'),
            (timedelta(days=1, minutes=15), timedelta(days=1, minutes=90), '03.01.2099 00:45 - 03.01.2099 02:00'),
            (timedelta(minutes=15), timedelta(days=1, minutes=90), '02.01.2099 00:45 - 03.01.2099 02:00'),
            (timedelta(minutes=-90), timedelta(minutes=90), '01.01.2099 23:00 - 02.01.2099 02:00'),
        )
        with (
            mock.patch('plugins.dwd.datetime', wraps=datetime) as clock,
            mock.patch.object(shtime, 'now', return_value=now),
            mock.patch.object(shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')),
        ):
            clock.now.return_value = now
            for start_delta, end_delta, expected in cases:
                with self.subTest(expected=expected):
                    start, end = now + start_delta, now + end_delta
                    self.get.return_value.content = archive(alert(onset=start, expires=end))
                    job.fire()
                    category = 'upcoming.sturm' if start > now else 'sturm'
                    self.assertEqual(self.rig.item(f'weather.home.{category}.time_range')(), expected)

    def test_warning_time_ranges_survive_failed_fetch_and_clear_after_expiry(self):
        now = datetime.now(timezone.utc)
        self.get.return_value.content = archive(
            alert(), alert(onset=now + timedelta(hours=1), expires=now + timedelta(hours=2), text='Upcoming wind')
        )
        job = self.rig.job('update_warnings')
        assert job is not None
        job.fire()
        active = self.rig.item('weather.home.sturm.time_range')
        upcoming = self.rig.item('weather.home.upcoming.sturm.time_range')
        values = active(), upcoming()
        self.assertTrue(all(values))

        self.get.side_effect = requests.ConnectionError('unavailable')
        with self.assertLogs(level='ERROR'):
            job.fire()
        self.assertEqual((active(), upcoming()), values)

        self.get.side_effect = None
        self.get.return_value.content = archive(alert(expires=now - timedelta(seconds=1)))
        job.fire()
        self.assertEqual((active(), upcoming()), ('', ''))

    def test_warning_time_range_uses_effective_and_supports_late_items_and_missing_end(self):
        now = datetime(2099, 1, 1, 12, tzinfo=timezone.utc)
        root = ElementTree.fromstring(alert(onset=now - timedelta(hours=1), expires=now + timedelta(hours=1)))
        info = root.find(f'{CAP}info')
        assert info is not None
        onset = info.find(f'{CAP}onset')
        assert onset is not None
        info.remove(onset)
        ElementTree.SubElement(info, f'{CAP}effective').text = (now - timedelta(hours=1)).isoformat()
        self.get.return_value.headers = {'Last-Modified': format_datetime(now, usegmt=True)}
        items = self.rig.sh.items
        assert items is not None
        late = items.create_item(
            'weather.home.late_range', {'type': 'str', 'dwd_warning@home': 'sturm.time_range'}, persist=False
        )
        assert late is not None
        job = self.rig.job('update_warnings')
        assert job is not None
        shtime = self.home.shtime
        assert shtime is not None
        with (
            mock.patch('plugins.dwd.datetime', wraps=datetime) as clock,
            mock.patch.object(shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')),
        ):
            clock.now.return_value = now
            self.get.return_value.content = archive(ElementTree.tostring(root))
            job.fire()
            self.assertEqual(late(), '01.01.2099 12:00 - 01.01.2099 14:00')

            expires = info.find(f'{CAP}expires')
            assert expires is not None
            info.remove(expires)
            self.get.return_value.content = archive(ElementTree.tostring(root))
            job.fire()
            self.assertEqual(late(), '')
            self.assertEqual(self.rig.item('weather.home.sturm.time_range')(), '')
            self.assertEqual(self.rig.item('weather.home.sturm')(), 1)

    def test_all_upcoming_categories_are_registered(self):
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        categories = {
            'THUNDERSTORM': 'gewitter',
            'GLAZE': 'glatteisregen',
            'RAIN': 'regen',
            'SNOWFALL': 'schnee',
            'WIND': 'sturm',
            'FROST': 'temperatur',
            'SLIPPERINESS': 'strassenglaette',
        }
        self.get.return_value.content = archive(
            *(alert(groups=(group,), onset=future, text=group) for group in categories)
        )
        self.rig.job('update_warnings').fire()
        for group, category in categories.items():
            with self.subTest(category=category):
                self.assertEqual(self.rig.item(f'weather.home.upcoming.{category}')(), 1)
                self.assertEqual(self.rig.item(f'weather.home.upcoming.{category}.str')(), group)
                self.assertEqual(self.rig.item(f'weather.home.{category}')(), 0)

    def test_item_created_after_run_is_updated(self):
        item = self.rig.sh.items.create_item(
            'weather.home.late', {'type': 'num', 'dwd_warning@home': 'sturm.level'}, persist=False
        )
        self.rig.job('update_warnings').fire()
        self.assertEqual(item(), 1)

    def test_image_links_are_initialized_without_fetch_and_for_late_items(self):
        prefix = 'https://www.wettergefahren.de/'
        expected = {
            'radar': 'DWD/wetter/radar/Webradar_Deutschland.jpg',
            'radar_legend': 'stat/wetter/legende_niederschlagsradar.png',
            'satellite': 'DWD/wetter/sat/satbild_hrvir_akt.png',
            'satellite_weather': 'DWD/wetter/sat/satwetter/njob_satrad.png',
            'forecast_today': 'DWD/wetter/wv_allg/deutschland/bilder/Deutschland_heute_spaet.jpg',
            'forecast_tomorrow': 'DWD/wetter/wv_allg/deutschland/bilder/Deutschland_morgen_spaet.jpg',
        }
        for name, path in expected.items():
            with self.subTest(name=name):
                self.assertEqual(self.rig.item(f'weather.home_images.{name}')(), prefix + path)
                self.assertEqual(self.rig.item(f'weather.away_images.{name}')(), prefix + path)
        late = self.rig.sh.items.create_item(
            'weather.home_images.late', {'type': 'str', 'dwd_data@home': 'image_radar'}, persist=False
        )
        self.assertEqual(late(), prefix + expected['radar'])
        self.assertNotIn(late, self.away.get_item_list())
        self.get.assert_not_called()

    def test_no_registered_items_does_not_fetch(self):
        self.home.stop()
        for item in self.home.get_item_list():
            self.home.remove_item(item)
        self.home.run()
        self.rig.job('update_warnings').fire()
        self.get.assert_not_called()

    def test_stop_and_restart_controls_updates(self):
        self.home.stop()
        self.home._update_items()
        self.get.assert_not_called()
        self.home.run()
        self.rig.job('update_warnings').fire()
        self.assertEqual(self.rig.item('weather.home.sturm')(), 1)


class TestCoordinateConfiguration(unittest.TestCase):
    def test_partial_or_invalid_coordinates_fail_initialization(self):
        for parameters in ({'latitude': '52'}, {'latitude': '91', 'longitude': '13'}):
            with self.subTest(parameters=parameters), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(PluginNotLoaded):
                    load_plugin(directory, 'plugins.dwd', 'DWD', '', params=parameters)

    def test_legacy_uwz_alias_resolves_and_returns_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            rig = load_plugin(
                directory, 'plugins.dwd', 'DWD', '', section='uwz', params={'latitude': '52', 'longitude': '13'}
            )
            with mock.patch('plugins.dwd.requests.get') as get:
                get.return_value.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}
                get.return_value.content = archive(alert())
                self.assertIs(rig.sh.plugins.uwz, rig.plugin)
                self.assertEqual(rig.sh.plugins.uwz.get_warnings()['sturm']['level'], 1)


class TestWebInterface(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(__file__).resolve().parents[3]
        http = mock.Mock()
        http.gtemplates_dir = str(root / 'modules' / 'http' / 'webif' / 'gtemplates')
        http.gstatic_dir = str(root / 'modules' / 'http' / 'webif' / 'gstatic')
        self.http = http
        modules = self.enterContext(mock.patch('lib.model.smartplugin.Modules'))
        modules.get_instance.return_value.get_module.side_effect = lambda name: http if name == 'http' else None
        self.rig = load_plugin(directory, 'plugins.dwd', 'DWD', '')
        self.rig.sh.lat, self.rig.sh.lon = 52.0, 13.0
        self.assertTrue(http.register_webif.called)
        self.webif = http.register_webif.call_args.args[0]
        self.assertIsInstance(self.webif, import_module('plugins.dwd.webif').WebInterface)
        self.get = self.enterContext(mock.patch('plugins.dwd.requests.get'))
        self.get.return_value.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}
        translations = lib.shyaml.yaml_load(str(root / 'plugins' / 'dwd' / 'locale.yaml'))['plugin_translations']
        self.enterContext(mock.patch.dict(lib.translation._translations, {'plugin/dwd': translations}))

    def test_default_location_and_translated_escaped_warnings(self):
        self.get.return_value.content = archive(alert(text='<script>warning</script>'))
        for language, category in (('de', 'Sturm'), ('en', 'Wind'), ('fr', 'Vent')):
            with self.subTest(language=language), mock.patch.object(lib.translation, '_default_language', language):
                page = self.webif.index()
                self.assertIn('52.0, 13.0', page)
                self.assertIn(f'>{category}</td>', page)
                self.assertIn('&lt;script&gt;warning&lt;/script&gt;', page)
                self.assertNotIn('<script>warning</script>', page)

    def test_header_shows_selected_stations_without_additional_requests(self):
        self.get.return_value.content = archive(alert())
        with mock.patch.object(lib.translation, '_default_language', 'de'):
            page = self.webif.index()
        header = page[page.index('id="webif-headtable"') : page.index('id="webif-allbuttons"')]
        self.assertIn('52.0, 13.0', header)
        self.assertEqual(header.count('Noch keine Daten verfügbar.'), 2)
        self.get.assert_called_once_with(self.rig.plugin._url, timeout=(10, 30))

        self.rig.plugin._latest_forecast = {
            'station': {'name': '<Forecast>', 'id': '123', 'latitude': 52.3, 'longitude': 13.1},
            'issued_at': '2099-01-01T00:00:00Z',
            'times': ['2099-01-01T01:00:00Z'],
            'elements': {},
        }
        with mock.patch.object(lib.translation, '_default_language', 'de'):
            page = self.webif.index()
        header = page[page.index('id="webif-headtable"') : page.index('id="webif-allbuttons"')]
        self.assertIn('&lt;Forecast&gt; (123)', header)
        self.assertIn('52.3, 13.1', header)
        self.assertEqual(header.count('Noch keine Daten verfügbar.'), 1)

        self.rig.plugin._latest_observations = {
            'station': {'name': 'Observation', 'id': '456', 'latitude': 51.2, 'longitude': 12.4},
            'observed_at': '2099-01-01T00:00:00Z',
            'values': {},
        }
        for language, forecast_label, observation_label in (
            ('de', 'Vorhersagestation', 'Beobachtungsstation'),
            ('en', 'Forecast station', 'Observation station'),
            ('fr', 'Station de prévision', 'Station d&#39;observation'),
        ):
            with self.subTest(language=language), mock.patch.object(lib.translation, '_default_language', language):
                page = self.webif.index()
                header = page[page.index('id="webif-headtable"') : page.index('id="webif-allbuttons"')]
                self.assertIn(f'<th scope="row"><strong>{forecast_label}</strong></th>', header)
                self.assertIn(f'<th scope="row"><strong>{observation_label}</strong></th>', header)
                self.assertIn('&lt;Forecast&gt; (123)', header)
                self.assertIn('Observation (456)', header)
                self.assertIn('51.2, 12.4', header)
                self.assertNotIn('<Forecast>', header)

    def test_header_shows_configured_polling_intervals(self):
        self.rig.plugin._cycle = 123
        self.rig.plugin._forecast_cycle = 456
        self.rig.plugin._observation_cycle = 789
        self.get.return_value.content = archive(alert())
        for language, title, warnings, forecast, observations in (
            ('de', 'Abfrageintervalle', 'Wetterwarnungen', 'Vorhersage', 'Beobachtungen'),
            ('en', 'Polling intervals', 'Weather warnings', 'Forecast', 'Observations'),
            ('fr', 'Intervalles de mise à jour', 'Alertes météorologiques', 'Prévisions', 'Observations'),
        ):
            with self.subTest(language=language), mock.patch.object(lib.translation, '_default_language', language):
                page = self.webif.index()
                header = page[page.index('id="webif-headtable"') : page.index('id="webif-allbuttons"')]
                self.assertIn(title, header)
                self.assertIn(f'{warnings}: 123 s', header)
                self.assertIn(f'{forecast}: 456 s', header)
                self.assertIn(f'{observations}: 789 s', header)

    def test_explicit_coordinates_override_default_location(self):
        with tempfile.TemporaryDirectory() as directory:
            rig = load_plugin(directory, 'plugins.dwd', 'DWD', '', params={'latitude': '48', 'longitude': '9'})
            rig.sh.lat, rig.sh.lon = 52.0, 13.0
            webif = self.http.register_webif.call_args.args[0]
            self.get.return_value.content = archive(alert(polygon='47,8 47,10 49,10 49,8 47,8'))
            with mock.patch.object(lib.translation, '_default_language', 'en'):
                page = webif.index()
            self.assertIn('48.0, 9.0', page)
            self.assertIn('>Wind</td>', page)

    def test_warning_times_use_smarthome_timezone_and_daylight_saving(self):
        first = alert(
            onset=datetime.fromisoformat('2099-03-29T00:30:00+00:00'),
            expires=datetime.fromisoformat('2099-03-29T01:30:00+00:00'),
        )
        second = ElementTree.fromstring(alert(onset=datetime.fromisoformat('2099-01-01T20:01:02.345678-04:30')))
        info = second.find(f'{CAP}info')
        info.remove(info.find(f'{CAP}expires'))
        self.get.return_value.content = archive(first, ElementTree.tostring(second))
        with (
            mock.patch.object(lib.translation, '_default_language', 'de'),
            mock.patch.object(self.rig.plugin.shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')),
        ):
            page = self.webif.index()
        self.assertIn('Beginn: 29.03.2099 01:30 CET (UTC+01:00) &mdash; Ende: 29.03.2099 03:30 CEST (UTC+02:00)', page)
        self.assertIn('Beginn: 02.01.2099 01:31:02.345678 CET (UTC+01:00) &mdash; Ende: -', page)
        with mock.patch.object(self.rig.plugin.shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')):
            self.assertEqual(
                self.webif._format_timestamp('2026-12-31T11:00:00+01:00'), '31.12.2026 11:00 CET (UTC+01:00)'
            )
            self.assertEqual(
                self.webif._format_timestamp('2026-12-31T18:00:00+01:00'), '31.12.2026 18:00 CET (UTC+01:00)'
            )
        with (
            mock.patch.object(lib.translation, '_default_language', 'de'),
            mock.patch.object(self.rig.plugin.shtime, 'tzinfo', return_value=timezone.utc),
        ):
            page = self.webif.index()
        self.assertIn('Beginn: 29.03.2099 00:30 UTC (UTC+00:00) &mdash; Ende: 29.03.2099 01:30 UTC (UTC+00:00)', page)

    def test_warning_icons_status_and_source_position(self):
        now = datetime.now(timezone.utc)
        self.get.return_value.content = archive(
            alert(groups=('WIND', 'TORNADO', 'THUNDERSTORM'), text='Active warning'),
            alert(groups=('RAIN',), onset=now + timedelta(minutes=15), text='Upcoming rain'),
            alert(groups=('FOG',), onset=now + timedelta(minutes=30), text='Upcoming fog'),
        )
        for language, active, upcoming in (
            ('de', 'Aktiv', 'Bevorstehend'),
            ('en', 'Active', 'Upcoming'),
            ('fr', 'Active', 'À venir'),
        ):
            with self.subTest(language=language), mock.patch.object(lib.translation, '_default_language', language):
                page = self.webif.index()
                active_start = page.index('data-warning-status="active"')
                upcoming_start = page.index('data-warning-status="upcoming"', active_start)
                fallback_start = page.index('data-warning-status="upcoming"', upcoming_start + 1)
                source_start = page.index('<p class="alert alert-info mt-3">Quelle: Deutscher Wetterdienst')
                active_card = page[active_start:upcoming_start]
                upcoming_card = page[upcoming_start:fallback_start]
                fallback_card = page[fallback_start : page.index('</div>\n</div>', fallback_start)]
                self.assertIn('fa-wind me-2', page[:active_start])
                self.assertEqual(active_card.count('fa-wind me-1'), 1)
                self.assertIn('fa-cloud-bolt me-1', active_card)
                self.assertIn(f'text-bg-warning">{active}</span>', active_card)
                self.assertIn('fa-cloud-showers-heavy me-1', upcoming_card)
                self.assertIn(f'text-bg-info">{upcoming}</span>', upcoming_card)
                self.assertIn('fa-triangle-exclamation me-1', fallback_card)
                self.assertIn('Upcoming fog', fallback_card)
                self.assertLess(source_start, page.index('fa-wind me-2'))

    def test_forecast_observations_and_details_are_rendered_and_escaped(self):
        warning = ElementTree.fromstring(alert())
        info = warning.find(f'{CAP}info')
        ElementTree.SubElement(info, f'{CAP}headline').text = '<script>headline</script>'
        self.get.return_value.content = archive(ElementTree.tostring(warning))
        self.rig.sh.items.create_item(
            'weather.webif.temperature',
            {'type': 'num', 'dwd_forecast': 'TTT.value'},
            persist=False,
            create_missing_parents=True,
        )
        self.rig.plugin._latest_forecast = {
            'station': {'name': '<station>', 'id': '123'},
            'issued_at': '2026-01-01T00:00:00Z',
            'times': ['2027-01-10T16:00:00.000Z', '2027-07-10T16:00:00.000Z'],
            'elements': {
                'TTT': {'unit': 'K', 'description': '<temperature>', 'values': [0, None]},
                'DD': {'unit': '0°..360°', 'description': 'Wind direction', 'values': [1, 2]},
                'ww': {'unit': '-', 'description': 'Significant Weather', 'values': [61, 63]},
                'unknown': {'unit': '-', 'description': '<temperature>', 'values': [0, 0]},
            },
        }
        self.rig.plugin._latest_observations = {
            'station': {'name': 'Observation', 'id': '456'},
            'observed_at': '2026-01-01T00:00:00+00:00',
            'values': {'<field>': {'value': 12.5, 'unit': '<unit>'}},
            'latest_values': {
                '<field>': {
                    'value': 12.5,
                    'unit': '<unit>',
                    'description': '<measurement>',
                    'observed_at': '2025-12-31T23:00:00+00:00',
                },
                'present_weather': {'value': 5, 'unit': 'CODE_TABLE'},
                'past_weather_1': {'value': 6, 'unit': 'CODE_TABLE'},
                'past_weather_2': {'value': 7, 'unit': 'CODE_TABLE'},
                'other_code': {'value': 8, 'unit': 'CODE_TABLE'},
            },
        }
        for language, period_note, weather_codes in (
            ('de', 'beziehen sich auf den gewählten Vorhersagezeitpunkt', 'WMO-Wetterschlüssel'),
            ('en', 'refer to the selected forecast time', 'WMO weather codes'),
            ('fr', 'se rapportent à l&#39;heure de prévision sélectionnée', 'Codes météo de l’OMM'),
        ):
            with (
                self.subTest(language=language),
                mock.patch.object(lib.translation, '_default_language', language),
                mock.patch.object(self.rig.plugin.shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')),
            ):
                page = self.webif.index()
                self.assertIn(period_note, page)
                self.assertIn('&lt;script&gt;headline&lt;/script&gt;', page)
                self.assertIn('&lt;station&gt;', page)
                self.assertIn('&lt;field&gt;', page)
                self.assertIn('&lt;unit&gt;', page)
                self.assertIn('&lt;temperature&gt;', page)
                self.assertIn('&lt;measurement&gt;', page)
                self.assertIn('12.5', page)
                self.assertIn('01.01.2026 00:00 CET (UTC+01:00)', page)
                self.assertIn('01.01.2026 01:00 CET (UTC+01:00)', page)
                self.assertIn('<option value="0">10.01.2027 17:00 CET (UTC+01:00)</option>', page)
                self.assertIn('<option value="1">10.07.2027 18:00 CEST (UTC+02:00)</option>', page)
                self.assertIn('data-values="[0, null]"', page)
                self.assertIn('0°..360°', page)
                for name, url in (
                    ('present_weather', 'poi_present_weather_zuordnung_pdf.pdf'),
                    ('past_weather_1', 'https://codes.wmo.int/bufr4/codeflag/0-20-004'),
                    ('past_weather_2', 'https://codes.wmo.int/bufr4/codeflag/0-20-005'),
                ):
                    with self.subTest(observation=name):
                        start = page.index(f'({name})</small>')
                        row = page[start : page.index('</tr>', start)]
                        self.assertIn(url, row)
                        self.assertNotIn('0-20-003', row)
                start = page.index('(other_code)</small>')
                self.assertIn('CODE_TABLE', page[start : page.index('</tr>', start)])
                temperature_row = page[
                    page.index('data-search="TTT') : page.index('</tr>', page.index('data-search="TTT'))
                ]
                direction_row = page[page.index('data-search="DD') : page.index('</tr>', page.index('data-search="DD'))]
                weather_row = page[page.index('data-search="ww') : page.index('</tr>', page.index('data-search="ww'))]
                self.assertIn('class="badge text-bg-info">Item</span>', temperature_row)
                self.assertNotIn('class="badge text-bg-info">Item</span>', direction_row)
                self.assertIn(
                    'href="https://codes.wmo.int/bufr4/codeflag/0-20-003" target="_blank" rel="noopener noreferrer"',
                    weather_row,
                )
                self.assertIn(f'>{weather_codes}</a>', weather_row)
                self.assertNotIn('codes.wmo.int', direction_row)
                self.assertNotIn('2027-01-10T16:00:00.000Z', page)
                self.assertNotIn('Webradar_Deutschland.jpg', page)
                self.assertEqual(page.count('Quelle: Deutscher Wetterdienst'), 3)
                self.assertEqual(page.count('<p class="alert alert-info mt-3">Quelle: Deutscher Wetterdienst'), 3)
                self.assertIn('GeoBasis-DE / BKG 2021', page)
                self.assertIn(
                    'class="btn btn-outline-dark btn-sm fw-bold" '
                    'href="https://www.wettergefahren.de/warnungen/warnsituation.html"',
                    page,
                )

    def test_observation_badges_code_dialogs_and_forecast_descriptions(self):
        self.get.return_value.content = archive(alert())
        for path, attribute in (
            ('weather.test.temperature', 'temperature.value'),
            ('weather.test.visibility_available', 'visibility.available'),
            ('weather.test.weather_code', 'present_weather.value'),
        ):
            self.rig.sh.items.create_item(
                path,
                {'type': 'num' if attribute.endswith('.value') else 'bool', 'dwd_observation': attribute},
                persist=False,
                create_missing_parents=True,
            )
        self.rig.sh.items.return_item('weather.test.weather_code')(6.0, 'test')
        self.rig.plugin._latest_forecast = {
            'station': {'name': 'Forecast', 'id': '123'},
            'issued_at': '2026-01-01T00:00:00Z',
            'times': ['2026-01-01T01:00:00Z'],
            'elements': {
                'Rd10': {
                    'unit': '%',
                    'description': 'Probability of precipitation > 1.0 mm during the last 24 hours',
                    'values': [2],
                },
                'ZZZ': {'unit': '', 'description': 'New DWD description', 'values': [3]},
                'ww': {'unit': '-', 'description': 'Significant Weather', 'values': [61.0]},
            },
        }
        temperature_name = self.rig.plugin._observation_fields['temperature']
        visibility_name = self.rig.plugin._observation_fields['visibility']
        self.rig.plugin._latest_observations = {
            'station': {'name': 'Observation', 'id': '456'},
            'observed_at': '2026-01-01T00:00:00Z',
            'values': {},
            'latest_values': {
                temperature_name: {'value': 12, 'unit': 'Grad C'},
                visibility_name: {'value': 2, 'unit': 'km'},
                'present_weather': {'value': 6.0, 'unit': 'CODE_TABLE'},
                'past_weather_1': {'value': 6, 'unit': 'CODE_TABLE'},
                'unknown_code': {'value': 3.5, 'unit': 'CODE_TABLE'},
            },
        }
        for language, translated, weather_label in (
            (
                'de',
                'Wahrscheinlichkeit für Niederschlag über 1,0 mm während der letzten 24 Stunden',
                'Gefrierender Nebel',
            ),
            ('en', 'Probability of precipitation &gt; 1.0 mm during the last 24 hours', 'Freezing fog'),
            (
                'fr',
                'Probabilité de précipitations supérieures à 1,0 mm pendant les 24 dernières heures',
                'Brouillard givrant',
            ),
        ):
            with (
                self.subTest(language=language),
                mock.patch.object(lib.translation, '_default_language', language),
                mock.patch.object(self.rig.sh, '_default_language', language),
            ):
                page = self.webif.index()
                self.assertIn(translated, page)
                self.assertIn('New DWD description', page)
                self.assertIn('<td class="dwd-forecast-value">61</td>', page)
                present_start = page.index('(present_weather)</small>')
                self.assertIn('<td>6</td>', page[present_start : page.index('CODE_TABLE</button>', present_start)])
                unknown_start = page.index('(unknown_code)</small>')
                self.assertIn('<td>3.5</td>', page[unknown_start : page.index('CODE_TABLE</button>', unknown_start)])
                for name, has_item in ((temperature_name, True), (visibility_name, False)):
                    start = page.index(f'({name})</small>')
                    row = page[start : page.index('</tr>', start)]
                    self.assertEqual('class="badge text-bg-info">Item</span>' in row, has_item)
                    if name == temperature_name:
                        self.assertIn('°C', row)
                        self.assertNotIn('Grad C', row)
                self.assertEqual(
                    self.rig.plugin._latest_observations['latest_values'][temperature_name]['unit'], 'Grad C'
                )
                self.assertIn('>°C</td>', page[page.index('data-item-group="observations"') :])
                weather_item_row = page[page.index('weather.test.weather_code') :]
                self.assertIn('>6</td>', weather_item_row[: weather_item_row.index('</tr>')])
                start = page.index('(present_weather)</small>')
                dialog = page[start : page.index('</dialog>', start)]
                self.assertIn('>CODE_TABLE</button>', dialog)
                self.assertIn('class="btn btn-outline-primary btn-sm dwd-open-code"', dialog)
                self.assertIn('showModal()', page)
                self.assertIn('<tr class="table-info"><td>6</td>', dialog)
                self.assertIn(weather_label, dialog)
                self.assertIn('poi_present_weather_zuordnung_pdf.pdf?__blob=publicationFile&amp;v=5', dialog)
                start = page.index('(past_weather_1)</small>')
                dialog = page[start : page.index('</dialog>', start)]
                self.assertIn('0-20-004', dialog)
                self.assertIn('<tr class="table-info"><td>6</td>', dialog)
                start = page.index('(unknown_code)</small>')
                dialog = page[start : page.index('</dialog>', start)]
                self.assertIn('>CODE_TABLE</button>', dialog)
                self.assertNotIn('<table', dialog)
        with mock.patch.object(self.rig.sh, '_default_language', 'es'):
            page = self.webif.index()
        start = page.index('(present_weather)</small>')
        self.assertIn('Freezing fog', page[start : page.index('</dialog>', start)])

    def test_category_detail_items_show_formatted_json(self):
        self.get.return_value.content = archive(alert())
        values = [
            {
                'description': '<script>danger</script>',
                'onset': '2027-01-10T16:00:00Z',
                'parameters': [{'name': 'nested', 'value': 'shown'}],
            }
        ]
        active = self.rig.sh.items.create_item(
            'weather.webif.active_details',
            {'type': 'list', 'dwd_warning': 'sturm.details'},
            persist=False,
            create_missing_parents=True,
        )
        active(values, 'test')
        self.rig.sh.items.create_item(
            'weather.webif.upcoming_details', {'type': 'list', 'dwd_warning': 'sturm.upcoming_details'}, persist=False
        )
        with mock.patch.object(self.rig.plugin.shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')):
            page = self.webif.index()

        for item, expected in (('active_details', values), ('upcoming_details', [])):
            with self.subTest(item=item):
                start = page.index(f'weather.webif.{item}')
                row = page[start : page.index('</tr>', start)]
                self.assertIn('<details class="dwd-json-tree" data-timestamps=', row)
                raw = row.split('<pre style=', 1)[1].split('>', 1)[1].split('</pre>', 1)[0]
                self.assertEqual(json.loads(unescape(raw)), expected)
                self.assertNotIn('<script>danger</script>', row)
                if expected:
                    timestamps = row.split('data-timestamps="', 1)[1].split('"', 1)[0]
                    self.assertEqual(
                        json.loads(unescape(timestamps))['2027-01-10T16:00:00Z'], '10.01.2027 17:00 CET (UTC+01:00)'
                    )

    def test_registered_items_are_shown_but_unrelated_items_are_not(self):
        self.get.return_value.content = archive(alert())
        wind = self.rig.sh.items.create_item(
            'weather.webif.wind',
            {'type': 'num', 'dwd_warning': 'sturm.level'},
            persist=False,
            create_missing_parents=True,
        )
        wind(2, 'test')
        self.rig.sh.items.create_item(
            'weather.webif.upcoming_wind', {'type': 'num', 'dwd_warning': 'sturm.upcoming_level'}, persist=False
        )
        forecast = self.rig.sh.items.create_item(
            'weather.webif.forecast', {'type': 'dict', 'dwd_data': 'forecast'}, persist=False
        )
        forecast(
            {
                'station': 'example',
                'times': ['2027-01-10T16:00:00.000Z', '2027-99-10T16:00:00Z'],
                'elements': {'TTT': {'values': [1, None], 'description': '<script>forecast</script>'}},
            },
            'test',
        )
        observations = self.rig.sh.items.create_item(
            'weather.webif.observations', {'type': 'dict', 'dwd_data': 'observations'}, persist=False
        )
        observations(
            {
                'station': 'observation station',
                'values': {
                    'temperature': {
                        'value': 12,
                        'unit': '<script>unit</script>',
                        'observed_at': '2027-07-10T16:00:00+00:00',
                    }
                },
            },
            'test',
        )
        self.rig.sh.items.create_item(
            'weather.webif.temperature', {'type': 'num', 'dwd_observation': 'temperature.value'}, persist=False
        )
        self.rig.sh.items.create_item(
            'weather.webif.forecast_temperature', {'type': 'num', 'dwd_forecast': 'TTT.value'}, persist=False
        )
        self.rig.sh.items.create_item(
            'weather.webif.forecast_wind', {'type': 'num', 'dwd_forecast': 'FF.value'}, persist=False
        )
        self.rig.sh.items.create_item(
            'weather.webif.forecast_wind_unit', {'type': 'str', 'dwd_forecast': 'FF.unit'}, persist=False
        )
        forecast_time = self.rig.sh.items.create_item(
            'weather.webif.forecast_time', {'type': 'str', 'dwd_forecast': 'valid_at'}, persist=False
        )
        forecast_time('2027-01-10T16:00:00.000Z', 'test')
        observation_time = self.rig.sh.items.create_item(
            'weather.webif.observation_time',
            {'type': 'str', 'dwd_observation': 'temperature.observed_at'},
            persist=False,
        )
        observation_time('2027-07-10T16:00:00+00:00', 'test')
        self.rig.plugin._latest_forecast = {
            'station': {'name': 'Forecast', 'id': '123'},
            'issued_at': '2027-01-10T15:00:00Z',
            'times': ['2027-01-10T16:00:00Z'],
            'elements': {
                'TTT': {'unit': 'K', 'description': 'Temperature', 'values': [280]},
                'FF': {'unit': 'm/s', 'description': 'Wind speed', 'values': [3]},
            },
        }
        self.rig.plugin._latest_observations = {
            'station': {'name': 'Observation', 'id': '456'},
            'observed_at': '2027-07-10T16:00:00Z',
            'values': {},
            'latest_values': {
                'dry_bulb_temperature_at_2_meter_above_ground': {
                    'value': 12,
                    'unit': '°C',
                    'observed_at': '2027-07-10T16:00:00Z',
                }
            },
        }
        details = self.rig.sh.items.create_item(
            'weather.webif.details', {'type': 'list', 'dwd_data': 'warning_details'}, persist=False
        )
        details(
            [{'description': '<script>danger</script>', 'parameters': [{'name': 'full', 'value': 'shown'}]}], 'test'
        )
        self.rig.sh.items.create_item('weather.webif.unrelated', {'type': 'num'}, persist=False)
        with mock.patch.object(self.rig.plugin.shtime, 'tzinfo', return_value=tz.gettz('Europe/Berlin')):
            page = self.webif.index()
        self.assertIn('weather.webif.wind', page)
        self.assertIn('sturm.level', page)
        upcoming_start = page.index('weather.webif.upcoming_wind')
        upcoming_row = page[upcoming_start : page.index('</tr>', upcoming_start)]
        self.assertIn('sturm.upcoming_level', upcoming_row)
        self.assertIn('weather.webif.forecast', page)
        self.assertIn('1 Einträge', page)
        self.assertIn('<details class="dwd-json-tree" data-timestamps=', page)
        self.assertIn('parameters', page)
        self.assertIn('shown', page)
        self.assertIn(r'\u003cscript\u003edanger\u003c/script\u003e', page)
        self.assertNotIn('<script>danger</script>', page)
        forecast_start = page.index('weather.webif.forecast')
        forecast_row = page[forecast_start : page.index('</tr>', forecast_start)]
        self.assertIn('<details class="dwd-json-tree" data-timestamps=', forecast_row)
        self.assertIn('example', forecast_row)
        self.assertIn('"values"', forecast_row)
        self.assertIn('2027-01-10T16:00:00.000Z', forecast_row)
        self.assertIn('10.01.2027 17:00 CET (UTC+01:00)', forecast_row)
        self.assertIn('2027-99-10T16:00:00Z', forecast_row)
        self.assertIn(r'\u003cscript\u003eforecast\u003c/script\u003e', forecast_row)
        self.assertNotIn('<script>forecast</script>', page)
        observation_start = page.index('weather.webif.observations')
        observation_row = page[observation_start : page.index('</tr>', observation_start)]
        self.assertIn('<details class="dwd-json-tree" data-timestamps=', observation_row)
        self.assertIn('observation station', observation_row)
        self.assertIn('"temperature"', observation_row)
        self.assertIn('2027-07-10T16:00:00+00:00', observation_row)
        self.assertIn('10.07.2027 18:00 CEST (UTC+02:00)', observation_row)
        self.assertIn(r'\u003cscript\u003eunit\u003c/script\u003e', observation_row)
        self.assertNotIn('<script>unit</script>', page)
        warnings_group = page[page.index('data-item-group="warnings"') : page.index('data-item-group="observations"')]
        observation_group = page[
            page.index('data-item-group="observations"') : page.index('data-item-group="forecast"')
        ]
        self.assertIn('weather.webif.wind', warnings_group)
        self.assertNotIn('weather.webif.temperature', warnings_group)
        self.assertIn('weather.webif.observations', observation_group)
        self.assertIn('weather.webif.temperature', observation_group)
        self.assertIn('temperature.value', observation_group)
        observation_value_start = observation_group.index('weather.webif.temperature')
        observation_value_row = observation_group[
            observation_value_start : observation_group.index('</tr>', observation_value_start)
        ]
        self.assertIn('<td>°C</td>', observation_value_row)
        self.assertIn('<summary class="card-header">Temperatur (2)</summary>', observation_group)
        self.assertNotIn('weather.webif.wind', observation_group)
        self.assertIn('10.07.2027 18:00 CEST (UTC+02:00)', observation_group)
        forecast_group = page[page.index('data-item-group="forecast"') :]
        self.assertIn('weather.webif.forecast_temperature', forecast_group)
        self.assertIn('TTT.value', forecast_group)
        forecast_value_start = forecast_group.index('weather.webif.forecast_temperature')
        forecast_value_row = forecast_group[forecast_value_start : forecast_group.index('</tr>', forecast_value_start)]
        self.assertIn('<td>K</td>', forecast_value_row)
        wind_start = forecast_group.index('<summary class="card-header">Wind (2)</summary>')
        wind_group = forecast_group[wind_start : forecast_group.index('</details>', wind_start)]
        self.assertIn('weather.webif.forecast_wind', wind_group)
        self.assertIn('weather.webif.forecast_wind_unit', wind_group)
        self.assertIn('<td>m/s</td>', wind_group)
        self.assertNotIn('weather.webif.forecast_temperature', wind_group)
        self.assertIn('<summary class="card-header">Temperatur (1)</summary>', forecast_group)
        self.assertIn('10.01.2027 17:00 CET (UTC+01:00)', forecast_group)
        self.assertEqual(forecast_time(), '2027-01-10T16:00:00.000Z')
        self.assertEqual(observation_time(), '2027-07-10T16:00:00+00:00')
        self.assertNotIn('weather.webif.unrelated', page)

    def test_no_remote_images_are_loaded_even_when_warning_fetch_fails(self):
        class Images(HTMLParser):
            def __init__(self):
                super().__init__()
                self.remote = []

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                if tag == 'img' and attributes.get('src', '').startswith('https://www.wettergefahren.de/'):
                    self.remote.append(attributes['src'])

        self.get.side_effect = requests.ConnectionError('unavailable')
        for language, tab, notice in (
            ('de', 'Wetterbilder', 'unvollständig oder verzögert'),
            ('en', 'Weather images', 'incomplete or delayed'),
            ('fr', 'Images météo', 'incomplète ou retardée'),
        ):
            with self.subTest(language=language), mock.patch.object(lib.translation, '_default_language', language):
                page = self.webif.index()
                self.assertNotIn(tab, page)
                self.assertIn(notice, page)
                self.assertIn('https://www.wettergefahren.de/warnungen/warnsituation.html', page)
                images = Images()
                images.feed(page)
                self.assertEqual(images.remote, [])

    def test_empty_and_failed_responses_are_distinct(self):
        self.get.return_value.content = archive(alert(onset=datetime.now(timezone.utc) + timedelta(hours=1)))
        with mock.patch.object(lib.translation, '_default_language', 'en'):
            self.assertIn('No active matching supported warnings for this location.', self.webif.index())
            self.get.side_effect = requests.ConnectionError('unavailable')
            page = self.webif.index()
            self.assertIn('Could not retrieve warnings.', page)
            self.assertNotIn('No active matching supported warnings for this location.', page)
