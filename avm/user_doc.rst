
.. index:: Plugins; avm
.. index:: avm

===
avm
===

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left

Allgemeine Informationen
========================

Das Plugin liest und steuert FRITZ!Box und FRITZ!Repeater sowie die an einer FRITZ!Box angemeldeten Smarthome Geräte.
Es verwendet dafür folgende Schnittstellen:

- **TR-064**: Informationen und Funktionen von FRITZ!Box und FRITZ!Repeater
- **Call Monitor**: eingehende und ausgehende Anrufe (nur FRITZ!Box)
- **AHA-HTTP-Interface**: Smarthome Geräte (nur FRITZ!Box)
- **Smart Home REST API**: Smarthome Geräte, ab FRITZ!OS 8.20 (nur FRITZ!Box)

Beschreibung der Schnittstellen durch FRITZ!:

- Übersicht: https://fritz.com/pages/schnittstellen
- TR-064: https://fritz.support/resources/TR-064_Overview.pdf
- TR-064, Telefonbuch und Anrufliste: https://fritz.support/resources/TR-064_Contact_SCPD.pdf
- TR-064, Netzwerkgeräte: https://fritz.support/resources/TR-064_Hosts.pdf
- TR-064, WAN-Verbindung: https://fritz.support/resources/TR-064_WAN_IP_Connection.pdf
- TR-064, Telefonie: https://fritz.support/resources/TR-064_VoIP.pdf
- AHA-HTTP-Interface: https://fritz.support/resources/AHA-HTTP-Interface.pdf
- Smart Home REST API: https://fritz.support/resources/SmarthomeRestApiFRITZOS85.yaml

Die Smarthome Funktionen wurden anhand folgender Stände der Beschreibungen umgesetzt:

- AHA-HTTP-Interface: Version 1.63, Dokument vom 05.08.2025
- Smart Home REST API: Version 1.0.1 für FRITZ!OS 8.50, vom 18.09.2026

Nicht alle Möglichkeiten dieser Beschreibungen sind umgesetzt. Es fehlen:

- bei beiden Schnittstellen: Geräte, Gruppen und Vorlagen umbenennen, die Anmeldung neuer Geräte sowie die Auswahl von
  Farben aus der Farbpalette der FRITZ!Box über Items
- AHA-HTTP-Interface: Farbvorlagen anlegen und die Metadaten von Vorlagen ändern
- Smart Home REST API: Gruppen, Vorlagen und Routinen anlegen, Geräte, Gruppen, Vorlagen und Routinen ändern oder löschen,
  Zeitschaltungen und Geofencing


Unterstützung erhält man im Forum unter: https://knx-user-forum.de/forum/supportforen/smarthome-py/934835-avm-plugin


Umstellung auf Version 2.4.0
============================

Voraussetzung
-------------

Version 2.4.0 benötigt SmartHomeNG ab 2.1.0-dev.3 (bisher 1.8).

Bitte prüfen
------------

Items und ``etc/plugin.yaml`` können meist unverändert bleiben. Anpassungen sind nötig, wenn einer dieser Punkte zutrifft:

- **Trigger des Anrufmonitors:** Die Nummern in ``avm_incoming_allowed`` und ``avm_target_number`` gehören in
  Anführungszeichen, sonst gehen führende ``0`` und ``+`` verloren.
- **Rufnummernfilter:** ``call_monitor_incoming_filter`` gilt jetzt auch für ``call_event``, ``call_direction`` und
  ``monitor_trigger``. Ein Trigger, dessen ``avm_target_number`` nicht zum Filter passt, löst nicht mehr aus.
- **Rufumleitungen:** ``deflections_details`` und ``get_deflections()`` liefern ein dict mit der Nummer der Umleitung als
  Schlüssel statt des XML-Textes. Das Item benötigt ``type: dict``.
- **Nicht verfügbare Werte:** Items behalten ihren Wert, statt ``False`` zu erhalten, bspw. wenn das Gerät nicht erreichbar
  ist. ``get_deflection()`` liefert dann ``None``. Für Smarthome Geräte ohne Batterie werden ``battery_level`` und
  ``battery_low`` nicht mehr gesetzt.
- **Temperaturen über TR-064:** Die veralteten Werte ``temperature``, ``set_temperature_reduced`` und
  ``set_temperature_comfort`` werden in °C geliefert statt in 0,1 °C, eine Umrechnung im Item entfällt.
  ``set_temperature`` liefert jetzt die Solltemperatur statt der Firmwareversion.
- **Datenzähler:** ``wan_total_bytes_sent`` und ``wan_total_bytes_received`` werden mit 64 Bit gelesen, wenn das Gerät
  diese Zähler anbietet, und beginnen dann nicht mehr alle 4 GiB bei 0. Bei der Umstellung kann der Wert einmalig springen,
  was Auswertungen von Differenzen betrifft.
- **Telefonbuch:** ``get_contact_name_by_phone_number()`` vergleicht vollständige Nummern, Teile einer Nummer finden keinen
  Kontakt mehr. Nummern ab fünf Ziffern werden auch ohne Vorwahl gefunden.
- **Logiken:** Die Funktion ``get_aha_items()`` heißt jetzt ``get_smarthome_items()``.

Veraltete Schreibweisen
-----------------------

Beide funktionieren weiterhin, sollten aber bei Gelegenheit ersetzt werden:

- Plugin Parameter ``avm_home_automation: true`` durch ``avm_smarthome: AHA``, siehe `Smarthome Geräte`_
- structs ``avm.aha_*`` durch ``avm.smarthome_*``, bspw. ``avm.aha_switch`` durch ``avm.smarthome_switch``

Neu in 2.4.0
------------

- Smarthome Geräte können zusätzlich oder ausschließlich über die Smart Home REST API angesprochen werden, siehe
  `Smart Home REST API`_.
- Neue Werte, die es nur über die REST API gibt: ``illuminance``, ``alert_type``, ``thermostat_state``, ``outlet_state``,
  ``smartmeter_state``, ``update_available``, ``unit_type``, ``product_category``, ``temperature_lock``,
  ``temperature_lock_min``, ``temperature_lock_max``, ``electricity_rate``, ``co2_emission``, ``statistics_energy_24h`` und
  ``statistics_energy_week``.
- Neue Werte und Befehle für beide Schnittstellen: ``blind_action``, ``template_apply``, ``trigger_enabled``, ``current``,
  ``adaptive_heating_active``, ``last_alert_time``, ``last_button_time``, ``next_change_time``, ``next_change_temperature``
  und ``statistics_energy_daily``.
- Gruppen von Smarthome Geräten werden auch über das AHA-HTTP-Interface gelesen.
- Das Plugin kann gestoppt, neu gestartet und über ``pause_item`` angehalten werden, siehe `Plugin pausieren`_.
- Ist ein Gerät beim Start nicht erreichbar, wird die Verbindung nachgeholt, sobald es wieder antwortet.

Korrigiertes Verhalten
----------------------

Diese Fehler sind behoben, das Ergebnis weicht daher von früheren Versionen ab:

- Die Zeitachse der Statistiken war umgekehrt, und Monatswerte konnten dem falschen Monat zugeordnet werden. Die
  Statistiken für Feuchtigkeit, Spannung, Leistung und Energie werden jetzt gefüllt.
- 28 °C über AHA schaltet den Thermostaten nicht mehr auf "an", das Schreiben von 126.5 über REST schaltet ihn aus.
- ``wol()`` weckt das Gerät auf, und ``wps_active`` zeigt den tatsächlichen Zustand von WPS.
- ``call_direction`` bleibt während eines eingehenden Anrufs ``incoming``. Zum Verhalten bei einem zweiten Anruf siehe
  `Anrufmonitor`_.
- Items werden erst nach mehreren Fehlern in Folge ignoriert, nicht mehr nach zwei Fehlern insgesamt.


Konfiguration der Fritz!Box
===========================

Für die Nutzung der Informationen über Telefonereignisse muss der CallMonitor aktiviert werden. Dazu muss auf
einem direkt an die Fritz!Box angeschlossenen Telefon (Analog, ISDN S0 oder DECT) #96*5* eingegeben werden.

Bei neueren Firmware Versionen (ab FRITZ!OS 7) muss die Anmeldung an der Box von "nur mit Kennwort" auf "Benutzername
und Kennwort" umgestellt werden. Es sollte ein eigener Benutzer für das Plugin auf der FRITZ!Box eingerichtet werden. Für
den Zugriff auf Smarthome Geräte benötigt dieser die Berechtigung "Smart Home".


Konfiguration des Plugins
=========================

Alle Plugin Parameter und die Informationen zur Item-spezifischen Konfiguration des Plugins sind
unter :doc:`/plugins_doc/config/avm` beschrieben.

.. code-block:: yaml

    # etc/plugin.yaml
    fritzbox:
        plugin_name: avm
        host: 192.168.178.1
        username: smarthome
        password: geheim
        call_monitor: true          # Anrufe überwachen
        avm_smarthome: REST+AHA     # Zugriff auf Smarthome Geräte


Mehrere Geräte (Plugin-Instanzen)
---------------------------------

Für jede FRITZ!Box und jeden FRITZ!Repeater wird ein eigener Abschnitt angelegt. Der Name des Abschnitts ist der Name der
Plugin-Instanz:

.. code-block:: yaml

    # etc/plugin.yaml
    fritzbox_1:
        plugin_name: avm
        host: 192.168.178.1
        username: smarthome
        password: geheim

    repeater_1:
        plugin_name: avm
        host: 192.168.178.2
        username: smarthome
        password: geheim

Das Item-Attribut ``instance`` legt fest, zu welcher Instanz ein Item gehört. Es gilt für das Item und
alle Items darunter, solange diese kein eigenes ``instance`` setzen. Die Attribute des Plugins werden dann ohne Zusatz
angegeben:

.. code-block:: yaml

    # items/avm.yaml
    avm:
        fritzbox:
            instance: fritzbox_1
            uptime:
                type: num
                avm_data_type: uptime
            wan_ip:
                type: str
                avm_data_type: wan_ip
        repeater:
            instance: repeater_1
            uptime:
                type: num
                avm_data_type: uptime

- Die Schreibweise mit Zusatz am Attribut, bspw. ``avm_data_type@fritzbox_1: uptime``, ist weiterhin möglich und hat Vorrang
  vor ``instance``.
- Nutzen Items unterhalb auch andere Plugins mit mehreren Instanzen, wird eine Liste angegeben, bspw.
  ``instance: [fritzbox_1, broker1]``.
- Items ohne Angabe einer Instanz gehören zur Standard-Instanz. Bei mehreren Abschnitten wird sie mit
  ``default_instance: true`` in der ``etc/plugin.yaml`` festgelegt; darunter liegende Items wählen sie mit ``instance: default``.
- Mit ``legacy_instances: true`` in der ``etc/smarthome.yaml`` wird der Name der Instanz stattdessen
  mit dem Parameter ``instance`` in der ``etc/plugin.yaml`` festgelegt. Im Item wirkt ``instance`` dann nur auf structs; alle
  anderen Attribute benötigen den Zusatz.

Wird nur ein Gerät eingebunden, ist keine Angabe der Instanz nötig. Items aus älteren Versionen können mit
``tools/upgrade_check.py`` (Prüfung ``item-instance``) geprüft und angepasst werden. Weitere Informationen stehen unter
:doc:`Plugins </konfiguration/plugins>` und :doc:`instance </referenz/items/standard_attribute/instance>`.


Plugin pausieren
----------------

Mit dem Plugin Parameter ``pause_item`` wird ein Item angegeben, das die Ausführung des Plugins steuert:

.. code-block:: yaml

    # etc/plugin.yaml
    fritzbox:
        plugin_name: avm
        host: 192.168.178.1
        username: smarthome
        password: geheim
        pause_item: avm.pause

    # items/avm.yaml
    avm:
        pause:
            type: bool

Bei ``True`` beendet das Plugin alle Verbindungen zum Gerät, die Items behalten ihren Wert. Werte, die in dieser Zeit auf Items
geschrieben werden, werden nicht an das Gerät gesendet. Bei ``False`` werden die Verbindungen neu aufgebaut und die Items wieder
aktualisiert. Ist das Item bereits beim Start von SmartHomeNG ``True``, bspw. durch ``cache: true``, wird keine Verbindung
aufgebaut.


Anrufmonitor
------------

- ``call_monitor_incoming_filter`` beschränkt die eingehenden Anrufe auf eigene Rufnummern, die den Filter enthalten.
  Andere eingehende Anrufe ändern keine Items. Ausgehende Anrufe werden nicht gefiltert.
- Kommt während eines Gesprächs ein weiterer Anruf (Anklopfen), bleibt ``is_call_incoming`` bzw. ``is_call_outgoing``
  wahr, bis auch der letzte Anruf dieser Richtung beendet ist. Die Gesprächsdauer gehört zum zuletzt angenommenen Gespräch,
  die ``last_...``-Items gehören zum zuletzt begonnenen Anruf.
- Ein Item vom ``avm_data_type`` ``monitor_trigger`` wird gesetzt, wenn ein Anruf der Nummer ``avm_incoming_allowed``
  auf der eigenen Nummer ``avm_target_number`` eingeht. Beide Nummern werden so angegeben, wie die FRITZ!Box sie meldet,
  und **in Anführungszeichen**. Ohne diese liest SmartHomeNG eine Zahl, führende ``0`` und ``+`` gehen verloren.

.. code-block:: yaml

    tuerklingel:
        type: bool
        avm_data_type: monitor_trigger
        avm_incoming_allowed: '0891234567'
        avm_target_number: '987654'


Smarthome Geräte
----------------

Mit dem Plugin Parameter ``avm_smarthome`` wird festgelegt, über welche Schnittstelle das Plugin auf Smarthome Geräte zugreift:

- ``none``: kein Zugriff auf Smarthome Geräte (Standard)
- ``AHA``: nur AHA-HTTP-Interface
- ``REST``: nur Smart Home REST API, ab FRITZ!OS 8.20
- ``REST+AHA``: Smart Home REST API und ergänzend das AHA-HTTP-Interface

Bestehende Items müssen für die REST API nicht geändert werden, da für beide Schnittstellen dieselben Werte von
``avm_data_type`` verwendet werden. Bei einem ungültigen Wert, bspw. durch einen Tippfehler, wird ``none`` verwendet.

Der Parameter ``avm_home_automation`` ist veraltet. ``avm_home_automation: true`` entspricht ``avm_smarthome: AHA`` und wird nur
ausgewertet, wenn ``avm_smarthome`` nicht gesetzt ist.


Rollläden, Vorlagen und Routinen
--------------------------------

Vorlagen und Szenarien werden mit ``template_apply``, Routinen mit ``trigger_enabled`` gesteuert. Als ``avm_ain`` wird die
Kennung (UID) angegeben, die im WebIF im Reiter "AVM Smarthome Devices" steht. Damit eine Vorlage mehrmals nacheinander
angewendet werden kann, benötigt das Item ``enforce_updates: true`` oder ``autotimer``.

Rollläden werden mit ``blind_action`` gefahren. Nur die REST API liefert dabei die zuletzt gemeldete Aktion zurück, über
das AHA-HTTP-Interface kann der Wert nur gesetzt werden.

Beispiel:

.. code-block:: yaml

    smarthome:
        rollo:
            type: str
            avm_data_type: blind_action
            avm_ain: 11934 0368330-1
            enforce_updates: true
        nach_hause_kommen:
            type: bool
            avm_data_type: template_apply
            avm_ain: tmp9D4BAB-3F42B5C29
            enforce_updates: true
        routine_heizung:
            type: bool
            avm_data_type: trigger_enabled
            avm_ain: trg9D4BAB-3FC9C824E


Taster
------

``last_button_time`` liefert den Zeitpunkt des letzten Tastendrucks. Ein Taster eines Gerätes mit mehreren Tastern hat eine
eigene AIN. Mit dem AHA-HTTP-Interface liefert die AIN des Gerätes den zuletzt gedrückten seiner Taster.


Statistiken
-----------

Die Items mit den ``statistics_*`` Attributen erhalten eine Liste von ``[Zeitstempel, Wert]`` Paaren in aufsteigender
Reihenfolge, die bspw. in smartVISU als Serie dargestellt werden kann.

- Mit ``AHA`` und ``REST+AHA`` kommen die Statistiken vom AHA-HTTP-Interface. Nur ``statistics_energy_24h`` (letzte
  24 Stunden) und ``statistics_energy_week`` (letzte 7 Tage) gibt es ausschließlich über die REST API.
- Mit ``REST`` kommen alle Statistiken von der REST API. Die Monatswerte von ``statistics_energy`` reichen dort 24 statt
  12 Monate zurück.
- Die REST API liefert die Statistiken nicht mit der Übersicht, sondern nur mit einer eigenen Abfrage je Gerät. Abgefragt
  werden nur Geräte, für die es ein solches Item gibt, erneut im Raster der feinsten genutzten Statistik, spätestens nach
  einer Stunde. Bei manchen Geräten (bspw. Steckdosen) löst die Abfrage eine Funkabfrage durch die FRITZ!Box aus.
- Die REST API liefert keinen Zeitpunkt der Werte. Als Zeitpunkt des neuesten Wertes wird der Zeitpunkt der Abfrage
  verwendet, die älteren folgen im Abstand des Rasters. Jeder Zeitstempel liegt damit in dem Zeitraum, für den der Wert
  gilt, nennt aber nicht dessen Beginn (bspw. nicht Mitternacht bei Tageswerten).


Smart Home REST API
-------------------

- Welche Attribute die REST API unterstützt, steht unter :doc:`/plugins_doc/config/avm`. Einige gibt es nur dort, bspw.
  ``illuminance``, ``alert_type`` oder ``thermostat_state``.
- ``electricity_rate`` und ``co2_emission`` sind die in der FRITZ!Box hinterlegten Werte je kWh, keine berechneten Kosten.
  Sie werden für die AIN eines Gerätes mit Energiemessung geliefert.
- Mit ``REST+AHA`` wird zusätzlich das AHA-HTTP-Interface abgefragt, wenn ein Item ein Attribut nutzt, das es nur dort gibt,
  oder die REST API für ein Gerät keinen Wert liefert. Ist die REST API nicht verfügbar (bspw. älteres FRITZ!OS), wird
  stattdessen das AHA-HTTP-Interface genutzt. Items mit Attributen, die es nur über die REST API gibt, behalten in dieser Zeit
  ihren Wert.
- Mit ``REST`` werden Items mit Attributen, die es nur über AHA gibt, ignoriert und im Log gemeldet. Das betrifft auch einzelne
  Items aus den structs, bspw. ``device_id`` in ``smarthome_general``. Ist die REST API nicht verfügbar, behalten alle Items
  ihren Wert.
- Lehnt die FRITZ!Box die Abfrage ab, erfolgt der nächste Versuch nach 10 Minuten.
- Die REST API kennt Helligkeit und Höhe nur in Prozent. ``level`` (0-255) wird umgerechnet und kann daher nach dem Setzen
  geringfügig vom gesetzten Wert abweichen.

Im WebIF wird angezeigt, ob die REST API aktiv ist und über welche Schnittstelle der Wert eines Items kommt.


VPN-Status von Geräten
----------------------

Für Geräte, die als VPN-Peer mit der FRITZ!Box verbunden werden, kann bei den Items der Datentypen
`network_device`, `device_vpn`, `device_connection_type` und `device_connection_location` das optionale
Attribut `avm_vpn_hostname` gesetzt werden. Als Wert wird der `HostName` des Peers aus der TR-064-Hostliste
verwendet. Der Peer ist in den VPN-Einstellungen der FRITZ!Box (WireGuard oder IPsec) zu finden; falls der
Anzeigename abweicht, wird auch `FriendlyName` akzeptiert.

Bei `network_device` gilt das Gerät als verbunden, wenn es lokal aktiv ist oder der zugeordnete VPN-Peer
aktiv ist. `device_connection_location` liefert `local`, `remote` oder `offline`; `device_connection_type`
liefert `VPN`, wenn das Gerät nicht lokal, sondern über den zugeordneten VPN-Peer verbunden ist.


.. note::

    Kürzere Updatezyklen können abhängig vom FritzDevice aufgrund hoher CPU Auslastung zu Problemen
    (u.a. zu Nichterreichbarkeit des Webservice) führen. 
    Wird ein kürzerer Updatezyklus benötigt, sollte das SmartHomeNG Log beobachtet
    werden. Dort werden entsprechende Fehlermeldungen hinterlegt.


Attribute
=========

Welche Information ein Item erhält oder welche Funktion es steuert, wird mit dem Attribut ``avm_data_type`` festgelegt. Alle
möglichen Werte sind mit Beschreibung, Zugriff, Item-Typ und Schnittstelle unter :doc:`/plugins_doc/config/avm` aufgelistet.

Bei Smarthome Geräten bedeutet ``AHA``, dass der Wert über das AHA-HTTP-Interface verfügbar ist, ``REST`` steht für die Smart
Home REST API. Mit dem Plugin Parameter ``avm_smarthome`` wird festgelegt, welche davon genutzt wird. Bei ``REST+AHA`` sind alle
Werte verfügbar; ist ein Wert über beide verfügbar, wird REST genutzt.


item_structs
============
Zur Vereinfachung der Einrichtung von Items sind für folgende Item-structs vordefiniert:

Fritz!Box // Fritz!Repeater mit TR-064
    - ``info``  -  Allgemeine Information zur Fritz!Box oder Fritz!Repeater
    - ``monitor``  -  Call Monitor (nur Fritz!Box)
    - ``tam``  -  Anrufbeantworter (nur Fritz!Box)
    - ``deflection``  -  Rufumleitung (nur Fritz!Box)
    - ``wan``  -  WAN Verbindung (nur Fritz!Box)
    - ``wlan``  -  WLAN Verbindungen (Fritz!Box und Fritz!Repeater)
    - ``device``  -  Information zu einem bestimmten mit der Fritz!Box oder dem Fritz!Repeater verbundenen Netzwerkgerät (Fritz!Box und Fritz!Repeater)


Smarthome Geräte (bspw. FRITZ!DECT 100, FRITZ!DECT 200, FRITZ!DECT 210, FRITZ!DECT 300, FRITZ!DECT 440, FRITZ!DECT 500, Comet DECT)
    - ``smarthome_general``  -  Allgemeine Informationen eines AVM HomeAutomation Devices (alle)
    - ``smarthome_thermostat``  -  spezifische Informationen eines AVM HomeAutomation Thermostat Devices (thermostat)
    - ``smarthome_temperature_sensor``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Temperatursensor (temperature_sensor)
    - ``smarthome_humidity_sensor``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Feuchtigkeitssensor (bspw. FRITZ!DECT 440) (humidity_sensor)
    - ``smarthome_alert``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Alarmfunktion (alarm)
    - ``smarthome_switch``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Schalter (switch)
    - ``smarthome_powermeter``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Strommessung (powermeter)
    - ``smarthome_level``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Dimmfunktion oder Höhenverstellung (dimmable_device)
    - ``smarthome_blind``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Blind / Rollo (blind)
    - ``smarthome_on_off``  -  spezifische Informationen eines AVM HomeAutomation Devices mit An/Aus (on_off_device)
    - ``smarthome_button``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Button (bspw. FRITZ!DECT 440) (button)
    - ``smarthome_color``  -  spezifische Informationen eines AVM HomeAutomation Devices mit Color (bspw. FRITZ!DECT 500) (color_device)

Diese structs können mit dem AHA-HTTP-Interface und der Smart Home REST API verwendet werden. Attribute, die es nur über die
REST API gibt, sind darin nicht enthalten.

Bis Version 2.3 begannen die Namen mit ``aha_``, bspw. ``aha_switch`` statt ``smarthome_switch``. Die alten Namen sind veraltet,
funktionieren aber weiterhin und liefern dieselben Items.

Welche Funktionen Euer spezifisches Gerät unterstützt, könnt ihr im WebIF im Reiter "AVM Smarthome Devices" im "Device Details (dict)" unter "device_functions" sehen.


Item Beispiel mit Verwendung der structs ohne Instanz
-----------------------------------------------------

.. code-block:: yaml

    avm:
        fritzbox:
            info:
                struct:
                  - avm.info
            reboot:
                type: bool
                visu_acl: rw
                avm_data_type: reboot
                enforce_updates: yes
            monitor:
                struct:
                  - avm.monitor
            tam:
                struct:
                  - avm.tam
            rufumleitung:
                rufumleitung_1:
                    struct:
                      - avm.deflection
                rufumleitung_2:
                    avm_deflection_index: 2
                    struct:
                      - avm.deflection
            wan:
                struct:
                  - avm.wan
            wlan:
                struct:
                  - avm.wlan
            connected_devices:
                mobile_1:
                    avm_mac: xx:xx:xx:xx:xx:xx
                    struct:
                      - avm.device
                mobile_2:
                    avm_mac: xx:xx:xx:xx:xx:xx
                    struct:
                      - avm.device
        smarthome:
            hkr_og_bad:
                type: foo
                avm_ain: 'xxxxx xxxxxxx'
                struct:
                  - avm.smarthome_general
                  - avm.smarthome_thermostat
                  - avm.smarthome_temperature_sensor


Item Beispiel mit Verwendung der structs mit Instanz
----------------------------------------------------

Das Attribut ``instance`` wird an einem übergeordneten Item angegeben und gilt für alle structs darunter:

.. code-block:: yaml

    smarthome:
        instance: fritzbox_1
        socket_3D_Drucker:
            type: foo
            avm_ain: 'xxxxx xxxxxxx'
            struct:
              - avm.smarthome_general
              - avm.smarthome_switch
              - avm.smarthome_powermeter
              - avm.smarthome_temperature_sensor
            temperature:
                database: 'yes'
            power:
                database: 'yes'

Hier wird zusätzlich das Item "smarthome.socket_3D_Drucker.temperature", welches durch das struct erstellt wird, um das
Attribut "database" ergänzt, um den Wert in die Datenbank zu schreiben.

.. note::

    Steht ``instance`` direkt an dem Item mit dem struct, erhalten die Attribute aus dem struct den Zusatz ``@fritzbox_1`` und
    haben damit Vorrang vor Attributen ohne Zusatz. Soll dann ein im struct gesetzter Wert geändert werden, wird der Zusatz
    benötigt, bspw. ``avm_deflection_index@fritzbox_1: 2``. Steht ``instance`` an einem übergeordneten Item, genügt
    ``avm_deflection_index: 2``.


Plugin Funktionen
=================

Die Funktionen werden mit ``sh.plugins.<Name des Abschnitts in der etc/plugin.yaml>`` aufgerufen. In den folgenden Beispielen
heißt der Abschnitt ``fritzbox_7490``.

cancel_call
-----------

Beendet einen aktiven Anruf.


get_call_origin
---------------

Gib den Namen des Telefons zurück, das aktuell als 'call origin' gesetzt ist.

.. code-block:: python

    phone_name = sh.plugins.fritzbox_7490.get_call_origin()


CURL for this function:

.. code-block:: bash

    curl --anyauth -u user:password "https://fritz.box:49443/upnp/control/x_voip" -H "Content-Type: text/xml; charset="utf-8"" -H "SoapAction:urn:dslforum-org:service:X_VoIP:1#X_AVM-DE_DialGetConfig" -d "<?xml version='1.0' encoding='utf-8'?><s:Envelope s:encodingStyle='http://schemas.xmlsoap.org/soap/encoding/' xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'><s:Body><u:X_AVM-DE_DialGetConfig xmlns:u='urn:dslforum-org:service:X_VoIP:1' /></s:Body></s:Envelope>" -s -k


get_calllist
------------
Ermittelt ein Array mit dicts aller Einträge der Anrufliste (Attribute 'Id', 'Type', 'Caller', 'Called', 'CalledNumber', 'Name', 'Numbertype', 'Device', 'Port', 'Date',' Duration' (einige optional)).


get_contact_name_by_phone_number(phone_number)
----------------------------------------------
Durchsucht das Telefonbuch mit einer (vollständigen) Telefonnummer nach Kontakten. Falls kein Name gefunden wird, wird die Telefonnummer zurückgeliefert.


get_device_log_from_lua
-----------------------
Ermittelt die Logeinträge auf dem Gerät über die LUA Schnittstelle /query.lua?mq_log=logger:status/log.


get_device_log_from_tr064
-------------------------
Ermittelt die Logeinträge auf dem Gerät über die TR-064 Schnittstelle.


get_host_details
----------------
Ermittelt die Informationen zu einem Host an einem angegebenen Index.
dict keys: name, interface_type, ip_address, mac_address, is_active, lease_time_remaining


get_hosts
---------
Ermittelt ein Array mit den Details aller verbundenen Hosts. Verwendet wird die Funktion "get_host_details".
Mit dem Parameter "only_active" werden nur aktive Hosts geliefert.

Beispiel einer Logik, die die Hosts von 3 verbundenen Geräten in eine Liste zusammenführt und in ein Item schreibt.
'avm.devices.device_list'

.. code-block:: python

    hosts = sh.plugins.fritzbox_7490.get_hosts(True)
    hosts_300 = sh.plugins.wlan_repeater_300.get_hosts(True)
    hosts_1750 = sh.plugins.wlan_repeater_1750.get_hosts(True)

    for host_300 in hosts_300:
        new = True
        for host in hosts:
            if host_300['mac_address'] == host['mac_address']:
                new = False
        if new:
            hosts.append(host_300)
    for host_1750 in hosts_1750:
        new = True
        for host in hosts:
            if host_1750['mac_address'] == host['mac_address']:
                new = False
        if new:
            hosts.append(host_1750)

    string = '<ul>'
    for host in hosts:
        device_string = '<li><strong>'+host['name']+':</strong> '+host['ip_address']+', '+host['mac_address']+'</li>'
        string += device_string

    string += '</ul>'
    sh.avm.devices.device_list(string)


get_host_vpn
------------
Prüft, ob ein Host über VPN verbunden ist. Der Host wird mit dem Parameter "mac_address" oder "vpn_identifier" (Hostname,
Anzeigename oder IP-Adresse) angegeben.

.. code-block:: python

    vpn_active = sh.plugins.fritzbox_7490.get_host_vpn(vpn_identifier='mein-handy')


get_hosts_dict
--------------
Liefert die Informationen aller Hosts als Dictionary. Mit dem Parameter "only_active" werden nur aktive Hosts geliefert.


get_hosts_list
--------------

Ermittelt ein Array mit (gefilterten) Informationen der verbundenen Hosts. Dabei wird die Abfrage der "Host List Contents" verwendet.
Der Vorteil gegenüber "get_hosts" liegt in der deutlich schnelleren Abfrage.

Die Abfrage der Hosts liefert folgende Werte:

  - 'Index'
  - 'IPAddress'
  - 'MACAddress'
  - 'Active'
  - 'HostName'
  - 'InterfaceType'
  - 'Port'
  - 'Speed'
  - 'UpdateAvailable'
  - 'UpdateSuccessful'
  - 'InfoURL'
  - 'MACAddressList'
  - 'Model'
  - 'URL'
  - 'Guest'
  - 'RequestClient'
  - 'VPN'
  - 'WANAccess'
  - 'Disallow'
  - 'IsMeshable'
  - 'Priority'
  - 'FriendlyName'
  - 'FriendlyNameIsWriteable'


Auf all diese Werte kann mit dem Parameter "filter_dict" gefiltert werden. Dabei können auch mehrere Filter gesetzt werden.

Das folgende Beispiel liefert alle Informationen zu den aktiven Hosts zurück:

.. code-block:: python

    hosts = sh.plugins.fritzbox_7490.get_hosts_list(filter_dict={'Active': True})


Das folgende Beispiel liefert alle Informationen zu den aktiven Hosts zurück, bei den ein Update vorliegt:

.. code-block:: python

    hosts = sh.plugins.fritzbox_7490.get_hosts_list(filter_dict={'Active': True, 'UpdateAvailable': True})


Des Weiteren können über den Parameter "identifier_list" die Identifier des Hosts festgelegt werden, die zurückgegeben werden sollen.
Möglich sind: 'index', 'ipaddress', 'macaddress', 'hostname', 'friendlyname'

Das folgende Beispiel liefert 'IPAddress' und 'MACAddress' zu den aktiven Hosts zurück, bei den ein Update vorliegt:

.. code-block:: python

    hosts = sh.plugins.fritzbox_7490.get_hosts_list(identifier_list=['ipaddress', 'macaddress'], filter_dict={'Active': True, 'UpdateAvailable': True})


get_mesh_topology
-----------------
Liefert die Mesh-Topologie als Dictionary.


get_phone_name
--------------
Gibt den Namen eines Telefons an einem Index zurück. Der zurückgegebene Wert kann in 'set_call_origin' verwendet werden.

.. code-block:: python

    phone_name = sh.plugins.fritzbox_7490.get_phone_name(1)


get_phone_numbers_by_name(name)
-------------------------------
Durchsucht das Telefonbuch mit einem Namen nach Kontakten und liefert die zugehörigen Telefonnummern.

.. code-block:: python

    result_numbers = sh.plugins.fritzbox_7490.get_phone_numbers_by_name('Mustermann')
    result_string = ''
    keys = {'work': 'Geschäftlich', 'home': 'Privat', 'mobile': 'Mobil', 'fax_work': 'Fax', 'intern': 'Intern'}
    for contact in result_numbers:
        result_string += '<p><h2>'+contact+'</h2>'
        i = 0
        result_string += '<table>'
        while i < len(result_numbers[contact]):
            number = result_numbers[contact][i]['number']
            type_number = keys[result_numbers[contact][i]['type']]
            result_string += '<tr><td>' + type_number + ':</td><td><a href="tel:' + number + '" style="font-weight: normal;">' + number + '</a></td></tr>'
            i += 1
        result_string += '</table></p>'
    sh.general_items.number_search_results(result_string)


is_host_active
--------------
Prüft, ob eine MAC Adresse auf dem Gerät aktiv ist. Das kann bspw. für die Umsetzung einer Präsenzerkennung genutzt
werden.

CURL for this function:

.. code-block:: bash

    curl --anyauth -u user:password "https://fritz.box:49443/upnp/control/hosts" -H "Content-Type: text/xml; charset="utf-8"" -H "SoapAction:urn:dslforum-org:service:Hosts:1#GetSpecificHostEntry" -d "<?xml version='1.0' encoding='utf-8'?><s:Envelope s:encodingStyle='http://schemas.xmlsoap.org/soap/encoding/' xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'><s:Body><u:GetSpecificHostEntry xmlns:u='urn:dslforum-org:service:Hosts:1'><s:NewMACAddress>XX:XX:XX:XX:XX:XX</s:NewMACAddress></u:GetSpecificHostEntry></s:Body></s:Envelope>" -s -k


reboot
------
Startet das Gerät neu.


reconnect
---------
Verbindet das Gerät neu mit dem WAN (Wide Area Network).


set_call_origin
---------------
Setzt den 'call origin', bspw. vor dem Aufruf von 'start_call'. Typischerweise genutzt vor der Verwendung von "start_call".
Der Origin kann auch direkt am Fritzdevice eingerichtet werden: "Telefonie -> Anrufe -> Wählhilfe verwenden ->
Verbindung mit dem Telefon".

.. code-block:: python

    sh.plugins.fritzbox_7490.set_call_origin("<phone_name>")


start_call
----------
Startet einen Anruf an eine übergebene Telefonnummer (intern oder extern).

.. code-block:: python

    sh.plugins.fritzbox_7490.start_call('0891234567')
    sh.plugins.fritzbox_7490.start_call('**9')


wol(mac_address)
----------------
Sendet einen WOL (WakeOnLAN) Befehl an eine MAC Adresse.


get_number_of_deflections
-------------------------
Liefert die Anzahl der Rufumleitungen zurück.


get_deflection
--------------
Liefert die Details der Rufumleitung der angegebenen ID zurück (Default-ID = 0)


get_deflections
---------------
Liefert die Details aller Rufumleitungen zurück.


set_deflection_enable
---------------------
Schaltet die Rufumleitung mit angegebener ID an oder aus.

.. code-block:: python

    sh.plugins.fritzbox_7490.set_deflection_enable(deflection_id=0, new_enable=True)


set_tam
-------
Schaltet den Anrufbeantworter mit angegebenem Index an oder aus.

.. code-block:: python

    sh.plugins.fritzbox_7490.set_tam(tam_index=0, new_enable=True)



Farb- und Helligkeitseinstellungen bspw. an FRITZ!DECT 500
==========================================================

Zur Einstellung von Farbe und Helligkeit bspw. an einem DECT500 stehen diverse Attributwerte zur Verfügung.
Diese sind:

- level: Level/Niveau von 0 bis 255 (Setzen & Status) | Zugriff: rw | Item-Type: num 

- levelpercentage: Level/Niveau von 0% bis 100% (Setzen & Status) | Zugriff: rw | Item-Type: num 

- hue: Hue von 0 bis 359 (Status und Setzen) | Zugriff: rw | Item-Type: num 

- saturation: Saturation von 0 bis 255 (Status und Setzen) | Zugriff: rw | Item-Type: num 

- colortemperature: Farbtemperatur von 2700K bis 6500K (Status und Setzen) | Zugriff: rw | Item-Type: num 

- color: Farbwerte als Liste [hue, saturation] (Status und Setzen) | Zugriff: rw | Item-Type: list 

- hsv: Farbwerte und Helligkeit als Liste [hue, saturation, level] (Status und Setzen) | Zugriff: rw | Item-Type: list 


Farbeinstellung
---------------

Zur Einstellung von Farbe werden die Größen **hue** und **saturation** verwendet. Die Angabe von Hue erfolgt in Grad von 0° bis 359°. Die Angabe von Saturation erfolgt im Bereich von 0 bis 255

Es sind Attributwerte verfügbar, mit denen **hue** und **saturation** jeweils getrennt geändert werden, als auch der Attributwert **color**, bei dem **hue** und **saturation** gemeinsam als Liste [hue,saturation] übergeben und damit geändert werden.


Helligkeitseinstellungen
------------------------

Die Einstellung der Helligkeit kann über die Attributwerte **level** im Bereich 0 bis 255 oder über **levelpercentage** im Wertebereich 0% bis 100% vorgenommen werden.
Bei Verwendung der Smart Home REST API wird **level** auf ganze Prozent gerundet.


Kombinierte Einstellung von Farbe und Helligkeit
------------------------------------------------

Die kombinierte Einstellung von Farbe und Helligkeit kann über den Attributwert **hsv** vorgenommen werden. Dabei muss der Wert eine Liste aus **hue**, **saturation** und **level** (0 bis 255), also [hue, saturation, level] sein.


Einstellung der Farbtemperatur im "Weiß-Modus"
----------------------------------------------

Um eine spezifische Farbtemperatur im "Weiß-Modus" darzustellen, wird der Attributwert **colortemperature** verwendet. Geschieht dies, wird in der Leuchte der Modus von "Full Color" auf "White" geändert.
Als Itemwerte sind Farbtemperaturen in Kelvin im Bereich 2700K bis 6500K zulässig.
Die Umstellung auf den "Full Color" Mode erfolgt automatisch, wenn Hue oder Saturation Werte gesendet werden.



Web Interface
=============

Das avm Plugin verfügt über ein Webinterface, mit dessen Hilfe die Items die das Plugin nutzen
übersichtlich dargestellt werden.

Aufruf des Webinterfaces
------------------------

Das Plugin kann aus dem Admin-IF aufgerufen werden. Dazu auf der Seite Plugins in der entsprechenden
Zeile das Icon in der Spalte **Web Interface** anklicken.

Es werden nur die Tabs angezeigt, deren Funktionen im Plugin aktiviert sind bzw. die von Fritzdevice unterstützt werden.

Im Kopf der Seite wird angezeigt, ob die Verbindungen zum Gerät bestehen und welche Schnittstellen für Smarthome Geräte
aktiv sind (REST-API und AHA). Kann die REST API nicht genutzt werden, steht dort der Grund.

Im WebIF stehen folgende Reiter zur Verfügung:


AVM TR-064 Items
----------------

Tabellarische Auflistung aller Items, die mit dem TR-064 Protokoll ausgelesen werden


AVM Smarthome Items
-------------------
Tabellarische Auflistung aller Items, die mit dem AHA Protokoll oder der Smart Home REST API ausgelesen werden (Items der AVM HomeAutomation Geräte).
Die Spalte "Quelle" zeigt, über welche Schnittstelle der Wert kommt.


AVM Smarthome Devices
---------------------

Auflistung der mit der Fritzbox verbundenen AVM HomeAutomation Geräte und Gruppen. Darunter stehen Vorlagen, Szenarien und
Routinen mit ihrer Kennung, die als ``avm_ain`` angegeben wird.


AVM Call Monitor Items
----------------------

Tabellarische Auflistung des Anrufmonitors (nur wenn dieser konfiguriert ist)


AVM Log-Einträge
----------------

Listung der Logeinträge der Fritzbox


AVM Plugin-API
--------------

Beschreibung der Plugin-API. Ist für das Plugin das Log-Level INFO oder DEBUG eingestellt, wird stattdessen der Reiter "AVM Maintenance"
mit Informationen zur Fehlersuche angezeigt, u.a. mit der letzten Antwort von AHA-HTTP-Interface und REST API.


Vorgehen bei Funktionserweiterung des Plugins bzw. Ergänzung weiterer Werte für Itemattribut `avm_data_type`
============================================================================================================

Alle möglichen Werte des Itemattributs `avm_data_type` werden in der Datei `item_attributes_master.py` im Dict
`AVM_DATA_TYPES` gepflegt, mit einer Zeile pro Wert. Für einen neuen Wert wird dort eine bestehende Zeile kopiert und
angepasst:

.. code-block:: python

    'switch_state': {'interface': 'smarthome', 'group': 'switch', 'sub_group': None, 'access': 'rw', 'type': 'bool', 'deprecated': False, 'supported_by_repeater': False, 'api': ['AHA', 'REST'], 'description': 'Schaltzustand Steckdose (Status und Setzen)'},

- ``access`` legt den Zugriff fest: ``ro`` (nur lesen), ``wo`` (nur schreiben) oder ``rw`` (lesen und schreiben).
- ``type`` ist der Typ des Items.
- ``api`` wird nur bei Smarthome Geräten angegeben und nennt die Schnittstellen, über die der Wert verfügbar ist:
  ``['AHA']``, ``['REST']`` oder ``['AHA', 'REST']``.

Das Plugin liest dieses Dict direkt und bildet daraus selbst die Gruppen, mit denen es arbeitet.

.. important::

    Nach jeder Änderung muss `update_plugin_yaml.py` ausgeführt werden. Das Skript überträgt Werte und Beschreibungen in die
    `plugin.yaml`; der Bereich zwischen den Kommentaren `BEGIN generated` und `END generated` darf dort nicht von Hand geändert
    werden. Die Tests des Plugins prüfen, ob beide Dateien zusammenpassen und die structs nur gültige Werte verwenden.
