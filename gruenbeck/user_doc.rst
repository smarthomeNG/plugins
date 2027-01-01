gruenbeck
=========

Das Plugin liest eine Grünbeck-Enthärtungsanlage über die Grünbeck-Cloud aus.
Es ist für softliQ:SE21 vorgesehen und benötigt Python ab Version 3.12 sowie
ein bestehendes Cloud-Konto. Die Anlage benötigt eine Internetverbindung.
Das Plugin unterstützt keine Änderungen an Einstellungen oder Befehle.
Die Abhängigkeit aus ``plugins/gruenbeck/requirements.txt`` muss in der
Python-Umgebung von SmartHomeNG installiert sein.

Konfiguration
-------------

.. code-block:: yaml

    gruenbeck:
        plugin_name: gruenbeck
        username: 'name@example.com'
        password: 'passwort'
        cycle: 300

Die Zugangsdaten gehören in die lokale Plugin-Konfiguration und nicht in
öffentlich zugängliche Dateien. ``cycle`` bestimmt das Aktualisierungs- und
Wiederholungsintervall in Sekunden (Standard 300, mindestens 30). ``timeout``
begrenzt eine Cloud-Anfrage in Sekunden (Standard 15).

Enthält das Konto genau ein unterstütztes Gerät, wird es automatisch gewählt.
Bei mehreren Geräten werden die Cloud-Geräte-IDs im Log angezeigt. In diesem
Fall muss ``device_id`` auf die ID der gewünschten Anlage gesetzt werden.
Die ID ist nicht die Seriennummer.

Items
-----

Mit ``gruenbeck_value`` wird ein Item einem Wert zugeordnet. Die Werte werden
bei einer erfolgreichen Cloud-Antwort aktualisiert; bei Verbindungsfehlern
bleibt der letzte Itemwert erhalten. Welche Werte verfügbar sind, hängt von
Anlage und Cloud ab. Fehlende Werte werden nicht geschrieben.

Bei softliQ:SE stammen ``raw_water`` und ``soft_water`` aus den
Geräteeinstellungen, sofern sie nicht direkt in den Geräteinformationen
enthalten sind. ``soft_water`` ist dabei die eingestellte Weichwasserhärte;
``actual_value_soft_water_hardness`` ist der separate aktuelle Messwert, falls
die Anlage ihn liefert. ``nominal_flow`` kann ebenfalls aus den Parametern
stammen. Bei einem fehlgeschlagenen Parameterabruf bleiben die zuletzt
geschriebenen Parameterwerte erhalten; die übrigen Werte werden weiter
aktualisiert.

.. code-block:: yaml

    enthaertung:
        durchfluss:
            type: num
            gruenbeck_value: current_flow_rate
        salzreichweite:
            type: num
            gruenbeck_value: salt_range

Alternativ stellt ``struct: gruenbeck.softliq`` eine kleine Auswahl bereit.
Die folgenden Namen können verwendet werden:

====================================  ======  ===================================
Wert                                  Typ     Bedeutung / Einheit
====================================  ======  ===================================
name                                  str     Gerätename
series                                str     Geräteserie
serial_number                         str     Seriennummer
has_error                             bool    Anlage meldet einen Fehler
mode                                  num     Betriebsmodus
nominal_flow                          num     Nenndurchfluss
raw_water                             num     Rohwasserhärte
soft_water                            num     Eingestellte Weichwasserhärte
next_regeneration                     str     Nächste Regeneration (ISO 8601)
hardware_version                      str     Hardwareversion
software_version                      str     Softwareversion
soft_water_quantity                   num     Weichwassermenge Austauscher 1 (l)
soft_water_quantity_2                 num     Weichwassermenge Austauscher 2 (l)
regeneration_counter                  num     Anzahl Regenerationen
current_flow_rate                     num     Durchfluss Austauscher 1 (m³/h)
current_flow_rate_2                   num     Durchfluss Austauscher 2 (m³/h)
remaining_capacity_volume             num     Restkapazität Austauscher 1 (m³)
remaining_capacity_volume_2           num     Restkapazität Austauscher 2 (m³)
remaining_capacity_percentage         num     Restkapazität Austauscher 1 (%)
remaining_capacity_percentage_2       num     Restkapazität Austauscher 2 (%)
salt_range                            num     Salzreichweite (Tage)
salt_consumption                      num     Salzverbrauch (kg)
next_service                          num     Wartung in Tagen
regeneration_remaining_time           num     Verbleibender Regenerationsschritt
regeneration_step                     num     Regenerationsschritt
make_up_water_volume                  num     Nachspeisewassermenge (l)
actual_value_soft_water_hardness      num     Aktuelle Weichwasserhärte (°dH)
====================================  ======  ===================================

Die Echtzeitwerte stammen aus der Cloud-WebSocket-Verbindung. Für die
Interpretation von Betriebsmodus und Regenerationsschritt gelten die Angaben
der Anlage beziehungsweise der verwendeten Cloud-Bibliothek.

Webinterface
------------

Das Webinterface zeigt die Plugin-Parameter sowie die registrierten Items mit
Gerätewert und aktuellem Itemwert. Das Passwort wird nur maskiert angezeigt.
Die Oberfläche unterstützt Deutsch, Englisch und Französisch entsprechend der
SmartHomeNG-Spracheinstellung. Zum Aktualisieren wird die Seite neu geladen.
Sie benötigt das HTTP-Modul; dessen Webinterface-Anmeldung schützt den Zugriff
nur, wenn dort ein Passwort eingerichtet ist.
