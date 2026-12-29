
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


Unterstützung erhält man im Forum unter: https://knx-user-forum.de/forum/supportforen/smarthome-py/934835-avm-plugin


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


Smart Home REST API
-------------------

- Welche Attribute die REST API unterstützt, ist unten bei den Attributen angegeben. Einige gibt es nur dort, bspw.
  ``illuminance``, ``alert_type`` oder ``blind_action``.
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
- Vorlagen und Szenarien werden mit ``template_apply``, Routinen mit ``trigger_enabled`` gesteuert. Als ``avm_ain`` wird die
  Kennung (UID) angegeben, die im WebIF im Reiter "AVM Smarthome Devices" steht. Damit eine Vorlage mehrmals nacheinander
  angewendet werden kann, benötigt das Item ``enforce_updates: true`` oder ``autotimer``.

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


Attribute und Beschreibung
==========================

Dieses Kapitel wurde automatisch durch Ausführen des Skripts 'item_attributes_master.py' erstellt.

Nachfolgend eine Auflistung der möglichen Attribute für das Plugin:


TR064-Interface
---------------

- uptime: Laufzeit des Fritzdevice in Sekunden | Zugriff: ro | Item-Type: num

- serial_number: Serialnummer des Fritzdevice | Zugriff: ro | Item-Type: str

- software_version: Software Version | Zugriff: ro | Item-Type: str

- hardware_version: Hardware Version | Zugriff: ro | Item-Type: str

- manufacturer: Hersteller; als Item nicht nutzbar, da "manufacturer" immer als AHA-Attribut ausgewertet wird | Zugriff: ro | Item-Type: str

- product_class: Produktklasse | Zugriff: ro | Item-Type: str

- manufacturer_oui: Hersteller OUI | Zugriff: ro | Item-Type: str

- model_name: Modellname | Zugriff: ro | Item-Type: str

- description: Modellbeschreibung | Zugriff: ro | Item-Type: str

- device_log: Geräte Log | Zugriff: ro | Item-Type: str

- security_port: Security Port | Zugriff: ro | Item-Type: str

- reboot: Startet das Gerät neu, wenn das Item auf True gesetzt wird. Für wiederholtes Auslösen "enforce_updates: true" setzen oder das Item zurücksetzen | Zugriff: wo | Item-Type: bool

- myfritz_status: MyFritz Status (an/aus) | Zugriff: ro | Item-Type: bool

- call_direction: Richtung des letzten Anrufes | Zugriff: ro | Item-Type: str

- call_event: Status des letzten Anrufes | Zugriff: ro | Item-Type: str

- monitor_trigger: Monitortrigger | Zugriff: ro | Item-Type: bool

- is_call_incoming: Eingehender Anruf erkannt | Zugriff: ro | Item-Type: bool

- last_caller_incoming: Letzter Anrufer | Zugriff: ro | Item-Type: str

- last_call_date_incoming: Zeitpunkt des letzten eingehenden Anrufs | Zugriff: ro | Item-Type: str

- call_event_incoming: Status des letzten eingehenden Anrufs | Zugriff: ro | Item-Type: str

- last_number_incoming: Nummer des letzten eingehenden Anrufes | Zugriff: ro | Item-Type: str

- last_called_number_incoming: Angerufene Nummer des letzten eingehenden Anrufs | Zugriff: ro | Item-Type: str

- is_call_outgoing: Ausgehender Anruf erkannt | Zugriff: ro | Item-Type: bool

- last_caller_outgoing: Letzter angerufener Kontakt | Zugriff: ro | Item-Type: str

- last_call_date_outgoing: Zeitpunkt des letzten ausgehenden Anrufs | Zugriff: ro | Item-Type: str

- call_event_outgoing: Status des letzten ausgehenden Anrufs | Zugriff: ro | Item-Type: str

- last_number_outgoing: Nummer des letzten ausgehenden Anrufes | Zugriff: ro | Item-Type: str

- last_called_number_outgoing: Letzte verwendete Telefonnummer für ausgehenden Anruf | Zugriff: ro | Item-Type: str

- call_duration_incoming: Dauer des eingehenden Anrufs | Zugriff: ro | Item-Type: num

- call_duration_outgoing: Dauer des ausgehenden Anrufs | Zugriff: ro | Item-Type: num

- tam: TAM an/aus | Zugriff: rw | Item-Type: bool

- tam_name: Name des TAM | Zugriff: ro | Item-Type: str

- tam_new_message_number: Anzahl der neuen Nachrichten | Zugriff: ro | Item-Type: num

- tam_old_message_number: Anzahl der alten Nachrichten | Zugriff: ro | Item-Type: num

- tam_total_message_number: Gesamtanzahl der Nachrichten | Zugriff: ro | Item-Type: num

- wan_connection_status: WAN Verbindungsstatus | Zugriff: ro | Item-Type: str

- wan_connection_error: WAN Verbindungsfehler | Zugriff: ro | Item-Type: str

- wan_is_connected: WAN Verbindung aktiv | Zugriff: ro | Item-Type: bool

- wan_uptime: WAN Verbindungszeit | Zugriff: ro | Item-Type: num

- wan_ip: WAN IP Adresse | Zugriff: ro | Item-Type: str

- wan_ip_v6: WAN IPv6 Adresse | Zugriff: ro | Item-Type: str

- wan_upstream: WAN Upstream Datenmenge | Zugriff: ro | Item-Type: num

- wan_downstream: WAN Downstream Datenmenge | Zugriff: ro | Item-Type: num

- wan_total_packets_sent: WAN Verbindung-Anzahl insgesamt versendeter Pakete | Zugriff: ro | Item-Type: num

- wan_total_packets_received: WAN Verbindung-Anzahl insgesamt empfangener Pakete | Zugriff: ro | Item-Type: num

- wan_current_packets_sent: WAN Verbindung-Anzahl aktuell versendeter Pakete | Zugriff: ro | Item-Type: num

- wan_current_packets_received: WAN Verbindung-Anzahl aktuell empfangener Pakete | Zugriff: ro | Item-Type: num

- wan_total_bytes_sent: WAN Verbindung-Anzahl insgesamt versendeter Bytes | Zugriff: ro | Item-Type: num

- wan_total_bytes_received: WAN Verbindung-Anzahl insgesamt empfangener Bytes | Zugriff: ro | Item-Type: num

- wan_current_bytes_sent: WAN Verbindung-Anzahl aktuelle Bitrate Senden | Zugriff: ro | Item-Type: num

- wan_current_bytes_received: WAN Verbindung-Anzahl aktuelle Bitrate Empfangen | Zugriff: ro | Item-Type: num

- wan_link: WAN Link | Zugriff: ro | Item-Type: bool

- wlanconfig: WLAN An/Aus | Zugriff: rw | Item-Type: bool

- wlanconfig_ssid: WLAN SSID | Zugriff: ro | Item-Type: str

- wlan_guest_time_remaining: Verbleibende Zeit, bis zum automatischen Abschalten des Gäste-WLAN | Zugriff: ro | Item-Type: num

- wlan_associates: Anzahl der verbundenen Geräte im jeweiligen WLAN | Zugriff: ro | Item-Type: num

- wps_active: Schaltet WPS für das entsprechende WlAN an / aus | Zugriff: rw | Item-Type: bool

- wps_status: WPS Status des entsprechenden WlAN | Zugriff: ro | Item-Type: str

- wps_mode: WPS Modus des entsprechenden WlAN | Zugriff: ro | Item-Type: str

- wlan_total_associates: Anzahl der verbundenen Geräte im WLAN | Zugriff: ro | Item-Type: num

- hosts_count: Anzahl der Hosts | Zugriff: ro | Item-Type: num

- hosts_info: Informationen über die Hosts | Zugriff: ro | Item-Type: dict

- mesh_topology: Topologie des Mesh | Zugriff: ro | Item-Type: dict

- number_of_hosts: Anzahl der verbundenen Hosts (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: num

- hosts_url: URL zu Hosts (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: str

- mesh_url: URL zum Mesh (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: str

- network_device: Verbindungsstatus des Gerätes // Defines Network device via MAC-Adresse | Zugriff: ro | Item-Type: bool

- device_ip: Geräte-IP (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: str

- device_connection_type: Verbindungstyp (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: str

- device_hostname: Gerätename (Muss Child von "network_device" sein | Zugriff: ro | Item-Type: str

- device_vpn: VPN-Verbindung des Gerätes (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: bool

- device_connection_location: Erreichbarkeit des Gerätes: local, remote oder offline (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: str

- connection_status: Verbindungsstatus (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: bool

- is_host_active: Host aktiv? (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: bool

- host_info: Informationen zum Host (Muss Child von "network_device" sein) | Zugriff: ro | Item-Type: str

- number_of_deflections: Anzahl der eingestellten Rufumleitungen | Zugriff: ro | Item-Type: num

- deflections_details: Details zu allen Rufumleitung (als dict) | Zugriff: ro | Item-Type: dict

- deflection_details: Details zur Rufumleitung (als dict); Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item | Zugriff: ro | Item-Type: dict

- deflection_enable: Rufumleitung Status an/aus; Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: rw | Item-Type: bool

- deflection_type: Type der Rufumleitung; Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: ro | Item-Type: str

- deflection_number: Telefonnummer, die umgeleitet wird; Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: ro | Item-Type: str

- deflection_to_number: Zielrufnummer der Umleitung; Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: ro | Item-Type: str

- deflection_mode: Modus der Rufumleitung; Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: ro | Item-Type: str

- deflection_outgoing: Outgoing der Rufumleitung; Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: ro | Item-Type: str

- deflection_phonebook_id: Phonebook_ID der Zielrufnummer (Only valid if Type==fromPB); Angabe der Rufumleitung mit Parameter "avm_deflection_index" im Item bzw Parent-Item | Zugriff: ro | Item-Type: num

- aha_device: Steckdose schalten; siehe "switch_state"; benötigt "avm_ain" im Item oder bis zu 5 Ebenen darüber | Zugriff: rw | Item-Type: bool

- hkr_device: Status des HKR (OPEN; CLOSED; TEMP) | Zugriff: ro | Item-Type: str

- set_temperature: siehe "target_temperature" | Zugriff: ro | Item-Type: num

- temperature: siehe "current_temperature" | Zugriff: ro | Item-Type: num

- set_temperature_reduced: siehe "temperature_reduced" | Zugriff: ro | Item-Type: num

- set_temperature_comfort: siehe "temperature_comfort" | Zugriff: ro | Item-Type: num

- firmware_version: siehe "fw_version" | Zugriff: ro | Item-Type: str


Smarthome-Interface
-------------------

"API" gibt an, über welche Schnittstelle ein Attribut verfügbar ist: "AHA" (AHA-HTTP-Interface) oder "REST" (Smart Home REST API). Mit dem Plugin Parameter "avm_smarthome" wird festgelegt, welche davon genutzt wird. Bei "REST+AHA" sind alle Attribute verfügbar; ist ein Attribut über beide verfügbar, wird REST genutzt.

- device_id: Geräte-ID | Zugriff: ro | Item-Type: str | API: AHA

- manufacturer: Hersteller | Zugriff: ro | Item-Type: str | API: AHA, REST

- product_name: Produktname | Zugriff: ro | Item-Type: str | API: AHA, REST

- fw_version: Firmware Version | Zugriff: ro | Item-Type: str | API: AHA, REST

- connected: Verbindungsstatus | Zugriff: ro | Item-Type: bool | API: AHA, REST

- device_name: Gerätename | Zugriff: ro | Item-Type: str | API: AHA, REST

- tx_busy: Verbindung aktiv | Zugriff: ro | Item-Type: bool | API: AHA

- device_functions: Im Gerät vorhandene Funktionen | Zugriff: ro | Item-Type: list | API: AHA

- set_target_temperature: Soll-Temperatur Setzen | Zugriff: wo | Item-Type: num | API: AHA, REST

- target_temperature: Soll-Temperatur (Status und Setzen) | Zugriff: rw | Item-Type: num | API: AHA, REST

- current_temperature: Ist-Temperatur | Zugriff: ro | Item-Type: num | API: AHA, REST

- temperature_reduced: Eingestellte reduzierte Temperatur | Zugriff: ro | Item-Type: num | API: AHA, REST

- temperature_comfort: Eingestellte Komfort-Temperatur | Zugriff: ro | Item-Type: num | API: AHA, REST

- temperature_offset: Eingestellter Temperatur-Offset | Zugriff: ro | Item-Type: num | API: AHA

- set_window_open: Window-Open-Funktion (Setzen) | Zugriff: wo | Item-Type: bool | API: AHA, REST

- window_open: Window-Open-Funktion (Status und Setzen) | Zugriff: rw | Item-Type: bool | API: AHA, REST

- windowopenactiveendtime: Zeitliches Ende der "Window Open" Funktion | Zugriff: ro | Item-Type: num | API: AHA, REST

- set_hkr_boost: Boost-Funktion (Setzen) | Zugriff: wo | Item-Type: bool | API: AHA, REST

- hkr_boost: Boost-Funktion (Status und Setzen) | Zugriff: rw | Item-Type: bool | API: AHA, REST

- boost_active: Status der "Boost" Funktion | Zugriff: ro | Item-Type: bool | API: AHA

- boostactiveendtime: Zeitliches Ende der Boost Funktion | Zugriff: ro | Item-Type: num | API: AHA, REST

- summer_active: Status der "Sommer" Funktion | Zugriff: ro | Item-Type: bool | API: AHA, REST

- holiday_active: Status der "Holiday" Funktion | Zugriff: ro | Item-Type: bool | API: AHA, REST

- battery_low: Battery-low Status | Zugriff: ro | Item-Type: bool | API: AHA, REST

- battery_level: Batterie-Status in % | Zugriff: ro | Item-Type: num | API: AHA, REST

- lock: Tastensperre über UI/API aktiv | Zugriff: ro | Item-Type: bool | API: AHA, REST

- device_lock: Tastensperre direkt am Gerät ein | Zugriff: ro | Item-Type: bool | API: AHA, REST

- errorcode: Fehlercodes die der HKR liefert | Zugriff: ro | Item-Type: num | API: AHA, REST

- set_simpleonoff: Gerät/Aktor/Lampe an-/ausschalten | Zugriff: wo | Item-Type: bool | API: AHA, REST

- simpleonoff: Gerät/Aktor/Lampe (Status und Setzen) | Zugriff: rw | Item-Type: bool | API: AHA, REST

- set_level: Level/Niveau von 0 bis 255 (Setzen) | Zugriff: wo | Item-Type: num | API: AHA, REST

- level: Level/Niveau von 0 bis 255 (Setzen & Status) | Zugriff: rw | Item-Type: num | API: AHA, REST

- set_levelpercentage: Level/Niveau in Prozent von 0% bis 100% (Setzen) | Zugriff: wo | Item-Type: num | API: AHA, REST

- levelpercentage: Level/Niveau in Prozent von 0% bis 100% (Setzen & Status) | Zugriff: rw | Item-Type: num | API: AHA, REST

- set_hue: Hue mit Wertebereich von 0° bis 359° (Setzen) | Zugriff: wo | Item-Type: num | API: AHA, REST

- hue: Hue mit Wertebereich von 0° bis 359° (Status und Setzen) | Zugriff: rw | Item-Type: num | API: AHA, REST

- set_saturation: Saturation mit Wertebereich von 0 bis 255 (Setzen) | Zugriff: wo | Item-Type: num | API: AHA, REST

- saturation: Saturation mit Wertebereich von 0 bis 255 (Status und Setzen) | Zugriff: rw | Item-Type: num | API: AHA, REST

- set_colortemperature: Farbtemperatur mit Wertebereich von 2700K bis 6500K (Setzen) | Zugriff: wo | Item-Type: num | API: AHA, REST

- colortemperature: Farbtemperatur mit Wertebereich von 2700K bis 6500K (Status und Setzen) | Zugriff: rw | Item-Type: num | API: AHA, REST

- unmapped_hue: Hue mit Wertebereich von 0° bis 359° (Status und Setzen) | Zugriff: rw | Item-Type: num | API: AHA, REST

- unmapped_saturation: Saturation mit Wertebereich von 0 bis 255 (Status und Setzen) | Zugriff: rw | Item-Type: num | API: AHA, REST

- color: Farbwerte als Liste [Hue, Saturation] (Status und Setzen) | Zugriff: rw | Item-Type: list | API: AHA, REST

- hsv: Farbwerte und Helligkeit als Liste [Hue (0-359), Saturation (0-255), Level (0-255)] (Status und Setzen) | Zugriff: rw | Item-Type: list | API: AHA, REST

- color_mode: Aktueller Farbmodus (1-HueSaturation-Mode; 4-Farbtemperatur-Mode) | Zugriff: ro | Item-Type: num | API: AHA, REST

- supported_color_mode: Unterstützer Farbmodus (1-HueSaturation-Mode; 4-Farbtemperatur-Mode) | Zugriff: ro | Item-Type: num | API: AHA, REST

- fullcolorsupport: Lampe unterstützt setunmappedcolor | Zugriff: ro | Item-Type: bool | API: AHA

- mapped: von den Colordefaults abweichend zugeordneter HueSaturation-Wert gesetzt | Zugriff: ro | Item-Type: bool | API: AHA, REST

- switch_state: Schaltzustand Steckdose (Status und Setzen) | Zugriff: rw | Item-Type: bool | API: AHA, REST

- switch_mode: Zeitschaltung oder manuell schalten | Zugriff: ro | Item-Type: str | API: AHA

- switch_toggle: Schaltzustand umschalten (toggle) | Zugriff: wo | Item-Type: bool | API: AHA, REST

- power: Leistung in W (Aktualisierung alle 2 min) | Zugriff: ro | Item-Type: num | API: AHA, REST

- energy: absoluter Verbrauch seit Inbetriebnahme in Wh | Zugriff: ro | Item-Type: num | API: AHA, REST

- voltage: Spannung in V (Aktualisierung alle 2 min) | Zugriff: ro | Item-Type: num | API: AHA, REST

- humidity: Relative Luftfeuchtigkeit in % (FD440) | Zugriff: ro | Item-Type: num | API: AHA, REST

- alert_state: letzter übermittelter Alarmzustand | Zugriff: ro | Item-Type: bool | API: AHA, REST

- blind_mode: automatische Zeitschaltung oder manuell fahren | Zugriff: ro | Item-Type: str | API: AHA

- endpositionsset: ist die Endlage für das Rollo konfiguriert | Zugriff: ro | Item-Type: bool | API: AHA, REST

- statistics_temp: Wertestatistik für Temperatur | Zugriff: ro | Item-Type: list | API: AHA

- statistics_hum: Wertestatistik für Feuchtigkeit | Zugriff: ro | Item-Type: list | API: AHA

- statistics_voltage: Wertestatistik für Spannung | Zugriff: ro | Item-Type: list | API: AHA

- statistics_power: Wertestatistik für Leistung | Zugriff: ro | Item-Type: list | API: AHA

- statistics_energy: Wertestatistik für Energie | Zugriff: ro | Item-Type: list | API: AHA

- unit_type: Art der Einheit, z.B. avmPlugSocket, avmThermostat oder windowOpenCloseDetector | Zugriff: ro | Item-Type: str | API: REST

- update_available: Update der Firmware des Gerätes verfügbar | Zugriff: ro | Item-Type: bool | API: REST

- thermostat_state: Zustand des Heizkörperreglers, z.B. noError, noAdapt oder valveInstall; siehe auch "errorcode" | Zugriff: ro | Item-Type: str | API: REST

- adaptive_heating_active: adaptive Heizregelung heizt aktuell vor einem Schaltpunkt auf | Zugriff: ro | Item-Type: bool | API: REST

- next_change_time: Zeitpunkt der nächsten Temperaturänderung als Unix-Timestamp, 0 bei unbekannt | Zugriff: ro | Item-Type: num | API: REST

- next_change_temperature: Soll-Temperatur nach der nächsten Temperaturänderung; 126.5 = aus, 127 = an | Zugriff: ro | Item-Type: num | API: REST

- current: Stromstärke in A | Zugriff: ro | Item-Type: num | API: REST

- outlet_state: Zustand der Steckdose: valid, overcurrent oder relayStuck | Zugriff: ro | Item-Type: str | API: REST

- smartmeter_state: Meldungen des Stromzähler-Sensors mit Komma getrennt, z.B. noData oder scatteredLight; leer, wenn keine vorliegt | Zugriff: ro | Item-Type: str | API: REST

- illuminance: Beleuchtungsstärke in Lux | Zugriff: ro | Item-Type: num | API: REST

- alert_type: Art des Alarms, mehrere mit Komma getrennt, z.B. open, closed, smoke, motion oder none | Zugriff: ro | Item-Type: str | API: REST

- last_alert_time: Zeitpunkt des letzten Alarms als Unix-Timestamp, 0 bei unbekannt | Zugriff: ro | Item-Type: num | API: REST

- last_button_time: Zeitpunkt des letzten Tastendrucks als Unix-Timestamp | Zugriff: ro | Item-Type: num | API: REST

- blind_action: Rollladen fahren: open, close oder stop; liefert die zuletzt gemeldete Aktion | Zugriff: rw | Item-Type: str | API: REST

- template_apply: Vorlage oder Szenario mit True anwenden; "avm_ain" ist die Kennung der Vorlage (tmp...) | Zugriff: wo | Item-Type: bool | API: REST

- trigger_enabled: Routine aktivieren oder deaktivieren; "avm_ain" ist die Kennung der Routine (trg...) | Zugriff: rw | Item-Type: bool | API: REST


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

Auflistung der mit der Fritzbox verbundenen AVM HomeAutomation Geräte. Bei Verwendung der Smart Home REST API werden auch
Vorlagen, Szenarien und Routinen mit ihrer Kennung aufgelistet, die als ``avm_ain`` angegeben wird.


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

Aufgrund der Vielzahl der möglichen Werte des Itemattributs `avm_data_type` werden der entsprechende Teil der `plugin.yaml`, die Liste
der Attribute in dieser Dokumentation und die Datei `item_attributes.py`, die vom Plugin verwendet wird, automatisch erstellt.

Die Masterinformationen des Itemattributs `avm_data_type` sowie die Skripte zum Erstellen der Dateien sind in der
Datei `item_attributes_master.py` enthalten.

.. important::

    Korrekturen, Erweiterungen etc. des Itemattributs `avm_data_type` sollten nur in der Datei `item_attributes_master.py`
    im Dict der Variable `AVM_DATA_TYPES` vorgenommen werden. Das Ausführen der Datei `item_attributes_master.py` (main) erstellt
    die `item_attributes.py` und aktualisiert `valid_list` und `valid_list_description` von `avm_data_type` in `plugin.yaml`
    sowie das Kapitel zu den Attributen in `user_doc.rst`.

Bei Attributen der Smarthome Geräte gibt das Feld `api` an, über welche Schnittstellen der Wert verfügbar ist:
``['AHA']``, ``['REST']`` oder ``['AHA', 'REST']``.
