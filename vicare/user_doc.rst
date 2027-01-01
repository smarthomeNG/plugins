.. index:: Plugins; vicare
.. index:: vicare

======
vicare
======

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left

Das Plugin liest Viessmann Geräte über das ViCare Backend und sendet Befehle an sie. Es braucht eine Internetverbindung
und einen Zugang, wie ihn auch die ViCare App nutzt.

Anforderungen
=============

Im `Viessmann Developer Portal <https://app.developer.viessmann-climatesolutions.com>`_ wird einmalig ein API Client
angelegt. Die Anmeldung erfolgt mit den Zugangsdaten der ViCare App.

* Google reCAPTCHA: ausgeschaltet
* Redirect URI: zum Beispiel ``http://localhost:4210``

Die angezeigte Client ID und die Redirect URI gehören in die Konfiguration des Plugins.

Konfiguration
=============

Alle Parameter und Item-Attribute sind unter :doc:`/plugins_doc/config/vicare` beschrieben.

.. code-block:: yaml

    vicare:
        plugin_name: vicare
        clientID: 0123456789abcdef0123456789abcdef
        redirectUrl: http://localhost:4210
        # cycle: 120

Viessmann erlaubt etwa 1450 Anfragen am Tag und 120 in 10 Minuten. Jede Abfrage braucht eine Anfrage je Gateway, egal
wie viele Items es gibt, dazu kommen die Befehle. Andere Programme mit demselben Zugang zählen möglicherweise mit. Ist
das Limit erreicht, pausiert das Plugin bis zu dem Zeitpunkt, den Viessmann nennt.

Anmeldung
=========

Das Plugin speichert kein Passwort. Die Anmeldung erfolgt einmalig im Webinterface unter **Anmeldung**:

1. **Anmeldung starten** und dann **Bei Viessmann anmelden** anklicken.
2. Nach der Anmeldung leitet Viessmann auf die Redirect URI um. Meist zeigt der Browser dort eine Fehlerseite, das ist
   in Ordnung.
3. Die ganze Adresse dieser Seite in das Feld kopieren und **Anmeldung abschließen**. Das muss zügig gehen, weil der
   enthaltene Code nur kurz gültig ist.

Die Anmeldung gilt 180 Tage. Ist sie abgelaufen, steht im Log eine Warnung und die Anmeldung muss wiederholt werden.

Die Token liegen in ``var/plugin_data/vicare/tokens.json``. Diese Datei gibt Zugriff auf die Heizung und darf nicht
veröffentlicht werden.

Items
=====

Werte lesen
-----------

``vicare_feature`` nennt das Merkmal, ``vicare_property`` die Eigenschaft darin. Beides zeigt das Webinterface unter
**Werte** fertig zum Kopieren an.

.. code-block:: yaml

    heizung:
        online:
            type: bool
            vicare_feature: onlineStatus

        aussentemperatur:
            type: num
            vicare_feature: heating.sensors.temperature.outside

        verdichter_starts:
            type: num
            vicare_feature: heating.compressors.0.statistics
            vicare_property: starts

        strom_heute:
            type: num
            vicare_feature: heating.power.consumption.total
            vicare_property: day.0

* Ohne ``vicare_property`` liest das Item die Eigenschaft ``value`` oder die einzige, die das Merkmal hat.
* Ist die Eigenschaft eine Liste, wählt eine Zahl hinter einem Punkt den Eintrag aus. ``day.0`` ist der erste.

Fehlt ein Merkmal oder ist es gerade nicht verfügbar, behält das Item seinen Wert und im Log steht einmalig eine Warnung.
``onlineStatus`` zeigt, ob die letzte Abfrage erfolgreich war.

Befehle senden
--------------

``vicare_command`` nennt den Befehl, das Merkmal steht wie beim Lesen in ``vicare_feature``. Das Webinterface zeigt unter
**Befehle** alle Befehle mit den erlaubten Werten. Das Plugin prüft den Wert vor dem Senden. Ein ungültiger Wert wird
nicht gesendet, und das Item erhält spätestens mit der nächsten Abfrage wieder den Wert des Geräts.

.. code-block:: yaml

    warmwasser:
        solltemperatur:
            type: num
            vicare_feature: heating.dhw.temperature.main
            vicare_command: setTargetTemperature
            vicare_read_after_write: 5

        einmalladung_starten:
            type: bool
            enforce_updates: true
            vicare_feature: heating.dhw.oneTimeCharge
            vicare_property: none
            vicare_command: activate

    heizkurve:
        neigung:
            type: num
            vicare_feature: heating.circuits.1.heating.curve
            vicare_property: slope
            vicare_command: setCurve.slope

* Mit ``vicare_property: none`` sendet das Item nur und erhält keine Werte.
* Das Plugin sendet im Hintergrund und nacheinander, Logiken warten also nicht auf die Antwort von Viessmann. Ob ein
  Befehl angenommen wurde, steht im Log.
* ``vicare_read_after_write`` liest die Werte nach der angegebenen Zeit in Sekunden neu, mindestens nach 2. So zeigen
  alle Items schon vor der nächsten Abfrage, was der Befehl bewirkt hat. Mehrere Befehle kurz nacheinander führen zu
  einer einzigen Abfrage. Ein ungültiger Wert wird sofort durch den letzten Wert des Geräts ersetzt. In den Structs sind
  5 Sekunden eingestellt, ``vicare_read_after_write: 0`` am Item schaltet das ab.
* Ein Befehl ohne Parameter wird nur bei ``True`` gesendet.
* Hat ein Befehl mehrere Parameter, steht der Parameter hinter einem Punkt. Für die übrigen sendet das Plugin den
  aktuellen Wert mit. So lässt sich wie oben nur die Neigung der Heizkurve ändern. Alternativ nennt ``vicare_command``
  nur den Befehl und das Item enthält ein dict mit allen Parametern.
* Zeitprogramme sind ein Item vom Typ ``dict`` mit dem Aufbau, den ``vicare_property: entries`` liefert.

Mehrere Geräte
--------------

Ohne ``vicare_device_id`` sucht das Plugin das Merkmal bei allen Geräten und bevorzugt das Heizgerät. Haben mehrere
Heizgeräte das Merkmal, liest es vom ersten und sendet keine Befehle, bis ``vicare_device_id`` angegeben ist. Die IDs
zeigt das Webinterface unter **Geräte**. Kommt eine ID an mehreren Gateways vor, wird sie als
``<Seriennummer des Gateways>/<ID>`` angegeben.

Informationen über ein Gerät liefert ``vicare_device_data``, alle auf einmal der Struct ``vicare.device``:

.. code-block:: yaml

    waermepumpe:
        _device_id: '0'
        struct: vicare.device

Fertige Item-Strukturen
=======================

Für die meisten Werte gibt es Structs. Bei Geräten mit anderem Umfang erhalten manche Items keinen Wert. Sind es mehr
als fünf, meldet das Log sie zusammen in einer Warnung, die einzelnen Items zeigt der Log-Level INFO.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Struct
     - Inhalt
   * - ``anlage``
     - Außentemperatur, Druck, Sperren, Eingriffe des Netzbetreibers, Meldungen und Urlaub
   * - ``heizkreis``
     - Betriebsart, Heizkurve, Solltemperaturen, Vorlauf und Zeitprogramm. ``_nummer`` wählt den Heizkreis
   * - ``warmwasser``
     - Temperaturen, Sollwerte, Betriebsart, Einmalladung, Zirkulation und Zeitprogramme
   * - ``waermepumpe``
     - Verdichter, Inverter, Kältekreis, Außengerät, Primär- und Sekundärkreis, Puffer
   * - ``heizstab``
     - Zustand, Starts, Betriebsstunden und Stromverbrauch
   * - ``energie``
     - Strom und Wärme für Heizen, Warmwasser und Kühlen, dazu COP, SCOP und SPF
   * - ``gasheizung``
     - Brenner, Kesseltemperaturen, Pumpe und Gasverbrauch
   * - ``zweiter_waermeerzeuger``
     - Hybridanlagen: Zustand, Mischer, Strategie und Preise
   * - ``stromspeicher``
     - Batterie, Photovoltaik und Netzanschluss
   * - ``wallbox``
     - Ladevorgang
   * - ``lueftung``
     - Lüftungsgeräte: Stufen, Temperaturen, Feuchte, Bypass, Filter und Ventilatoren
   * - ``raum``
     - Einzelraumregelung. ``_nummer`` wählt den Raum
   * - ``funkgeraet``
     - Heizkörperthermostat, Fußbodenregler oder Klimasensor. ``_device_id`` nennt das Gerät
   * - ``device``
     - Informationen über ein Gerät. ``_device_id`` nennt das Gerät
   * - ``energy_statistics``, ``energy_total``
     - Werte eines Energiemerkmals als Listen oder Summen. ``_rx_key`` nennt das Merkmal
   * - ``heizung_Vitodens_200``
     - Struct aus Version 1

.. code-block:: yaml

    heizung:
        warmwasser:
            struct: vicare.warmwasser

        radiatoren:
            struct: vicare.heizkreis
            _nummer: 0

        fussboden:
            struct: vicare.heizkreis
            _nummer: 1

Items, die auch senden, haben ``visu_acl: rw``. Eigene Items mit ``{n}`` im Merkmal erhalten die Nummer aus
``vicare_number``.

Umstieg von Version 1
=====================

Version 2 braucht SmartHomeNG ab 2.1 (derzeit der develop-Stand). Nach dem Austausch SmartHomeNG komplett neu starten,
sonst fehlen die neuen Structs. Die Items und die Konfiguration können unverändert bleiben. Eine noch gültige Anmeldung übernimmt das Plugin beim
ersten Start aus ``refreshToken`` in der ``etc/plugin.yaml``. Danach können ``accessToken`` und ``refreshToken`` dort
gelöscht werden.

Die Attribute aus Version 1 gelten weiter. Neue Items sind mit der kürzeren Schreibweise einfacher:

.. list-table::
   :header-rows: 1

   * - Version 1
     - Neu
   * - | ``vicare_rx_key: heating.dhw``
       | ``vicare_path: ['active', 'value']``
     - | ``vicare_feature: heating.dhw``
       | ``vicare_property: active``
   * - ``vicare_path: ['day', 'value', 0]``
     - ``vicare_property: day.0``
   * - | ``vicare_tx_key: heating.dhw.operating.modes.active``
       | ``vicare_tx_path: ['setMode', 'params', 'mode']``
     - | ``vicare_feature: heating.dhw.operating.modes.active``
       | ``vicare_command: setMode``

Ein Item nutzt eine der beiden Schreibweisen. Stehen beide darin, gilt die neue, und im Log steht eine Warnung.

Web Interface
=============

* **Items**: alle Items des Plugins mit ihren Werten
* **Werte**: alle Merkmale der Geräte mit den Attributen zum Lesen
* **Befehle**: alle Befehle mit den Attributen zum Senden und den erlaubten Werten
* **Geräte**: die gefundenen Geräte
* **Anmeldung**: Anmeldung bei Viessmann
