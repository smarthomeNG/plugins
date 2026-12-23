snmp
====

Das Plugin fragt Werte von Netzwerkgeräten per SNMP ab, zum Beispiel von Druckern, NAS, Routern oder
Switches. Es unterstützt SNMPv1, SNMPv2c und SNMPv3 und nutzt die Python-Bibliothek ``puresnmp``.

Jede Plugin-Instanz fragt ein Gerät ab. Alle OIDs der Items werden in jedem Zyklus mit möglichst wenigen
Anfragen gelesen (``snmp_max_oids`` OIDs pro Anfrage). Liefert das Gerät für einzelne OIDs keinen Wert, fragt
das Plugin die OIDs dieser Anfrage einzeln ab. Fehler werden je Item einmal als Warnung protokolliert, danach
nur noch als Debug-Meldung. Antwortet das Gerät nicht, wird das einmal als Warnung protokolliert und erneut
gemeldet, sobald es wieder antwortet. Die Items behalten in dieser Zeit ihren letzten Wert.


Anforderungen
-------------

Das Plugin benötigt die Python-Pakete ``puresnmp`` (ab 2.0) und ``puresnmp-crypto``. ``puresnmp-crypto`` ist
nur für die Verschlüsselung bei SNMPv3 (DES, AES) nötig.

Das Gerät muss SNMP-Abfragen zulassen. Bei vielen Geräten muss SNMP erst in der Web-Oberfläche des Geräts
eingeschaltet werden.


Konfiguration
-------------

Die Parameter sind auf der Seite mit den Konfigurationsinformationen des Plugins beschrieben.

SNMPv2c:

.. code-block:: yaml

    snmp_drucker:
        plugin_name: snmp
        snmp_host: 192.168.2.94
        snmp_community: public
        cycle: 300

SNMPv3 mit Authentifizierung und Verschlüsselung:

.. code-block:: yaml

    snmp_nas:
        plugin_name: snmp
        snmp_host: nas.fritz.box
        snmp_version: '3'
        snmp_user: shng
        snmp_auth_protocol: sha1
        snmp_auth_key: geheim1234
        snmp_priv_protocol: aes
        snmp_priv_key: geheim5678

Viele Geräte verlangen für SNMPv3 Schlüssel mit mindestens 8 Zeichen.

Mit ``pause_item`` kann das Plugin über ein bool-Item angehalten (``True``) und wieder gestartet (``False``)
werden, zum Beispiel solange ein Gerät ausgeschaltet ist.


Mehrere Geräte
~~~~~~~~~~~~~~

Für jedes Gerät wird ein eigener Abschnitt in ``etc/plugin.yaml`` angelegt. Der Name des Abschnitts ist der
Name der Instanz. Ein Item ordnet sich einer Instanz zu, indem es selbst oder ein übergeordnetes Item das
Attribut ``instance`` mit dem Namen des Abschnitts hat. Alternativ wird der Instanzname an das Attribut
angehängt (``snmp_oid@snmp_drucker``).


Items
-----

snmp_oid
~~~~~~~~

Die OID, deren Wert das Item erhält, zum Beispiel ``'1.3.6.1.2.1.1.1.0'``. Ein führender Punkt wird ignoriert.

snmp_prop
~~~~~~~~~

Legt fest, wie der Wert der OID umgewandelt wird. Ohne ``snmp_prop`` wird für Items vom Typ ``num`` und ``bool``
``value`` verwendet, sonst ``string``.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Wert
     - Umwandlung
   * - ``value``
     - Zahl. TimeTicks (z.B. ``sysUpTime``) werden in Sekunden umgerechnet. Text mit Einheit wird in eine Zahl
       umgewandelt: ``45 C`` und ``1200 RPM`` in eine ganze Zahl, ``12.5 %`` in den Anteil ``0.125``,
       Werte in ``MB``, ``GB`` und ``TB`` mit drei Nachkommastellen, andere Werte mit zwei Nachkommastellen.
   * - ``string``
     - Text. Er wird als UTF-8 gelesen, ist das nicht möglich, als Latin-1. Andere SNMP-Typen werden als Text
       dargestellt, z.B. eine IP-Adresse oder eine OID.
   * - ``hex-string``
     - Text, den das Gerät als Hex-Ziffern überträgt (z.B. ``4d 46 43``). Ist der Wert keine Folge von
       Hex-Ziffern, wird er wie bei ``string`` gelesen.
   * - ``mac-address``
     - MAC-Adresse in der Form ``aa:bb:cc:dd:ee:ff``.
   * - ``ip-address``
     - IP-Adresse, aus dem SNMP-Typ IpAddress, aus Text (z.B. ``192.168.2.94``) oder aus 4 bzw. 16 Bytes.
   * - ``error-state``
     - Fehlerzustand eines Druckers (``hrPrinterDetectedErrorState``, RFC 3805). Bei einem Item vom Typ
       ``str`` die Namen der gemeldeten Fehler, durch Komma getrennt (z.B. ``lowToner, doorOpen``), leer ohne
       Fehler. Bei Typ ``list`` eine Liste der Namen, bei Typ ``num`` die Bitmaske.
   * - ``brother``
     - Ein Eintrag aus einem Wartungswert von Brother-Druckern, siehe unten. Der Code des Eintrags steht in
       ``snmp_brother_code``.

Die Namen bei ``error-state``: ``lowPaper``, ``noPaper``, ``lowToner``, ``noToner``, ``doorOpen``, ``jammed``,
``offline``, ``serviceRequested``, ``inputTrayMissing``, ``outputTrayMissing``, ``markerSupplyMissing``,
``outputNearFull``, ``outputFull``, ``inputTrayEmpty``, ``overduePreventMaint``.

snmp_brother_code
~~~~~~~~~~~~~~~~~

Code des Eintrags bei ``snmp_prop: brother``, zwei Hex-Ziffern wie ``6f``.

snmp_status
~~~~~~~~~~~

Ein Item vom Typ ``bool`` mit ``snmp_status: reachable`` ist ``True``, wenn das Gerät bei der letzten Abfrage
geantwortet hat, sonst ``False``. Das Item braucht kein ``snmp_oid``. Hat eine Instanz nur solche Items, fragt
das Plugin ``sysUpTime.0`` (``1.3.6.1.2.1.1.3.0``) ab; jede Antwort des Geräts gilt als erreichbar.


Beispiel
~~~~~~~~

.. code-block:: yaml

    nas:
        instance: snmp_nas

        erreichbar:
            type: bool
            snmp_status: reachable

        cpu_temperatur:
            type: num
            snmp_oid: '1.3.6.1.4.1.24681.1.2.5.0'
            snmp_prop: value

        cpu_auslastung:
            remark: Anteil 0 bis 1
            type: num
            snmp_oid: '1.3.6.1.4.1.24681.1.2.1.0'
            snmp_prop: value

        hostname:
            type: str
            snmp_oid: '1.3.6.1.2.1.1.5.0'

        mac_adresse:
            type: str
            snmp_oid: '1.3.6.1.2.1.2.2.1.6.2'
            snmp_prop: mac-address


Structs
-------

Das Plugin bringt drei Structs mit. Das Item, das ``struct`` angibt, braucht das Attribut ``instance`` mit
dem Namen der Plugin-Instanz:

.. code-block:: yaml

    drucker:
        instance: snmp_drucker
        struct:
          - snmp.system
          - snmp.printer
          - snmp.brother

``snmp.system``
    Erreichbarkeit und die System-Gruppe der MIB-II: Beschreibung, Laufzeit in Sekunden, Kontakt, Name und
    Standort. Alle SNMP-Geräte liefern diese Werte.

``snmp.printer``
    Werte der Printer-MIB (RFC 3805) für den ersten Drucker eines Geräts: Modell, Seriennummer, Geräte- und
    Druckerstatus, Fehlerzustand, Anzeige, Seitenzähler und Toner. Für den Toner liefern viele Drucker statt
    eines Füllstands ``-3`` (vorhanden) oder ``-2`` (unbekannt).

``snmp.brother``
    Firmware, Resttoner und Restlebensdauer der Trommel in Prozent, verbleibende Seiten bis zum Trommelwechsel
    und Seitenzähler von Brother-Laserdruckern.


Brother-Wartungswerte
---------------------

Brother-Laserdrucker liefern unter ``1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5`` Wartungswerte, die die Printer-MIB nicht
enthält, zum Beispiel den Resttoner in Prozent. Jeder dieser Werte besteht aus mehreren Einträgen mit einem
Code und einer Zahl. Mit ``snmp_prop: brother`` und ``snmp_brother_code`` erhält ein Item die Zahl eines
Eintrags. Fragen mehrere Items dieselbe OID ab, wird sie nur einmal gelesen.

Brother dokumentiert die Codes nicht. Die folgende Tabelle beruht auf einem MFC-L2860DWE. Andere Modelle können
andere Codes liefern; welche Einträge ein Gerät hat, zeigt das Web-Interface bei einer Abfrage der OID.

.. list-table::
   :header-rows: 1
   :widths: 30 10 60

   * - OID
     - Code
     - Bedeutung
   * - ``...5.5.8.0``
     - ``6f``
     - Resttoner in Hundertstel Prozent (``9900`` = 99 %)
   * - ``...5.5.8.0``
     - ``41``
     - Restlebensdauer der Trommel in Hundertstel Prozent
   * - ``...5.5.8.0``
     - ``11``
     - Anzahl der Trommeln
   * - ``...5.5.10.0``
     - ``00``
     - Seitenzähler
   * - ``...5.5.11.0``
     - ``82``
     - Verbleibende Seiten bis zum Trommelwechsel

.. code-block:: yaml

    resttoner:
        type: num
        snmp_oid: '1.3.6.1.4.1.2435.2.3.9.4.2.1.5.5.8.0'
        snmp_prop: brother
        snmp_brother_code: 6f
        eval: value / 100


Web-Interface
-------------

Der Kopf zeigt das abgefragte Gerät, ob es bei der letzten Abfrage geantwortet hat, den Zeitpunkt der letzten
Abfrage und den letzten Verbindungsfehler.

Der Reiter **Items** listet alle Items der Instanz mit OID, ``snmp_prop``, aktuellem Wert, letzter
Aktualisierung und einem etwaigen Fehler bei der Abfrage oder Umwandlung.

Im Reiter **OID abfragen** lässt sich eine beliebige OID des Geräts lesen, ohne ein Item anzulegen. **GET** liest
eine OID und zeigt, was jede Einstellung von ``snmp_prop`` aus dem Wert macht. Das hilft bei der Wahl von
``snmp_prop`` und zeigt die Einträge von Brother-Wartungswerten. **WALK** liest alle OIDs unterhalb der
angegebenen OID, höchstens 500 Werte.


Umstieg von Version 1
---------------------

Version 2 ist nicht vollständig kompatibel mit Version 1:

- Die Werte ``mac-adress`` und ``ip-adress`` von ``snmp_prop`` heißen jetzt ``mac-address`` und
  ``ip-address``. Für die alten Schreibweisen meldet SmartHomeNG beim Laden der Items eine Warnung und
  verwendet ``value``; die Umwandlung schlägt dann fehl. Die Items müssen angepasst werden.
- ``snmp_host`` muss angegeben werden. ``snmp_community`` ist ohne Angabe ``public``.
- ``error-state`` liefert die Namen der gemeldeten Fehler statt der Position des ersten Fehlerbits.
- ``string`` liest Text als UTF-8 statt als ASCII; Umlaute werden damit richtig dargestellt.
- Das Plugin benötigt ``puresnmp`` ab Version 2.0.
