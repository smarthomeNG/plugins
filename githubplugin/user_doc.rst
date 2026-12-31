
.. index:: Plugins; githubplugin
.. index:: githubplugin


============
githubplugin
============

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left


Beschreibung
============

Wenn man das Plugin eines anderen Autors ausprobieren oder testen möchte, muss es aus einem fremden Repository von GitHub in die eigene Installation eingebunden werden.

Dieses Plugin ermöglicht es komfortabel, fremde Plugins von GitHub zu installieren und wieder zu deinstallieren. 

Die Bedienung des Plugins und die Übersicht über installierte Plugins erfolgt über das Web-Interface, das über die Admin-UI von SmartHomeNG zugänglich ist.

Dort können Plugins angezeigt, installiert und entfernt  sowie durch einen pull aktualisiert werden. Das Aktualisieren von installierten Plugins ist nur möglich, wenn deren git-Verzeichnisse keine veränderten, gelöschten oder hinzugefügten Dateien enthalten und alle neuen Commits zu GitHub hochgeladen wurden (push).

Beim Installieren wird das Plugin automatisch ausgewählt, wenn im gewählten PR oder Branch genau ein Plugin geändert wurde. Sind es mehrere, stehen sie mit dem Zusatz "(geändert)" am Anfang der Liste. Sind die Änderungen nicht bekannt, wird das Plugin ausgewählt, das so heißt wie der Branch.

Das Entfernen ist auch ohne Verbindung zu GitHub möglich oder wenn der Branch dort schon gelöscht ist. Dabei wird auch der Worktree gelöscht, sofern ihn kein anderes Plugin nutzt.

Lokale Änderungen und eigene Commits im Worktree werden nie überschrieben oder gelöscht: solange sie vorhanden sind, lehnt das Plugin das Entfernen, das Ersetzen und eine erneute Installation desselben Branches ab. Sie müssen vorher mit git zu GitHub hochgeladen (push) oder verworfen werden. Wer sie nicht mehr braucht, kann auch das in der Meldung genannte Verzeichnis löschen. Installiert wird immer der aktuelle Stand von GitHub.

Das Plugin legt im Verzeichnis `plugins` das Unterverzeichnis `priv_repos` an, in dem die heruntergeladenen Daten abgelegt werden. Für jedes Plugin werden die folgenden Dateien bzw. Verzeichnisse benötigt:

- ein Repository ("git clone") in `plugins/priv_repos/<Autor>/`; dieser Ordner kann durch mehrere Plugins genutzt werden,
- ein Ordner mit Worktree-Daten für den jeweiligen Branch in `plugins/priv_repos/<Autor>_wt_<Branch>/`,
- eine Verknüpfung/Symlink `plugins/priv_<Name>`, die auf den Plugin-Ordner im Worktree verlinkt.

Dabei ist Name ein Bezeichner, der vom Nutzer selbst festgelegt werden kann. Dieser wird dann in der Form `priv_<Name>` auch in der `etc/plugin.yaml` als Bezeichner für das Plugin verwendet.

Im Status-Bereich zeigt das Web-If an, wieviele Zugriffe in der aktuellen Konfiguration pro Stunde möglich und wieviele noch verfügbar sind. Wenn die Zugriffe verbraucht sind, wird die Zeit bis zum nächsten Rücksetzzeitpunkt angezeigt und alle 10 Sekunden aktualisiert.

Originale ersetzen (Pull Requests testen)
-----------------------------------------

Mit dem Parameter `allow_replace: true` kann ein Plugin unter seinem richtigen Namen **anstelle des Originals** installiert werden, z.B. um einen Pull Request ohne Änderung der `etc/plugin.yaml` zu testen. Dazu wird im Installationsdialog "Original-Plugin ersetzen" ausgewählt.

- Das Original wird mit allen lokalen Änderungen nach `plugins/priv_repos/_originals/<Plugin>/` verschoben, an seine Stelle tritt der Symlink.
- Beim Entfernen über das Web-Interface wird das Original wieder eingesetzt. Das funktioniert auch, wenn `allow_replace` inzwischen wieder ausgeschaltet ist.
- Wird für dasselbe Plugin ein weiterer Pull Request installiert, ersetzt er den vorherigen; das Original bleibt erhalten.

Damit der andere Code verwendet wird, muss das Plugin nach dem Installieren und nach dem Entfernen in der Admin-UI neu geladen werden. Bis SmartHomeNG 2.0 muss stattdessen SmartHomeNG neu gestartet werden; das ist auch nötig, wenn sich die Item-Attribute oder Item-Structs des Plugins unterscheiden.

.. important::

   Wieder eingesetzt wird nur der Code. Daten, die das getestete Plugin geändert hat, z.B. in einer Datenbank, werden nicht zurückgesetzt.

Solange ein Original ersetzt ist, zeigt git im Verzeichnis `plugins` Änderungen an. Ein `git pull` wird abgelehnt, wenn er das ersetzte Plugin betrifft; nach dem Entfernen ist er wieder möglich. `git restore` oder `git reset --hard` legen das Original zusätzlich zum aufbewahrten wieder an. Das Plugin meldet das beim Start im Log und ändert dann nichts, eines der beiden Verzeichnisse muss von Hand entfernt werden.

Ersetzt das githubplugin sich selbst und startet die neue Version nicht, muss das Original im SmartHomeNG-Verzeichnis von Hand wieder eingesetzt werden:

.. code-block:: bash

   rm plugins/githubplugin && mv plugins/priv_repos/_originals/githubplugin plugins/githubplugin

Anforderungen
=============

Notwendige Software
-------------------

Das Plugin benötigt die Python-Pakete GitPython und PyGithub.

Konfiguration
=============

Das Plugin benötigt keine Konfiguration.

Um Original-Plugins ersetzen zu können, muss das eingeschaltet werden:

.. code-block:: yaml

   githubplugin:
       plugin_name: githubplugin
       allow_replace: true

Ohne weiteres Zutun sind 60 Zugriffe pro Stunde möglich. Für normale Nutzer, die gelegentlich neue Plugins zum Testen oder Ausprobieren installieren, reicht das völlig aus. Wenn mehr Zugriffe benötigt werden, kann auf der Seite `GitHub App-Tokens <https://github.com/settings/tokens>` ein Token registriert und in der Plugin-Konfiguration hinterlegt werden. Damit sind bis zu 5000 Zugriffe pro Stunde möglich.

Die Plugin-Parameter sind unter :doc:`/plugins_doc/config/githubplugin` beschrieben.

