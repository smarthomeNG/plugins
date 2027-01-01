dwd
===

Das Plugin liest Wetterwarnungen, MOSMIX-L-Vorhersagen und Stationsbeobachtungen
aus den Open-Data-Angeboten des Deutschen Wetterdienstes (DWD). Es unterstützt
mehrere Standorte. Ortsnamen und Postleitzahlen werden nicht in Koordinaten
umgewandelt.

Konfiguration
-------------

Beispiel für zwei Standorte in ``etc/plugin.yaml``:

.. code-block:: yaml

    dwd:
        plugin_name: dwd
        default_instance: true
        cycle: 300

    dwd_berlin:
        plugin_name: dwd
        instance: dwd_berlin
        latitude: '52.52'
        longitude: '13.40'
        warning_language: en

Ohne ``latitude`` und ``longitude`` wird der SmartHomeNG-Standort verwendet.
Für einen anderen Standort müssen beide Koordinaten als Dezimalgrad angegeben
werden. ``warning_language`` wählt die Sprache der DWD-Warnungen sowie der
Wetterbeschreibungen für Vorhersagen und Beobachtungen. ``auto`` (Standard)
verwendet die in SmartHomeNG
konfigurierte Sprache, sofern sie ``de``, ``en`` oder ``fr`` ist; andernfalls
wird Englisch verwendet. Mit ``de``, ``en`` oder ``fr`` lässt sich die Sprache
fest vorgeben. Die Sprache der Weboberfläche wird unabhängig davon durch
SmartHomeNG bestimmt.

``cycle`` (Standard 600 Sekunden), ``forecast_cycle`` (3600 Sekunden) und
``observation_cycle`` (600 Sekunden) legen die jeweiligen Abfrageintervalle
fest. Die im Beispiel eingestellten 300 Sekunden sind eine Empfehlung für
Warnungen, keine bestätigte Vorgabe des DWD. Ein Dienst wird nur abgefragt,
wenn mindestens ein entsprechendes Item der Instanz zugeordnet ist. Zur
Stationsauswahl benötigte Verzeichnisse werden einen Tag lang zwischengespeichert.

Items
-----

Die Struct ``warnings`` legt pro Warnungstyp numerische Items und
untergeordnete Textitems ``str`` und ``time_range`` für aktive und bevorstehende Warnungen
sowie Listen-Items ``details`` an.
Vorhersagen und Beobachtungen werden jeweils als Dict gespeichert; die
Structs legen zusätzlich einzelne Vorhersage- und Messwert-Items an:

.. code-block:: yaml

    weather:
        warnings:
            struct: dwd.warnings@dwd
        dwd_forecast:
            struct: dwd.forecast@dwd
        dwd_observations:
            struct: dwd.observations@dwd
        dwd_images:
            struct: dwd.images@dwd
        warnings_berlin:
            struct: dwd.warnings@dwd_berlin

Einzelne Items lassen sich alternativ mit
``dwd_warning`` zuordnen, etwa ``dwd_warning@dwd: sturm.level`` oder
``sturm.text`` für aktive sowie ``sturm.upcoming_level`` oder
``sturm.upcoming_text`` für bevorstehende Warnungen. Für die vollständigen
Datensätze ist ``dwd_data`` mit ``warning_details``, ``forecast`` oder
``observations`` verwendbar.
Ein einzelner Beobachtungswert kann beispielsweise mit
``dwd_observation@dwd: temperature.value`` zugeordnet werden.
Ein einzelnes Vorhersageelement kann entsprechend mit
``dwd_forecast@dwd: TTT.value`` zugeordnet werden.
Die Struct ``images`` stellt die Bild-URLs als Textitems bereit:
``radar``, ``radar_legend``, ``satellite``, ``satellite_weather``,
``forecast_today`` und ``forecast_tomorrow``. Sie werden ohne Bildabfrage
gesetzt. Einzelne Bildlinks lassen sich über ``dwd_data`` mit dem jeweiligen
Namen und dem Präfix ``image_`` zuordnen, beispielsweise ``image_radar``.

Warnungen
---------

Die Kategorien sind ``gewitter``, ``glatteisregen``, ``regen``, ``schnee``,
``sturm``, ``temperatur`` und ``strassenglaette``. Pro Kategorie stehen die
höchste aktive Warnstufe (1 bis 4) und deren Beschreibung zur Verfügung.
Beispielsweise enthalten ``weather.warnings.sturm`` und
``weather.warnings.sturm.str`` die höchste aktive Sturmwarnstufe und deren
Beschreibung. Unter ``weather.warnings.upcoming.sturm`` und
``weather.warnings.upcoming.sturm.str`` stehen getrennt die höchste
bevorstehende Sturmwarnstufe und deren Beschreibung. Dieselbe Struktur gilt
für die anderen Kategorien. ``weather.warnings.sturm.details`` enthält alle
aktiven Sturmwarnungen für den Standort, ``weather.warnings.upcoming.sturm.details``
alle bevorstehenden. Diese Listen enthalten dieselben Datensätze wie das
übergeordnete ``weather.warnings.details``, gefiltert nach Kategorie und Status.
Ohne passende Warnung ist die jeweilige Liste leer; bei einem Abruffehler bleibt
der bisherige Wert erhalten. Einzelne Listen-Items lassen sich mit
``dwd_warning@dwd: sturm.details`` oder ``sturm.upcoming_details`` zuordnen.

``weather.warnings.sturm.time_range`` und
``weather.warnings.upcoming.sturm.time_range`` enthalten jeweils den Zeitraum
derselben Warnung wie Warnstufe und Beschreibung. Bei mehreren gleich starken
Warnungen wird die zuerst gelesene Meldung verwendet, nicht der gemeinsame
Zeitraum aller Meldungen.

Das Format ist ``TT.MM.JJJJ HH:MM - TT.MM.JJJJ HH:MM``,
beispielsweise ``29.03.2099 01:30 - 29.03.2099 03:30``. Es wird die
konfigurierte SmartHomeNG-Zeitzone verwendet, einschließlich Sommerzeit;
eine Zeitzonenbezeichnung wird nicht angezeigt.
Liegen Beginn und Ende beide am heutigen Tag in dieser Zeitzone, werden nur
Stunden und Minuten angezeigt, beispielsweise ``14:00 - 18:30``.
Für andere Tage und Zeiträume über Mitternacht bleiben beide Datumsangaben erhalten.
Einzelne Textitems lassen sich mit ``dwd_warning@dwd: sturm.time_range`` oder
``sturm.upcoming_time_range`` zuordnen. Der Beginn stammt aus dem CAP-Feld
``onset``, ersatzweise aus ``effective``, das Ende aus ``expires``. Ohne passende
Warnung oder bei fehlendem Beginn oder Ende bleibt der Zeitraum leer. Bei
Abruffehlern bleibt der bisherige Itemwert erhalten.

Alle gemeldeten zukünftigen Warnungen werden
berücksichtigt, unabhängig davon, wie weit ihr Beginn in der Zukunft liegt.
Ohne passende Warnung werden Stufe 0 und ein leerer Text gesetzt. Bei Beginn
einer Warnung wird sie nach dem nächsten erfolgreichen Abruf den aktiven
statt den bevorstehenden Items zugeordnet. Bei einem Fehler bleiben die
bisherigen Itemwerte erhalten und können veraltet sein.

Für aktive und bevorstehende Warnungen gelten dieselben Stufen. Das Plugin
ordnet das CAP-Feld ``severity`` wie folgt zu:

.. list-table::
   :header-rows: 1

   * - Itemwert
     - CAP-Schweregrad
   * - 0
     - Keine passende Warnung nach erfolgreichem Abruf
   * - 1
     - ``Minor`` (gering)
   * - 2
     - ``Moderate`` (mäßig)
   * - 3
     - ``Severe`` (schwer)
   * - 4
     - ``Extreme`` (extrem)

Je höher der Wert, desto höher der Schweregrad. Der CAP-Schweregrad einer
einzelnen Warnung steht auch im Feld ``severity`` ihres ``details``-Eintrags.

``details`` enthält dagegen alle zugeordneten aktiven **und bevorstehenden**
Warnungen, auch mehrere Warnungen derselben Kategorie, beispielsweise::

    [{'status': 'active', 'event': '...', 'headline': '...',
      'description': '...', 'instruction': '...', 'onset': '...',
      'expires': '...', 'urgency': '...', 'certainty': '...',
      'severity': '...', 'event_codes': [...], 'parameters': [...],
      'areas': [...]}]

Dies sind ausgewählte Felder der CAP-Meldung, nicht das vollständige CAP-XML.
Die Warnungen werden anhand der DWD-Polygone einschließlich ausgeschlossener
Flächen dem Standort zugeordnet. Nur für Warnungen ohne Polygon werden
``WARNCELLID``-Kennungen mit den DWD-Warngebieten für Binnenseen und Küsten
abgeglichen. Die Grenzen werden bei Bedarf vom DWD-GeoServer geladen und
einen Tag zwischengespeichert; der Standort wird beim Herunterladen nicht
übermittelt und die Zuordnung erfolgt lokal. Warnungen ohne Polygon und ohne
bekannte Warngebietsgrenze können nicht vollständig zugeordnet werden.
Höhenbeschränkungen werden nicht ausgewertet und stehen gegebenenfalls im
Warntext. Nicht unterstützte Warnungstypen und nicht zuordenbare aktive oder
bevorstehende Warnungen werden protokolliert.
Die Standortauswahl ist eine gefilterte Darstellung und kann unvollständig
oder verzögert sein. Die offiziellen Warnungen sind unter
https://www.wettergefahren.de/warnungen/warnsituation.html abrufbar.

Beispiel: Warnungen per E-Mail
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Das folgende Beispiel verschickt bei einer Änderung von
``weather.warnings.details`` eine E-Mail mit allen dann zugeordneten aktiven
und bevorstehenden Warnungen. Voraussetzung sind das oben gezeigte
``warnings``-Struct und ein konfiguriertes ``mailsend``-Plugin mit dem
Abschnittsnamen ``mail`` in ``etc/plugin.yaml``. SMTP-Zugangsdaten werden
in dessen Konfiguration hinterlegt, nicht in der Logik.

In ``etc/logic.yaml``:

.. code-block:: yaml

    dwd_warnungen_mail:
        filename: dwd_warnungen_mail.py
        watch_item: weather.warnings.details

Im konfigurierten Logikverzeichnis, normalerweise ``etc/logics/``, die Datei
``dwd_warnungen_mail.py`` anlegen und die Empfängeradresse anpassen:

.. code-block:: python

    from datetime import datetime

    def lokale_zeit(wert):
        if not wert:
            return 'unbekannt'
        return datetime.fromisoformat(wert).astimezone(shtime.tzinfo()).strftime('%d.%m.%Y %H:%M %Z')

    if trigger['by'] == 'Item' and trigger['value']:
        texte = []
        for warnung in trigger['value']:
            status = {'active': 'aktiv', 'upcoming': 'bevorstehend'}[warnung['status']]
            texte.append(
                f"{warnung.get('headline') or warnung.get('event') or 'Wetterwarnung'} ({status})\n"
                f"Beginn: {lokale_zeit(warnung.get('onset') or warnung.get('effective'))}\n"
                f"Ende: {lokale_zeit(warnung.get('expires'))}\n\n"
                f"{warnung.get('description') or '-'}\n\n"
                f"Verhalten: {warnung.get('instruction') or '-'}"
            )
        sh.plugins.mail.send(
            'empfaenger@example.org',
            'DWD-Wetterwarnungen',
            '\n\n---\n\n'.join(texte),
        )

Itempfad und Plugin-Abschnittsname müssen gegebenenfalls angepasst werden.
Eine unveränderte Liste löst normalerweise keine erneute E-Mail aus. Ändert
sich die Liste oder der Status einer Warnung, enthält die nächste E-Mail
erneut alle Warnungen; auch nach einem Neustart kann sie erneut versendet
werden. Eine leere Liste erzeugt keine Entwarnungs-E-Mail. Bei einem Fehler
protokolliert ``mailsend`` den Versandfehler; das Beispiel versucht den
Versand nicht erneut und bestätigt keine Zustellung.

Die E-Mail ist kein offizieller Warnkanal: Die Standortauswahl und der
zeitgesteuerte Abruf können unvollständig oder verzögert sein; auch die
Zustellung per E-Mail ist nicht garantiert. Offizielle Warnkanäle bleiben
maßgeblich.

Vorhersagen und Beobachtungen
----------------------------

Für jedes Produkt wird die nächstgelegene Station aus dem deutschen
Stationsverzeichnis gewählt, die im jeweiligen Produktverzeichnis vorhanden
ist. Daher können sich Vorhersage- und Beobachtungsstation unterscheiden.
Standorte außerhalb Deutschlands erhalten ebenfalls Daten der nächstgelegenen
verfügbaren Station aus diesem deutschen Verzeichnis; eine internationale
Stationssuche erfolgt nicht.

Vorhersage
~~~~~~~~~~

Die Vorhersage enthält alle vom DWD gelieferten Zeitschritte und Elemente::

    {'station': {'id': '...', 'name': '...', 'latitude': 52.0, 'longitude': 13.0},
     'issued_at': '...', 'times': ['...', '...'],
     'elements': {'TTT': {'unit': 'K', 'description': '...',
                          'values': [280.0, None]}}}

Die Indizes in ``values`` entsprechen denen in ``times``. Beschreibungen
mit einem Zeitraum wie ``last 24 hours`` beziehen sich auf das Intervall
vor dem jeweiligen Vorhersagezeitpunkt, nicht notwendigerweise auf die
vergangenen 24 Stunden ab jetzt. Ein solches Intervall kann teilweise vor
dem Ausgabezeitpunkt der Vorhersage liegen. Die Werte stammen aus dem
MOSMIX-Vorhersageprodukt und sind keine Stationsbeobachtungen.

Das Struct ``forecast`` legt unter ``weather.dwd_forecast.current`` für
folgende punktbezogene Vorhersageelemente numerische Items an. Die Tabelle
zeigt den Itemnamen und das zugehörige DWD-Element:

.. list-table::
   :header-rows: 1

   * - Itemname
     - DWD
     - Bedeutung
   * - ``reduced_pressure``
     - ``PPPP``
     - Reduzierter Luftdruck
   * - ``surface_pressure_absolute_error``
     - ``E_PPP``
     - Absoluter Fehler des Luftdrucks
   * - ``sea_level_pressure_icao``
     - ``QNH``
     - Auf Meereshöhe reduzierter Luftdruck nach ICAO-Standardatmosphäre
   * - ``temperature_2m``
     - ``TTT``
     - Temperatur in 2 m Höhe
   * - ``temperature_2m_absolute_error``
     - ``E_TTT``
     - Absoluter Fehler der Temperatur in 2 m Höhe
   * - ``dew_point_2m``
     - ``Td``
     - Taupunkt in 2 m Höhe
   * - ``dew_point_2m_absolute_error``
     - ``E_Td``
     - Absoluter Fehler des Taupunkts in 2 m Höhe
   * - ``temperature_5cm``
     - ``T5cm``
     - Temperatur in 5 cm Höhe
   * - ``wind_direction``
     - ``DD``
     - Windrichtung
   * - ``wind_direction_absolute_error``
     - ``E_DD``
     - Absoluter Fehler der Windrichtung
   * - ``wind_speed``
     - ``FF``
     - Windgeschwindigkeit
   * - ``wind_speed_absolute_error``
     - ``E_FF``
     - Absoluter Fehler der Windgeschwindigkeit in 10 m Höhe
   * - ``cloud_cover``
     - ``N``
     - Gesamtbewölkung
   * - ``cloud_cover_effective``
     - ``Neff``
     - Effektive Bewölkung
   * - ``cloud_cover_low_mid``
     - ``Nlm``
     - Tiefe und mittlere Bewölkung unter 7000 m
   * - ``cloud_cover_high``
     - ``Nh``
     - Hohe Bewölkung über 7 km
   * - ``cloud_cover_mid``
     - ``Nm``
     - Mittlere Bewölkung zwischen 2 und 7 km
   * - ``cloud_cover_low``
     - ``Nl``
     - Tiefe Bewölkung unter 2 km
   * - ``cloud_cover_below_500ft``
     - ``N05``
     - Bewölkung unter 500 Fuß
   * - ``convective_cloud_base``
     - ``H_BsC``
     - Untergrenze konvektiver Wolken
   * - ``visibility``
     - ``VV``
     - Sichtweite
   * - ``visibility_below_1000m_probability``
     - ``VV10``
     - Wahrscheinlichkeit für Sichtweite unter 1000 m
   * - ``significant_weather``
     - ``ww``
     - Signifikantes Wetter
   * - ``snow_depth``
     - ``SnCv``
     - Schneehöhe

Eigene Itemzuordnungen über ``dwd_forecast`` verwenden die DWD-Codes.
Die Structs legen keine ``unit``-Unteritems an. Bei Bedarf können Einheiten
als eigene Textitems mit ``dwd_forecast@dwd: TTT.unit`` oder
``dwd_observation@dwd: temperature.unit`` zugeordnet werden.

``significant_weather`` (``ww``) enthält einen Wettercode, keine Messgröße.
Die `WMO-Wetterschlüsseltabelle <https://codes.wmo.int/bufr4/codeflag/0-20-003>`_
beschreibt die Codes; beispielsweise steht ``61`` für leichten, anhaltenden
Regen ohne Gefrieren. Der Wert ist eine Vorhersage, keine Beobachtung.
Das zugehörige Textitem ``significant_weather.str`` beschreibt die Codes
``0`` bis ``99`` in der Sprache von ``warning_language``; einzeln kann es mit
``dwd_forecast@dwd: ww.text`` zugeordnet werden. Fehlt der Code, ist der Text
leer. Unbekannte oder nicht ganzzahlige Codes werden mit ihrem Wert als
unbekannt angezeigt und protokolliert. Der Text wird beim Vorhersageabruf
zusammen mit dem numerischen Item aktualisiert und bei einem Abruffehler
beibehalten.

Die Auswahl basiert auf den DWD-Elementdefinitionen; neue Elemente müssen
gegebenenfalls ergänzt werden. Zeitraumbasierte Werte wie
Niederschlagssummen, Böenspitzen oder ``Rd10`` bleiben im vollständigen
Vorhersage-Dict und in der Tabelle verfügbar, erhalten aber keine eigenen
Items. In der Vorhersagetabelle markiert ``Item`` die tatsächlich
zugeordneten Vorhersageelemente.

Bei jedem erfolgreichen Vorhersageabruf wird der erste Vorhersagezeitpunkt
ab dem Abrufzeitpunkt gewählt. ``weather.dwd_forecast.current.valid_at``
enthält diesen Zeitpunkt als ISO-8601-String in UTC. Alle einzelnen Werte
beziehen sich auf ihn, unabhängig von der Zeitauswahl im Webinterface.
Sie werden erst beim nächsten Vorhersageabruf neu ausgewählt. Fehlt für ein
Element an diesem Zeitpunkt ein Wert, ist sein numerisches Item ``0`` und
das untergeordnete Item ``available`` gleich ``false``; ein tatsächlicher
Wert ``0`` hat dagegen ``available: true``. Die Originaleinheiten des DWD,
etwa Kelvin für ``TTT``, stehen im Vorhersage-Dict und in der Itemübersicht
des Webinterfaces. Liegt kein zukünftiger Zeitpunkt vor, ist ``valid_at``
leer und alle Elemente sind nicht verfügbar. Bei einem
Abruffehler bleiben die bisherigen Werte und ihr Zeitpunkt erhalten und
können veraltet sein.

Beobachtungen
~~~~~~~~~~~~~

Der Beobachtungsdatensatz enthält die jüngste veröffentlichte Zeile der
gewählten Station, beispielsweise::

    {'station': {'id': '...', 'name': '...', 'latitude': 52.0, 'longitude': 13.0},
     'observed_at': '...',
     'values': {'dry_bulb_temperature_at_2_meter_above_ground':
                    {'unit': 'Grad C', 'value': None}},
     'latest_values': {'dry_bulb_temperature_at_2_meter_above_ground':
                           {'unit': 'Grad C', 'description': '...',
                            'value': 6.7, 'observed_at': '...'}}}

Elementnamen und Einheiten stammen vom DWD. Fehlende Messwerte sind ``None``.
``values`` enthält ausschließlich die neueste Beobachtungszeile.
``latest_values`` enthält für jedes Feld den letzten verfügbaren Wert aus
den vom DWD gelieferten Zeilen und dessen eigenen Zeitpunkt; ist kein Wert
vorhanden, sind Wert und Zeitpunkt ``None``. Da verschiedene Messwerte zu
verschiedenen Zeiten veröffentlicht werden, können diese Zeitpunkte älter
als ``observed_at`` sein. Nach einer erfolgreichen Abfrage ersetzt der neue
Datensatz den bisherigen Itemwert. Bei einem Abruf- oder Verarbeitungsfehler
bleibt der bisherige Itemwert erhalten.
Zeitstempel und Stationsangaben sollten vor der Verwendung geprüft werden:
Eine Station kann alte Daten liefern, auch wenn der Download erfolgreich war.
Das Plugin liefert keine numerischen Radarwerte.

Das Struct ``observations`` stellt außerdem diese einzelnen numerischen Items
unterhalb von ``weather.dwd_observations`` bereit:

.. list-table::
   :header-rows: 1

   * - Item
     - Messwert
   * - ``temperature``
     - Lufttemperatur in 2 m Höhe
   * - ``dew_point``
     - Taupunkttemperatur in 2 m Höhe
   * - ``humidity``
     - Relative Luftfeuchtigkeit
   * - ``pressure``
     - Auf Meereshöhe reduzierter Luftdruck
   * - ``wind_speed``
     - Mittlere Windgeschwindigkeit der letzten 10 Minuten
   * - ``wind_direction``
     - Mittlere Windrichtung der letzten 10 Minuten
   * - ``wind_gust``
     - Maximale Windgeschwindigkeit der letzten Stunde
   * - ``precipitation``
     - Niederschlagsmenge der letzten Stunde
   * - ``cloud_cover``
     - Gesamtbewölkung
   * - ``visibility``
     - Horizontale Sichtweite
   * - ``total_snow_depth``
     - Gesamte Schneehöhe
   * - ``present_weather``
     - Aktuelles Wetter als DWD-Beobachtungscode

Jedes dieser Items enthält den letzten verfügbaren Wert aus ``latest_values``
in der vom DWD gelieferten Einheit. Die untergeordneten Items ``available``
(bool) und ``observed_at`` (Zeitpunkt als ISO-8601-String in UTC) gehören
jeweils zu diesem Wert. Die Einheit steht im Beobachtungs-Dict und in der
Itemübersicht des Webinterfaces. Beispielsweise stehen
Temperatur und zugehöriger Zeitpunkt in ``weather.dwd_observations.temperature``
und ``weather.dwd_observations.temperature.observed_at``.
Das Webinterface stellt die DWD-Einheit ``Grad C`` als ``°C`` dar;
in den gespeicherten Rohdaten und separat konfigurierten Einheiten-Items
bleibt sie unverändert.

Liegt für ein Feld kein Wert vor, ist ``available`` gleich ``false``, der
Zahlenwert ``0`` und ``observed_at`` leer. Die Einheit im Dict bleibt
verfügbar, wenn der DWD das Feld mit Einheit, aber ohne Messwert liefert;
fehlt das Feld vollständig, ist sie leer. Ein gemessener Wert von ``0`` ist dagegen
an ``available: true`` erkennbar. ``available`` bestätigt nur, dass im
abgerufenen Datensatz ein Wert vorhanden ist, nicht dessen Aktualität.
Bei einem Abruffehler bleiben auch diese Items unverändert; Zeitstempel
deshalb vor der Nutzung prüfen.

``present_weather`` enthält den numerischen Beobachtungscode;
``present_weather.str`` beschreibt die DWD-Codes ``1`` bis ``31`` in der
mit ``warning_language`` gewählten Sprache.
Das Textitem kann auch einzeln mit
``dwd_observation@dwd: present_weather.text`` konfiguriert werden. Fehlt der
Wert, ist der Text leer; unbekannte oder nicht ganzzahlige Codes werden
protokolliert und als unbekannt mit ihrem Wert angezeigt. Bei einem
Abruffehler bleiben die bisherigen Werte erhalten. Der Messzeitpunkt steht
in ``present_weather.observed_at``. Die Sprache wird bei der Initialisierung
der Plugin-Instanz festgelegt.

Code-Tabellen
~~~~~~~~~~~~~

Die DWD-Einheit ``CODE_TABLE`` im Beobachtungs-Dict kennzeichnet einen
kodierten Wert und keine physikalische Einheit. Die Tabellen hängen vom
jeweiligen Feld ab: Für ``present_weather`` gilt die
`DWD-Zuordnung für das aktuelle Wetter <https://www.dwd.de/DE/leistungen/opendata/help/schluessel_datenformate/csv/poi_present_weather_zuordnung_pdf.pdf?__blob=publicationFile&v=5>`_;
für ``past_weather_1`` und ``past_weather_2`` gelten die
WMO-Tabellen `0 20 004 <https://codes.wmo.int/bufr4/codeflag/0-20-004>`_
und `0 20 005 <https://codes.wmo.int/bufr4/codeflag/0-20-005>`_.
Diese Beobachtungscodes dürfen nicht mit dem Vorhersageelement ``ww``
gleichgesetzt werden. Im Reiter ``Beobachtungen`` öffnet ein Klick auf
``CODE_TABLE`` eine Tabelle mit der jeweiligen Zuordnung und einem Link zur
offiziellen Quelle. Der aktuelle Code wird hervorgehoben. Die Tabelle lässt
sich mit ``Schließen`` oder durch einen Klick außerhalb schließen. Für
unbekannte Felder wird angegeben, dass keine Zuordnung bekannt ist; die
Originaldaten bleiben unverändert.

Webinterface und Fehler
----------------------

Das Webinterface ist auf Deutsch, Englisch und Französisch verfügbar. Es
zeigt Warnungs-, Vorhersage- und Beobachtungszeiten formatiert in der
SmartHomeNG-Zeitzone mit deren Namen und UTC-Abweichung, auch in der
aufklappbaren JSON-Ansicht. Die gespeicherten Itemwerte und die separat
aufklappbaren JSON-Rohdaten bleiben unverändert. Daneben zeigt es die zuletzt
erfolgreich geladenen Stationsdaten und die zugeordneten Items. Neben dem
Standort stehen die bei den letzten erfolgreichen Abfragen ausgewählten
Vorhersage- und Beobachtungsstationen sowie die konfigurierten Abfrageintervalle
in Sekunden; vor der ersten erfolgreichen Abfrage fehlen die Stationsangaben.
Warnungstypen werden mit Symbolen dargestellt; aktive und bevorstehende
Warnungen sind zusätzlich beschriftet und farblich unterschieden. Der Status
entspricht dem Zeitpunkt des Seitenaufrufs; zum Aktualisieren muss die Seite
neu geladen werden.
Unter ``Vorhersage`` lassen sich alle gelieferten Zeitpunkte und Messwerte
auswählen und durchsuchen. Bekannte Elementbeschreibungen werden auf Deutsch
und Französisch übersetzt; unbekannte bleiben im Original. In beiden Tabellen
markiert ``Item`` ein tatsächlich zugeordnetes Wert-Item, unabhängig davon,
ob es über ein Struct oder einzeln konfiguriert wurde. Ein allein zugeordnetes
Dict-, Zeitstempel- oder Verfügbarkeits-Item bewirkt keine Markierung.
``Beobachtungen`` zeigt die letzten verfügbaren Messwerte mit ihrem jeweiligen
Zeitpunkt; ``Items`` gruppiert die dieser Plugin-Instanz zugeordneten Items
nach Warnungen, Beobachtungen, Vorhersage und Bildlinks sowie in aufklappbaren
Wetterkategorien und zeigt den Inhalt der allgemeinen und kategorisierten
Warnungslisten ``details`` sowie von ``forecast`` und ``observations`` an. Verschachtelte Objekte
und Listen lassen sich einzeln aufklappen; zusätzlich stehen die Rohdaten
als JSON bereit. Bildlinks werden als Itemwerte angezeigt; das Webinterface
lädt keine Wetterbilder. Die verlinkten Bilder können unabhängig von der
Plugin-Abfrage nicht verfügbar oder veraltet sein.
Beim Laden der Seite werden Warnungen erneut abgefragt; Vorhersage und
Beobachtungen stammen aus den jeweiligen Item-Abfragen.

Bei Verbindungsfehlern oder ungültigen Daten bleiben die bisherigen Itemwerte
erhalten und können veraltet sein. Ein mehr als eine Stunde altes Warnarchiv
wird als Fehler behandelt. Das gilt auch, wenn benötigte Warngebietsgrenzen
nicht geladen werden können. Fehlende Warnungen nach einem Fehler bedeuten
keine Entwarnung; das Plugin ersetzt keine offiziellen Warnkanäle.
Ist der DWD nicht erreichbar (Verbindungsfehler oder Zeitüberschreitung),
protokollieren die regelmäßigen Abfragen dies einmal als Fehler ohne Traceback
und versuchen es im nächsten Zyklus erneut.
``sh.plugins.dwd.get_warnings()`` beziehungsweise ``get_warning_details()``
führen jeweils eine eigene Warnungsabfrage durch und melden Fehler an den
Aufrufer.

Datenquellen und Nutzungsbedingungen
-----------------------------------

Warnungen, Vorhersagen und Beobachtungen stammen vom frei zugänglichen
Open-Data-Server des Deutschen Wetterdienstes. Die Bildlinks verweisen
dagegen auf seine öffentliche Wetterwebsite; das Plugin enthält keine Kopien
dieser Bilder. Beim Öffnen der Links wird die IP-Adresse des aufrufenden
Geräts an den DWD übermittelt.
Die Warngebietsgrenzen für Binnenseen und Küsten stammen vom DWD-GeoServer:
© GeoBasis-DE / BKG 2021 (Daten modifiziert).

Der DWD erlaubt die Weiterverwendung frei zugänglicher Geodaten mit
Quellenvermerk. Dazu zählt er auch Wetter- und Klimainformationen mit
Ortsbezug auf seinen öffentlichen Webseiten. Für andere Inhalte seiner
Webseiten gelten gesonderte Einschränkungen. Satellitenbilder enthalten
Daten von EUMETSAT; der DWD erklärt, für die Verwendung von Informationen
Dritter in seinen eigenen Leistungen über die erforderlichen Rechte zu
verfügen.
Wer die verlinkten Bilder selbst anzeigt oder weiterverwendet, muss die
geltenden Nutzungsbedingungen und Quellenvermerke beachten; bei den
Satellitenbildern ist auch ``EUMETSAT / DWD`` als Quelle angegeben.

Für die Weiterverwendung gelten die
`DWD-Nutzungsbedingungen <https://www.wettergefahren.de/copyright.html>`_
und die `Vorgaben für Quellenvermerke
<https://www.wettergefahren.de/vorlagen_quellenangabe.html>`_.
