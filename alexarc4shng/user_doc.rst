
.. index:: Plugins; alexarc4shng (Remote Control for Alexa devices)
.. index:: Alexa; alexarc4shng Plugin


============
alexarc4shng
============

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 650px
   :height: 350px
   :scale: 50 %
   :align: left


Das Plugin bietet die Möglichkeit, ein Alexa-Echo-Gerät über smartHomeNG fernzusteuern.
So ist es möglich, einen TuneIn-Radio-Kanal einzuschalten, Nachrichten über Text2Speech zu senden,
wenn ein Ereignis auf dem knx-Bus oder auf der Visu eintritt, etc.

Voraussetzungen
===============

* Python requests
* ein gültiges Cookie aus einer Sitzung auf einer alexa.amazon-Webseite
* "base64"-codierte Anmeldedaten in der etc/plugin.yaml Datei

Für die automatische Anmeldung wird zusätzlich ``alexapy==1.43.0`` benötigt.
Falls diese Abhängigkeit nicht über die Requirements installiert wurde, im
Python-Environment von SmartHomeNG manuell installieren:

.. code-block:: bash

    python -m pip install 'alexapy==1.43.0'

Für Alexa-Listen und ``LastAlexa`` muss der installierte AlexaPy-Build die
jeweilige moderne OAuth-API bereitstellen. Fehlt diese, meldet das Plugin
die Funktion als nicht unterstützt.

Cookie
------

Die automatische Anmeldung verwendet ``alexapy`` und benötigt SmartHomeNG 1.12 oder neuer
mit Python 3.11 oder neuer.
Das MFA-Secret einer Authenticator-App kann für die automatische Anmeldung verwendet
werden. Fordert Amazon ein CAPTCHA oder eine andere interaktive Verifizierung an,
ist die automatische Anmeldung nicht möglich; die Meldung erscheint im Webinterface.
Schlägt eine erneute Anmeldung fehl, bleibt eine von Amazon weiterhin bestätigte
bestehende Sitzung für die Geräteabfrage nutzbar.

Automatische Aktualisierung und Webanmeldung werden als vollständige
Login-Transaktionen nacheinander ausgeführt. Die Sperre umfasst auch das
Erstellen der OAuth-Sitzung, Validierung, Speichern und Zurücksetzen bei
Fehlern. Das Schließen der OAuth-Sitzung wartet auf eine laufende Anmeldung.
Auch die Abmeldung ist vollständig gegen gleichzeitige Anmeldungen gesperrt.
Die Anfrage an Amazon hat ein Zeitlimit von 30 Sekunden. Unabhängig von
HTTP-Fehlern oder Ausnahmen wird die lokale OAuth-Sitzung geschlossen und der
Anmeldestatus zurückgesetzt.

Jeder Anmeldeversuch verwendet eine separate OAuth-Sitzung. Erst nach
erfolgreicher Validierung und Speicherung der Cookies ersetzt sie die bisherige
Sitzung. Bei einem Fehler wird nur der neue Versuch geschlossen; die bisherige
OAuth-Sitzung und ihre weiterhin gültigen Cookies bleiben erhalten.

Kandidaten-Cookies werden geprüft, ohne die aktiven Zugangsdaten zu ersetzen.
Erst nach erfolgreichem Speichern werden Cookies und CSRF-Token gemeinsam
veröffentlicht. Geräteanfragen verwenden eine synchronisierte Kopie dieses
Paars und können während einer Anmeldung die bisherige Sitzung weiter nutzen.

Erste Möglichkeit - ohne im Plugin gespeicherte Anmeldedaten:

Für viele gängige Browser gibt es Erweiterungen zum Exportieren von Cookies.
Bei erfolgreicher automatischer Anmeldung über AlexaPy ist dieser manuelle
Export nicht erforderlich.

Beispiel für Google Chrome:

1. Die Erweiterung
   `Cookie-Editor <https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm>`_
   aus dem Chrome Web Store installieren.
2. Für die deutsche Alexa-Region ``https://alexa.amazon.de/`` öffnen und bei
   Amazon anmelden.
3. Im angemeldeten Tab Cookie-Editor öffnen und die Cookies im Format
   **Netscape** exportieren. JSON und Header-String sind für den Import in
   dieses SmartHomeNG-Plugin nicht geeignet.
4. Den exportierten Text aus der Zwischenablage im Webinterface des
   SmartHomeNG-Plugins auf dem Tab **Cookie-Handling** in das Cookie-Textfeld
   einfügen und speichern.
5. Nach erfolgreicher Prüfung erscheinen die Echo-Geräte auf dem Geräte-Tab.

Falls Amazon die Alexa-Webseite für das Konto nicht mehr anbietet, stattdessen
die automatische Anmeldung über AlexaPy verwenden. Für Alexa-Listen und
``LastAlexa`` reicht ein Cookie-Import allein nicht aus; diese Funktionen
benötigen eine über das Plugin aufgebaute OAuth-Sitzung.

.. warning::

   Exportierte Cookies können Zugriff auf das Amazon-Konto ermöglichen.
   Nicht weitergeben oder in Git, öffentliche Tickets oder Screenshots aufnehmen.

Zweite Möglichkeit - mit Anmeldedaten:

Wenn das Plugin gestartet wird und Anmeldedaten in der plugin.yaml gefunden werden, überprüft das Plugin,
ob die Informationen in der Cookie-Datei noch gültig sind. Falls nicht, versucht das Plugin, sich selbst mit den
Anmeldedaten anzumelden und speichert die Informationen in der Cookie-Datei. Das Cookie wird im unter "login_update_cycle"
in der plugin.yaml angegebenen Zyklus aktualisiert.

Anmeldedaten
------------

Nutzername und Passwort können im Web Interface oder via Python entsprechend kodiert werden

.. code-block:: python

    import base64
    base64.b64encode("user.test@gmail.com:your_pwd".encode("utf-8"))


Konfiguration
=============

Die Informationen zur Konfiguration des Plugins sind unter :doc:`/plugins_doc/config/alexarc4shng` beschrieben.

plugin.yaml
-----------

.. code-block:: yaml

  AlexaRc4shNG:
      plugin_name: alexarc4shng
      cookiefile: /usr/local/smarthome/plugins/alexarc4shng/cookies.txt
      host: alexa.amazon.de
      item_2_enable_alexa_rc: <Item zum Aktivieren>
      alexa_credentials: <USER>:<PWD> (kodiert!)
      login_update_cycle: 432000
      mfa_secret: <MFA-Secret>

items.yaml
----------

Sie können bis zu 99 Befehle pro shng-Element angeben.
Das Plugin scannt die item.yaml während der Initialisierung nach Befehlen von 01 bis 99.

.. important::
  Bitte starten Sie jedes Mal mit 01 pro Item, also alexa_cmd_01. Die Befehlsnummern müssen fortlaufend sein, vergessen Sie keine.
  Der Scan der Befehle endet, wenn kein Befehl mit der nächsten Nummer gefunden wird.**

Ein Command ist wie folgt aufgebaut:

.. code-block:: yaml

   alexa_cmd_01: comparison:EchoDevice:Commandlet:Value_to_Send

Unterstützte Vergleiche (comparison):

- "True" oder "False" für boolsche Werte
- für numerische Werte "<=", ">=", "=", "<", ">"

Numerische Vergleiche benötigen ein Item vom Typ ``num``. Dezimalwerte im
Schwellwert dürfen einen Punkt oder ein Komma verwenden, beispielsweise
``<20.5`` oder ``<20,5``. Ungültige Schwellwerte oder numerische Vergleiche
an anderen Itemtypen werden protokolliert; es wird kein Befehl gesendet.
Boolesche Werte und Zeichenketten werden weiterhin als Text direkt verglichen.

Beispiele
=========

Radiostation
------------

``TuneInNew`` sucht einen Sender anhand seines Namens über
``Alexa.Music.PlaySearchPhrase`` mit dem Anbieter ``TUNEIN``. Der feste
Inhaltstoken der alten Vorlage wurde entfernt. Als Testwert beispielsweise
``MDR JUMP`` eingeben, nicht die Stations-ID und nicht die TuneIn-URL.
Umlaute, Leerzeichen und Sonderzeichen im Suchtext bleiben erhalten.
Die Vorlage verwendet dieselbe Sequenzstruktur wie AlexaPy ``play_music()``.

.. code-block:: yaml

  alexa_cmd_01: 'True:EchoDotKueche:TuneInNew:MDR JUMP'

Amazon entscheidet, welcher Sender zur Suchphrase passt. Ein angenommener
Befehl garantiert daher nicht, dass der gewünschte Sender gefunden wurde.
Senderverfügbarkeit hängt auch von Region, Konto und TuneIn ab.

``StartTuneInStation`` bleibt für bestehende Konfigurationen mit Stations-ID
erhalten. Der Name lautet ``StartTuneInStation``, nicht ``SetTuneInStation``.
Dieser Befehl nutzt weiterhin den älteren Endpunkt
``/api/tunein/queue-and-play``; seine Verfügbarkeit bei Amazon ist nicht
garantiert. Bei Fehlern kann stattdessen ``TuneInNew`` mit dem Sendernamen
verwendet werden.

.. code-block:: yaml

  alexa_cmd_01: True:EchoDotKueche:StartTuneInStation:s96141

- Value = True bedeutet, dass das item() "ON" wird
- EchodotKueche = Gerätename, an das der Befehl gesendet werden soll
- StartTuneInStation = Name des Befehls
- s96141 = Wert der Radiostation als guideID, Stationsnamen werden nicht unterstützt (hier S96141 = baden.fm)

Die Stations-ID muss aus ``s`` und Ziffern bestehen. Führende und abschließende
Leerzeichen werden entfernt, ein großes ``S`` wird in ``s`` umgewandelt.
Leere Werte, Sendernamen und ungültige IDs werden mit einer Meldung im
Kommunikationsprotokoll abgelehnt, ohne eine Anfrage an Amazon zu senden.
URL-Platzhalter werden als einzelne Parameterwerte kodiert.

Bei HTTP 429 nicht wiederholt testen: Amazon begrenzt die Anfragen.
Das Plugin sendet keinen automatischen Wiederholungsversuch.

Um die Stations-ID zu finden, suchen Sie nach Ihrer Station auf TuneIn.com. Greifen Sie auf Ihre Seite zu und
verwenden Sie die letzten Ziffern der resultierenden URL für die ID. Zum Beispiel:
Wenn Ihre TuneIn.com-URL `http://tunein.com/radio/tuneinstation-s######/` ist, dann wäre Ihre Stations-ID `"s######"`.

Text senden
-----------

Beispiel zum Senden von Text mit dem im Wert enthaltenen Element basierend auf einem Wert unter 20 Grad:

.. code-block:: yaml

  alexa_cmd_01: <20.0:EchoDotKueche:Text2Speech:Die Temperatur in der Küche ist niedriger als 20 Grad. Die Temperatur ist jetzt #test.testzimmer.temperature.actual/#

- Value           = <20.0 - Befehl senden, wenn der Wert des Elements kleiner als 20.0 wird
- EchodotKueche   = Gerätename, an das der Befehl gesendet werden soll
- Text2Speech     = Name des Befehls
- Value_to_Send   = Die Temperatur in der Küche ist niedriger als 20 Grad. Die Temperatur ist jetzt #test.testzimmer.temperature.actual/#
- #test.testzimmer.temperature.actual/# = Elementpfad des einzufügenden Werts

Beispiel Itemdefinition
-----------------------

.. code-block:: yaml

   OG:
       Buero:
           name: Buero
           Licht:
               type: bool
               alexa_name: Licht Büro
               alexa_description: Licht Büro
               alexa_actions: Einschalten Ausschalten
               alexa_icon: LICHT
               alexa_cmd_01: True:EchoDotKueche:StartTuneInStation:s96141
               alexa_cmd_02: True:EchoDotKueche:Text2Speech:Hallo das Licht im Büro ist eingeschaltet
               alexa_cmd_03: False:EchoDotKueche:Text2Speech:Hallo das Licht im Büro ist aus
               alexa_cmd_04: 'False:EchoDotKueche:Pause: '
               visu_acl: rw
               knx_dpt: 1
               knx_listen: 1/1/105
               knx_send: 1/1/105
               enforce_updates: 'true'

Logiken
=======

Beispiellogik, um Items mit Listeninformationen (Todo, Shopping) zu füllen

.. code-block:: Python

    from datetime import datetime

    # get the Todo-List
    myList=sh.plugins.AlexaRc4shNG.get_list('TO_DO')
    for entry in myList:
      if entry['completed'] == True:
        entry['icon'] = 'control_clear'
      else:
        entry['icon'] = 'control_home'
      entry['date'] = datetime.fromtimestamp((entry['updatedDateTime']/1000)).strftime("%d.%m.%Y, %H:%M:%S")

    # Write list to Item - type should be list
    sh.Alexa_Lists.list.todo(myList)

    # get the shopping-List
    myList=sh.plugins.AlexaRc4shNG.get_list('SHOPPING_LIST')
    for entry in myList:
      if entry['completed'] == True:
        entry['icon'] = 'control_clear'
      else:
        entry['icon'] = 'jquery_shop'
      entry['date'] = datetime.fromtimestamp((entry['updatedDateTime']/1000)).strftime("%d.%m.%Y, %H:%M:%S")

    # Write list to Item - type should be list
    sh.Alexa_Lists.list.shopping(myList)

Einbinden in der smartVISU

.. code-block:: HTML

    status.activelist('','Alexa_Lists.list.todo','value','date','value','info')
    status.activelist('','Alexa_Lists.list.shopping','value','date','value','info')

.. image:: assets/Alexa_lists.jpg
   :class: screenshot


Platzhalter
===========

- <mValue>                = Value to send as alpha
- <nValue>                = Value to send as numeric
- "#item.path/#"          = item-path of the value that should be inserted into text or ssml
- <serialNumber>          = SerialNo. of the device where the command should go to
- <familiy>               = device family
- <deviceType>            = deviceType
- <deviceOwnerCustomerId> = OwnerID of the device

.. important::

  Platzhalter sind mit "<", ">", "#" und "/#" kennzuzeichnen!

Kommandos erstellen
===================

Öffnen Sie das Web-Interface für Alexa auf Amazon. Wählen Sie die Seite aus, die Sie überwachen möchten.
Bevor Sie auf den Befehl klicken, öffnen Sie den Debugger des Browsers (F12). Wählen Sie den Netzwerk-Tab aus.
Wenn Sie auf den Befehl klicken, den Sie überwachen möchten, wird der Netzwerkverkehr im Debugger angezeigt.
Hier erhalten Sie alle Informationen, die Sie benötigen.
Normalerweise werden Informationen an Amazon gesendet. Konzentrieren Sie sich also auf die Post-Methoden.

.. image:: assets/pic1.jpg
   :alt: Browser Debugger
   :class: screenshot

Als Beispiel zum Überwachen der Station-ID einer TuneIn Radio-Station sehen Sie dies direkt im Kontext, wenn Sie Ihre Maus auf den Post-Befehl bewegen.
Sie können die URL in die Zwischenablage kopieren und sie im Plugin verwenden.

Sie können sie auch als cUrl kopieren, in einen Editor einfügen und die Payload im --data-Abschnitt des cUrl finden.

.. image:: assets/pic2.jpg
   :alt: Post Befehl
   :class: screenshot

Für einige Befehle müssen Sie die Payload kennen. Dies können Sie durch Überwachung der Daten herausfinden.
Wählen Sie den Netzwerkbefehl aus. Wählen Sie dann den Tab mit den Headern aus. Unten finden Sie die Formulardaten.
Sie können die Payload in die Zwischenablage kopieren und sie im Web Interface einfügen.

.. image:: assets/pic3.jpg
   :alt: Header
   :class: screenshot

Vergessen Sie nicht, die Werte für deviceOwnerCustomerId, customerID, serialNumber, family und Werte durch die Platzhalter zu ersetzen

.. code-block:: text

   <deviceOwnerCustomerIdcustomerID>
   <serialNumber>
   <serialNumber>
   <family>
   <mValue> (für Alpha-Werte)
   <nValue> (für numerische Werte)

Web Interface
=============

Alexa-Listen
------------

Der Tab ``Alexa Lists`` lädt die von Amazon bereitgestellten Listen beim ersten
Öffnen direkt über die moderne OAuth-Listen-API von AlexaPy, nicht über den alten
``/api/namedLists``-Endpunkt. Auch benutzerdefinierte Listen werden angezeigt.
Mit ``Refresh lists`` werden alle Listen erneut abgerufen. AlexaPy lädt dabei
auch weitere Seiten mit Listeneinträgen; unvollständige Antworten gelten als Fehler.
Die Einträge werden mit ihrem Status (offen oder erledigt) angezeigt; unbekannte
Statuswerte werden ausdrücklich als solche dargestellt.
Fehlt ein Klartextname, werden Systemlisten anhand ihres Typs als Einkaufs- oder
Aufgabenliste bezeichnet. Andere Listen ohne Klartextnamen werden als unbenannt
angezeigt. Die technische Listen-ID ist nur als Tooltip am Titel sichtbar.
Die Logik sowie die Items werden dabei nicht ausgeführt oder verändert.
Bei einem Fehler bleiben bereits angezeigte Daten erhalten; die Fehlermeldung
zeigt beispielsweise einen fehlenden OAuth-Login oder eine ungültige Antwort an.

Für Listen reicht ein importiertes Cookie nicht aus. Sind Benutzername und Passwort
konfiguriert, meldet sich das Plugin beim Start automatisch mit AlexaPy an, auch wenn
die gespeicherten Cookies und der Zeitstempel noch gültig sind. Ein MFA-Schlüssel
wird verwendet, wenn konfiguriert; MFA ist nicht für jedes Konto erforderlich.
Bei interaktiven Amazon-Prüfungen kann weiterhin eine manuelle Anmeldung nötig sein.
Fehlgeschlagene Anmeldungen werden protokolliert. Der vorhandene Scheduler prüft
weiterhin das konfigurierte Aktualisierungsintervall; es gibt keine Dauerschleife.
Die OAuth-Sitzung wird im Speicher gehalten, beim Aktualisieren der Listen
wiederverwendet und beim Logout oder Stoppen des Plugins geschlossen.
Der installierte AlexaPy-Build muss die Methoden ``AlexaAPI.get_lists`` und
``AlexaAPI.get_list_items`` unterstützen; fehlt diese Funktionalität, meldet der
Tab dies ausdrücklich. Diese APIs stehen in der benötigten AlexaPy-Version 1.43.0 zur Verfügung.
Die lokale Logik ``etc/logics/alexa_lists.py`` verwendet dieselbe OAuth-Abfrage und
schreibt weiterhin ``list.todo``, ``list.shopping`` sowie deren ``html``-Items.
Systemlisten werden anhand der Typen ``SHOP`` und ``TODO`` zugeordnet. Bei fehlenden,
mehrdeutigen oder ungültigen Listen bleiben alle vier Items unverändert.
``get_list()`` und das ältere Beispiel oben verwenden weiterhin die alte API.

Funktionen
----------

Im Tab ``MFA Login`` zeigt ein Statusbereich, ob bereits eine Anmeldung mit
AlexaPy/OAuth oder nur mit Cookies besteht und ob ein MFA-Authentifikatorschlüssel
konfiguriert ist. Ein konfigurierter Schlüssel bedeutet nicht, dass Amazon ihn
bei der letzten Anmeldung angefordert hat. Bei bestehender Konfiguration muss
die MFA-Einrichtung nicht erneut durchlaufen werden.
Der ``LogIn``-Button in diesem Statusbereich verwendet die gespeicherten
Zugangsdaten und denselben AlexaPy-Login wie im ersten Tab. Das Ergebnis erscheint
direkt darunter. Während einer Login-Anfrage sind beide Login-Buttons deaktiviert.
Besteht bereits eine Anmeldung mit aktiver OAuth-Sitzung, werden der Login-Button
und das Ergebnisfeld im MFA-Tab ausgeblendet. Eine reine Cookie-Anmeldung genügt
hierfür nicht, damit die fehlende OAuth-Sitzung weiterhin aufgebaut werden kann.
Die Anzeige ist eine Momentaufnahme beim Laden der Seite; nach dem Ein- oder
Ausloggen muss die Seite neu geladen werden.
Das neutrale Schlüsselsymbol kennzeichnet die MFA-Einrichtung, nicht einen
erfolgreichen MFA-Login. Bei fehlendem PyOTP wird weiterhin gewarnt.
PyOTP wird für die Schlüsselprüfung und Code-Erzeugung sowie von AlexaPy benötigt.

Auf dem Web-Interface können eigene Commandlets (Funktionen) definiert werden. Die folgenden Funktionen sind auf dem Web-Interface verfügbar:

- Speichern einer Cookie-Datei, um Zugang zum Alexa-Web-Interface zu erhalten
- Manuelles Login mit Ihren Zugangsdaten (gespeichert in der /etc/plugin.yaml)
- Sehen Sie alle verfügbaren Geräte, wählen Sie eines aus um Test-Funktionen zu senden
- Commandlets definieren - Sie können Commandlets laden, speichern, löschen, prüfen und testen
- die Commandlets können mit einem Klick auf die Liste in das Webinterface geladen werden
- die Json-Struktur kann auf dem WebInterface geprüft werden

In der API-URL und im JSON-Payload müssen die echten Werte aus dem Alexa-Webinterface durch Platzhalter ersetzt werden, siehe oben.
Für Testfunktionen ist die Verwendung der Platzhalter nicht unbedingt notwendig.

Cookies
-------

Im ersten Tab kann das Cookie File gespeichert werden.

.. image:: assets/webif1.jpg
   :class: screenshot

Exportieren Sie es mit einem Cookie.txt-Add-On Ihres Browsers. Kopieren Sie es in die Zwischenablage.
Fügen Sie es in das Textfeld in der Web-Benutzeroberfläche ein und speichern Sie es ab.
Nun werden die verfügbaren Geräte aus Ihrem Alexa-Konto erkannt und auf dem zweiten Tab angezeigt.

Geräte
------

Im zweiten Tab werden die verfügbaren Geräte angezeigt - Durch click auf ein Gerät wird dieses selektiert und steht für Tests zur Verfügung:

.. image:: assets/webif2.jpg
   :class: screenshot

Kommandos verwalten
-------------------

Vor einem Test kann das Zielgerät im Tab ``Command Handling`` über die Auswahlliste
``selected Device`` gewählt werden. Die Auswahl wird auch mit dem Tab ``Alexa Devices``
synchronisiert.
Im Tab ``Alexa Devices`` ist das gewählte Gerät farbig und mit einem ausgewählten
Optionsfeld markiert. Ein Klick auf eine andere Gerätezeile oder deren Optionsfeld
wechselt das Zielgerät und aktualisiert die Auswahlliste sowie den Kopfbereich.
Das gewählte Gerät erscheint im Kopfbereich und bleibt beim Neuladen in derselben
Browsersitzung ausgewählt, solange es weiterhin in der Geräteliste vorhanden ist.

Im dritten Tab werden die Commandlets verwaltet - mit Klick auf die Liste der Commandlets wird dieses ins WebIF geladen:

.. image:: assets/webif3.jpg
   :class: screenshot

Bestehende Commandlets
^^^^^^^^^^^^^^^^^^^^^^

- Play (Spielt das zuletzt pausierte Medium ab)
- Pause (Pausiert das aktuelle Medium)
- Next und Previous (Nächster bzw. vorheriger Titel, sofern der Medienanbieter dies unterstützt)
- Stop (Stoppt die Wiedergabe auf dem gewählten Echo)
- Text2Speech (Sendet einen Text an das Echo, das Echo spricht ihn)
- MultiText2Speech (Spricht den Text als Sequenz auf dem gewählten Echo; der Name bleibt für bestehende Items erhalten)
- StartTuneInStation (Startet eine TuneIn-Radiostation mit der angegebenen GuideID, siehe auch Beispiele weiter oben)
- TuneInNew (Sucht und startet einen TuneIn-Sender anhand seines Namens)
- SSML (Sprachausgabe von Text mit Speech Synthesis Markup Language)
- VolumeAdj (Erhöht oder senkt die aktuelle Lautstärke um ganze Prozentpunkte, auch im Web-Test)
- VolumeSet (Setzt die Lautstärke auf einen Wert zwischen 0 und 100 Prozent)

Sie können Testwerte im Feld für die Werte eingeben. Drücken Sie "Test", und der Befehl wird an das Gerät gesendet.
Ein Testwert ist nur erforderlich, wenn die Payload oder API-URL ``<mValue>``
oder ``<nValue>`` enthält. Für ``Next``, ``Previous`` und ``Stop`` das Zielgerät
auswählen und das Wertefeld leer lassen.
Sie erhalten den HTTP-Status der Anfrage zurück.
Nur HTTP 2xx gilt als erfolgreicher Test. Fehler wie HTTP 400 werden als Fehler
angezeigt; Details stehen im Kommunikationsprotokoll. Netzwerk-Anfragen haben
ein Timeout von 30 Sekunden.

``MultiText2Speech`` enthält keine feste Sequenz-ID und kein fest hinterlegtes
zweites Gerät mehr. Für eine PV-Ansage mit mehreren Messwerten genügt auch
``Text2Speech``. Alle Referenzen der Form ``#item.pfad/#`` werden ersetzt,
einschließlich wiederholter Referenzen. Fehlt ein referenziertes Item, wird
kein Befehl gesendet.

Die mitgelieferten Commandlets sind keine vollständige Liste aller Alexa-Funktionen:
Verfügbarkeit und HTTP-Antworten hängen auch von Amazon, dem Echo-Modell und dem
Medienanbieter ab. ``LastAlexa`` ist eine lesende OAuth-Abfrage und kann mit dem
Test-Button verwendet werden (siehe unten). ``LoadPlayerInfo`` bleibt eine
Abfragevorlage, kein normales POST-Kommando für den Test-Button. ``StartRoutine`` enthält eine
Beispielsequenz, keine Auswahl einer Routine anhand ihres Namens.
``TuneInNew`` nutzt die TuneIn-Sendersuche; für eine eigene Stations-ID
ist weiterhin ``StartTuneInStation`` vorgesehen, sofern Amazon den älteren
Endpunkt unterstützt.
``PushToDevice`` verweist auf die Alexa-Entwicklerkonsole, nicht auf einen
normalen Echo-Steuerungsendpunkt, und ist nicht mit dem normalen Plugin-Login
als allgemeines Display-Kommando nutzbar.

LastAlexa
^^^^^^^^^

``LastAlexa`` ermittelt über Amazons aktuelle Sprachhistorie den Namen des Echos,
das den letzten verwertbaren Sprachbefehl verarbeitet hat. Gemeint ist nicht
das Ziel einer Plugin-Ansage oder der aktuell Musik spielende Echo.
Die Historie kann verzögert sein; AlexaPy durchsucht derzeit die letzten sieben
Tage und höchstens zehn Seiten. Die gesamte Abfrage hat ein Timeout von 30 Sekunden.
AlexaPy berücksichtigt nur bestätigte Sprachaktivitäten mit gültiger Gerätekennung
und Zeitstempel. Routine-Aktivitäten und unbekannte Aktivitätstypen werden übersprungen.

Im Webinterface ``LastAlexa`` neu auswählen und ``Test`` drücken. Ein Zielgerät
und ein Testwert sind dafür nicht erforderlich. Das Ergebnis ist beispielsweise
``Last Alexa: Küche`` statt eines HTTP-Status. Bestehende, noch im Editor geladene
Vorlagen mit leerem Payload und ``/api/activities`` werden ebenfalls als lesende
Abfrage behandelt; der alte Endpunkt wird nicht mehr angesprochen.

In einer Logik kann der Gerätename mit ``sh.<pluginname>.get_last_alexa()`` gelesen
werden. Die Methode benötigt die aktive OAuth-Anmeldung des Plugins; Cookies
allein reichen nicht aus. Eine leere oder nicht verfügbare Sprachhistorie,
ein unbekanntes Gerät und Sitzungs- oder API-Fehler lösen ``RuntimeError`` aus.
Bei unbekannten Geräten die Geräteliste aktualisieren. Ein AlexaPy-Build ohne
die moderne Sprachhistorien-API wird ausdrücklich als nicht unterstützt gemeldet.
Bei HTTP 429 nicht sofort erneut testen; das Plugin fügt keine Wiederholungsschleife hinzu.
Das Plugin gibt nur den Gerätenamen zurück und protokolliert keine Transkripte
oder Antworttexte aus der Sprachhistorie.

PV-Ansagen
^^^^^^^^^^

Zum Testen ``Text2Speech`` oder ``MultiText2Speech`` laden, ein Echo auswählen
und folgenden Text als Testwert eingeben:

.. code-block:: text

    Die Photovoltaik erzeugt aktuell 3500 Watt. Heute wurden 12,5 Kilowattstunden erzeugt.

Für echte Messwerte müssen die Itempfade und Einheiten zur eigenen Konfiguration
passen. Dieses Beispiel erwartet Leistung in Watt und Tagesenergie in kWh:

.. code-block:: yaml

    pv_ansage:
        type: bool
        enforce_updates: true
        alexa_cmd_01: 'True:EchoKueche:Text2Speech:Die Photovoltaik erzeugt aktuell #pv.power/# Watt. Heute wurden #pv.energy_today/# Kilowattstunden erzeugt.'

``EchoKueche`` durch den Gerätenamen aus dem Plugin ersetzen.
Ein Schreiben von ``True`` auf ``pv_ansage`` löst die Ansage aus; numerische
Itemwerte werden mit Dezimalkomma eingesetzt.

Für gerundete Werte kann eine Logik die Ansage direkt zusammensetzen:

.. code-block:: python

    power = sh.pv.power()  # Watt
    energy = f'{sh.pv.energy_today():.1f}'.replace('.', ',')  # kWh
    text = (
        f'Die Photovoltaik erzeugt aktuell {power:.0f} Watt. '
        f'Heute wurden {energy} Kilowattstunden erzeugt.'
    )
    status = sh.plugins.alexarc4shng.send_cmd('EchoKueche', 'Text2Speech', text)
    if status is None or not 200 <= status < 300:
        logger.error('PV-Ansage fehlgeschlagen: HTTP %s; siehe Kommunikationsprotokoll', status)

Lautstärke schrittweise ändern
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

``VolumeAdj`` akzeptiert beispielsweise ``+5``, ``5`` oder ``-5``.
Bei aktueller Lautstärke 40 ergibt ``+5`` den Wert 45 und ``-5`` den Wert 35.
Das Ergebnis wird auf 0 bis 100 begrenzt. ``VolumeSet`` bleibt ein absoluter
Befehl: Der Testwert ``40`` setzt die Lautstärke auf 40.

Vor jeder relativen Änderung liest das Plugin die aktuelle Lautstärke des
gewählten Echos über ``LoadPlayerInfo``. Scheitert diese Abfrage, etwa wegen
HTTP 429, fehlender Lautstärke oder ungültiger JSON-Daten, wird keine
Lautstärkeänderung gesendet. Es gibt keinen Ersatzwert 50 und keinen
automatischen Wiederholungsversuch.

Lautstärkebefehle für denselben Echo werden nacheinander ausgeführt. Die
Sperre umfasst die Abfrage, den Versand und die Aktualisierung des lokalen
Lautstärkewerts. So gehen gleichzeitige Schritte aus Items und Webtests nicht
verloren; Befehle für andere Echos werden dadurch nicht blockiert.

Die Vorlage ``VolumeAdj`` verwendet ``volumeDelta`` als Plugin-Anweisung.
Das Plugin ersetzt dieses Feld vor dem Versand durch den berechneten absoluten
``volumeLevel``; Amazon erhält kein ``volumeDelta``. Nach einer Änderung der
Vorlage diese im Webinterface neu auswählen, bevor ein Test gesendet wird.

Beispiel für einen booleschen Taster:

.. code-block:: yaml

    volume_up:
        type: bool
        enforce_updates: true
        alexa_cmd_01: 'True:EchoKueche:VolumeAdj:+5'

Mit ``enforce_updates: true`` können auch wiederholte Schreibzugriffe mit
``True`` eine weitere Änderung auslösen. Boolesche Taster behalten ihren Typ;
numerische Lautstärke-Items werden nur nach einem erfolgreichen Befehl mit
dem gesendeten absoluten Wert aktualisiert.

.. important::

  Für Tests sollten Sie die Payload nicht ändern, sondern einfach das Testwert-Feld verwenden.

SSML Hinweise
^^^^^^^^^^^^^

Auszugebender Text ist in <speak></speak> Tags einzubetten.

Beispiel

.. code-block::

    <speak>
    I want to tell you a secret.<amazon:effect name="whispered">I am not a real human.</amazon:effect>.
        Can you believe it?
    </speak>

Außerdem können SpeechCons wie folgt genutzt werden.

.. code-block::

    <speak>
        Here is an example of a speechcon.
        <say-as interpret-as="interjection">ach du liebe zeit.</say-as>.
    </speak>

Weitere Infos: `SSML <https://developer.amazon.com/docs/custom-skills/speech-synthesis-markup-language-ssml-reference.html>`_ und `SpeechCons <https://developer.amazon.com/docs/custom-skills/speechcon-reference-interjections-german.html#including-a-speechcon-in-the-text-to-speech-response>`_

Kommunikationsprotokoll
----------------------

Der Tab ``Communication-Protocol`` zeigt die vom Plugin gesammelten Protokolleinträge
schreibgeschützt an. Neue Einträge werden beim Neuladen der Seite übernommen.
Ohne Einträge erscheint ``no data available``.

Danksagung
==========

- `Alex von Loetzimmer <https://blog.loetzimmer.de/2017/10/amazon-alexa-hort-auf-die-shell-echo.html>`_
- `Ingo <https://github.com/Apollon77>`_
- `Michael, OpenHAB2 <https://community.openhab.org/t/released-openhab2-amazon-echo-control-binding-controlling-alexa-from-openhab2/37844>`_
- Jonofe vom Edomi-Forum

Disclaimer
==========

TuneIn, Amazon Echo, Amazon Echo Spot, Amazon Echo Show, Amazon Music, Amazon Prime, Alexa und alle anderen Produkte und Unternehmen von Amazon,
TuneIn und anderen sind Marken™ oder eingetragene® Marken ihrer jeweiligen Inhaber.
Die Verwendung bedeutet nicht, dass eine Verbindung zu ihnen besteht oder dass sie sie unterstützen.
