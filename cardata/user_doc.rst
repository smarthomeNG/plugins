cardata
========

Das Plugin liest Fahrzeugdaten ueber den BMW CarData Stream und stellt sie
als SmartHomeNG-Items bereit. Es sendet keine Fahrzeugbefehle. Die
Verfuegbarkeit einzelner Werte haengt vom Fahrzeug und von BMW ab.

Umstellung von bmw_cardata
--------------------------

In der Plugin-Konfiguration ``plugin_name: bmw_cardata`` durch
``plugin_name: cardata`` ersetzen. In Item-Dateien ``bmw_cardata.vehicle``
durch ``cardata.vehicle`` und die Attribute ``bmw_cardata`` sowie
``bmw_cardata_description_de``, ``bmw_cardata_description_en`` und
``bmw_cardata_description_fr`` durch die entsprechenden Namen mit
``cardata`` ersetzen. Ein spezifischer Logger heisst nun ``plugins.cardata``.

Die BMW-Freigabe ist erneut erforderlich. Die alte Token-Datei unter
``var/plugin_data/bmw_cardata/tokens.json`` wird nicht uebernommen und bleibt
unveraendert bestehen; sie enthaelt weiterhin ein Geheimnis.

Voraussetzungen
---------------

* BMW ConnectedDrive mit zugeordnetem Fahrzeug und aktivem CarData-Zugang.
* Im BMW-Portal eine CarData-Client-ID erzeugen und den Zugriff auf den
  CarData-Stream freischalten. Danach die gewuenschten Datenpunkte in der
  Streaming-Konfiguration auswaehlen und speichern.
* Die MQTT-Bibliothek ``paho-mqtt`` wird auch vom SmartHomeNG-MQTT-Modul
  verwendet.

Nach dem Start die Weboberflaeche des Plugins oeffnen. Sobald die
BMW-Freigabe erforderlich ist, erscheinen dort der Geraetecode und ein Link
zur BMW-Seite. Dort anmelden, den Code eingeben und das Geraet freigeben.
Die Seite zeigt den Verbindungsstatus sowie die konfigurierten CarData-Items
mit ihren aktuellen Item-Werten und dem Zeitpunkt der letzten Item-Aktualisierung.
Im Kopfbereich stehen der Stream-Status, die VIN, die Anzahl registrierter
Items und die verwendete Uebertragung.
Die Item-Liste befindet sich auf einem eigenen Reiter und zeigt den Item-Typ und die Beschreibung
in der konfigurierten SmartHomeNG-Sprache, sofern sie vorhanden ist.
Der Aktualisieren-Knopf liest die aktuellen SmartHomeNG-Itemwerte erneut;
er fordert keine neuen Fahrzeugdaten bei BMW an.
Die Beschreibungen der mitgelieferten Items enthalten dokumentierte BMW-Werte
oder Wertebereiche; diese koennen je nach Fahrzeug abweichen. Ein numerisches
Item kann BMW-Statuscodes wie ``INVALID`` oder ``-NA-`` nicht als Wert speichern.
Ein Initialwert ist nicht notwendigerweise ein empfangener Fahrzeugwert. Falls das HTTP-Modul nicht
aktiviert ist, stehen Adresse und Code weiterhin im SmartHomeNG-Log.
Die Weboberflaeche zeigt gegebenenfalls auch Standortdaten. Sie und das Log
muessen vor unberechtigtem Zugriff geschuetzt
werden; insbesondere sollte die HTTP-Authentifizierung aktiviert und die
Verbindung abgesichert sein.

Das Plugin speichert
den erneuerbaren Zugangstoken unter ``var/plugin_data/cardata/tokens.json``.
Diese Datei enthaelt ein Geheimnis und muss durch die Zugriffsrechte des
Betriebssystems vor anderen Benutzern und Backups geschuetzt werden. Sie
darf nicht veroeffentlicht werden.

BMW erlaubt nur eine Stream-Verbindung pro Konto. Andere CarData-Clients
muessen daher getrennt werden. Der Stream liefert nur Daten, die das
Fahrzeug sendet; direkt nach einem Neustart sind Werte moeglicherweise noch
nicht vorhanden oder nicht aktuell. Das Plugin fragt keinen REST-Snapshot ab.
Die direkte Verbindung zum BMW-Server nutzt nicht die MQTT-Konfiguration
des SmartHomeNG-MQTT-Moduls.

Konfiguration
-------------

.. code-block:: yaml

    cardata:
        plugin_name: cardata
        client_id: '<CarData-Client-ID>'
        vin: '<Fahrzeug-Identifizierungsnummer>'

Die mitgelieferte Item-Struktur kann in einer Item-Datei eingebunden werden:

.. code-block:: yaml

    bmw:
        struct: cardata.vehicle

Sie enthaelt unter anderem Bewegungsstatus, Kilometerstand, elektrische Reichweite, Batterie,
Ladestatus, Inspektionstermin, Standort, Tueren, Fenster, Klimatisierung und Reifendruck. Die
Deskriptoren muessen einzeln in der BMW-Streaming-Konfiguration aktiviert sein.
Je nach Fahrzeug werden nicht alle Werte unterstuetzt oder gesendet. Ein
Initialwert bedeutet nicht, dass bereits ein Messwert empfangen wurde.
Die Einheiten liefert BMW; beispielsweise ist die Ladeleistung in Watt, die
verbleibende Ladezeit in Minuten und der Reifendruck in kPa angegeben.
Boolean-Datenpunkte wie die Tuerzustaende verwenden den Item-Typ ``bool``.
Zustandscodes werden als Text uebernommen und nicht in Boolean-Werte umgerechnet.
Der Bewegungsstatus ``is_moving`` kann beispielsweise ``ASN_isTrue``,
``ASN_isFalse`` oder ``ASN_isUnknown`` enthalten.
Der Inspektionstermin ``service.inspection_date_legal`` wird als Text unveraendert
uebernommen.
``electrical_system.battery_voltage`` enthaelt die Spannung der Bordnetzbatterie
in Volt, nicht die Spannung der Hochvoltbatterie.
``location.altitude`` und die Items unter ``tire_pressure_target`` verwenden den
Typ ``foo``, damit neben Zahlen auch der BMW-Wert ``-NA-`` erhalten bleibt.
Entfernungen, Hoehe und elektrischer Verbrauch koennen je nach Fahrzeug in
unterschiedlichen Einheiten geliefert werden. ``charging.time_remaining_estimate``
und ``charging.time_remaining`` bezeichnen unterschiedliche BMW-Deskriptoren.

Jedes Item bezeichnet mit ``cardata`` einen im BMW-Portal aktivierten
technischen Deskriptor. Der Wert wird unveraendert uebernommen; Typ und Einheit
muessen zum gewaehlten Datenpunkt passen. Beispiel:

.. code-block:: yaml

    bmw:
        odometer:
            type: num
            cardata: vehicle.vehicle.travelledDistance
        latitude:
            type: num
            cardata: vehicle.cabin.infotainment.navigation.currentLocation.latitude
        longitude:
            type: num
            cardata: vehicle.cabin.infotainment.navigation.currentLocation.longitude
        battery:
            type: num
            cardata: vehicle.powertrain.electric.battery.stateOfCharge.displayed
        electric_range:
            type: num
            cardata: vehicle.drivetrain.electricEngine.remainingElectricRange
        charging:
            type: str
            cardata: vehicle.drivetrain.electricEngine.charging.status
        driver_door:
            type: bool
            cardata: vehicle.cabin.door.row1.driver.isOpen
        driver_window:
            type: str
            cardata: vehicle.cabin.window.row1.driver.status
        climate:
            type: str
            cardata: vehicle.cabin.hvac.preconditioning.status.comfortState

Weitere Deskriptoren und ihre Einheiten stehen im
`BMW CarData Katalog <https://www.bmw.de/de-de/mybmw/public/cardata-telematic-catalogue/>`_.
Die Wertebereiche in den Struct-Beschreibungen stammen aus diesem Katalog;
die tatsaechlich empfangenen Werte koennen davon abweichen.
Fuer selbst konfigurierte Items koennen optionale Beschreibungen ueber die
Attribute ``cardata_description_de``, ``cardata_description_en``
und ``cardata_description_fr`` angegeben werden.
Werte wie ``INVALID`` oder Zustandscodes werden nicht in Boolean-Werte
umgerechnet. Der ausgewaehlte Item-Typ muss die gelieferten Werte aufnehmen
koennen.
