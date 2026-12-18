.. index:: Plugins; vacations (Deutsche Schulferien)
.. index:: vacations
.. index:: Ferien; vactions

vacations
#########

Konfiguration
=============

Die Informationen zur Konfiguration des Plugins sind unter :doc:`/plugins_doc/config/vacations` beschrieben.

Datenquelle
-----------

Das Plugin ruft die verfügbaren Jahre von der `Deutsche Schulferien API
<https://github.com/maxleistner/deutsche-schulferien-api>`_ ab. Der bisherige Parameter
``api_url`` für einen eigenen Ferien-API-Server wird nicht mehr verwendet und kann aus
der Plugin-Konfiguration entfernt werden. Die Daten stehen unter der Lizenz
`CC BY-SA 4.0 <https://creativecommons.org/licenses/by-sa/4.0/>`_.

Bei jedem Abruf lädt das Plugin die verfügbaren Jahre und fragt für jedes Jahr die Ferien
aller Bundesländer gemeinsam ab. Bei acht verfügbaren Jahren sind das acht API-Anfragen
pro Zyklus; der Standardzyklus beträgt sechs Stunden.

``get_vacation()`` liefert ein plugin-eigenes ``Vacation``-Objekt mit den Attributen
``start``, ``end``, ``year``, ``province_code``, ``name``, ``short_name``, ``full_name`` und
``slug``. ``short_name`` und ``name`` enthalten den Namen aus der API, beispielsweise
``osterferien``. ``full_name`` ergänzt Bundesland und Jahr, beispielsweise
``Osterferien Bayern 2027``. ``get_vacation_name()`` liefert weiterhin den kurzen Namen
mit großem Anfangsbuchstaben. Das Objekt stammt nicht mehr aus dem Python-Paket
``ferien-api``; das bisherige Attribut ``state_code`` heißt jetzt ``province_code``.

Bundesländer
------------

Die API-Funktionen ``get_vacation()``, ``get_vacation_name()`` und ``is_vacation()``
akzeptieren für ``province`` folgende Kürzel. Ohne Angabe wird ``province`` aus
``etc/holidays.yaml`` verwendet.

* ``BW``: Baden-Württemberg
* ``BY``: Bayern
* ``BE``: Berlin
* ``BB``: Brandenburg
* ``HB``: Bremen
* ``HH``: Hamburg
* ``HE``: Hessen
* ``MV``: Mecklenburg-Vorpommern
* ``NI``: Niedersachsen
* ``NW``: Nordrhein-Westfalen
* ``RP``: Rheinland-Pfalz
* ``SL``: Saarland
* ``SN``: Sachsen
* ``ST``: Sachsen-Anhalt
* ``SH``: Schleswig-Holstein
* ``TH``: Thüringen


Web Interface
=============

Das vacations Plugin verfügt über ein Webinterface, mit dessen Hilfe die Daten des Plugins
übersichtlich dargestellt werden.

.. important::

   Das Webinterface des Plugins kann mit SmartHomeNG v1.4.2 und davor **nicht** genutzt werden.
   Es wird dann nicht geladen. Diese Einschränkung gilt nur für das Webinterface. Ansonsten gilt
   für das Plugin die in den Metadaten angegebene minimale SmartHomeNG Version.


Aufruf des Webinterfaces
------------------------

Das Plugin kann aus dem backend aufgerufen werden. Dazu auf der Seite Plugins in der entsprechenden
Zeile das Icon in der Spalte **Web Interface** anklicken.

Außerdem kann das Webinterface direkt über ``http://smarthome.local:8383/vacations`` aufgerufen werden.


Beispiele
---------

Folgende Informationen können im Webinterface angezeigt werden:

Oben rechts werden allgemeine Parameter zum Plugin angezeigt.

Im ersten Tab werden die Feriendaten angezeigt, die das vacations Plugin bereitstellt:
Der Jahresfilter gilt für alle Bundesländer und zeigt standardmäßig alle Jahre an.
Ferien, die das aktuelle Datum einschließen, werden farblich hervorgehoben.

.. image:: assets/webif1.jpg
   :class: screenshot

Im zweiten Tab wird die API des vacations Pluggins angezeigt. Die Funktionen können bspw. aus einer Logik heraus zur
Bedatung von Items genutzt werden:

.. image:: assets/webif2.jpg
   :class: screenshot


