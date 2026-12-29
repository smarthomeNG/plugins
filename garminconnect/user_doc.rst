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
Tages an. Das optionale Struct ``garminconnect.lifetime`` ergänzt Garmin-
Gesamtwerte::

    garmin_connect:
        struct:
            - garminconnect.daily
            - garminconnect.lifetime
            - garminconnect.lifetime_activities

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

Die Gesamtwerte ``lifetime_distance_meters``, ``lifetime_kilocalories`` und
``lifetime_steps`` sowie ``lifetime_active_days`` werden von Garmin unabhängig vom ausgewählten Datum
abgerufen. Die Distanz wird in Metern und die Energie in Kilokalorien geliefert.
Welche Zeiträume Garmin berücksichtigt, bestimmt Garmin selbst. Fehlende oder
ungültige Gesamtwerte überschreiben vorhandene Itemwerte nicht.

Das Struct ``garminconnect.lifetime_activities`` enthält Summen und Mittelwerte
der aufgezeichneten Aktivitäten für Distanz, Dauer, Kalorien, Höhengewinn und
Bewegungsdauer sowie den Mittelwert der mittleren Pulswerte pro Aktivität.
Distanz und Höhengewinn sind in Metern, Dauer und Bewegungsdauer in Sekunden.
Diese Werte beziehen sich auf aufgezeichnete Aktivitäten und sind nicht mit
den Garmin-Gesamtwerten für den gesamten Alltag gleichzusetzen. Bei fehlenden
Messwerten bleiben die bisherigen Itemwerte erhalten. Mit ``database: init``
können die einzelnen numerischen Items in der Datenbank gespeichert werden.
Im Webinterface werden die Aktivitätswerte auf der Seite ``Aktivitäten gesamt``
zusätzlich nach Aktivitätsart aufgeschlüsselt. Garmin bestimmt, welche
Kennzahlen verfügbar sind. Der Durchschnittspuls wird als Mittelwert der
Aktivitätspulswerte angezeigt; eine Summe ist nicht sinnvoll.

Das Struct enthält außerdem die Gesamtzahlen für Radfahren, Laufen, Wandern,
Gehen, Schwimmen und Wassersport. Garmin gruppiert dabei die zugehörigen Unterarten;
Wandern, Gehen, Schwimmen und Wassersport sind getrennte Gruppen. Die Werte umfassen bereits aufgezeichnete
Aktivitäten. Fehlt eine Gruppe und stimmen die Gruppenzahlen mit der
Gesamtzahl überein, wird ihre Anzahl als Null gesetzt. Bei unvollständigen
oder ungültigen Daten bleibt der bisherige Itemwert erhalten. Mit ``database: init``
werden künftige Änderungen gespeichert; frühere Datenbankeinträge werden nicht
nachträglich erzeugt. Die Anzahl ist auch im Webinterface sichtbar.

Fehlende numerische Felder in einer erfolgreichen Antwort werden als ``0``
gesetzt (nur Tageswerte). Eine Null bedeutet daher nicht zwingend, dass tatsächlich keine
Aktivität stattgefunden hat. Schlägt die Abfrage fehl, behalten die Items
ihren letzten Wert. Fehler werden im Log ausgegeben.

Webinterface
============

Der Tagesüberblick zeigt die Statistiken und einen Pulsverlauf. Über die
Datumsauswahl im Tagesüberblick oder auf der Seite ``Aktivitäten`` können auch
Daten anderer Tage angezeigt werden. Die Seite ``Aktivitäten`` zeigt die
Einzelaktivitäten und deren Summen für das gewählte Datum. Zeitdauern werden
auf Sekunden und Distanzen auf Meter gerundet dargestellt; die Distanz wird in
Kilometern und Metern angezeigt. Auf der Seite ``Aktivitäten gesamt`` werden
Dauern in Tagen, Stunden, Minuten und Sekunden dargestellt. Die Datumsauswahl im Webinterface ändert keine
Items: diese enthalten weiterhin die Daten des aktuellen Tages beziehungsweise
die Gesamtwerte. Die Gesamtwerte im Tagesüberblick werden unabhängig vom
gewählten Datum geladen. Die Seite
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
Auf breiten Bildschirmen stehen sie rechts neben den Tages- und Gesamtwerten.

Plugin-Funktionen
=================

Die Funktionen ``get_stats(date_str)``, ``get_heart_rates(date_str)`` und
``get_activities(date_str)`` liefern Daten für das angegebene Datum. Ohne Datum
wird der aktuelle Tag verwendet. Das Datum kann beispielsweise als
``yyyy-mm-dd`` oder ``dd.mm.yyyy`` angegeben werden. ``get_activities``
liefert die Aktivitätsliste und deren Summen als Dictionary; bei einem
Anmeldefehler liefern die Funktionen ``None``. Aktivitäten werden direkt für
den gewählten Tag abgefragt, auch wenn dieser weit zurückliegt.
Auf der Seite ``Plugin-API`` zeigt ein Beispiel den Aufruf aus einer Logik;
``PLUGIN_CONFIG`` steht dabei für den Namen des Plugin-Abschnitts.
