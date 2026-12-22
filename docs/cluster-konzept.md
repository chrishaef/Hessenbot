# Hessenbot-Cluster: Konzept

Diese Seite beschreibt, wozu der Cluster dient, wie er arbeitet und wo seine Grenzen liegen. Die Einrichtung steht in [cluster-setup.md](cluster-setup.md), Hardware und Funkgerät in [cluster-hardware.md](cluster-hardware.md).

## Ziel

Der Cluster soll das Mesh weiter versorgen, wenn ein Standort durch Strom-, Internet- oder Telekommunikationsausfall wegfällt, vor allem der Master. Dazu teilen alle Standorte ihre Daten, und die Slaves übernehmen die Aufgaben des Masters, solange er nicht erreichbar ist.

## Aufbau

Jeder Standort ist ein Raspberry Pi mit direkt angeschlossenem Funkgerät (`meshtasticd`), einem vollständigen Hessenbot und einer eigenen CouchDB. Ein Standort ist Master, die anderen sind Slaves.

```
Standort Master                          Standort Slave
┌──────────────────────────┐             ┌──────────────────────────┐
│ Hessenbot (Rolle master) │◄── 8421 ────│ Hessenbot (Rolle slave)  │
│ CouchDB                  │──── 5984 ──►│ CouchDB                  │
│ Funkgerät                │             │ Funkgerät                │
└────────────┬─────────────┘             └────────────┬─────────────┘
             │        Heartbeat über MQTT             │
             └───────────► MQTT-Broker ◄──────────────┘
```

| Verbindung | Zweck |
|---|---|
| Slave-Bot zum Master, Port 8421 | Heartbeat alle 30 Sekunden, mit gemeinsamem Token |
| Master-CouchDB zur Slave-CouchDB, Port 5984 | Replikation der Daten in beide Richtungen |
| Master-Bot über den MQTT-Broker zu den Slave-Bots | zweiter Heartbeat, signiert mit dem Token |

Die ersten beiden laufen direkt zwischen den Standorten, am besten über ein VPN.

## Grundregeln

1. **Jeder Bot bleibt er selbst.** Jeder Standort hat seine eigene Node-ID und seinen eigenen Schlüssel und tritt nie unter der Identität eines anderen auf.
2. **Alle haben denselben Datenbestand.** Jeder Bot arbeitet weiter auf seinen lokalen Dateien und gleicht sie einmal pro Minute mit seiner CouchDB ab. Die CouchDBs replizieren über den Master. Eine Änderung ist nach ein bis zwei Minuten überall.
3. **Es handelt immer nur einer.** Im Normalbetrieb stellt nur der Master DMs und Group-DMs zu, sendet Blitzwatch-Alarme und beantwortet Befehle in den Kanälen. Slaves nehmen alles an, senden davon aber nichts selbst. So bekommt niemand etwas doppelt.
4. **Fällt der Master aus, übernehmen die Slaves.** Bleiben beide Heartbeats aus, wechselt ein Slave nach anderthalb bis zwei Minuten in den Standalone-Modus und handelt selbst.

Eine DM, die ein Nutzer direkt an einen Slave schickt, beantwortet dieser Slave immer selbst, auch im Normalbetrieb.

## Use Cases

| Situation | Was passiert | Wodurch |
|---|---|---|
| Nutzer schreibt einen BBS-Beitrag an einem Slave | Der Beitrag steht kurz darauf an allen Standorten | Abgleich und Replikation |
| Nutzer hinterlässt eine BBS-DM an einem Slave | Der Master stellt sie zu, sobald er den Empfänger hört. Der Stand ist überall sichtbar. | gemeinsame Warteschlange, Regel 3 |
| Nutzer stellt einen Befehl in einem Kanal | Der Master antwortet, die Slaves schweigen | Regel 3 |
| Umfrage mit Stimmen an verschiedenen Standorten | Alle Stimmen zählen zusammen | jede Stimme ist ein eigener Datensatz |
| Blitzwatch-Abo an einem beliebigen Standort | Der Master alarmiert. Die Wartezeit nach einem Alarm gilt für alle. | geteilte Einstellungen und Alarmzeiten |
| Master-Standort fällt komplett aus | Slaves melden sich im Kanal, stellen wartende DMs zu, alarmieren, beantworten Kanalbefehle und DMs an den Master | beide Heartbeats fehlen, Standalone-Modus |
| Nur die Verbindung zwischen den Standorten fällt aus | Der Master arbeitet weiter, die Slaves übernehmen nicht. Der Datenabgleich ruht und holt später auf. | Heartbeat über MQTT |
| Master-Bot läuft, hat aber Funk oder MQTT verloren | Der Master meldet das im Heartbeat, die Slaves übernehmen | Statusfeld im Heartbeat |
| Nutzer schreibt während des Ausfalls den Master an | Ein Slave liest die DM und antwortet von seiner eigenen Node-ID als Stellvertreter | Master-Schlüssel, Trace-Datei oder MQTT |
| Master kommt zurück | Slaves gehen in den Normalbetrieb. Der Master übernimmt ihren Stand und sendet nichts doppelt. | Abgleich des Zustellstands |
| Ein Slave fällt aus | Nichts geht verloren. Nach der Rückkehr holt er alles nach. | Replikation, Löschmarkierungen |

## Ausfall erkennen

Der Slave prüft den Master auf zwei Wegen:

- **Direkt:** alle 30 Sekunden eine Abfrage an den Master. Die Antwort enthält, ob die Funk- und MQTT-Anbindung des Masters steht.
- **Über MQTT:** Der Master meldet sich alle 30 Sekunden auf einem eigenen Topic am Broker. Die Meldung ist mit dem Cluster-Token signiert und trägt einen Zeitstempel; gefälschte oder wiederholte Meldungen verwirft der Slave.

Der Slave übernimmt, wenn dreimal in Folge keiner der beiden Wege den Master zeigt, oder wenn der Master selbst meldet, dass seine Anbindung ausgefallen ist. Den Wechsel sagt er im Ansage-Kanal an, ebenso die Rückkehr.

## DMs an den Master übernehmen

Ein Funkgerät reicht DMs an fremde Node-IDs nicht an den Bot weiter. Deshalb braucht der Slave zwei Dinge:

- **Den privaten Schlüssel des Masters.** Der Master liest ihn aus seinem Funkgerät. Über „Key senden“ geht er nur an den gewählten Slave. Er wird nur im Bot-Prozess zum Lesen benutzt, nie in ein Funkgerät geladen, und nur im Standalone-Modus.
- **Einen Empfangsweg.** Vorgesehen ist die Trace-Datei von `meshtasticd`: Das Funkgerät schreibt jedes empfangene Paket roh in eine Datei, der Bot liest mit. Das braucht weder Internet noch Broker, und MQTT am Funkgerät bleibt an. Zusätzlich möglich ist der MQTT-Broker, an den Gateways solche DMs verschlüsselt hochladen.

Der Slave entschlüsselt die DM nach dem Verfahren der Firmware und antwortet von seiner eigenen Node-ID, gekennzeichnet als Stellvertreter. Der Nutzer bekommt die Antwort als neue Unterhaltung mit dem Slave.

## Datenabgleich

Abgeglichen werden BBS-Beiträge, DMs, Group-DMs, Umfragen, Orte, Checkliste, Inventar mit Warenkörben, NodeDB, Blitzwatch und News. Das Lagebild bleibt je Standort.

- **Erkennen, wer geändert hat:** Jeder Datensatz hat einen standortübergreifenden Schlüssel. Der Bot merkt sich den zuletzt abgeglichenen Stand und sieht daran, welche Seite geändert hat.
- **Löschungen:** Sie bleiben als Markierung erhalten und erreichen auch Standorte, die offline waren.
- **Zusammenführen:** Wo es geht, werden zwei Fassungen kombiniert. Bei Group-DMs gilt der weitere Stand je Empfänger, bei der NodeDB ergänzen sich die Felder, Stimmen einer Umfrage sind einzelne Datensätze.
- **Schutz vor Massenlöschung:** Ein plötzlich leerer Bestand wird zurückgeholt, statt überall gelöscht zu werden.

## Grenzen

- **Erreichbarkeit im Normalbetrieb:** Der Master muss Empfänger und Kanäle erreichen, über Funk oder MQTT. Eine DM an einen Node oder ein Kanalbefehl, den nur ein Slave per Funk hört, bleibt im Normalbetrieb unbeantwortet.
- **Slaves untereinander:** Die Replikation läuft über den Master. Fällt er aus, sehen sich die Slaves nicht. Hören mehrere denselben Empfänger oder Befehl, kann jeder zustellen oder antworten.
- **Beide Heartbeats weg, Master läuft:** Verliert ein Slave sowohl die direkte Verbindung als auch den Broker, während der Master weiterarbeitet, handeln beide. Für Nodes, die beide erreichen, sind dann Doppelzustellungen möglich.
- **Gleichzeitige Änderungen:** Am selben Datensatz bleibt die später abgeglichene Fassung. Beim Inventar kann der Bestand dann abweichen.
- **Übernahme von Master-DMs:** Der Slave muss den öffentlichen Schlüssel des Absenders kennen und die DM empfangen. Die Trace-Datei gibt es nur mit `meshtasticd`.
- **Schlüssel:** Der Master-Schlüssel liegt nach der Übergabe unverschlüsselt in den CouchDBs von Master und Slave.
- **Eigene Aussendungen je Standort:** MOTD, News und Warnmeldungen richten sich nach der `config.ini` des Standorts und laufen überall, wo sie eingeschaltet sind.

## Stand der Prüfung

Datenabgleich, Zustellregel, Schlüsselübergabe und Übernahme sind mit einem Master, zwei Slaves und echten CouchDB-Containern durchgespielt. Die Entschlüsselung stimmt mit dem Testvektor der Firmware überein. Heartbeat über HTTP und MQTT, Trace-Datei und Cluster-Seite sind durch automatische Tests abgedeckt. Noch nicht geprüft ist alles mit echtem Funkgerät und echtem Broker: der Compose-Stack, das Auslesen des Schlüssels, die Trace-Datei eines laufenden `meshtasticd` und der Heartbeat über einen echten Broker.
