.. index:: Plugins; homeconnect
.. index:: homeconnect

===========
homeconnect
===========

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left

Das Plugin bindet Hausgeräte an, die über die
`BSH/Siemens HomeConnect-Schnittstelle <https://www.home-connect.com/>`_ verwaltet werden. Der
Zugriff erfolgt per OAuth2.

Voraussetzungen
================

Für den Zugriff wird neben einem regulären HomeConnect-Konto eine Registrierung als Entwickler
unter `developer.home-connect.com <https://developer.home-connect.com/>`_ benötigt, um eine
**Client ID** und ein **Client Secret** zu erhalten.

Konfiguration
=============

Die Informationen zur Konfiguration des Plugins sind unter :doc:`/plugins_doc/config/homeconnect`
beschrieben.

Web Interface
=============

Über das Webinterface wird der OAuth2-Autorisierungsprozess gestartet und der aktuelle
Token-Status angezeigt. Der Kopfbereich zeigt den Abfragezyklus in Sekunden. Client ID und
Client Secret sind zunächst maskiert und lassen sich anzeigen oder kopieren.

.. important::

   Ohne eine erfolgreiche OAuth2-Autorisierung über das Webinterface liefert das Plugin keine
   Daten. Läuft der Access Token ab, erneuert das Plugin ihn vor der nächsten Anfrage selbst
   mit dem Refresh Token. Schlägt die Erneuerung fehl, wird eine Warnung protokolliert und im
   nächsten Zyklus erneut versucht. Ist der Refresh Token ungültig geworden, muss der
   Autorisierungsprozess über das Webinterface wiederholt werden.

Der Tab **OAuth2 Daten** enthält den Link zum Start der Autorisierung sowie Ablaufzeit, Scope und
Refresh Token des aktuellen Tokens.

Der Tab **Plugin-API** listet die vom Plugin bereitgestellten, aus Logiken aufrufbaren Funktionen
mit Beschreibung und Parametern auf.

Ein Programm kann beispielsweise aus einer Logik gestartet werden:

.. code-block:: python

   homeconnect = sh.plugins.get('homeconnect')
   result = homeconnect.start_program('HA-ID-AUS-DEM-WEBINTERFACE', 'Dishcare.Dishwasher.Program.Eco50')

Die verfügbaren Programmschlüssel stehen im Item ``available_programs`` oder in der Funktion
``get_programs_available(ha_id)``. Optional nimmt ``start_program`` als drittes Argument eine Liste
von Options-Dictionaries mit ``key`` und ``value`` entgegen. Bei Erfolg liefert die Funktion das
Antwort-Dictionary der API, bei einer leeren Antwort ``{}``; das bestätigt die Annahme der Anfrage,
nicht den tatsächlichen Start des Geräts. Ein Fehler beim Start liefert ``''``, eine unbekannte
haId ``None``; beide Fälle werden protokolliert. Fehler beim Abrufen der Geräteliste können als
Ausnahme weitergegeben werden.

Der Start setzt die entsprechenden Home-Connect-Berechtigungen und die Freigabe am Gerät voraus.
Welche Programme und Optionen verfügbar sind und ob ein Fernstart möglich ist, hängt vom Gerät
und dessen Zustand ab.

Mit ``stop_program(ha_id, program_key, options=None)`` kann das aktuell aktive Programm gestoppt
werden. ``program_key`` und ``options`` bleiben aus Kompatibilitätsgründen in der Signatur, werden
beim Stoppen aber nicht verwendet. Die Rückgabewerte entsprechen denen von ``start_program``.

Der Tab **Geräte** zeigt die über HomeConnect registrierten Geräte, einschließlich der
**haId**, die für die Item-Attribute **ha_id** benötigt wird. Programme und ihre Optionen werden
dort als strukturierte Werte angezeigt. **Alle Programme** zeigt alle von Home Connect gemeldeten
Programme; **Verfügbare Programme** zeigt nur die aktuell verfügbaren Programme.
Das Webinterface ist auf Deutsch, Englisch und Französisch übersetzt.

Geschirrspüler-Items
===================

Der Struct ``homeconnect.dishwasher`` legt Items für die Verbindung, den
Betriebs- und Türzustand, die verfügbaren, aktiven und ausgewählten Programme sowie deren Optionen an.
Das Plugin überträgt keine Änderungen dieser Items an das Gerät; in Visualisierungen sind sie
schreibgeschützt.
Alle vom Gerät gemeldeten Statuswerte stehen zusätzlich im Dictionary ``statuses``. Das
Dictionary verwendet die Home-Connect-Schlüssel; die Werte enthalten die jeweiligen Messwerte.
``remaining_program_time`` wird in Sekunden und ``program_progress`` in Prozent angegeben.
``is_running`` und ``door_closed`` leiten per Item-Eval aus den Status-Strings ab, ob das
Gerät läuft beziehungsweise die Tür geschlossen ist; sie erscheinen auch in der Item-Liste des
Webinterfaces. Ein fehlender Status löst keine
Aktualisierung des zugehörigen Bool-Items aus.
Welche Werte verfügbar sind, hängt vom Gerät und den erteilten Berechtigungen ab.

Die haId wird am Struct-Item oder an jedem einzelnen Item angegeben:

.. code-block:: yaml

   dishwasher:
       struct: homeconnect.dishwasher
       ha_id: 'HA-ID-AUS-DEM-WEBINTERFACE'

Die Daten werden im konfigurierten ``cycle`` abgefragt. Ist kein Programm aktiv, wird
``active_program`` geleert; die letzten numerischen Werte und Optionen bleiben erhalten.
Bei fehlenden Daten oder Verbindungsfehlern bleiben die betreffenden Items unverändert.

Der Standardwert für ``cycle`` beträgt 600 Sekunden. Mit dem vollständigen Geschirrspüler-Struct
erzeugt ein verbundenes Gerät bis zu fünf API-Anfragen pro Zyklus, also 720 Anfragen pro Tag.
Weitere Geräte, Plugin-Funktionen und das Webinterface können zusätzliche Anfragen erzeugen. Das
Intervall muss daher gegebenenfalls erhöht werden, um das API-Limit einzuhalten. Ein ausdrücklich
konfigurierter ``cycle`` überschreibt den Standardwert. Eine bereits erreichte API-Sperre endet
erst nach der von Home Connect gemeldeten Wartezeit.
