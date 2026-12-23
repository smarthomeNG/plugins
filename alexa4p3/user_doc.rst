
.. index:: Plugins; alexa4p3 (Amazon Echo/Alexa Unterstützung)
.. index:: Alexa; alexa4p3 Plugin

========
alexa4p3
========

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left


Plugin zur Ansteuerung von SmartHomeNG via Amazon Echo bzw. Alexa


Konfiguration
=============

Die Informationen zur Konfiguration des Plugins sind unter :doc:`/plugins_doc/config/alexa4p3` beschrieben.

Es muss ein funktionierender Skill in der Amazon Developer Konsole / AWS Lambda erstellt werden.

Hier ist eine ausführliche Dokumentation als PDF :download:`Alexa_V3_plugin </plugins/alexa4p3/assets/Alexa_V3_plugin.pdf>`


.. important::

   Das Alexa-Plugin kann nicht mit **SmartHomeNG-Versionen vor v1.5.2** genutzt werden.
   Es wird dann nicht geladen.


Unbekannte Alexa-Geräte
-----------------------

Meldet das Plugin ``unknown endpoint``, fordert Alexa ein Gerät an, dessen ``endpointId``
nicht in der Geräteliste des Plugins vorhanden ist. Vergleiche die ID mit der Spalte
``Device-ID`` im Web-Interface und mit dem Item-Attribut ``alexa_device``. Ohne explizites
``alexa_device`` erzeugt das Plugin die ID aus dem Gerätenamen.

Prüfe beim Start die Meldungen zu ungültigen Geräten oder ``alexa_actions``. Ist das Gerät
nicht mehr konfiguriert, lösche den veralteten Eintrag in der Alexa-App und starte bei Bedarf
die Gerätesuche erneut. Das Plugin beantwortet solche Anfragen mit
``Alexa.ErrorResponse`` und ``NO_SUCH_ENDPOINT``; es legt keine Ersatzgeräte an.


Alexa-Interfaces
================

Neben den einfachen Schalt- und Dimmfunktionen unterstützt das Plugin eine Reihe weiterer
Alexa-Interfaces. Die zugehörigen Item-Attribute sind unter :doc:`/plugins_doc/config/alexa4p3`
beschrieben; im Folgenden wird beschrieben, wie die Interfaces zusammenspielen.

ThermostatController
---------------------

Mit ``alexa_thermo_config`` wird angegeben, welcher Zahlenwert welchem Alexa-Thermostatmodus
(AUTO/HEAT/COOL/ECO/OFF) entspricht, z.B. passend zu den Werten von KNX DPT 20
(0 = Auto, 1 = Comfort, 2 = Standby, 3 = Economy, 4 = Building Protection). Das Thermostat-Item
selbst erhält ``alexa_icon: THERMOSTAT``. Für die Ist-Temperatur wird ein separates Item mit
``alexa_icon: TEMPERATURE_SENSOR`` und ``alexa_actions: ReportTemperature`` angelegt - der
Temperatursensor liefert nur den Wert, der Thermostat-Controller regelt Soll-Temperatur und Modus.

ColorController
-----------------

``alexa_color_value_type`` legt fest, ob Alexa Farben als RGB-Liste (``[120, 40, 65]``) oder als
HSB-Liste (``[350.5, 0.7138, 0.6524]``) an das Item übergibt. Die Helligkeit bleibt bei einem
Farbwechsel unverändert - bei HSB-Werten wird der bisherige Helligkeitswert dazu intern gepuffert.
Für eine per Sprachbefehl änderbare Helligkeit zusätzlich einen BrightnessController einrichten.

RangeController und PercentageController
-------------------------------------------

Beide eignen sich für stufenlose Aktoren wie Rollläden. Wird beim RangeController zusätzlich
``alexa_icon: EXTERIOR_BLIND`` oder ``alexa_icon: INTERIOR_BLIND`` gesetzt, aktiviert das Plugin
automatisch erweiterte Sprachausdrücke wie "öffnen/schließen" bzw. "hoch/runter". Der Wert von
``alexa_range_delta`` bestimmt dabei, um wie viel Prozent sich die Position pro "hoch"/"runter"-Befehl
ändert (bei 100 fährt der Rollladen bei diesen Befehlen komplett auf/zu). RangeController und
PercentageController können am selben Item kombiniert werden.

Weitere Steuerungs-Controller
-----------------------------

Die folgenden Alexa-Payload-V3-Actions können über ``alexa_actions`` an Items gebunden werden:

* ``SetVolume`` und ``AdjustVolume`` sowie ``SetMute`` für ``Alexa.Speaker``.
* ``ChangeChannel`` und ``SkipChannels`` für ``Alexa.ChannelController``.
* ``SelectInput`` für ``Alexa.InputController``.
* ``SetMode`` und ``AdjustMode`` für ``Alexa.ModeController``.
* ``TurnToggleOn`` und ``TurnToggleOff`` für ``Alexa.ToggleController``.
* ``ReportMotionState`` zur Meldung eines Bewegungsmelders.
* ``ReportBatteryLevel`` zur Abfrage eines Batterieladestands von 0 bis 100 Prozent.
* ``ReportPower`` zur Abfrage einer Leistung in Watt.

``ReportBatteryLevel`` meldet den Wert als schreibgeschützten ``Alexa.RangeController`` mit dem
Namen „Ladestand“ (``de-DE``, ``en-US`` und ``en-GB``). Ein Zahlenwert außerhalb von 0 bis 100
oder ein Item, das seit dem Start noch nicht aktualisiert wurde, wird nicht als Ladestand gemeldet.
Die Abfrage meldet den letzten Itemwert; die Aktualität hängt von der Datenquelle ab.

.. code:: yaml

    battery_level:
        type: num
        alexa_name: Solarbatterie
        alexa_description: Ladestand der Solarbatterie
        alexa_icon: OTHER
        alexa_actions: ReportBatteryLevel
        alexa_retrievable: true

Das Item muss den Ladezustand als Prozentwert liefern. Ein möglicher Sprachbefehl ist
„Alexa, wie hoch ist der Ladestand von Solarbatterie?“; die Erkennung hängt von Alexa ab.

``ReportPower`` meldet einen Zahlenwert als schreibgeschützten ``Alexa.RangeController`` mit dem
Namen „Leistung in Watt“. Die Unter- und Obergrenze müssen zur Anlage passen und Vielfache der
positiven Schrittweite ``alexa_power_precision`` sein. Die Schrittweite ist optional; ohne Angabe
beträgt sie 0,01 Watt. Der Messwert wird auf die nächste Stufe gerundet:

.. code:: yaml

    solar_power:
        type: num
        alexa_name: Solaranlage
        alexa_description: Aktuelle Solarleistung
        alexa_icon: OTHER
        alexa_actions: ReportPower
        alexa_retrievable: true
        alexa_power_min: -100
        alexa_power_max: 30000
        alexa_power_precision: 0.01
        alexa_power_invert: false

Mit ``alexa_power_invert: true`` wird für Alexa das Vorzeichen umgekehrt, ohne den Itemwert zu
ändern. Die Unter- und Obergrenze beziehen sich auf den umgekehrten Wert.

Vor der ersten Aktualisierung oder außerhalb der Grenzen ist der Wert nicht verfügbar. Die Abfrage
meldet den letzten Itemwert; die Aktualität hängt von der Datenquelle ab. Alexa unterstützt für
``RangeController`` keine Einheit Watt: Der Wert wird ohne Einheit übertragen. Ob Alexa „Watt“
aus dem Namen ausspricht und die Frage „Alexa, wie hoch ist die Leistung in Watt von Solaranlage?“
erkennt, hängt von Alexa ab.

Mit „Gerät“ ist hier das Alexa-Gerät (Endpoint) gemeint, nicht das physische Gerät. Items mit
derselben ``alexa_device``-ID gehören zum selben Alexa-Gerät. Ohne ``alexa_device`` erzeugt das
Plugin die ID aus ``alexa_name`` (oder, falls nicht angegeben, aus ``name``); gleiche oder ähnlich
geschriebene Namen können dabei dieselbe ID ergeben.

Pro Alexa-Gerät darf je Mess-Action nur ein Item konfiguriert sein: Zum Beispiel können
``ReportBatteryLevel`` und ``ReportPower`` zusammen auf einem Gerät liegen, aber nicht zwei
``ReportPower``-Items. Sollen zwei Leistungswerte abgefragt werden, benötigen sie unterschiedliche
Alexa-Geräte, etwa „Solaranlage“ und „Netzbilanz“. Bei mehrfach zugeordneten Items oder ungültigen
Leistungsgrenzen wird die betreffende Messung nicht bekanntgegeben oder gemeldet; andere gültige
Geräteeigenschaften bleiben verfügbar.

Falls die Geräte-ID (``alexa_device``) mit der internen Mess-Instanz ``Battery.Charge`` oder
``Power.Measurement`` übereinstimmt und das Gerät auch einen steuerbaren RangeController besitzt,
verhindert das Plugin eine Überschneidung automatisch. Ändert sich dadurch die Mess-Instanz eines
bestehenden Geräts, muss es in Alexa erneut gesucht werden.

Für Lautstärke und andere Prozentwerte kann ``alexa_item_range`` den Zahlenbereich des Items
festlegen. Bei Mute und Toggle legen ``alexa_item_turn_on`` und ``alexa_item_turn_off`` die
Itemwerte für die Zustände fest. Für ``SelectInput`` muss ``alexa_inputs`` die unterstützten
Alexa-Eingangsbezeichnungen enthalten, zum Beispiel ``['HDMI 1', 'HDMI 2']``. Channel- und
Input-Werte werden direkt an das Item geschrieben; ``SkipChannels`` setzt numerische Sender voraus.
Mehrere ``SelectInput``-Items eines Geräts müssen identische ``alexa_inputs``-Listen in gleicher
Reihenfolge haben; andernfalls wird ``Alexa.InputController`` für das Gerät nicht bekanntgegeben.
Für ``ChangeChannel`` werden Sendernummer und Rufzeichen unterstützt, nicht jedoch ausschließlich
übermittelte Affiliate-Rufzeichen. Bei der Statusabfrage werden numerische Itemwerte als Sendernummer
und andere Werte als Rufzeichen gemeldet.

Mode und Toggle benötigen grundsätzlich ein Konfigurations-Dictionary mit ``instance`` und
``capabilityResources``. Bei Mode kommt ``configuration`` mit ``ordered`` und mindestens zwei
``supportedModes`` hinzu. Die Itemwerte entsprechen den ``value``-Feldern der Modi.
Das Dictionary wird als mehrzeiliger String mit Python-Literalen angegeben, damit SmartHomeNG es
als Item-Attribut und nicht als untergeordnete Items einliest. Für Boolesche Werte darin
``True`` und ``False`` verwenden.

Für Garagentore kann statt des Mode-Dictionarys das Preset ``garage_door`` verwendet werden:

.. code:: yaml

    garage_position:
        type: str
        initial_value: Position.Unknown
        alexa_name: Garage
        alexa_icon: GARAGE_DOOR
        alexa_actions: SetMode
        alexa_mode_preset: garage_door
        alexa_retrievable: true

Das Preset verwendet ``GarageDoor.Position`` sowie die Itemwerte ``Position.Up``, ``Position.Down``
und ``Position.Unknown``. Der unbekannte Zustand hat Bezeichnungen für ``de-DE``, ``en-US`` und
``en-GB``. Das Item muss mit den eigenen Befehlen und der Positionsrückmeldung verbunden werden.
Eine explizite ``alexa_mode_config`` hat Vorrang vor dem Preset. Für andere Modi, Instanzen oder
Sprachen kann weiterhin eine eigene Konfiguration angegeben werden.

Beispiel für eine eigene Konfiguration zum Öffnen und Schließen eines Garagentors:

.. code:: yaml

    garage_position:
        type: str
        initial_value: Position.Down
        alexa_name: Garage
        alexa_icon: GARAGE_DOOR
        alexa_actions: SetMode
        alexa_retrievable: true
        alexa_mode_config: |-
            {
              'instance': 'GarageDoor.Position',
              'capabilityResources': {'friendlyNames': [
                {'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Mode'}}
              ]},
              'configuration': {
                'ordered': False,
                'supportedModes': [
                  {'value': 'Position.Up', 'modeResources': {'friendlyNames': [
                    {'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Open'}}
                  ]}},
                  {'value': 'Position.Down', 'modeResources': {'friendlyNames': [
                    {'@type': 'asset', 'value': {'assetId': 'Alexa.Value.Close'}}
                  ]}}
                ]
              },
              'semantics': {
                'actionMappings': [
                  {'@type': 'ActionsToDirective',
                   'actions': ['Alexa.Actions.Open', 'Alexa.Actions.Raise'],
                   'directive': {'name': 'SetMode', 'payload': {'mode': 'Position.Up'}}},
                  {'@type': 'ActionsToDirective',
                   'actions': ['Alexa.Actions.Close', 'Alexa.Actions.Lower'],
                   'directive': {'name': 'SetMode', 'payload': {'mode': 'Position.Down'}}}
                ],
                'stateMappings': [
                  {'@type': 'StatesToValue', 'states': ['Alexa.States.Open'], 'value': 'Position.Up'},
                  {'@type': 'StatesToValue', 'states': ['Alexa.States.Closed'], 'value': 'Position.Down'}
                ]
              }
            }

Für Garagentore verlangt Amazon die Kategorie ``GARAGE_DOOR`` und ``ModeController``; Alexa
fragt laut Amazon vor dem Öffnen nach einer Bestätigung. Das Item muss mit dem Aktor verbunden
werden. Ein geschriebener Itemwert bestätigt nicht, dass die Bewegung ausgeführt wurde; die
Sicherheitsfunktionen des Torantriebs und die tatsächliche Positionsrückmeldung bleiben erforderlich.
Diese neuen Interfaces melden Änderungen nicht proaktiv an Alexa; ``ReportMotionState`` ermöglicht
lediglich die Statusabfrage.

Beispiel für einen Toggle:

.. code:: yaml

    oscillate:
        type: bool
        alexa_name: Ventilator
        alexa_icon: FAN
        alexa_actions: TurnToggleOn TurnToggleOff
        alexa_toggle_config: |-
            {
              'instance': 'Fan.Oscillate',
              'capabilityResources': {'friendlyNames': [
                {'@type': 'asset', 'value': {'assetId': 'Alexa.Setting.Oscillate'}}
              ]}
            }

PlaybackController für "Stopp"
---------------------------------

Der PlaybackController wird zweckentfremdet, um fahrende Rollläden per "Alexa, stoppe den Rollladen
Büro" anzuhalten (Action ``Stop``). Das funktioniert nur, wenn beim Rollladen **kein** TurnOn/TurnOff
definiert ist, sondern ausschließlich ``AdjustPercentage``/``SetPercentage``. Das Stop-Item sollte
``enforce_updates: true`` gesetzt haben und sich idealerweise per ``autotimer`` selbst zurücksetzen.

LockController
---------------

Bei "Unlock" wird ein "ON" (1) auf das Item geschrieben, bei "Lock" ebenfalls ein "ON" (1) - jeweils
auf unterschiedliche Items/Gruppenadressen. Ohne konfiguriertes ``ReportLockState`` meldet das Plugin
standardmäßig den Zustand "Locked" zurück; nach einem Befehl wird immer der ausgeführte Befehl
gemeldet (Locked/Unlocked). Amazon verlangt für die Sprachsteuerung von Schlössern zusätzlich einen
in der Alexa-App hinterlegten 4-stelligen PIN, der bei jedem Öffnen abgefragt wird - das lässt sich
nicht umgehen.

CameraStreamController
------------------------

Kameras müssen den Anforderungen von Amazon entsprechen (TLSv1.2, erreichbar über Port 443). Für
Kameras im lokalen Netzwerk, die diese Anforderungen nicht direkt erfüllen, wird ein separater
Proxy benötigt (``AlexaCamProxy4P3``); die zugehörigen Zugangsdaten werden über ``alexa_proxy_credentials``
konfiguriert. Auf Seite 4 des Web-Interfaces lässt sich der passende YAML-Eintrag für eine Kamera
interaktiv erzeugen, siehe unten.


Beispiel-Konfigurationen
==========================

Ein (fast) perfekter Rollladen
--------------------------------

Mit RangeController (inkl. der automatischen erweiterten Ausdrücke für Rollläden) und dem
zweckentfremdeten PlaybackController für "Stopp" lässt sich ein Rollladen wie folgt per Sprache
steuern: hoch/runter, öffnen/schließen, auf einen Prozentwert fahren, sowie stoppen.

.. code:: yaml

    Rolladen:
        alexa_name: Rollladen Büro
        alexa_device: rolladen_buero
        alexa_description: Rollladen Büro
        alexa_icon: EXTERIOR_BLIND
        alexa_proactivelyReported: 'False'
        alexa_retrievable: 'True'

        move:
            type: num
            visu_acl: rw
            knx_dpt: 1
            knx_send: 3/2/23
            enforce_updates: 'true'

        stop:
            type: num
            visu_acl: rw
            enforce_updates: 'true'
            knx_dpt: 1
            knx_send: 3/1/23
            alexa_device: rolladen_buero
            alexa_actions: Stop
            alexa_retrievable: 'False'
            alexa_proactivelyReported: 'False'
            autotimer: 1 = 0

        pos:
            type: num
            visu_acl: rw
            knx_dpt: 5
            knx_listen: 3/3/23
            knx_send: 3/4/23
            knx_init: 3/3/23
            enforce_updates: 'true'
            alexa_actions: SetRangeValue AdjustRangeValue
            alexa_retrievable: 'True'
            alexa_range_delta: 20
            alexa_item_range: 0-255

Items abhängig vom zuletzt genutzten Echo-Gerät schalten
------------------------------------------------------------

Ist zusätzlich das Plugin ``alexarc4shng`` aktiv, lässt sich per Logik ermitteln, welches Echo-Gerät
zuletzt einen Sprachbefehl entgegengenommen hat. Damit können z.B. raumabhängige Schaltungen für
Licht oder Rollladen realisiert werden. Zunächst ein generisches Item anlegen:

.. code:: yaml

    Licht_pauschal:
        alexa_name: Licht
        alexa_device: Licht_pauschal
        alexa_description: Licht Pauschal
        alexa_icon: OTHER
        alexa_actions: TurnOn TurnOff
        alexa_proactivelyReported: 'False'
        type: num
        visu_acl: rw
        enforce_updates: 'true'

Eine Logik, die durch dieses Item getriggert wird, schaltet dann abhängig vom zuletzt genutzten
Echo-Gerät das passende Item:

.. code:: python

    #!/usr/bin/env python3
    # last_alexa.py

    myAlexa = sh.plugins.alexarc4shng.get_last_alexa()
    if myAlexa is not None:
        triggeredItem = trigger['source']
        triggerValue = trigger['value']
        if triggeredItem == "test.testzimmer.Licht_pauschal":
            if myAlexa == "ShowKueche":
                sh.EG.Kueche.Spots_Sued(triggerValue)
            if myAlexa == "Wohnzimmer":
                sh.OG.Wohnzimmer.Spots_Nord(triggerValue)
                sh.OG.Wohnzimmer.Spots_Sued(triggerValue)


Webinterface
------------

Das Alexa4P3-Plugin verfügt über ein Webinterface, mit dessen Hilfe die Items die das Plugin nutzt übersichtlich dargestellt werden.
Das Web-Interface enthält ein selbst rotierendes Protokoll für die Kommunikation mit dem Amazon-Servern.
Mehr Funktionen des Web-Interfaces siehe unten.


Beispielfunktionen
-------------------

Beleuchtung einschalten :

- **Alexa, schalte das Küchenlicht ein**
- **Alexa, dimme das Küchenlicht um 10 Prozent**
- **Alexa, stelle das Küchenlicht auf 40 Prozent**


Temperatur einstellen:

- **Alexa, stelle die Temperatur in der Küche auf 25 Grad**
- **Alexa, erhöhe die Temperatur in der Küche um 2 Grad**

Temperatur abfragen :

- **Alexa, wie ist die Temperatur in der Küche**


Farben an RGB und HSV-Leuchten einstellen:

- **Alexa, stelle das Licht im Wohnzimmer auf rosa**


Kameras zeigen (nur Show / Spot / FireTV-Geräte)

- **Alexa, zeige die Türkamera**



Webinterface-Funktionen
------------------------

Auf der ersten Seite werden alle Alexa-Geräte, ihre ``alexa_icon``-Kategorien, die definierten Actions sowie die jeweiligen Aliase angezeigt. Actions in Payload-Version 3 werden grün angezeigt. Actions in Payload-Version 2 werden in rot angezeigt.
Ein Häkchen in der Spalte „Status abrufbar“ kennzeichnet Geräte mit aktiviertem ``alexa_retrievable``.
Eine Zusammenfassung wird oben rechts dargestellt. Durch anklicken eine Zeile kann ein Alexa-Geräte für die Testfunktionen auf Seite 3 des Web-Interfaces auswewählt werden

.. image:: assets/Alexa4P3_Seite1.jpg
   :class: screenshot

Auf der Zweiten Seite wird ein Kommunikationsprotokoll zur Alexa-Cloud angezeigt.

.. image:: assets/Alexa4P3_Seite2.jpg
   :class: screenshot

Auf Seite drei können “Directiven” ähnlich wie in der Lambda-Test-Funktion der Amazon-Cloud ausgeführt werden. Der Endpunkt kann direkt auf der Testseite oder durch Anklicken auf Seite 1 ausgewählt werden. Die Kommunikation wird auf Seite 2 protokolliert.
Bestehende Direktiven können links ausgewählt und anschließend geprüft, bearbeitet oder getestet werden.
So könnne einzelne Geräte und “Actions” getestet werden.

.. image:: assets/Alexa4P3_Seite3.jpg
   :class: screenshot

Auf Seite 4 kann interaktiv ein YAML-Eintrag für einen Alexa-Kamera erzeugt werden. Der fertige YAML-Eintrag wird unten erzeugt und kann via Cut & Paste in die Item-Definition von shNG übernommen werden.

.. image:: assets/Alexa4P3_Seite4.jpg
   :class: screenshot

Auf der Registerkarte „Alexa-Aktionen“ werden alle verfügbaren ``alexa_actions`` mit ihren zugehörigen Item-Attributen in einer Tabelle aufgeführt. Die Tabelle lässt sich nach Action oder Attribut filtern. Allgemeine Geräteattribute stehen oberhalb der Tabelle.
