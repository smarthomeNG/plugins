apiurl|/localhost:9001
description|Setzt einen konfigurierten Modus, z. B. Garagentor oeffnen/schliessen oder Luefterstufe. instance und mode im JSON anpassen.
json|{"directive": {"header": {"name": "SetMode", "namespace": "Alexa.ModeController", "instance": "Fan.Speed", "payloadVersion": "3", "messageId": "<message id>", "correlationToken": "<an opaque correlation token>"}, "endpoint": {"endpointId": "<endpoint id>", "scope": {"token": "<an OAuth2 bearer token>", "type": "BearerToken"}, "cookie": {}}, "payload": {"mode": "Speed.Low"}}}
