.. index:: Plugins; rpi_info
.. index:: rpi_info

========
rpi_info
========

.. image:: webif/static/img/plugin_logo.png
   :alt: plugin logo
   :width: 300px
   :height: 300px
   :scale: 50 %
   :align: left

Unterstützte Geräte
===================

Raspberry Pi


Konfiguration
=============

Die Pluginparameter und die Informationen zur Item-spezifischen Konfiguration des Plugins sind
unter :doc:`/plugins_doc/config/rpi_info` beschrieben.

Mit ``pause_item`` kann das Plugin über ein bool-Item angehalten (``True``) und wieder gestartet (``False``)
werden.

Kann ein Wert nicht gelesen werden, behält das Item seinen bisherigen Wert. Im Log steht dazu eine Warnung.


Web Interface
=============

Das Plugin stellt ein WebIF zur Verfügung, in dem alle mit dem Plugin verknüpften Items gelistet sind.
