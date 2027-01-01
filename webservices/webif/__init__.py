import logging

import cherrypy

from lib.model.smartplugin import SmartPluginWebIf
from lib.utils import Utils


_ITEM_PATH = '/items/{item_path}'
_ITEM_WRITE_SUMMARY = 'Wert eines Items setzen'


REST_API_ENDPOINTS = (
    {
        'method': 'GET',
        'path': '/items',
        'summary': 'Alle freigegebenen Items abfragen',
        'request': (
            'Optional: mode=val, mode=flat '
            '(nur die Werte, mit Unterstrichen statt Punkten in den Schlüsseln, z. B. pv_power statt pv.power) oder mode=full.'
        ),
        'response': 'Itemwerte und je nach Modus Metadaten.',
        'query': True,
    },
    {
        'method': 'GET',
        'path': _ITEM_PATH,
        'summary': 'Ein Item abfragen',
        'request': 'item_path: Vollständiger Item-Pfad; optional mode=val oder mode=full.',
        'response': 'Itemwert und je nach Modus Metadaten.',
        'path_params': ('item_path',),
        'query': True,
    },
    {
        'method': 'PUT',
        'path': _ITEM_PATH,
        'summary': _ITEM_WRITE_SUMMARY,
        'request': 'JSON-Body mit dem neuen Wert (String, Zahl oder Boolean).',
        'response': 'Bei Erfolg JSON null; bei ungültigem Item oder Wert ein Fehlerobjekt.',
        'path_params': ('item_path',),
        'mutating': True,
        'body_example': 'true',
    },
    {
        'method': 'POST',
        'path': _ITEM_PATH,
        'summary': _ITEM_WRITE_SUMMARY,
        'request': 'JSON-Body mit dem neuen Wert (String, Zahl oder Boolean).',
        'response': 'Bei Erfolg JSON null; bei ungültigem Item oder Wert ein Fehlerobjekt.',
        'path_params': ('item_path',),
        'mutating': True,
        'body_example': 'true',
    },
    {
        'method': 'GET',
        'path': '/itemsets',
        'summary': 'Item-Sets auflisten',
        'request': 'Keine Parameter.',
        'response': 'Liste der konfigurierten Item-Set-Namen.',
    },
    {
        'method': 'GET',
        'path': '/itemset/{set_id}',
        'summary': 'Items eines Sets abfragen',
        'request': (
            'set_id: Name des Item-Sets; optional mode=val, mode=flat '
            '(wie val, aber mit Unterstrichen statt Punkten in den Schlüsseln, z. B. pv_power statt pv.power) oder mode=full.'
        ),
        'response': 'Werte und je nach Modus Metadaten der Set-Items.',
        'path_params': ('set_id',),
        'query': True,
    },
)

SIMPLE_API_ENDPOINTS = (
    {
        'method': 'GET',
        'path': '/items',
        'summary': 'Alle freigegebenen Items abfragen',
        'request': (
            'Optional: mode=val, mode=flat '
            '(nur die Werte, mit Unterstrichen statt Punkten in den Schlüsseln, z. B. pv_power statt pv.power) oder mode=full.'
        ),
        'response': 'Itemwerte und je nach Modus Metadaten.',
        'query': True,
    },
    {
        'method': 'GET',
        'path': _ITEM_PATH,
        'summary': 'Ein Item abfragen',
        'request': 'item_path: Vollständiger Item-Pfad; optional mode=val oder mode=full.',
        'response': 'Itemwert und je nach Modus Metadaten.',
        'path_params': ('item_path',),
        'query': True,
    },
    {
        'method': 'GET',
        'path': '/items/{item_path}/{value}',
        'summary': _ITEM_WRITE_SUMMARY,
        'request': 'item_path: Vollständiger Item-Pfad; value: neuer Wert.',
        'response': 'Erfolgs- oder Fehlermeldung.',
        'path_params': ('item_path', 'value'),
        'mutating': True,
    },
    {
        'method': 'GET',
        'path': '/itemset/{set_id}',
        'summary': 'Items eines Sets abfragen',
        'request': (
            'set_id: Name des Item-Sets; optional mode=val, mode=flat '
            '(wie val, aber mit Unterstrichen statt Punkten in den Schlüsseln, z. B. pv_power statt pv.power) oder mode=full.'
        ),
        'response': 'Werte und je nach Modus Metadaten der Set-Items.',
        'path_params': ('set_id',),
        'query': True,
    },
)


class WebInterface(SmartPluginWebIf):
    def __init__(self, webif_dir, plugin):
        """
        Initialization of instance of class WebInterface

        :param webif_dir: directory where the webinterface of the plugin resides
        :param plugin: instance of the plugin
        :type webif_dir: str
        :type plugin: object
        """
        self.logger = logging.getLogger(__name__)
        self.webif_dir = webif_dir
        self.plugin = plugin

        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))

    @cherrypy.expose
    def index(self, reload=None):
        """
        Build index.html for cherrypy

        Render the template and return the html file to be delivered to the browser

        :return: contents of the template after being rendered
        """
        items_filtered = []
        item_sets = self.plugin._get_item_sets()
        items_sorted = sorted(self.plugin.items.return_items(), key=lambda k: str.lower(k['_path']), reverse=False)
        for item in items_sorted:
            if self.plugin.get_mode() == 'all' or self.plugin.has_iattr(item.conf, 'webservices_set'):
                if item.type() in ['str', 'bool', 'num'] or (
                    item.type() in ['foo'] and item._path in self.plugin.ALLOWED_FOO_PATHS
                ):
                    items_filtered.append(item)
        select_options = {
            'item_path': [item.property.path for item in items_filtered],
            'set_id': sorted(item_sets, key=str.casefold),
        }

        rest_api_endpoints = REST_API_ENDPOINTS
        simple_api_endpoints = SIMPLE_API_ENDPOINTS
        if self.plugin.is_readonly():
            rest_api_endpoints = [endpoint for endpoint in REST_API_ENDPOINTS if not endpoint.get('mutating')]
            simple_api_endpoints = [endpoint for endpoint in SIMPLE_API_ENDPOINTS if not endpoint.get('mutating')]

        tmpl = self.tplenv.get_template('index.html')
        return tmpl.render(
            p=self.plugin,
            item_data=items_filtered,
            ip=Utils.get_local_ipv4_address(),
            port=self.plugin.mod_http.get_local_port(),
            servicesport=self.plugin.mod_http.get_local_servicesport(),
            tabcount=3,
            tab1title='REST',
            tab2title='Simple Webservice',
            tab3title=self.translate('Item-Sets'),
            item_sets=item_sets,
            select_options=select_options,
            use_service_auth=self.plugin._use_service_auth,
            readonly=self.plugin.is_readonly(),
            rest_api_endpoints=rest_api_endpoints,
            simple_api_endpoints=simple_api_endpoints,
        )
