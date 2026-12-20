"""Web interface for BMW CarData authorization and items."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import cherrypy

from lib.model.smartplugin import SmartPluginWebIf

if TYPE_CHECKING:
    from .. import BmwCarData


class WebInterface(SmartPluginWebIf):
    """Display the connection state, BMW device authorization and items."""

    def __init__(self, webif_dir: str, plugin: BmwCarData) -> None:
        """Initialize the template environment for the plugin.

        :param webif_dir: Directory containing the web interface.
        :param plugin: BMW CarData plugin instance.
        """
        self.logger = plugin.logger
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))

    @cherrypy.expose
    def index(self) -> str:
        """Render and return the setup and connection status page."""
        cherrypy.response.headers['Cache-Control'] = 'no-store'
        return self.tplenv.get_template('index.html').render(p=self.plugin)

    @cherrypy.expose
    def get_data_html(self, dataSet: str | None = None) -> bytes:
        """Return the current status and configured items as JSON.

        :param dataSet: Dataset requested by the web interface.
        :return: UTF-8 encoded JSON without authentication tokens.
        """
        cherrypy.response.headers['Content-Type'] = 'application/json'
        cherrypy.response.headers['Cache-Control'] = 'no-store'
        description_attribute = f'bmw_cardata_description_{self.plugin.get_sh().get_defaultlanguage().lower()}'
        items = [
            {
                'path': item.property.path,
                'type': item.property.type,
                'descriptor': self.plugin.get_iattr_value(item.conf, 'bmw_cardata'),
                'value': None if (value := item()) is None else str(value),
                'last_update': item.last_update().strftime('%d.%m.%Y %H:%M:%S'),
                'description': self.plugin.get_iattr_value(item.conf, description_attribute, ''),
            }
            for item in sorted(self.plugin.get_item_list(), key=lambda item: item.property.path)
        ]
        return json.dumps({**self.plugin.get_web_status(), 'items': items}).encode('utf-8')
