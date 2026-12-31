import re
import zipfile
from datetime import datetime
from xml.etree import ElementTree

import cherrypy
import requests

from lib.item.item import Item
from lib.model.smartplugin import SmartPluginWebIf

from ..weather_codes import PRESENT_WEATHER_CODES, WEATHER_LANGUAGES


_JSON_TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\Z')
_FORECAST_GROUPS = {
    'PPPP': 'Luftdruck',
    'E_PPP': 'Luftdruck',
    'QNH': 'Luftdruck',
    'TTT': 'Temperatur',
    'E_TTT': 'Temperatur',
    'Td': 'Temperatur',
    'E_Td': 'Temperatur',
    'T5cm': 'Temperatur',
    'DD': 'Wind',
    'E_DD': 'Wind',
    'FF': 'Wind',
    'E_FF': 'Wind',
    'N': 'Bewölkung',
    'Neff': 'Bewölkung',
    'Nlm': 'Bewölkung',
    'Nh': 'Bewölkung',
    'Nm': 'Bewölkung',
    'Nl': 'Bewölkung',
    'N05': 'Bewölkung',
    'H_BsC': 'Bewölkung',
    'VV': 'Sichtweite',
    'VV10': 'Sichtweite',
    'ww': 'Wetter',
    'SnCv': 'Schnee',
}
_OBSERVATION_GROUPS = {
    'temperature': 'Temperatur',
    'dew_point': 'Temperatur',
    'humidity': 'Luftfeuchtigkeit',
    'pressure': 'Luftdruck',
    'wind_speed': 'Wind',
    'wind_direction': 'Wind',
    'wind_gust': 'Wind',
    'precipitation': 'Niederschlag',
    'cloud_cover': 'Bewölkung',
    'visibility': 'Sichtweite',
    'total_snow_depth': 'Schnee',
    'present_weather': 'Wetter',
}
_PAST_WEATHER = (
    'Durchgehend höchstens halb bedeckt',
    'Teils höchstens halb, teils mehr als halb bedeckt',
    'Durchgehend mehr als halb bedeckt',
    'Sandsturm, Staubsturm oder Schneetreiben',
    'Nebel, Eisnebel oder starker Dunst',
    'Nieselregen',
    'Regen',
    'Schnee oder Schneeregen',
    'Schauer',
    'Gewitter mit oder ohne Niederschlag',
    'Kein signifikantes Wetter',
    'Sicht vermindert',
    'Treibende Partikel, Sicht vermindert',
    'Nebel',
    'Niederschlag',
    'Nieselregen',
    'Regen',
    'Schnee oder Eiskörner',
    'Schauer oder zeitweiliger Niederschlag',
    'Gewitter',
)
_OBSERVATION_CODE_TABLES = {
    'present_weather': {
        'url': 'https://www.dwd.de/DE/leistungen/opendata/help/schluessel_datenformate/csv/'
        'poi_present_weather_zuordnung_pdf.pdf?__blob=publicationFile&v=5',
        'values': tuple(enumerate(PRESENT_WEATHER_CODES, 1)),
    },
    'past_weather_1': {
        'url': 'https://codes.wmo.int/bufr4/codeflag/0-20-004',
        'values': (*enumerate(_PAST_WEATHER), (31, 'Fehlender Wert')),
    },
    'past_weather_2': {
        'url': 'https://codes.wmo.int/bufr4/codeflag/0-20-005',
        'values': (*enumerate(_PAST_WEATHER), (31, 'Fehlender Wert')),
    },
}


class WebInterface(SmartPluginWebIf):
    """Display DWD warnings for this plugin instance."""

    def __init__(self, webif_dir, plugin):
        self.logger = plugin.logger
        self.webif_dir = webif_dir
        self.plugin = plugin
        self.tplenv = self.init_template_environment(autoescape_templates=('index.html',))
        self.tplenv.filters['dwd_timestamp'] = self._format_timestamp
        self.tplenv.filters['dwd_json_timestamps'] = self._json_timestamps
        self.tplenv.filters['dwd_item_unit'] = self._item_unit
        self.tplenv.filters['dwd_display_unit'] = self._display_unit
        self.tplenv.filters['dwd_display_code'] = self._display_code

    @staticmethod
    def _display_unit(unit: str | None) -> str:
        return '°C' if unit == 'Grad C' else unit or ''

    @staticmethod
    def _display_code(value: int | float | None) -> int | float | None:
        return int(value) if isinstance(value, float) and value.is_integer() else value

    def _format_timestamp(self, value: str | None) -> str:
        if not value:
            return '-'
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is None:
            raise ValueError('DWD timestamp has no timezone')
        local_zone = self.plugin.shtime.tzinfo()
        if local_zone is None:
            raise ValueError('SmartHomeNG timezone is not configured')
        timestamp = timestamp.astimezone(local_zone)
        precision = 'microseconds' if timestamp.microsecond else 'seconds' if timestamp.second else 'minutes'
        time_part = timestamp.time().isoformat(timespec=precision)
        offset = timestamp.isoformat(timespec=precision)[11 + len(time_part) :]
        zone_name = timestamp.tzname()
        zone_label = f' {zone_name}' if zone_name else ''
        return f'{timestamp:%d.%m.%Y} {time_part}{zone_label} (UTC{offset})'

    def _json_timestamps(self, value) -> dict[str, str]:
        labels: dict[str, str] = {}
        pending = [value]
        while pending:
            current = pending.pop()
            if isinstance(current, dict):
                pending.extend(current.values())
            elif isinstance(current, (list, tuple)):
                pending.extend(current)
            elif isinstance(current, str) and current not in labels and _JSON_TIMESTAMP.fullmatch(current):
                try:
                    datetime.fromisoformat(current)
                except ValueError:
                    self.logger.debug('Leaving an invalid date-like JSON value unchanged')
                else:
                    labels[current] = self._format_timestamp(current)
        return labels

    def _item_unit(self, config: dict[str, str]) -> str:
        if config.get('field') != 'value':
            return ''
        if 'forecast' in config:
            forecast = self.plugin._latest_forecast
            element = forecast['elements'].get(config['forecast']) if forecast else None
        elif 'observation' in config:
            observations = self.plugin._latest_observations
            name = self.plugin._observation_fields[config['observation']]
            element = observations['latest_values'].get(name) if observations else None
        else:
            return ''
        return (element['unit'] or '') if element is not None else ''

    def _item_groups(self) -> list[tuple[str, str, dict[str, list[Item]]]]:
        groups: dict[str, tuple[str, dict[str, list[Item]]]] = {
            'warnings': ('Wetterwarnungen', {}),
            'observations': ('Beobachtungen', {}),
            'forecast': ('Vorhersage', {}),
            'images': ('Bildlinks', {}),
        }
        for item in sorted(self.plugin.get_item_list(), key=lambda entry: entry.property.path):
            config = self.plugin.get_item_config(item)
            data = config.get('data', '')
            if 'category' in config:
                group, category = 'warnings', config['category']
            elif data == 'warning_details':
                group, category = 'warnings', 'Datensätze'
            elif 'observation' in config:
                group = 'observations'
                category = _OBSERVATION_GROUPS.get(config['observation'], 'Sonstige')
            elif data == 'observations':
                group, category = 'observations', 'Datensätze'
            elif 'forecast' in config:
                group = 'forecast'
                category = _FORECAST_GROUPS.get(
                    config['forecast'], 'Datensätze' if not config['forecast'] else 'Sonstige'
                )
            elif data == 'forecast':
                group, category = 'forecast', 'Datensätze'
            elif data.startswith('image_'):
                group, category = 'images', 'Bildlinks'
            else:
                continue
            groups[group][1].setdefault(category, []).append(item)
        return [(key, label, categories) for key, (label, categories) in groups.items() if categories]

    def _observation_value_items(self) -> set[str]:
        names = set()
        for item in self.plugin.get_item_list():
            config = self.plugin.get_item_config(item)
            if 'observation' in config and config.get('field') == 'value':
                names.add(self.plugin._observation_fields[config['observation']])
        return names

    @cherrypy.expose
    def index(self, reload=None):
        """Fetch current warnings and render the overview.

        :param reload: Optional reload parameter from the web interface.
        :return: Rendered overview page.
        """
        try:
            warnings, details, _ = self.plugin._get_warning_data()
            failed = False
        except (requests.RequestException, ValueError, TypeError, zipfile.BadZipFile, ElementTree.ParseError):
            warnings = {}
            details = []
            failed = True
        coordinates = self.plugin._coordinates
        if coordinates is None:
            coordinates = (self.plugin._sh.lat, self.plugin._sh.lon)
        template = self.tplenv.get_template('index.html')
        return template.render(
            p=self.plugin,
            warnings=warnings,
            details=details,
            forecast=self.plugin._latest_forecast,
            observations=self.plugin._latest_observations,
            failed=failed,
            coordinates=coordinates,
            item_groups=self._item_groups(),
            observation_value_items=self._observation_value_items(),
            observation_code_tables=_OBSERVATION_CODE_TABLES,
            weather_language_index=WEATHER_LANGUAGES.get(self.plugin._sh.get_defaultlanguage().lower(), 1),
        )
