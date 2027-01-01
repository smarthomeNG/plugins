.. index:: Plugins; tankerkoenig
.. index:: tankerkoenig

============
tankerkoenig
============

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left


Anforderungen
=============

Es wird ein persönlicher API-Key von Tankerkönig benötigt. Dafür muss man sich unter
https://creativecommons.tankerkoenig.de
registrieren.

.. important::

   Tankerkönig erlaubt nur eine begrenzte Anzahl an Anfragen. Es sollten nicht zu häufig
   und nicht für zu viele Tankstellen gleichzeitig Daten abgefragt werden - siehe
   https://creativecommons.tankerkoenig.de/#techInfo. Für Hausautomationen ist höchstens eine
   Abfrage alle 5 Minuten erlaubt, ``price_update_cycle`` sollte also mindestens 300 sein. Andernfalls
   kann der API-Key gesperrt werden. Stammdaten einer Tankstelle (Name,
   Adresse, ...) ändern sich praktisch nie und sollten deshalb einmalig gespeichert werden
   (z.B. in einem Item oder einer eigenen Datenhaltung), statt sie bei jeder Preisabfrage
   erneut mit abzurufen. Andernfalls kann es zu einer Kontaktaufnahme durch Tankerkönig
   wegen unangemessener Nutzung der Schnittstelle kommen.


Konfiguration
=============

Diese Plugin Parameter und die Informationen zur Item-spezifischen Konfiguration des Plugins sind
unter :doc:`/plugins_doc/config/tankerkoenig` beschrieben.

Am einfachsten wird eine Tankstelle mit dem mitgelieferten Struct angelegt. Die ID der Tankstelle findet man zum
Beispiel mit der Funktion ``get_petrol_stations`` (siehe Beispiele).

.. code:: yaml

    tankstelle:
        type: str
        tankerkoenig_id: 24a381e3-0d72-416d-bfd8-b2f65f6e5802
        tankerkoenig_attr: name
        struct: tankerkoenig.petrol_station

Geschlossene Tankstellen melden keine Preise. Die Items behalten dann den letzten Preis, ob die Tankstelle geöffnet ist,
zeigt das Item mit ``tankerkoenig_attr: Open``. Auch wenn Tankerkönig nicht erreichbar ist, bleiben alle Werte
unverändert. Der Ausfall und sein Ende werden je einmal im Log gemeldet.

Die Stammdaten werden nach dem Start und danach im Abstand von ``details_update_cycle`` abgefragt. Fehlen sie wegen eines
Fehlers, wird die Abfrage stündlich wiederholt.

Ein Item mit ``tankerkoenig_admin: update`` startet eine Preisabfrage, wenn es auf ``True`` gesetzt wird, und wird danach
zurückgesetzt.


Beispiele
=========

Günstigste Tankstelle im Umkreis ermitteln und in Items schreiben:

.. code:: python

    cheapest = sh.plugins.tankerkoenig.get_petrol_stations(sh._lat, sh._lon, 'diesel', 'price', rad='10')
    sh.petrol_station.cheapest.name(cheapest[0]['name'])
    sh.petrol_station.cheapest.isOpen(cheapest[0]['isOpen'])
    sh.petrol_station.cheapest.price(cheapest[0]['price'])

Mit ``'all'`` statt ``'diesel'`` enthält das Ergebnis die Preise aller Sorten in ``e5``, ``e10`` und ``diesel`` statt in
``price`` und ist nach Entfernung sortiert. Findet sich keine Tankstelle oder schlägt die Abfrage fehl, ist die Liste leer.

Daten einer bekannten, per ID referenzierten Tankstelle abrufen:

.. code:: python

    detail = sh.plugins.tankerkoenig.get_petrol_station_detail(sh.petrol_station.DemoBavariaPetrol.conf['tankerkoenig_id'])
    sh.petrol_station.DemoBavariaPetrol.name(detail['name'])
    sh.petrol_station.DemoBavariaPetrol.isOpen(detail['isOpen'])
    sh.petrol_station.DemoBavariaPetrol.diesel(detail['diesel'])


Web Interface
=============

Das Webinterface hat zwei Reiter. Reiter 1 zeigt die verbundenen Items und deren Werte, Reiter 2 die Tankstellen mit
Preisen, Status und Öffnungszeiten. Mit dem Button **Preise jetzt abfragen** werden die Preise sofort aktualisiert.
