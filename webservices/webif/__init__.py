import logging

import cherrypy

from lib.logic import Logics
from lib.model.smartplugin import SmartPluginWebIf
from lib.plugin import Plugins
from lib.scheduler import Scheduler
from lib.utils import Utils


REST_API_ENDPOINTS = (
    {
        'method': 'GET',
        'path': '/status',
        'summary': 'SmartHomeNG-Status, Version und Laufzeit',
        'request': 'Keine Parameter.',
        'response': 'Core-Status, Version und Laufzeit.',
    },
    {
        'method': 'GET',
        'path': '/plugins',
        'summary': 'Geladene Plugins und deren Status auflisten',
        'request': 'Keine Parameter.',
        'response': 'Liste mit Plugin-, Instanz-, Versions- und Laufzeitinformationen.',
    },
    {
        'method': 'GET',
        'path': '/plugins/{config_name}',
        'summary': 'Status einer Plugin-Instanz abfragen',
        'request': 'config_name: Abschnittsname aus etc/plugin.yaml.',
        'response': 'Plugin-, Instanz-, Versions- und Laufzeitinformationen.',
        'path_params': ('config_name',),
    },
    {
        'method': 'GET',
        'path': '/logics',
        'summary': 'Geladene Logiken und deren Status auflisten',
        'request': 'Keine Parameter.',
        'response': 'Liste mit Aktivierungsstatus und Zeitplan.',
    },
    {
        'method': 'POST',
        'path': '/logic/{logic_name}/trigger',
        'summary': 'Eine aktivierte Logik auslösen',
        'request': 'logic_name: Name einer geladenen Logik.',
        'response': 'Annahme der Ausführung (HTTP 202).',
        'path_params': ('logic_name',),
    },
    {
        'method': 'GET',
        'path': '/scheduler',
        'summary': 'Scheduler-Einträge auflisten',
        'request': 'Keine Parameter.',
        'response': 'Liste mit Aktivierungsstatus, Priorität und nächster Ausführung.',
    },
    {
        'method': 'GET',
        'path': '/scheduler/{entry_name}',
        'summary': 'Scheduler-Eintrag abfragen',
        'request': 'entry_name: Vollständiger Name des Scheduler-Eintrags.',
        'response': 'Aktivierungsstatus, Priorität und nächste Ausführung.',
        'path_params': ('entry_name',),
    },
    {
        'method': 'PUT',
        'path': '/scheduler/{entry_name}',
        'summary': 'Scheduler-Eintrag aktivieren oder pausieren',
        'request': 'JSON: {"active": true} oder {"active": false}.',
        'response': 'Bestätigter neuer Aktivierungsstatus.',
        'path_params': ('entry_name',),
        'body_example': '{"active": false}',
    },
    {
        'method': 'POST',
        'path': '/restart',
        'summary': 'SmartHomeNG neu starten',
        'request': 'Keine Parameter.',
        'response': 'Annahme des Neustarts (HTTP 202).',
    },
    {
        'method': 'DELETE',
        'path': '/logs/rotated',
        'summary': 'Rotierte Logdateien löschen',
        'request': 'Keine Parameter.',
        'response': 'Anzahl und Namen der gelöschten Dateien.',
    },
    {
        'method': 'GET',
        'path': '/items',
        'summary': 'Alle freigegebenen Items abfragen',
        'request': 'Optional: mode=val oder mode=full.',
        'response': 'Itemwerte und je nach Modus Metadaten.',
        'query': True,
    },
    {
        'method': 'GET',
        'path': '/items/{item_path}',
        'summary': 'Ein Item abfragen',
        'request': 'item_path: Vollständiger Item-Pfad; optional mode=val oder mode=full.',
        'response': 'Itemwert und je nach Modus Metadaten.',
        'path_params': ('item_path',),
        'query': True,
    },
    {
        'method': 'PUT',
        'path': '/items/{item_path}',
        'summary': 'Wert eines Items setzen',
        'request': 'JSON-Body mit dem neuen Wert (String, Zahl oder Boolean).',
        'response': 'Aktualisierter Itemwert.',
        'path_params': ('item_path',),
        'body_example': 'true',
    },
    {
        'method': 'POST',
        'path': '/items/{item_path}',
        'summary': 'Wert eines Items setzen',
        'request': 'JSON-Body mit dem neuen Wert (String, Zahl oder Boolean).',
        'response': 'Aktualisierter Itemwert.',
        'path_params': ('item_path',),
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
        'request': 'set_id: Name des Item-Sets; optional mode=val oder mode=full.',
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
        'request': 'Optional: mode=val oder mode=full.',
        'response': 'Itemwerte und je nach Modus Metadaten.',
        'query': True,
    },
    {
        'method': 'GET',
        'path': '/items/{item_path}',
        'summary': 'Ein Item abfragen',
        'request': 'item_path: Vollständiger Item-Pfad; optional mode=val oder mode=full.',
        'response': 'Itemwert und je nach Modus Metadaten.',
        'path_params': ('item_path',),
        'query': True,
    },
    {
        'method': 'GET',
        'path': '/items/{item_path}/{value}',
        'summary': 'Wert eines Items setzen',
        'request': 'item_path: Vollständiger Item-Pfad; value: neuer Wert.',
        'response': 'Erfolgs- oder Fehlermeldung.',
        'path_params': ('item_path', 'value'),
        'mutating': True,
    },
    {
        'method': 'GET',
        'path': '/itemset/{set_id}',
        'summary': 'Items eines Sets abfragen',
        'request': 'set_id: Name des Item-Sets; optional mode=val oder mode=full.',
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
        logics = Logics.get_instance()
        scheduler = Scheduler.get_instance()
        plugins = Plugins.get_instance()
        select_options = {
            'logic_name': logics.get_loaded_logics() if logics is not None else [],
            'entry_name': [entry.name for entry in scheduler.get_entries()] if scheduler is not None else [],
            'config_name': sorted(plugin.get_configname() for plugin in plugins.return_plugins())
            if plugins is not None
            else [],
            'item_path': [item.property.path for item in items_filtered],
            'set_id': sorted(item_sets, key=str.casefold),
        }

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
            rest_api_endpoints=REST_API_ENDPOINTS,
            simple_api_endpoints=SIMPLE_API_ENDPOINTS,
        )
