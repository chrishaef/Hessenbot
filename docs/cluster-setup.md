# Hessenbot-Cluster einrichten

Diese Anleitung beschreibt, wie ein Master und ein oder mehrere Slaves des Hessenbot aufgesetzt werden. Sie gilt für den Branch `clusterbot`. Hardware und Funkgerät-Einstellungen stehen in [cluster-hardware.md](cluster-hardware.md).

Der Cluster ist ein Prototyp. Abschnitt 1 sagt, was heute funktioniert und was nicht. Bitte zuerst lesen, bevor ein Standort darauf aufgebaut wird.

## 1. Was der Cluster heute kann

Jeder Standort betreibt einen vollständigen Bot mit eigenem Funkgerät und eigener Node-ID. Der Cluster ergänzt das um eine Überwachung des Masters und um eine gemeinsame Datenbank.

| Funktion | Stand |
|---|---|
| Rollen Master, Slave, Standalone über Umgebungsvariablen | funktioniert |
| Slave überwacht den Master (Heartbeat) und meldet einen Ausfall im Kanal | funktioniert |
| Cluster-Seite im Web-Admin (`/cluster`), nur für Administratoren | funktioniert |
| CouchDB-Replikation zwischen Master und Slave | funktioniert, in beide Richtungen |
| Abgleich der BBS-DM-Warteschlange | nur zwischen Slaves, siehe unten |
| Abgleich von BBS-Beiträgen, Orten, Checkliste, Inventar | funktioniert nicht |
| Slave beantwortet DMs, die an den Master gerichtet sind | funktioniert nicht |
| „Key senden“ auf der Cluster-Seite | ohne Wirkung, nicht benutzen |
| Spalte „Zuletzt gesehen“ der Slave-Liste | bleibt auf „noch nie“ |

Zu den Einschränkungen im Einzelnen:

- **BBS-DM-Warteschlange.** Nur Slaves gleichen ihre Warteschlange mit der CouchDB ab, der Master-Bot nicht. DMs, die am Master warten, erreichen die Slaves also nicht. Bei mehreren Slaves hält jeder eine Kopie derselben DM und kann sie zustellen, wenn er den Empfänger hört. Der Empfänger kann sie dann mehrfach bekommen.
- **Beiträge, Orte, Checkliste, Inventar.** Der Abgleich erwartet andere Tabellen und Felder, als der Bot verwendet. Die Datenbanken werden angelegt und repliziert, bleiben aber leer.
- **DMs an den Master.** Das Funkgerät gibt nur Rundrufe und Pakete an die eigene Node-ID an den Bot weiter. DMs an den Master kommen beim Slave-Bot deshalb nie an. Auch die Entschlüsselung im Code entspricht nicht dem Verfahren der Firmware. Der Master-Schlüssel wird darum nirgends gebraucht: `HESSENBOT_MASTER_PRIVATE_KEY` bleibt leer.
- **Antworten im Kanal.** Master und Slaves antworten unabhängig voneinander. Hören mehrere Bots denselben Befehl in einem Kanal, antwortet jeder von ihnen.

Geprüft wurden die Replikation mit zwei CouchDB-3.3-Containern, der Heartbeat über HTTP und die Cluster-Seite in automatischen Tests. Nicht geprüft ist der vollständige Compose-Stack mit angeschlossenem Funkgerät.

## 2. Aufbau

```
Standort Master                          Standort Slave
┌──────────────────────────┐             ┌──────────────────────────┐
│ Hessenbot (Rolle master) │◄── 8421 ────│ Hessenbot (Rolle slave)  │
│   Web-Admin + Cluster-API│  Heartbeat  │   Web-Admin              │
│ CouchDB                  │──── 5984 ──►│ CouchDB                  │
│ Funkgerät                │ Replikation │ Funkgerät                │
└──────────────────────────┘             └──────────────────────────┘
```

Es gibt zwei Netzwerkverbindungen, beide laufen unverschlüsselt über HTTP:

| Von | Nach | Port | Zweck |
|---|---|---|---|
| Slave-Bot | Master, Web-Admin | 8421 | Heartbeat alle 30 Sekunden |
| Master-CouchDB | Slave-CouchDB | 5984 | Replikation in beide Richtungen |

Der Master baut die Replikation auf, nicht der Slave. Der Master muss deshalb die CouchDB jedes Slaves erreichen können. Ein Slave hinter einem Heimrouter braucht dafür ein VPN.

Empfohlen ist ein VPN zwischen den Standorten, zum Beispiel WireGuard. Die Beispiele unten verwenden `10.8.0.1` für den Master und `10.8.0.2` für den Slave.

## 3. Voraussetzungen

An jedem Standort:

- Linux-Rechner mit Docker Engine und dem Compose-Plugin (`docker compose version`)
- Meshtastic-Funkgerät, per USB angeschlossen oder per TCP erreichbar
- Git

Für den Cluster:

- Alle Funkgeräte nutzen dieselbe LoRa-Region, dasselbe Modem-Preset und dieselben Kanäle.
- Der Kanal für Ansagen existiert auf jedem Funkgerät unter demselben Index. Voreingestellt ist Index 2.
- Die Standorte erreichen sich über die Adressen aus Abschnitt 2.
- Ein gemeinsames API-Token, erzeugt mit `openssl rand -hex 32`.

## 4. Vorbereitung an jedem Standort

Repository holen und die Arbeitsdateien anlegen:

```bash
git clone -b clusterbot https://github.com/chrishaef/Hessenbot.git
cd Hessenbot
cp config.template config.ini
mkdir -p data logs
```

`config.ini` muss vor dem ersten Start als Datei existieren. Fehlt sie, legt Docker an ihrer Stelle ein Verzeichnis an und der Bot startet nicht.

In `config.ini` diese Werte setzen:

```ini
[interface]
type = serial
port = /dev/ttyACM0

[webAdmin]
enabled = True
host = 0.0.0.0
port = 8420
```

- `port = 8420` ist nötig, weil die Compose-Dateien diesen Port des Containers veröffentlichen. Die Vorlage steht auf 5000.
- Ohne eingeschaltetes Web-Admin gibt es auf dem Master keinen Heartbeat-Endpunkt und keine Cluster-Seite.
- Bei einem Funkgerät am Netzwerk: `type = tcp` und `hostname = …` eintragen und in der Compose-Datei den Block `devices:` entfernen. Docker startet den Container sonst nicht, wenn `/dev/ttyACM0` fehlt.

Alle übrigen Einstellungen des Bots (Standort, Wetter, BBS und so weiter) werden wie bei einem einzelnen Bot in `config.ini` oder im Web-Admin vorgenommen. Die Cluster-Einstellungen stehen ausschließlich in den `.env`-Dateien.

## 5. Master einrichten

```bash
cp .env.master.template .env.master
nano .env.master
```

Diese Werte anpassen:

| Variable | Wert |
|---|---|
| `HESSENBOT_NODE_NAME` | Anzeigename, zum Beispiel `Hessenbot Master` |
| `HESSENBOT_API_TOKEN` | das gemeinsame Token |
| `HESSENBOT_MASTER_API_BIND` | VPN-Adresse des Masters, zum Beispiel `10.8.0.1` |
| `HESSENBOT_MASTER_PRIVATE_KEY` | leer lassen |
| `COUCHDB_PASS` | eigenes Passwort für die CouchDB des Masters |
| `HESSENBOT_WEB_PASSWORD` | Passwort für das Web-Admin |
| `HESSENBOT_WEB_SECRET` | zufälliger Wert, zum Beispiel aus `openssl rand -hex 32` |
| `MESHTASTIC_SERIAL_DEVICE` | Gerätepfad des Funkgeräts auf dem Rechner |

Starten:

```bash
docker compose -f docker-compose.master.yml --env-file .env.master up -d --build
docker compose -f docker-compose.master.yml logs -f hessenbot
```

Im Log müssen diese Zeilen erscheinen:

```
ClusterStore: databases ready
Cluster: starting — role=master node='Hessenbot Master'
Cluster: initialized as MASTER — 'Hessenbot Master'
```

Den Heartbeat-Endpunkt prüfen, am besten gleich vom Slave-Standort aus:

```bash
curl -H "Authorization: Bearer DAS_TOKEN" http://10.8.0.1:8421/cluster/ping
```

Erwartete Antwort:

```json
{"status": "ok", "role": "master", "node": "Hessenbot Master", "mqtt_ok": true, "ts": 1766400000.0}
```

`mqtt_ok` gibt an, ob die Verbindung des Master-Bots zu seinem Funkgerät steht. Bei `false` behandeln die Slaves den Master als ausgefallen.

## 6. Slave einrichten

```bash
cp .env.slave.template .env.slave
nano .env.slave
```

| Variable | Wert |
|---|---|
| `HESSENBOT_NODE_NAME` | Anzeigename, zum Beispiel `Hessenbot FFM`. Er steht in den Ansagen im Kanal. |
| `HESSENBOT_MASTER_URL` | Adresse des Masters ohne Port und ohne Schrägstrich am Ende, zum Beispiel `http://10.8.0.1` |
| `HESSENBOT_MASTER_API_PORT` | `8421` |
| `HESSENBOT_API_TOKEN` | dasselbe Token wie auf dem Master |
| `HESSENBOT_MASTER_PRIVATE_KEY` | leer lassen |
| `COUCHDB_PASS` | eigenes Passwort für die CouchDB dieses Slaves |
| `COUCHDB_BIND` | VPN-Adresse des Slaves, zum Beispiel `10.8.0.2` |
| `HESSENBOT_STANDALONE_ANNOUNCE_CHANNEL` | Kanal-Index für Ansagen |
| `HESSENBOT_WEB_PASSWORD`, `HESSENBOT_WEB_SECRET` | wie beim Master, eigene Werte |
| `MESHTASTIC_SERIAL_DEVICE` | Gerätepfad des Funkgeräts |

Mit `COUCHDB_BIND=127.0.0.1` ist die CouchDB von außen nicht erreichbar. Der Master kann dann keine Replikation aufbauen.

Starten:

```bash
docker compose -f docker-compose.slave.yml --env-file .env.slave up -d --build
docker compose -f docker-compose.slave.yml logs -f hessenbot
```

Erwartete Zeilen im Log:

```
ClusterStore: databases ready
ClusterStore: sync bridge started (interval=60s)
Cluster: starting — role=slave node='Hessenbot FFM'
Cluster: heartbeat started — interval=30s threshold=3
```

Solange der Master erreichbar ist, bleibt das Log danach ruhig. Meldungen wie `Cluster: master nicht erreichbar (1/3)` zeigen ein Problem mit Adresse, Port oder Token.

## 7. Slave am Master eintragen und Replikation starten

1. Im Web-Admin des Masters als Administrator anmelden.
2. Die Seite `/cluster` öffnen, zum Beispiel `http://127.0.0.1:8420/cluster`. Sie hat keinen Eintrag in der Navigation.
3. Unter „Slave hinzufügen“ ausfüllen:

   | Feld | Wert |
   |---|---|
   | Node-ID | Node-ID des Slave-Funkgeräts, zum Beispiel `!11223344` |
   | Name | Anzeigename des Slaves |
   | CouchDB-URL | Adresse der Slave-CouchDB aus Sicht des Masters, zum Beispiel `http://10.8.0.2:5984` |
   | User, Pass | `COUCHDB_USER` und `COUCHDB_PASS` aus der `.env.slave` |

4. „Autorisieren + Replikation starten“ wählen.

Ob die Replikation läuft, zeigt die CouchDB des Masters:

```bash
curl -s -u admin:MASTER_COUCH_PASS http://127.0.0.1:5984/_scheduler/docs
```

Für jeden Slave erscheinen elf Einträge. Jeder muss `"state": "running"` zeigen. Steht dort `crashing`, erreicht der Master die CouchDB des Slaves nicht oder die Zugangsdaten stimmen nicht. Der Grund steht im Feld `info`.

Der Eintrag in der Slave-Liste dient der Übersicht und dem Start der Replikation. Der Heartbeat hängt nicht davon ab: Jeder Slave mit gültigem Token kann den Master abfragen.

## 8. Ausfall testen

Master-Bot anhalten:

```bash
docker compose -f docker-compose.master.yml stop hessenbot
```

Auf dem Slave erscheint alle 30 Sekunden eine Warnung und nach dem dritten Fehlversuch der Wechsel:

```
Cluster: master nicht erreichbar (1/3)
Cluster: master nicht erreichbar (2/3)
Cluster: master nicht erreichbar (3/3)
Cluster: mode change normal → standalone_active
```

Das dauert anderthalb bis zwei Minuten. Im Ansage-Kanal sendet der Slave:

> 📡 Hessenbot FFM läuft im Standalone-Modus (Master nicht erreichbar). Ich beantworte Anfragen stellvertretend.

Der Slave beantwortet dabei weiterhin nur Anfragen an sich selbst und in den Kanälen, siehe Abschnitt 1.

Master wieder starten:

```bash
docker compose -f docker-compose.master.yml start hessenbot
```

Nach dem nächsten erfolgreichen Heartbeat:

```
Cluster: mode change standalone_active → normal
Cluster: resync complete after reconnect
```

und im Kanal:

> ✅ Hessenbot FFM wieder mit Master verbunden. Normalbetrieb.

## 9. Betrieb

**Aktualisieren.** An jedem Standort:

```bash
git pull
docker compose -f docker-compose.master.yml --env-file .env.master up -d --build
```

Auf Slaves entsprechend mit `docker-compose.slave.yml` und `.env.slave`.

**Key-Ansage.** Jeder Bot im Cluster sendet stündlich eine Zeile mit dem Anfang seines öffentlichen Schlüssels in den Ansage-Kanal, erstmals eine Minute nach dem Start. `HESSENBOT_KEY_ANNOUNCE_INTERVAL=0` schaltet das ab.

**Slave entfernen.** „Sperren“ auf der Cluster-Seite markiert den Slave nur in der Liste. Die Replikation läuft weiter, bis ihre Einträge gelöscht sind. Das geht in der Oberfläche der Master-CouchDB unter `http://127.0.0.1:5984/_utils`, Bereich „Replication“: alle Einträge löschen, deren Name die Node-ID des Slaves enthält. Danach am Slave-Standort den Stack stoppen.

**Datensicherung.** Die CouchDB-Daten liegen im Docker-Volume `couchdb_data` des jeweiligen Stacks. Die Daten des Bots liegen wie gewohnt in `data/` und `config.ini`.

**MQTT-Überwachung am Slave.** Mit `HESSENBOT_MQTT_CHECK=true` und `HESSENBOT_MQTT_BROKER_URL=mqtt://broker:1883` prüft der Slave bei jedem Heartbeat zusätzlich, ob der Broker eine TCP-Verbindung annimmt. Schlägt das fehl, zählt es wie ein Ausfall des Masters.

## 10. Fehlersuche

| Beobachtung | Ursache | Abhilfe |
|---|---|---|
| Slave meldet dauerhaft `master nicht erreichbar` | Adresse, Port oder Token falsch. Ein falsches Token sieht im Log genauso aus wie ein Ausfall. | Den `curl`-Aufruf aus Abschnitt 5 vom Slave-Rechner ausführen. Antwort 401 heißt falsches Token. |
| Slave meldet `MQTT ausgefallen` | Der Master-Bot hat keine Verbindung zu seinem Funkgerät. | Funkgerät und `[interface]` am Master prüfen. |
| `curl` auf `/cluster/ping` bekommt keine Verbindung | Web-Admin am Master aus, falscher Port oder kein Passwort gesetzt | `[webAdmin]` in `config.ini` und `HESSENBOT_WEB_PASSWORD` prüfen, Log nach `Web admin:` durchsuchen |
| `ClusterStore: CouchDB not reachable` | CouchDB-Container läuft nicht oder Passwort passt nicht | `docker compose … ps` und `COUCHDB_PASS` prüfen |
| Meldung „Replikation fehlgeschlagen“ beim Autorisieren | CouchDB hat die Replikationseinträge abgelehnt | Log der Master-CouchDB ansehen, URL und Zugangsdaten prüfen |
| Replikation steht auf `crashing` | Master erreicht die Slave-CouchDB nicht | `COUCHDB_BIND` am Slave und die Verbindung prüfen: `curl http://10.8.0.2:5984/` vom Master-Rechner |
| Cluster-Seite leitet auf die Übersicht um | Konto ist kein Administrator | Mit einem Administrator-Konto anmelden |
| Bot-Container startet nicht, Fehler zu `/dev/ttyACM0` | Funkgerät nicht angeschlossen oder anderer Pfad | `MESHTASTIC_SERIAL_DEVICE` anpassen |
| Keine Ansage im Kanal | Kanal-Index existiert auf dem Funkgerät nicht | `HESSENBOT_STANDALONE_ANNOUNCE_CHANNEL` auf einen vorhandenen Index setzen |

## 11. Sicherheit

- `.env.master` und `.env.slave` enthalten Passwörter und das Token. Sie stehen in `.gitignore` und `.dockerignore` und gehören nicht ins Repository.
- Der Port 8421 des Masters führt auf das vollständige Web-Admin samt Anmeldeseite. Er sollte nur im VPN erreichbar sein (`HESSENBOT_MASTER_API_BIND`).
- Das Token gilt auch für die Service-API (`/api/v1/dm`), die im Cluster-Betrieb auf jedem Bot eingeschaltet ist. Wer das Token kennt und das Web-Admin erreicht, kann darüber DMs ins Mesh senden. Alle Zugriffe stehen im Web-Admin unter „API“.
- Heartbeat und Replikation laufen über HTTP. Ohne VPN gehen Token und CouchDB-Passwörter im Klartext über das Netz.
- Die Zugangsdaten der Slave-CouchDB stehen in den Replikationseinträgen der Master-CouchDB.
- Jeder Standort bekommt ein eigenes CouchDB-Passwort.

## 12. Alle Variablen

| Variable | Rolle | Vorgabe | Bedeutung |
|---|---|---|---|
| `HESSENBOT_ROLE` | beide | `standalone` | `master`, `slave` oder `standalone`. Die Compose-Dateien setzen den Wert fest. |
| `HESSENBOT_NODE_NAME` | beide | `Hessenbot` | Anzeigename in Ansagen und auf der Cluster-Seite |
| `HESSENBOT_API_TOKEN` | beide | leer | gemeinsames Token für Heartbeat und Service-API |
| `HESSENBOT_MASTER_API_BIND` | Master | `0.0.0.0` | Adresse, auf der Port 8421 veröffentlicht wird |
| `HESSENBOT_MASTER_API_PORT` | beide | `8421` | Port der Cluster-API am Master |
| `HESSENBOT_MASTER_URL` | Slave | leer | Adresse des Masters ohne Port |
| `HESSENBOT_MASTER_NODE_ID` | Slave | `0` | Node-ID des Master-Funkgeräts. Ohne Wirkung, solange Slaves keine DMs an den Master übernehmen können. |
| `HESSENBOT_MASTER_PRIVATE_KEY` | beide | leer | leer lassen, siehe Abschnitt 1 |
| `COUCHDB_URL` | beide | `http://localhost:5984` | CouchDB aus Sicht des Bots. Die Compose-Dateien setzen `http://couchdb:5984`. |
| `COUCHDB_USER`, `COUCHDB_PASS` | beide | `admin` | Zugang zur eigenen CouchDB |
| `COUCHDB_BIND` | beide | `127.0.0.1` | Adresse, auf der die CouchDB veröffentlicht wird. Am Slave die VPN-Adresse. |
| `COUCHDB_PORT` | Slave | `5984` | veröffentlichter CouchDB-Port am Slave |
| `HESSENBOT_MASTER_COUCH_PORT` | Master | `5984` | veröffentlichter CouchDB-Port am Master |
| `HESSENBOT_HEARTBEAT_INTERVAL` | Slave | `30` | Sekunden zwischen zwei Heartbeats |
| `HESSENBOT_FAILOVER_THRESHOLD` | Slave | `3` | Fehlversuche bis zum Standalone-Modus |
| `HESSENBOT_STANDALONE_ANNOUNCE_CHANNEL` | beide | `2` | Kanal-Index für Ansagen |
| `HESSENBOT_KEY_ANNOUNCE_INTERVAL` | beide | `3600` | Sekunden zwischen Key-Ansagen, `0` schaltet sie ab |
| `HESSENBOT_SERVICE_CHECK_TTL` | Slave | `60` | Sekunden, für die der Dienststatus der Cluster-Seite zwischengespeichert wird |
| `HESSENBOT_MQTT_CHECK` | Slave | `false` | zusätzliche Prüfung des MQTT-Brokers |
| `HESSENBOT_MQTT_BROKER_URL` | Slave | leer | Adresse des Brokers für diese Prüfung |
| `HESSENBOT_WEB_PASSWORD` | beide | leer | Passwort des Web-Admin, hat Vorrang vor `config.ini` |
| `HESSENBOT_WEB_SECRET` | beide | leer | Schlüssel für die Sitzungen des Web-Admin |
| `WEB_ADMIN_BIND`, `WEB_ADMIN_PORT` | beide | `127.0.0.1`, `8420` | Adresse und Port, unter denen das Web-Admin am Rechner erreichbar ist |
| `MESHTASTIC_SERIAL_DEVICE` | beide | `/dev/ttyACM0` | Gerätepfad des Funkgeräts |

`HESSENBOT_MASTER_USER`, `HESSENBOT_MASTER_PASS` und am Slave `HESSENBOT_MASTER_COUCH_PORT` stehen in den Vorlagen, werden vom Code aber nicht ausgewertet.
