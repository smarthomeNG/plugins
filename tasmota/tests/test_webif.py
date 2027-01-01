"""
The buttons of the web interface.
"""

import json
import re
from pathlib import Path
from unittest import mock

from plugins.tasmota.webif import WebInterface

from .base import TasmotaTestBase


class TestButtons(TasmotaTestBase):
    def setUp(self):
        self.tasmota = self.plugin()
        self.published = mock.patch.object(self.tasmota, 'publish_topic').start()
        mock.patch.object(self.tasmota, 'get_broker_info').start()
        self.addCleanup(mock.patch.stopall)
        self.tasmota.broker_config = {}

        # without the template environment, which needs the http module
        self.web = WebInterface.__new__(WebInterface)
        self.web.plugin = self.tasmota
        self.web.logger = self.tasmota.logger
        self.web.tplenv = mock.MagicMock()

    def press(self, button_id: str, button: str) -> list:
        """Post the form of the page as a button does; the (topic, payload) published."""
        self.web.index(button=button, button_id=button_id)
        return [call.args[:2] for call in self.published.call_args_list]

    def test_status_button_interviews_its_device(self):
        self.assertEqual([('cmnd/dev1/Status0', '')], self.press('tasmota_status', 'dev1'))

    def test_zigbee_buttons_poll_the_devices(self):
        self.tasmota.tasmota_devices['dev1']['zigbee']['status'] = 'set'
        self.tasmota.tasmota_zigbee_devices['Fenster_01'] = {}

        for button_id, button in (('zbstatus', ''), ('zb_status', 'Fenster_01')):
            with self.subTest(button_id=button_id):
                self.published.reset_mock()
                self.assertEqual([('cmnd/dev1/ZbStatus3', 'Fenster_01')], self.press(button_id, button))

    def test_page_without_button_sends_nothing(self):
        self.web.index()

        self.published.assert_not_called()


class TestPageData(TestButtons.__base__):
    def test_data_of_the_page_contains_no_tags(self):
        plugin = self.plugin()
        plugin.tasmota_devices['dev1']['friendly_name'] = '<img src=x onerror=alert(1)>'
        web = WebInterface.__new__(WebInterface)
        web.plugin = plugin
        web.logger = plugin.logger

        response = web.get_data_html(dataSet='devices_info')

        self.assertNotIn('<', response)
        self.assertEqual('<img src=x onerror=alert(1)>', json.loads(response)['devices_info']['dev1']['friendly_name'])

    def test_page_reads_only_data_of_the_response(self):
        plugin = self.plugin()
        web = WebInterface.__new__(WebInterface)
        web.plugin = plugin
        web.logger = plugin.logger
        page = Path(__file__).parent.parent / 'webif' / 'templates' / 'index.html'
        handler = page.read_text(encoding='utf-8').split('function handleUpdatedData')[1].split('</script>')[0]

        for branch in handler.split("dataSet === '")[1:]:
            data_set = branch.split("'")[0]
            with self.subTest(data_set=data_set):
                with mock.patch.object(plugin, 'get_broker_info'), mock.patch.object(plugin, 'broker_uptime'):
                    response = json.loads(web.get_data_html(dataSet=data_set))
                for key in re.findall(r"objResponse\['(\w+)'\]", branch):
                    self.assertIn(key, response)


class TestItemTable(TestButtons.__base__):
    ITEMS_FILE = str(Path(__file__).parent / 'test_items_commands.yaml')

    def test_relay_column_shows_the_number_of_the_relay(self):
        plugin = self.plugin()
        web = WebInterface.__new__(WebInterface)
        web.plugin = plugin
        web.logger = plugin.logger

        items = json.loads(web.get_data_html(dataSet='items_info'))['items_info']

        self.assertEqual(
            ('1', '2', '-'), tuple(str(items[path]['relais']) for path in ('dev1.power', 'dev1.relay2', 'dev1.white'))
        )
