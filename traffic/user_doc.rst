.. index:: Plugins; traffic
.. index:: traffic

traffic
=======

Das Plugin fragt Reisezeiten mit der aktuellen Verkehrslage, Entfernungen und Fahranweisungen über die
`Google Routes API <https://developers.google.com/maps/documentation/routes>`_ ab.

Routen werden an Items festgelegt: Ein Item mit ``traffic_destination`` oder ``traffic_origin`` ist eine Route.
Es selbst und die Items darunter mit ``traffic_value`` erhalten die Werte der Route. Abgefragt wird eine Route, wenn ihr Item mit
``traffic_value: update`` auf ``True`` gesetzt wird, zum Beispiel per UZSU, ``cycle`` oder ``crontab``. Logiken
können außerdem beliebige Routen mit der Funktion ``get_route_info()`` abfragen.

Die Abfragen laufen in einem eigenen Thread; ein Item-Update oder eine Logik wartet nicht auf die Antwort.
Schlägt eine Abfrage fehl, behalten die Items ihre letzten Werte und das Item mit ``traffic_value: error``
erhält den Fehler. Ein Fehler wird einmal als Warnung protokolliert, Wiederholungen nur als Debug-Meldung.


Anforderungen
-------------

Das Plugin benötigt einen API-Key eines Google-Cloud-Projekts, in dem die **Routes API** aktiviert ist. Die
Directions API, die Version 1 des Plugins nutzte, kann Google in neuen Projekten nicht mehr aktivieren. Ein
Key, der bisher nur für die Directions API freigegeben war, muss für die Routes API freigegeben werden.

Die Routes API ist kostenpflichtig, enthält aber ein monatliches Freikontingent. Abfragen mit Verkehrslage
(``drive`` und ``two_wheeler``) zählen zur SKU *Routes: Compute Routes Pro*. Die aktuellen Preise und
Freikontingente stehen auf der
`Preisseite der Google Maps Platform <https://developers.google.com/maps/billing-and-pricing/pricing>`_.
Jede Abfrage einer Route ist eine Anfrage, auch eine Abfrage im Web-Interface. Eine Route, die alle 10 Minuten
abgefragt wird, braucht im Monat etwa 4.300 Anfragen. Es empfiehlt sich, im Google-Cloud-Projekt ein Limit für
die Anfragen pro Tag zu setzen.


Konfiguration
-------------

Die Parameter sind auf der Seite mit den Konfigurationsinformationen des Plugins beschrieben.

.. code-block:: yaml

    traffic:
        plugin_name: traffic
        apikey: <API-Key>
        language: de

Fehlt bei einer Route ``traffic_origin`` oder ``traffic_destination``, nutzt das Plugin dafür den Standort aus
``etc/smarthome.yaml`` (``lat`` und ``lon``): ohne ``traffic_origin`` als Start, ohne ``traffic_destination``
als Ziel. Das gilt auch für ``get_route_info()`` und die Abfrage im Web-Interface.

Mit ``pause_item`` kann das Plugin über ein bool-Item angehalten (``True``) und wieder gestartet (``False``)
werden. Solange es angehalten ist, fragt es keine Routen ab.


Items
-----

traffic_destination
~~~~~~~~~~~~~~~~~~~

Ziel der Route: eine Adresse (``Hauptmarkt 1, Nürnberg``) oder Koordinaten ``Breite, Länge``
(``49.4539, 11.0775``, auch als Liste ``[49.4539, 11.0775]``). Ohne Angabe der Standort aus
``etc/smarthome.yaml``. Ein Item mit ``traffic_destination`` oder ``traffic_origin`` legt eine Route fest.

traffic_origin
~~~~~~~~~~~~~~

Start der Route, wie ``traffic_destination``. Ohne Angabe der Standort aus ``etc/smarthome.yaml``.

traffic_mode
~~~~~~~~~~~~

Verkehrsmittel der Route, ohne Angabe ``drive``. Die Verkehrslage berücksichtigt die Routes API nur bei
``drive`` und ``two_wheeler``.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Wert
     - Verkehrsmittel
   * - ``drive``
     - Auto, mit Verkehrslage
   * - ``two_wheeler``
     - Motorrad oder Roller, mit Verkehrslage
   * - ``bicycle``
     - Fahrrad
   * - ``walk``
     - zu Fuß
   * - ``transit``
     - öffentliche Verkehrsmittel

traffic_avoid
~~~~~~~~~~~~~

Liste dessen, was die Route meidet: ``tolls`` (Maut), ``highways`` (Autobahnen), ``ferries`` (Fähren). Nur bei
``drive`` und ``two_wheeler``.

traffic_value
~~~~~~~~~~~~~

Der Wert der Route, den das Item erhält. Die Route ist am Item selbst oder am nächsten Item darüber mit
``traffic_origin`` oder ``traffic_destination`` festgelegt.

.. list-table::
   :header-rows: 1
   :widths: 25 10 65

   * - Wert
     - Typ
     - Inhalt
   * - ``travel_time``
     - num
     - Reisezeit in Sekunden, bei ``drive`` und ``two_wheeler`` mit der aktuellen Verkehrslage
   * - ``travel_time_static``
     - num
     - Reisezeit in Sekunden ohne Verkehrslage
   * - ``delay``
     - num
     - Verzögerung durch die Verkehrslage in Sekunden (``travel_time`` - ``travel_time_static``, mindestens 0)
   * - ``distance``
     - num
     - Entfernung in Metern
   * - ``summary``
     - str
     - Kurzbeschreibung der Route, z.B. ``A3``
   * - ``warnings``
     - list
     - Hinweise zur Route, z.B. Mautstrecken
   * - ``instructions``
     - list
     - Fahranweisungen
   * - ``instructions_html``
     - str
     - Fahranweisungen als HTML, je Anweisung ein Absatz
   * - ``error``
     - str
     - Fehler der letzten Abfrage, leer wenn sie geklappt hat
   * - ``update``
     - bool
     - ``True`` fragt die Route ab; danach setzt das Plugin das Item auf ``False``


Struct
------

Das Struct ``traffic.route`` enthält für jeden Wert ein Item (``update``, ``travel_time``,
``travel_time_static``, ``delay``, ``distance``, ``summary``, ``warnings``, ``instructions``,
``instructions_html``, ``error``). Das Item, das das Struct nutzt, legt mit ``traffic_destination`` und/oder
``traffic_origin`` die Route fest.

.. code-block:: yaml

    verkehr:

        arbeit:
            struct: traffic.route
            traffic_destination: 'Hauptmarkt 1, Nürnberg'

            update:
                # werktags um 6:30 und 7:00 abfragen
                crontab:
                  - '30 6 * * 0,1,2,3,4 = 1'
                  - '0 7 * * 0,1,2,3,4 = 1'

            minuten:
                type: num
                eval: round(sh...travel_time() / 60)
                eval_trigger: ..travel_time

        oma:
            struct: traffic.route
            traffic_origin: 'Bahnhofstraße 5, Fürth'
            traffic_destination: '49.4539, 11.0775'
            traffic_avoid:
              - highways

        heimweg:
            # ohne traffic_destination: Ziel ist der Standort aus smarthome.yaml
            struct: traffic.route
            traffic_origin: 'Hauptmarkt 1, Nürnberg'

Mit ``struct: uzsu.child`` am Item ``update`` lassen sich die Abfragezeiten auch per UZSU in der Visu einstellen.
``cycle: '600 = 1'`` fragt die Route alle 10 Minuten ab.

Ohne Struct reichen einzelne Items:

.. code-block:: yaml

    arbeit:
        type: num
        traffic_destination: 'Hauptmarkt 1, Nürnberg'
        traffic_value: travel_time

        abfragen:
            type: bool
            traffic_value: update
            enforce_updates: true
            cycle: '900 = 1'


Logiken
-------

``get_route_info(origin, destination, alternatives=False, departure_time='now', mode='driving')`` fragt eine
beliebige Route ab, wie in Version 1 des Plugins. Die Funktion wartet auf die Antwort und liefert ein dict:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Schlüssel
     - Inhalt
   * - ``distance``
     - Entfernung in Metern
   * - ``duration``
     - Reisezeit in Sekunden ohne Verkehrslage
   * - ``duration_in_traffic``
     - Reisezeit in Sekunden mit Verkehrslage, nur bei ``driving`` (``drive``) und ``two_wheeler``
   * - ``summary``
     - Kurzbeschreibung der Route
   * - ``instructions``, ``html_instructions``
     - Fahranweisungen als Liste und als HTML
   * - ``warnings``, ``html_warnings``
     - Hinweise als Liste und als HTML
   * - ``start_address``, ``end_address``
     - Start und Ziel wie angegeben
   * - ``start_location_lat``, ``start_location_lon``, ``end_location_lat``, ``end_location_lon``
     - Koordinaten von Start und Ziel
   * - ``copyrights``
     - ``Google``

Mit ``alternatives=True`` liefert die Funktion eine Liste mit der Route und ihren Alternativen. Findet die
Routes API keine Route, ist das Ergebnis leer (``{}`` bzw. ``[]``); bei einem Fehler ist es ``None`` und der
Fehler steht im Log. ``departure_time`` ist ``'now'`` oder die Abfahrtszeit in Sekunden seit dem 1.1.1970 (UTC).
``mode`` ist ``driving``, ``walking``, ``bicycling``, ``transit`` oder ein Wert von ``traffic_mode``.

Eine Logik kann auch eine Route der Items abfragen: Sie setzt das Item mit ``traffic_value: update`` auf ``True``
und wartet, bis das Plugin es auf ``False`` zurücksetzt. Dann sind alle Werte der Abfrage gesetzt, bei einem Fehler
das Item mit ``traffic_value: error``.

.. code-block:: python

    route = sh.plugins.traffic.get_route_info('49.4520, 11.0767', 'Hauptmarkt 1, Nürnberg')
    if route:
        sh.verkehr.reisezeit(route.get('duration_in_traffic', route['duration']))


Web-Interface
-------------

Der Kopf zeigt die Sprache, den Timeout und die Zahl der Anfragen an die Routes API seit Mitternacht.

Der Reiter **Routen** listet alle Routen mit Start, Ziel, Verkehrsmittel, dem Ergebnis der letzten Abfrage und
einem etwaigen Fehler. **Abfragen** fragt eine Route sofort ab.

Im Reiter **Route testen** lässt sich eine beliebige Route abfragen, ohne Items anzulegen.


Umstieg von Version 1
---------------------

- Das Plugin nutzt die Routes API statt der Directions API. Der API-Key muss für die Routes API freigegeben sein.
- ``get_route_info()`` liefert dieselben Schlüssel wie bisher. ``copyrights`` ist ``Google``,
  ``start_address`` und ``end_address`` sind der angegebene Start und das angegebene Ziel, da die Routes API
  keine Adressen liefert.
- Statt einer Logik, die ``get_route_info()`` aufruft und Items setzt, können die Routen an Items festgelegt
  werden (siehe `Items`_ und `Struct`_).
