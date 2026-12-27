.. index:: tasmota
.. index:: Plugins; tasmota
.. index:: mqtt; tasmota Plugin


=======
tasmota
=======

Das Plugin dient zur Steuerung von Tasmota Devices über MQTT. Zur Aktivierung von MQTT für die Tasmota Devices
bitte die Dokumentation des jeweiligen Devices zu Rate ziehen.

Unterstützte Funktionen sind:
    * Relais eines Tasmota Devices (bis zu 4)
    * Tasten eines Tasmota Devices (bis zu 4)
    * DS18B20 Temperatursensoren
    * AM2301 Sensoren für Temperatur und Luftfeuchte
    * SHT3X Sensoren für Temperatur und Luftfeuchte
    * ADC-Eingang eines ESPs
    * interner Temperatursensor eines ESP32
    * RGBW Dimmer (H801) mit Senden und Empfangen von HSB
    * RF-Daten Senden und Empfangen mit Sonoff Bridge RF
    * Zigbee Daten Empfangen mit Sonoff Zigbee Bridge
    * Tasmota SML


.. attention::

    Das Plugin kommuniziert über MQTT und benötigt das Modul ``mqtt``, welches die Kommunikation mit dem MQTT Broker
    durchführt. Dieses Modul muss geladen und konfiguriert sein, damit das Plugin funktioniert.


Konfiguration
=============

Für die Nutzung eines Tasmota Devices müssen in dem entsprechenden Item die zwei Attribute ``tasmota_topic`` und
``tasmota_attr`` konfiguriert werden, wie im folgenden Beispiel gezeigt:

.. code-block:: yaml

    schalter:
        type: bool
        tasmota_topic: delock_switch2
        tasmota_attr: relay

        leistung:
            type: num
            tasmota_topic: ..:.
            tasmota_attr: power

Für die Nutzung von Zigbee Devices über eine ZigbeeBridge mit Tasmota müssen in dem entsprechenden Item die drei Attribute
``tasmota_topic``, ``tasmota_zb_device`` oder  ``tasmota_zb_group`` und ``tasmota_zb_attr`` konfiguriert werden, wie im
folgenden Beispiel gezeigt:

.. code-block:: yaml

    temp:
        type: num
        tasmota_topic: SONOFF_ZB1
        tasmota_zb_device: snzb02_01
        tasmota_zb_attr: Temperature

Das Plugin versucht eine ZigBee-Bridge automatisch zu erkennen. Zudem kann diese auch per Attribut dediziert definiert werden:

.. code-block:: yaml

    temp:
        type: num
        tasmota_topic: ZB-GW03_01
        tasmota_zb_device: bridge

Für die Nutzung von SML Devices über ein Tasmota-Gerät müssen in dem entsprechenden Item die drei Attribute
``tasmota_topic``, ``tasmota_sml_device`` und ``tasmota_sml_attr`` konfiguriert werden, wie im
folgenden Beispiel gezeigt:

.. code-block:: yaml

    smartmeter_1:
        type: bool
        tasmota_topic: tasmota_sml2mqtt
        tasmota_sml_device: MT631
        tasmota_attr: online

        volt_p1:
            type: num
            tasmota_topic: ..:.
            tasmota_sml_device: ..:.
            tasmota_sml_attr: volt_p1

        total_in:
            type: num
            tasmota_topic: ..:.
            tasmota_sml_device: ..:.
            tasmota_sml_attr: total_in

Dabei definiert

    - ``tasmota_topic`` die Tasmota-Topic des Gerätes, an dem der SML-Lesekopf angeschlossen ist.
    - ``tasmota_sml_device`` den Namen des SML-Lesekopfes (Sensorname)
    - ``tasmota_sml_attr`` den Namen des Keys aus dem Werte-Dictionary, das dem Item zugewiesen werden soll.

Eine MQTT Message zum Beispiel oben:

.. code-block:: text

    ``tele/tasmota_sml2mqtt/SENSOR = {"Time":"2023-01-27T17:20:45","MT631":{"Total_in":0001.000}}``

Den Namen des SML-Devices (hier MT631), die Keys für das gelieferte Dictionary (Zuweisung der Werte) etc. werden direkt im
Tasmota-Script zur Konfiguration des SML-Devices definiert.

.. code-block:: text

    >D
    >B

    =>sensor53 r
    >M 1
    +1,3,s,0,9600,MT631
    1,77070100010800ff@1000,Gesamtverbrauch,KWh,Total_in,2
    1,77070100100700ff@1,aktueller Verbrauch,W,Power_curr,2
    #

Der Sendezyklus der Werte wird ebenfalls in der Konfiguration des Scripts mit <precision> definiert.
"number of decimal places. Add 16 to transmit the data immediately. Otherwise it is transmitted on TelePeriod only."
Siehe hierzu: https://tasmota.github.io/docs/Smart-Meter-Interface/#meter-metrics

.. code-block:: text
    
    1,1-0:1.8.0*255(@1,consumption,KWh,Total_in,4 precision of 4, transmitted only on TelePeriod
    1,1-0:1.8.0*255(@1,consumption,KWh,Total_in,20 precision of 4, transmitted immediately (4 + 16 = 20)

Vollständige Informationen zur Konfiguration und die Beschreibung der Item-Attribute sind unter **plugin.yaml** zu finden.

Full Topic der Devices
----------------------

Der Plugin-Parameter ``full_topic`` muss der Einstellung "Full Topic" in der MQTT Konfiguration der Tasmota Devices
entsprechen. Standard ist bei beiden ``%prefix%/%topic%/``. Weicht ein Device davon ab, schreibt das Plugin eine Warnung
ins Log.

    * ``%prefix%`` und ``%topic%`` müssen je einmal vorkommen. Reihenfolge und weitere Bestandteile sind frei, z.B.
      ``Home/%topic%/%prefix%/``.
    * Andere Platzhalter (z.B. ``%id%``) werden nicht unterstützt. Das Plugin warnt dann im Log und verwendet den Standard.
    * Groß- und Kleinschreibung wird beachtet.

Online-Status eines Devices
---------------------------

Das Attribut ``online`` zeigt, ob ein Device erreichbar ist:

    * Meldet das Device per LWT "Offline", gilt es sofort als offline.
    * Bleibt diese Meldung aus, gilt es als offline, wenn es zwei Telemetrie-Perioden (``telemetry_period``) + 5 Sekunden
      lang nichts gesendet hat. Eine einzelne verlorene Nachricht genügt also nicht. Geprüft wird einmal je
      Telemetrie-Periode; bei 300 Sekunden dauert es daher etwa 10 bis 15 Minuten.
    * Sendet das Device wieder, gilt es sofort als online.

Datenlücken bei Ausfall eines Devices
-------------------------------------

Items, die das ``database``-Plugin loggt, können bei Ausfall eines Devices im Datenbank-Log als ungültig markiert werden
(Datenlücke, der Item-Wert bleibt unverändert). Die Lücke endet mit dem nächsten vom Device gelieferten Wert. Das ist
standardmäßig aus und wird über Plugin-Parameter aktiviert:

    * ``invalidate_on_disconnect``: Das Device meldet per LWT "Offline". Ein beim Start wiederholtes (retained) "Offline"
      löst nichts aus.
    * ``invalidate_on_timeout``: Das Device hat länger als ``invalidate_timeout_factor`` * ``telemetry_period`` keine
      Nachricht gesendet. Das erfasst auch Geräte, deren LWT nicht ankommt (z.B. Ausfall des Brokers). Es setzt voraus,
      dass das Device Telemetrie in ``telemetry_period`` sendet; das Plugin stellt das auf den Devices ein. Für Devices,
      die das nicht tun, kann die Timeout-Invalidierung pro Item mit ``tasmota_invalidate_on_timeout: false`` ausgeschaltet
      werden (oder bei Plugin-Standard "aus" mit ``true`` für einzelne Items eingeschaltet).

Nicht markiert werden das ``online``-Item sowie Ereignis-Items (``button``, ``rf_key``).

Mehrere Sensoren an einem Device
--------------------------------

Die Attribute ``temp``, ``hum`` usw. erhalten je Device nur einen Wert. Liefert ein Device mehrere Sensoren, lässt sich
jeder einzeln über seinen Namen aus der Tasmota-Meldung und den Schlüssel ansprechen:

.. code-block:: yaml

    zweiter_fuehler:
        type: num
        tasmota_topic: ESP_01
        tasmota_sml_device: DS18B20-2
        tasmota_sml_attr: temperature

Devices mit mehreren Messkanälen (z. B. Shelly 2.5) melden Energiewerte als Liste, etwa ``"Power": [12, 30]``. Ein
Item wählt seinen Kanal mit ``tasmota_relay``. Ohne das Attribut erhält es die ganze Liste, was nur zum Itemtyp
``list`` passt. Werte, die das Device nur einmal meldet (z. B. die Spannung), bekommt jedes Item unverändert.

.. code-block:: yaml

    leistung_kanal_2:
        type: num
        tasmota_topic: SHELLY25_01
        tasmota_attr: power
        tasmota_relay: 2

Bekannte tasmota-Attribute
--------------------------

Die folgenden Attribute (Werte für das Item-Attribut ``tasmota_attr``) sind bisher bekannt und unterstützt:

    * "relay": Schalten des Relais -> bool, r/w
    * "button": Drücken einer Taste -> str, r/o
    * "online": Online Status des Tasmota Devices -> bool, r/o
    * "voltage": Spannung in Volt bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "current": Strom in Ampere bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "power": Leistung in Watt bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "apparent_power": Scheinleistung in VA bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "reactive_power": Blindleistung in var bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "power_factor": Leistungsfaktor (0-1) bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "total_starttime": Beginn der Zählung von "power_total" bei Tasmota Devices mit ENERGY Sensor -> str, r/o
    * "power_total": Verbrauch (gesamt) in kWh bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "power_yesterday": Verbrauch (gestern) in kWh bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "power_today": Verbrauch (heute) in kWh bei Tasmota Devices mit ENERGY Sensor -> num, r/o
    * "temp": Temperatur in °C bei Tasmota Devices mit TEMP Sensor (DS18B20, AM2301, SHT3X, BMP280, BME280, DHT11) -> num, r/o
    * "hum": Luftfeuchtigkeit in %rH bei Tasmota Devices mit HUM Sensor (AM2301) -> num, r/o
    * "dewpoint": Taupunkt in °C bei Tasmota Devices mit HUM und TEMP Sensor (AM2301) -> num, r/o
    * "pressure": Luftdruck in der am Device eingestellten Einheit bei Tasmota Devices mit Drucksensor (BMP280, BME280) -> num, r/o
    * "1wid": ID des 1-Wire Sensors (DS18B20) -> str, r/o
    * "hsb": Hue, Saturation, Brightness (HSB) bei RGBW Tasmota Devices (H801) -> list, r/w
    * "white": Helligkeit des Weißkanals in % bei RGBW Tasmota Devices (H801) -> num, r/w
    * "ct": Farbtemperatur in Mired (153 kaltweiß - 500 warmweiß) bei Tasmota Devices mit einstellbarer Farbtemperatur -> num, r/w
    * "dimmer": Dimmwert in % bei Tasmota Devices -> num, r/w
    * "rf_recv": Empfangene RF Daten bei Tasmota Device mit RF Sendemöglichkeit (SONOFF RF Bridge) -> str, r/o
    * "rf_send": Zu sendende RF Daten bei Tasmota Device mit RF Sendemöglichkeit (SONOFF RF Bridge) -> dict {'RfSync': 12220, 'RfLow': 440, 'RfHigh': 1210, 'RfCode':'#F06104'}, r/w
    * "rf_key_send": Zu sendender RF-Key bei Tasmota Device mit RF Sendemöglichkeit (SONOFF RF Bridge) -> num [1-16], r/w
    * "rf_key_recv": Empfangener RF-Key bei Tasmota Device mit RF Sendemöglichkeit (SONOFF RF Bridge), 0 bei Signalen ohne RF-Key -> num [0-16], r/o
    * "rf_key": Empfang und Senden des RF-Keys aus ``tasmota_rf_details`` (SONOFF RF Bridge) -> bool, r/w. Gesendet wird nur, wenn das Item den Wert erhält, den auch der Empfang setzt (``True``, bei ``<key>=false`` ``False``, bei ``<key>=toggle`` jede Änderung); ein Zurücksetzen, z.B. per ``autotimer``, sendet nichts.
    * "zb_permit_join": Schaltet das Pairing an der ZigBee Bridge ein/aus -> bool, r/w
    * "zb_forget": Löscht das Zigbee-Gerät aus dem Item Wert aus der Liste bekannter Geräte in der Zigbee-Bridge -> str, r/w
    * "zb_ping": Sendet ein Ping zum Zigbee-Gerät aus dem Item Wert -> str, r/w
    * "analog_temp": Temperatur am Analogeingang
    * "analog_temp1": Temperatur am Analogeingang1
    * "analog_a0": ADC-Eingang eines ESPs
    * "analog_range": ADC-Eingang eines ESPs
    * "esp32_temp": Temperatur des ESP32


Die folgenden ZigBee-Attribute (Werte für das Item-Attribut ``tasmota_zb_attr``) sind bisher bekannt und unterstützt:

    * "device": Geräte_ID Kurzform -> str, r/o
    * "power": Schalter true/false -> bool, r/w
    * "dimmer": Helligkeit 0-100 -> num, r/w
    * "hue": Farbwert 0-360 -> num, r/w
    * "sat": Sättigung 0-100 -> num, r/w
    * "ct": Farbtemperatur (mired scale), 150-500 -> num, r/w
    * "ct_k": Farbtemperatur (Kelvin), 2000-6700 -> num, r/w
    * "temperature": Temperatur -> num, r/o
    * "humidity": Feuchtigkeit -> num, r/o
    * "reachable": Erreichbarkeit -> bool, r/o
    * "batterypercentage": Batteriefüllung in % -> num, r/o
    * "batterylastseenepoch": Letzte Batteriemeldung -> datetime mit Zeitzone, r/o
    * "lastseen": Letzter Kontakt vor xx Sekunden -> num, r/o
    * "lastseenepoch": Letzter Kontakt -> datetime mit Zeitzone, r/o
    * "linkquality": Verbindungsqualität -> num, r/o
    * "ieeeaddr": IEEE-Adresse -> str, r/o
    * "modelid": Model-ID -> str, r/o
    * "manufacturer": Hersteller -> str, r/o
    * "colormode": Farbmodus -> num, r/o
    * "zonestatus": Zonenstatus -> num, r/o
    * "contact": Kontakt -> bool, r/o
    * "movement": Bewegung -> bool, r/o
    * "colortempstepup": Farbtemperatur +
    * "colortempstepdown": Farbtemperatur -
    * "dimmerstepup": Dimmer +
    * "dimmerstepdown": Dimmer -
    * "dimmermove": Dimmer
    * "aqaravibrationmode": aqaravibrationmode
    * "aqaravibration505": aqaravibration505
    * "batteryvoltage": Batteriespannung
    * "shutterclose": Rollo schließen
    * "shutteropen": Rollo öffnen
    * "endpoint": Endpunkt des Zigbee Devices, der die Meldung gesendet hat -> num, r/o
    * "huemove": Farbbewegung Hue
    * "0300!0a": 0300!0a
    * "0300!01": 0300!01
    * "0300!03": 0300!03
    * "0300!4c": 0300!4c
    * "0006!00": 0006!00
    * "0006!01": 0006!01
    * "0008!01": 0008!01
    * "0008!02": 0008!02
    * "0008!03": 0008!03
    * "0008!04": 0008!04
    * "0008!05": 0008!05


Die Zeitangaben "lastseenepoch" und "batterylastseenepoch" enthalten immer die Zeitzone von SmartHomeNG. In Logiken sind sie
deshalb mit ``sh.shtime.now()`` zu vergleichen, nicht mit ``datetime.now()`` ohne Zeitzone.

Weitere Attribute sind - z.B. bei neuen Geräten - möglich. In vielen Fällen können diese ohne weitere Änderungen genutzt werden; wenn dies in Einzelfällen nicht funktioniert, bitten wir um Information an die Entwickler.


Web Interface des Plugins
=========================

Tasmota Items
-------------

Das Webinterface zeigt die Items an, für die ein Tasmota Device konfiguriert ist.

.. image:: user_doc/assets/webif_tab1.jpg
   :class: screenshot


Tasmota Devices
---------------

Das Webinterface zeigt Informationen zu den konfigurierten Tasmota Devices an, sowie etwa hinzugekommene Devices, die
in SmartHomeNG noch nicht konfiguriert (mit einem Item verbunden) sind.

.. image:: user_doc/assets/webif_tab2.jpg
   :class: screenshot

Ein Klick auf das Tasmota Topic öffnet die Konfigurationsseite des Devices.


Tasmota Details
---------------

Das Webinterface zeigt Informationen mit Werten der Sensoren, Leuchten und RF, falls das jeweilige Tasmota Device diese
Informationen bereitstellt.

.. image:: user_doc/assets/webif_tab3.jpg
   :class: screenshot


Tasmota Zigbee Devices
----------------------

Das Webinterface zeigt Informationen der Zigbee Devices, die das jeweilige Device bereitstellt.
Dabei werden im jeweiligen Feld "Content Data" die verfügbaren Daten angezeigt. Um diese einem Item zuzuweisen,
muss die 'Device ID' als Wert für das Attribut 'tasmota_zb_device' und ein Key des Dictionary in der Spalte
'Content Data' als Wert für das Attribut 'tasmota_zb_attr' verwendet werden.

.. image:: user_doc/assets/webif_tab4.jpg
   :class: screenshot


Broker Information
------------------

Das Webinterface zeigt Informationen zum genutzten MQTT Broker an.

.. image:: user_doc/assets/webif_tab5.jpg
   :class: screenshot


Tasmota Maintenance
-------------------

Wenn der LogLevel des Plugins "DEBUG" oder "DEVELOP" ist, erscheint ein weiterer Tab mit weiteren Informationen zum Plugin.
