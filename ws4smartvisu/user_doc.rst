.. index:: Plugins; ws4smartvisu
.. index:: ws4smartvisu
.. index:: smartVISU; Webserver

============
ws4smartvisu
============

Das Plugin stellt einen Webserver für die Visualisierung
`smartVISU <https://github.com/Martin-Gleiss/smartvisu>`_ bereit. Ein eigener Webserver wie Apache oder nginx
ist damit nicht nötig. Es wird nur die CGI-Variante von PHP (``php-cgi``) gebraucht, die das Plugin für jeden
Aufruf einer PHP-Datei startet.

Der Webserver hat einen eigenen Port und ist von der Administrationsoberfläche unabhängig.

.. important::

    Wie bei einer Installation mit Apache oder nginx gibt es keine Anmeldung: Jeder, der den Port erreicht,
    kann die smartVISU bedienen und ihre Einstellungen ändern. Der Port darf deshalb nicht aus dem Internet
    erreichbar sein.


Anforderungen
=============

* PHP mit ``php-cgi``. Welche PHP-Version nötig ist, steht in der
  `Anleitung der smartVISU <https://github.com/Martin-Gleiss/smartvisu#system-requirements>`_.
* eine lokale Kopie der smartVISU
* das Modul ``websocket`` von SmartHomeNG, über das die smartVISU die Werte der Items erhält


Installation
============

PHP
---

Debian, Ubuntu und Raspberry Pi OS:

.. code-block:: bash

    sudo apt install php-cgi php-curl php-xml php-mbstring php-zip libawl-php

macOS mit Homebrew:

.. code-block:: bash

    brew install php

An der ``php.ini`` muss für das Plugin nichts geändert werden.

smartVISU
---------

Die smartVISU wird in ein Verzeichnis kopiert, das der Benutzer lesen und beschreiben kann, unter dem
SmartHomeNG läuft:

.. code-block:: bash

    git clone https://github.com/Martin-Gleiss/smartvisu.git /usr/local/smartvisu


Konfiguration
=============

Alle Parameter sind unter :doc:`/plugins_doc/config/ws4smartvisu` beschrieben.

plugin.yaml
-----------

.. code-block:: yaml

    ws4smartvisu:
        plugin_name: ws4smartvisu
        smartvisu_path: /usr/local/smartvisu
        # php_path: /opt/homebrew/bin/php-cgi
        # port: 8080

Die smartVISU ist danach unter ``http://<Rechner>:8080/`` erreichbar.

https
-----

Mit ``use_tls: true`` liefert das Plugin die smartVISU über https auf dem Port ``tls_port`` aus, der Port
``port`` wird dann nicht benutzt. Zertifikat und privater Schlüssel liegen im Verzeichnis ``etc``. Die
vorgegebenen Dateinamen sind dieselben wie beim Modul ``http``, beide können also dasselbe Zertifikat nutzen.

Können Zertifikat und Schlüssel nicht geladen werden, steht der Grund im Log und die smartVISU wird über http auf
dem Port ``port`` ausgeliefert.

.. note::

    Browser erlauben einer Seite, die über https geladen wurde, nur verschlüsselte Verbindungen. Deshalb muss
    TLS auch im Modul ``websocket`` aktiviert und in der smartVISU eingestellt werden.

pause_item
----------

Mit ``pause_item`` wird der Pfad eines Items vom Typ ``bool`` angegeben. Der Wert ``True`` hält den Webserver an,
``False`` startet ihn wieder.


Ausgelieferte Dateien
=====================

PHP-Dateien werden ausgeführt. Andere Dateien liefert das Plugin nur aus, wenn sie einen für Webseiten üblichen
Typ haben (HTML, CSS, JavaScript, JSON, CSV, PDF, Bilder, Schriften, Audio und Video). Alles andere wird als nicht
gefunden gemeldet, zum Beispiel ``config.ini``, ebenso Dateien und Verzeichnisse, deren Name mit einem Punkt
beginnt.


Fehlersuche
===========

Fehlermeldungen von PHP stehen im Log von SmartHomeNG, sofern in der ``php.ini`` kein ``error_log`` eingestellt
ist.

=============================  ======================================================================
Antwort des Webservers         Bedeutung
=============================  ======================================================================
502 Bad Gateway                ``php-cgi`` konnte nicht gestartet werden oder lieferte keine
                               gültige Antwort
504 Gateway Timeout            Das PHP-Skript hat 60 Sekunden lang nichts gesendet und wurde beendet
=============================  ======================================================================
