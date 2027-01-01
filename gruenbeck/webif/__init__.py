"""Web interface for the Grünbeck plugin."""

import cherrypy

from lib.model.smartplugin import SmartPluginWebIf


class WebInterface(SmartPluginWebIf):
    """Display the items registered with this plugin instance."""

    def __init__(self, webif_dir, plugin):
        """
        Initialize the interface.

        :param webif_dir: directory containing the web interface
        :param plugin: Grünbeck plugin instance
        """
        self.logger = plugin.logger
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment()
        # Older supported cores do not accept autoescape_templates.
        self.tplenv.autoescape = lambda name: name == 'index.html'

    @cherrypy.expose
    def index(self, reload=None):
        """
        Render the registered items and their current values.

        :param reload: optional reload parameter from the web interface
        :return: rendered HTML page
        """
        items = sorted(self.plugin.get_item_list(), key=lambda item: item.property.path.lower())
        values = [(item.property.path, self.plugin.get_item_mapping(item), item()) for item in items]
        return self.tplenv.get_template('index.html').render(p=self.plugin, item_values=values)
