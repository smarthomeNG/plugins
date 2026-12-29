.. index:: Plugins; garminconnect
.. index:: garminconnect

garminconnect
=============

Das Plugin ruft Tagesstatistiken, Pulswerte und Aktivitäten aus Garmin Connect
ab. Für den Zugriff werden ein Garmin-Connect-Konto und eine Internetverbindung
benötigt. Das Python-Paket ``garminconnect`` ist in den Plugin-Anforderungen
aufgeführt. Das Plugin benötigt mindestens Python 3.12.

Konfiguration
=============

Beispiel für ``etc/plugin.yaml``::

    garminconnect:
        plugin_name: garminconnect
        email: 'name@example.com'
        password: 'passwort'
        is_cn: false
        cycle: 3600

``email`` und ``password`` sind die Zugangsdaten des Garmin-Connect-Kontos.
``is_cn`` aktiviert die Nutzung von Garmin Connect in China und ist
standardmäßig ``false``. ``cycle`` bestimmt das Abfrageintervall in Sekunden;
der Standardwert beträgt 3600 Sekunden.

Items
=====

Das Struct ``garminconnect.daily`` legt Items für die Daten des aktuellen
Tages an::

    garmin_connect:
        struct: garminconnect.daily

Alternativ können einzelne Items mit dem Attribut ``garmin`` definiert
werden::

    garmin_connect:
        schritte:
            type: num
            garmin: total_steps

Die verfügbaren numerischen Werte sind:

* ``total_kilocalories`` und ``active_kilocalories``: Gesamt- und
  Aktivenergie in Kilokalorien.
* ``total_steps``: Anzahl der Schritte.
* ``total_distance_meters``: Gesamtstrecke in Metern.
* ``highly_active_seconds``, ``active_seconds``,
  ``moderately_active_seconds``, ``sedentary_seconds`` und
  ``sleeping_seconds``: Zeiten in Sekunden. Falls Garmin für die moderate
  Aktivität nur ``moderateIntensityMinutes`` liefert, wird dieser Wert in
  Sekunden umgerechnet.
* ``average_stress_level``: durchschnittlicher Stresslevel.
* ``resting_heart_rate``, ``min_heart_rate`` und ``max_heart_rate``:
  Ruhepuls sowie niedrigster und höchster Puls in Schlägen pro Minute.

``activities`` ist ein Item vom Typ ``dict``. Es enthält ``date``, die
Liste ``activities`` und ``totals`` mit Anzahl (``count``), Distanz
(``distance`` in Metern), Kilokalorien (``calories`` in kcal), Dauer (``duration`` in
Sekunden) und Schritten (``steps``). Die Summen beziehen sich auf die
gelieferten Aktivitäten, nicht auf die Tagesgesamtwerte.

Fehlende numerische Felder in einer erfolgreichen Antwort werden als ``0``
gesetzt. Eine Null bedeutet daher nicht zwingend, dass tatsächlich keine
Aktivität stattgefunden hat. Schlägt die Abfrage fehl, behalten die Items
ihren letzten Wert. Fehler werden im Log ausgegeben.

Tageswerte in der Datenbank speichern
-----------------------------------

Für die Speicherung wird ein konfiguriertes und aktives ``database``-Plugin
benötigt. Separate Verlaufsitems übernehmen um 23:59:59 Uhr den zuletzt
abgefragten Wert. Die laufend aktualisierten Garmin-Items selbst erhalten
kein ``database``-Attribut. Beispiel für die Schritte::

    garmin_connect:
        struct: garminconnect.daily
        history:
            total_steps:
                type: num
                garmin_history: total_steps
                eval: sh.garmin_connect.total_steps()
                crontab: '59 59 23 * * *'
                enforce_change: true
                database: init
                database_write_on_shutdown: false

Für weitere numerische Werte kann das Verlaufsitem mit passendem Itemnamen und
``eval``-Ausdruck wiederholt werden. ``enforce_change`` ermöglicht einen
Eintrag auch bei gleichem Wert an aufeinanderfolgenden Tagen. ``database: init``
stellt den letzten gespeicherten Wert beim Start wieder her;
``database_write_on_shutdown: false`` unterdrückt die zusätzliche Speicherung
beim Beenden.

Der Schnappschuss verwendet den letzten verfügbaren Itemwert, nicht zwingend
einen frisch von Garmin abgerufenen Endstand. Synchronisiert das Gerät oder
Garmin später, fehlen diese Daten im Schnappschuss. Ist SmartHomeNG zum
Ausführungszeitpunkt nicht verfügbar, wird die Aufzeichnung nicht nachgeholt.
Bei einem Fehler beim Abruf kann ein veralteter Wert gespeichert werden. Das
``database``-Plugin puffert Schreibvorgänge; die tatsächliche Speicherung kann
später erfolgen. Initialisierung und Datenbankverwaltung können zusätzliche
Einträge erzeugen.

Historische Tageswerte korrigieren
---------------------------------

Nach einer verspäteten Synchronisation kann im Tagesüberblick ein vergangener
Tag ausgewählt und mit ``Gespeicherten Tag aktualisieren`` erneut von Garmin
abgerufen werden. Nach Bestätigung werden nur die numerischen Verlaufsitems
mit ``garmin_history`` korrigiert. Das Attribut benennt denselben Tageswert wie
``garmin``; beide Attribute dürfen nicht auf demselben Item stehen. Für alle
Verlaufsitems das passende ``garmin_history`` ergänzen. Die laufenden Items,
der aktuelle Wert der Verlaufsitems und der neueste Datenbankwert bleiben
unverändert.

Standardmäßig wird das zuständige ``database``-Plugin automatisch aus den
registrierten Datenbank-Callbacks der Verlaufsitems ermittelt. Damit werden
auch abweichende Konfigurationsnamen wie ``database_timescale`` und
instanzbezogene Itemattribute berücksichtigt, ohne die Plugin-Konfiguration
lesen zu müssen. Alle Verlaufsitems müssen eindeutig demselben aktiven
Datenbank-Plugin zugeordnet sein; fehlende, mehrdeutige oder unterschiedliche
Zuordnungen werden vor dem Abruf und vor Datenbankänderungen abgelehnt.
``database_plugin`` bleibt als optionaler Konfigurationsname zur expliziten
Auswahl verfügbar; auch dann muss das Plugin für jedes Verlaufsitem einen
Callback registriert haben. Der Standardwert ist leer.

Korrigiert wird ein einzelner gespeicherter Schnappschuss in der letzten
Sekunde des Tages. Er muss abgeschlossen sein und einen späteren Eintrag
besitzen. Fehlende Schnappschüsse werden um 23:59:59 Uhr nur zwischen einem
abgeschlossenen Vorgänger und einem späteren Eintrag ergänzt. Dabei wird das
Vorgängerintervall nötigenfalls verkürzt und das neue Intervall bis zum
Folgeeintrag angelegt. Die Zeitgrenzen verwenden die SmartHomeNG-Zeitzone,
auch an Tagen mit Zeitumstellung.

Der neueste oder noch offene Schnappschuss wird ausdrücklich übersprungen,
da gepufferte Schreibvorgänge eine Korrektur wieder überschreiben könnten.
Das kann auch gestern betreffen, bis der nächste nächtliche Schnappschuss
gespeichert ist. Fehlende oder ungültige Garmin-Werte werden nicht durch
Nullen ersetzt. Das Webinterface zeigt pro Item, ob es aktualisiert, ergänzt
oder mit Begründung übersprungen wurde. Datenbankfehler brechen die gemeinsame
Transaktion ab. Das database-Plugin selbst wird nicht verändert.

Webinterface
============

Der Tagesüberblick zeigt die Statistiken und einen Pulsverlauf. Über die
Datumsauswahl im Tagesüberblick oder auf der Seite ``Aktivitäten`` können auch
Daten anderer Tage angezeigt werden. Die Seite ``Aktivitäten`` zeigt die
Einzelaktivitäten und deren Summen für das gewählte Datum. Zeitdauern werden
auf Sekunden und Distanzen auf Meter gerundet dargestellt; die Distanz wird in
Kilometern und Metern angezeigt. Die Datumsauswahl im Webinterface ändert keine
Items: diese enthalten weiterhin die Daten des aktuellen Tages. Die Seite
``Items`` zeigt die Typen und aktuell gespeicherten Werte aller dem Plugin
zugeordneten Items. Das Aktivitäten-Dictionary wird als aufklappbares,
formatiertes JSON angezeigt. Beim Öffnen der Seite und über die Schaltfläche
``Items aktualisieren`` werden die Werte erneut aus SmartHomeNG gelesen, ohne
eine Garmin-Abfrage auszulösen. Pulsverlauf und Aktivitäten werden
nach dem Tagesüberblick geladen. Das Plugin verwendet die angemeldete
Garmin-Sitzung für weitere Abfragen wieder; bei einem Authentifizierungsfehler
wird sie bei der nächsten Abfrage neu aufgebaut.

Weitere Diagramme zeigen die Aktivitätszeiten in Stunden, aktive und übrige
Kilokalorien sowie die Dauer der einzelnen Aktivitäten in Minuten. Aktivitätszeiten
können sich überschneiden und werden daher nicht als Anteile eines Tages dargestellt.
Schritte, Stress und Body Battery im Tagesverlauf werden über drei zusätzliche
Garmin-Abfragen im Hintergrund geladen. Die Schritte zeigen die Werte pro
geliefertem Zeitintervall, nicht eine kumulierte Tagessumme. Fehlende Daten werden
gekennzeichnet; negative Garmin-Platzhalter werden nicht als Messwerte dargestellt.
Im Stressdiagramm werden die vorhandenen Messpunkte über fehlende Werte hinweg
verbunden. Diese Verbindungen sind keine Messwerte. Im Body-Battery-Verlauf
bleiben Lücken erhalten.
Alle Diagramme beziehen sich auf das ausgewählte Datum und ändern keine Items.

Plugin-Funktionen
=================

Die Funktionen ``get_stats(date)``, ``get_heart_rates(date)`` und
``get_activities(date)`` liefern Daten für das angegebene Datum. Ohne Datum
wird der aktuelle Tag verwendet. Das Datum kann beispielsweise als
``yyyy-mm-dd`` oder ``dd.mm.yyyy`` angegeben werden. ``get_activities``
liefert die Aktivitätsliste und deren Summen als Dictionary; bei einem
Anmeldefehler liefern die Funktionen ``None``.
