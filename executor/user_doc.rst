.. index:: Plugins; executor
.. index:: executor

========
executor
========


.. image:: webif/static/img/plugin_logo.svg
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left

Einführung
~~~~~~~~~~

Das executor Plugin kann genutzt werden, um **Python Code** (z.B. für **Logiken**) zu testen.

.. important::

  Seien Sie sich bewusst, dass die Aktivierung dieses Plugins ein Sicherheitsrisiko darstellen könnte.
  Wenn andere Personen Zugriff auf die Web-Schnittstelle erhalten,
  kann man das ganze SmartHomeNG-Biest kontrollieren. Seien Sie also vorsichtig!!!


Konfiguration
=============

Das Aktivieren des Plugins ist ausreichend. Optional kann mit dem Parameter ``scripts`` in der ``etc/plugin.yaml``
ein Verzeichnis für Skripte angegeben werden, relativ zum Verzeichnis *var*. Ohne Angabe ist das ``executor_scripts``.

Der Parameter ``script_entries`` hat keine Funktion mehr, da sich die Skriptliste dem verfügbaren Platz anpasst.
Er darf in bestehenden Konfigurationen stehen bleiben.

Webinterface
============

Links stehen die gespeicherten Skripte und die mitgelieferten Beispiele. Die Liste lässt sich durchsuchen und sortieren.
Ein Klick auf einen Eintrag lädt das Skript in den Editor. Beispiele können geladen, aber nicht geändert oder gelöscht werden.
Beim Speichern eines Beispiels entsteht eine Kopie im Skriptverzeichnis.

*Speichern* oder Strg+S legt den Code unter dem angegebenen Dateinamen im Skriptverzeichnis ab. Ein Punkt neben dem Dateinamen
zeigt nicht gespeicherte Änderungen an. Vor dem Überschreiben einer anderen Datei, vor dem Löschen und vor dem Verwerfen von
Änderungen fragt das Webinterface nach.

*Ausführen* oder Strg+Enter sendet den Code an SmartHomeNG und führt ihn dort aus. Das kann gerade bei Datenbankabfragen
recht lange dauern. Ausgaben mit ``print`` und ``logger`` erscheinen unten, während der Code noch läuft. So lässt sich mit eigenen
Ausgaben der Fortschritt verfolgen. Der Code läuft auch weiter, wenn die Seite geschlossen wird. Am Ende wird die Laufzeit angezeigt, bei einem Fehler außerdem der Traceback, und
die Zeile wird im Editor markiert.

*Abbrechen* beendet den laufenden Code vor der nächsten Python-Anweisung. Wartet der Code gerade, zum Beispiel auf
eine Datenbankabfrage oder mit ``time.sleep()``, endet er erst danach. Bis dahin steht dort *Wird abgebrochen*. Bereits ausgeführte Schritte
werden nicht rückgängig gemacht, und selbst gestartete Threads laufen weiter. ``finally`` Blöcke werden noch ausgeführt.
Fängt der Code den Abbruch ab und läuft weiter, kann er nach fünf Sekunden erneut abgebrochen werden.

Weitere Tasten im Editor:

- Strg+Leertaste: Items und Pluginfunktionen vorschlagen, die den Text vor dem Cursor enthalten
- Strg+/: Zeilen aus- oder einkommentieren
- Strg+Q: Block ein- oder ausklappen

Umgebung des Codes
==================

Der Code läuft wie eine Logik in einem gemeinsamen Namensraum. Wie in einer Logik stehen ``sh``, ``items``, ``shtime``, ``env``,
``mqtt``, ``logger`` und ``trigger`` bereit, außerdem die Module ``time``, ``datetime``, ``random``, ``json``, ``pprint`` und ``logging``.
``exit()`` beendet den Code.

Unterschiede zu einer Logik:

- ``logic`` und ``logics`` gibt es nicht.
- ``logger`` schreibt in das Ergebnis und nicht in die Logdateien. Es werden alle Level angezeigt.
- ``trigger`` enthält nur feste Werte, ``trigger['by']`` ist ``Executor``.
- Ausgaben mit ``print`` aus selbst gestarteten Threads erscheinen nicht im Ergebnis, Ausgaben mit ``logger`` schon,
  solange der Code noch läuft.

Beispiel Python Code
====================

Sowohl ``logger`` als auch ``print`` funktionieren für die Ausgabe von Ergebnissen.
Die Idee ist, dass Logiken mehr oder weniger 1:1 kopiert und getestet werden können.


Loggertest
----------

.. code-block:: python

    logger.warning("Eine Warnung")
    logger.info("Eine Info")
    logger.debug("Eine Debugmeldung")
    logger.error("Eine Fehlermeldung")


Datenserien für ein Item ausgeben
---------------------------------

Abfragen von Daten aus dem database plugin für ein spezifisches Item:

.. code-block:: python

    import json

    def myconverter(o):
        import datetime
        if isinstance(o, datetime.datetime):
          return o.__str__()
    data = sh.<your item here>.series('max','1d','now')
    pretty = json.dumps(data, default = myconverter, indent = 2, separators=(',', ': '))
    print(pretty)


würde in folgendem Ergebnis münden:

.. code-block:: json

    {
      "sid": "ArbeitszimmerOG.Raumtemperatur|max|1d|now|100",
      "cmd": "series",
      "update": "2019-11-09 17:54:22.205668+01:00",
      "params": {
        "sid": "ArbeitszimmerOG.Raumtemperatur|max|1d|now|100",
        "update": true,
        "start": 1573317598203,
        "end": "now",
        "func": "max",
        "item": "ArbeitszimmerOG.Raumtemperatur",
        "step": 864000
      },
      "series": [
        [
          1573231198203,
          21.0
        ],
        [
          1573232535421,
          21.2
        ]
      ]
    }


Zählen der Datensätze in der Datenbank
--------------------------------------

Das folgende Snippet zeigt alle Datenbank-Items an und zählt die Einträge in der Datenbank. Vorsicht: Dies kann sehr lange dauern, wenn Sie eine große Anzahl von Einträgen mit Datenbankattributen haben.

.. code-block:: python

    from lib.item import Items
    items = Items.get_instance()
    myfiller = "                                                            "
    allItems = items.return_items()
    for myItem in allItems:
        if not hasattr(myItem,'db'):
            continue
        mycount = myItem.db('countall', 0)
        print (myItem.property.name + myfiller[0:len(myfiller)-len(myItem.property.name)]+ ' - Anzahl Datensätze :'+str(mycount))
