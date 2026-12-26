"""
The buttons of the web interface.
"""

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

        for button_id, button in (('zbstatus', ''), ('zb_ping', 'Fenster_01')):
            with self.subTest(button_id=button_id):
                self.published.reset_mock()
                self.assertEqual([('cmnd/dev1/ZbStatus3', 'Fenster_01')], self.press(button_id, button))

    def test_page_without_button_sends_nothing(self):
        self.web.index()

        self.published.assert_not_called()
