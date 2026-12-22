# Hessenbot-Cluster einrichten

Diese Anleitung beschreibt, wie ein Master und ein oder mehrere Slaves des Hessenbot aufgesetzt werden. Sie gilt für den Branch `clusterbot`. Hardware und Funkgerät-Einstellungen stehen in [cluster-hardware.md](cluster-hardware.md).

## 1. Was der Cluster kann

Jeder Standort betreibt einen vollständigen Bot mit eigenem Funkgerät und eigener Node-ID. Der Cluster ergänzt das um drei Dinge: einen gemeinsamen Datenbestand, eine Überwachung des Masters und die Übernahme durch die Slaves, wenn der Master ausfällt.

| Funktion | Stand |
|---|---|
| Rollen Master, Slave, Standalone über Umgebungsvariablen | funktioniert |
| Gemeinsamer Datenbestand: BBS-Beiträge, BBS-DMs, Orte, Checkliste, Inventar | funktioniert |
| Slave überwacht Master und MQTT und meldet einen Ausfall im Kanal | funktioniert |
| Slave übernimmt im Standalone-Modus die Zustellung wartender BBS-DMs | funktioniert |
| Cluster-Seite im Web-Admin (`/cluster`) mit Slave-Liste, nur für Administratoren | funktioniert |
| Slave beantwortet DMs, die an die Node-ID des Masters gerichtet sind | funktioniert nicht |
| „Key senden“ auf der Cluster-Seite | ohne Wirkung, nicht benutzen |

### Gemeinsamer Datenbestand

Jeder Bot gleicht seine Daten einmal pro Minute mit seiner CouchDB ab. Die CouchDBs replizieren untereinander über den Master. Eine Änderung ist nach etwa ein bis zwei Minuten an allen Standorten.

| Daten | Was übertragen wird |
|---|---|
| BBS-Beiträge | neue Beiträge und Löschungen |
| BBS-DMs | wartende DMs und ihr Zustellstand, einschließlich Lesebestätigung |
| Orte | gespeicherte Orte, Änderungen und Löschungen |
| Checkliste | Check-ins, Check-outs, Freigaben, Intervalle, Löschungen |
| Inventar | Artikel mit Preis und Bestand, Verkäufe, Leihen, Rückgaben |

Dabei gilt:

- Eine Datenart wird nur an Standorten abgeglichen, an denen die Funktion in `config.ini` eingeschaltet ist (`[bbs]`, `[checklist]`, `[inventory]`).
- Ändern zwei Standorte denselben Datensatz innerhalb derselben ein bis zwei Minuten, bleibt die später abgeglichene Fassung. Beim Inventar heißt das: Verkaufen zwei Standorte gleichzeitig denselben Artikel, stimmt der Bestand danach nicht.
- Zwei BBS-Beiträge mit gleichem Betreff und Text gelten als derselbe Beitrag. So verhält sich das BBS auch an einem einzelnen Bot.
- Die Nummern der BBS-Beiträge sind je Standort verschieden. `bbsread 3` zeigt an zwei Standorten nicht unbedingt denselben Beitrag.
- Nicht abgeglichen werden Group-DMs, Umfragen, die NodeDB, das Lagebild, Blitzwatch, News, die Warenkörbe des Inventars, `config.ini` und die Benutzer des Web-Admin.

### Wer BBS-DMs zustellt

Alle Standorte halten dieselbe Warteschlange. Zugestellt wird nach dieser Regel:

- Im Normalbetrieb stellt nur der Master zu. Er übernimmt auch Wiederholungen und das Ablaufen von DMs mit Lesebestätigung. Slaves nehmen DMs an und reichen sie weiter.
- Im Standalone-Modus stellt der Slave zu. Kommt der Master zurück, übernimmt er den Zustellstand der Slaves und stellt bereits zugestellte DMs nicht noch einmal zu.

Zwei Folgen dieser Regel:

- Der Master muss den Empfänger erreichen, über Funk oder über MQTT. Eine DM an einen Node, den nur ein Slave per Funk hört, wird im Normalbetrieb nicht zugestellt.
- Fällt der Master aus, erreichen sich auch die Slaves nicht mehr, weil die Replikation über ihn läuft. Hören mehrere Slaves denselben Empfänger, kann jeder von ihnen die DM zustellen.

### Was nicht geht

- **DMs an den Master.** Das Funkgerät gibt nur Rundrufe und Pakete an die eigene Node-ID an den Bot weiter. Eine DM an die Node-ID des Masters kommt beim Slave-Bot deshalb nie an und bleibt bei einem Ausfall unbeantwortet. Nutzer müssen dann den Slave anschreiben; dessen Ansage im Kanal nennt ihn. Der Master-Schlüssel wird nirgends gebraucht: `HESSENBOT_MASTER_PRIVATE_KEY` bleibt leer.
- **Antworten im Kanal.** Master und Slaves antworten unabhängig voneinander. Hören mehrere Bots denselben Befehl in einem Kanal, antwortet jeder von ihnen.

Geprüft wurden der Datenabgleich und die DM-Regel mit einem Master, zwei Slaves und drei CouchDB-3.3-Containern, außerdem der Heartbeat über HTTP und die Cluster-Seite in automatischen Tests. Nicht geprüft ist der vollständige Compose-Stack mit angeschlossenem Funkgerät.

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

[bbs]
enabled = True
```

- `port = 8420` ist nötig, weil die Compose-Dateien diesen Port des Containers veröffentlichen. Die Vorlage steht auf 5000.
- Ohne eingeschaltetes Web-Admin gibt es auf dem Master keinen Heartbeat-Endpunkt und keine Cluster-Seite.
- `[checklist]` und `[inventory]` einschalten, wenn diese Daten geteilt werden sollen. Die Schalter sollten an allen Standorten gleich stehen.
- Bei einem Funkgerät am Netzwerk: `type = tcp` und `hostname = …` eintragen und in der Compose-Datei den Block `devices:` entfernen. Docker startet den Container sonst nicht, wenn `/dev/ttyACM0` fehlt.

Alle übrigen Einstellungen des Bots (Standort, Wetter und so weiter) werden wie bei einem einzelnen Bot in `config.ini` oder im Web-Admin vorgenommen. Die Cluster-Einstellungen stehen ausschließlich in den `.env`-Dateien.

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
ClusterStore: sync bridge started (interval=60s)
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

`mqtt_ok` ist `false`, wenn der Master-Bot die Verbindung zu seinem Funkgerät verloren hat. Hält der Bot eine eigene MQTT-Verbindung (`[mqttListener]` in `config.ini`), zählt auch deren Ausfall. Die Slaves behandeln den Master bei `false` als ausgefallen.

## 6. Slave einrichten

```bash
cp .env.slave.template .env.slave
nano .env.slave
```

| Variable | Wert |
|---|---|
| `HESSENBOT_NODE_NAME` | Anzeigename, zum Beispiel `Hessenbot FFM`. Er steht in den Ansagen im Kanal und in der Slave-Liste des Masters. |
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
   | Name | Anzeigename des Slaves. Bleibt das Feld leer, gilt der Name aus dem Heartbeat. |
   | CouchDB-URL | Adresse der Slave-CouchDB aus Sicht des Masters, zum Beispiel `http://10.8.0.2:5984` |
   | User, Pass | `COUCHDB_USER` und `COUCHDB_PASS` aus der `.env.slave` |

4. „Autorisieren + Replikation starten“ wählen.

Ein laufender Slave steht meist schon in der Liste, bevor er eingetragen ist: Sein Heartbeat legt ihn als nicht autorisiert an. Die Node-ID lässt sich dort ablesen. Die Replikation startet erst über das Formular, weil nur dort die Zugangsdaten der Slave-CouchDB stehen.

Die Slave-Liste zeigt je Slave, wann der letzte Heartbeat kam und in welchem Modus der Slave ist. Bleibt der Heartbeat länger als drei Intervalle aus, steht dort „keine Meldung“.

Ob die Replikation läuft, zeigt die CouchDB des Masters:

```bash
curl -s -u admin:MASTER_COUCH_PASS http://127.0.0.1:5984/_scheduler/docs
```

Für jeden Slave erscheinen elf Einträge. Jeder muss `"state": "running"` zeigen. Steht dort `crashing`, erreicht der Master die CouchDB des Slaves nicht oder die Zugangsdaten stimmen nicht. Der Grund steht im Feld `info`.

Der Heartbeat hängt nicht vom Eintrag in der Liste ab: Jeder Slave mit gültigem Token kann den Master abfragen.

## 8. Abgleich und Ausfall testen

### Datenabgleich

Am Slave einen BBS-Beitrag schreiben, per Funk mit `bbspost` oder im Web-Admin. Nach spätestens zwei Minuten steht er im BBS des Masters. Im Log beider Bots erscheint dazu eine Zeile wie:

```
ClusterSync: hessenbot_bbs: 1 gesendet, 0 geholt, 0 lokal gelöscht, 0 als gelöscht gemeldet
```

### Ausfall des Masters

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

Ab jetzt stellt der Slave wartende BBS-DMs selbst zu.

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

Auf Slaves entsprechend mit `docker-compose.slave.yml` und `.env.slave`. Alle Standorte sollten denselben Stand haben.

**Key-Ansage.** Jeder Bot im Cluster sendet stündlich eine Zeile mit dem Anfang seines öffentlichen Schlüssels in den Ansage-Kanal, erstmals eine Minute nach dem Start. `HESSENBOT_KEY_ANNOUNCE_INTERVAL=0` schaltet das ab.

**Slave entfernen.** „Sperren“ auf der Cluster-Seite markiert den Slave als gesperrt und beendet seine Replikation. Bereits übertragene Daten bleiben an beiden Standorten. Danach am Slave-Standort den Stack stoppen. Der Heartbeat eines gesperrten Slaves wird weiter beantwortet.

**Datensicherung.** Die Daten des Bots liegen wie gewohnt in `data/` und `config.ini`, die der CouchDB im Docker-Volume `couchdb_data` des jeweiligen Stacks. `data/cluster_sync_state.json` hält fest, welchen Stand der Bot zuletzt abgeglichen hat. Die Datei gehört zum Standort und wird nicht zwischen Standorten kopiert. Geht sie verloren, gleicht der Bot beim nächsten Lauf neu ab; in der Zwischenzeit anderswo gelöschte Datensätze können dabei wieder auftauchen.

**Leerer Datenbestand.** Ist ein Datenbestand an einem Standort plötzlich leer, etwa weil eine Datei ersetzt wurde, löscht der Bot die Daten nicht im ganzen Cluster. Er holt sie zurück und schreibt eine Warnung ins Log.

**MQTT-Überwachung am Slave.** Mit `HESSENBOT_MQTT_CHECK=true` und `HESSENBOT_MQTT_BROKER_URL=mqtt://broker:1883` prüft der Slave bei jedem Heartbeat zusätzlich, ob der Broker eine TCP-Verbindung annimmt. Schlägt das fehl, zählt es wie ein Ausfall des Masters.

## 10. Fehlersuche

| Beobachtung | Ursache | Abhilfe |
|---|---|---|
| Slave meldet dauerhaft `master nicht erreichbar` | Adresse, Port oder Token falsch. Ein falsches Token sieht im Log genauso aus wie ein Ausfall. | Den `curl`-Aufruf aus Abschnitt 5 vom Slave-Rechner ausführen. Antwort 401 heißt falsches Token. |
| Slave meldet `MQTT ausgefallen` | Der Master-Bot hat keine Verbindung zu seinem Funkgerät oder zu seinem MQTT-Broker. | Funkgerät, `[interface]` und `[mqttListener]` am Master prüfen. |
| `curl` auf `/cluster/ping` bekommt keine Verbindung | Web-Admin am Master aus, falscher Port oder kein Passwort gesetzt | `[webAdmin]` in `config.ini` und `HESSENBOT_WEB_PASSWORD` prüfen, Log nach `Web admin:` durchsuchen |
| `ClusterStore: CouchDB not reachable` | CouchDB-Container läuft nicht oder Passwort passt nicht | `docker compose … ps` und `COUCHDB_PASS` prüfen |
| `ClusterStore: … sync failed` | Der Bot erreicht seine CouchDB nicht oder ein lokaler Datenbestand ist nicht lesbar. Die Meldung erscheint einmal je Fehler, nicht jede Minute. | Text der Meldung lesen, CouchDB-Container prüfen |
| Daten kommen am anderen Standort nicht an | Replikation läuft nicht, oder die Funktion ist dort ausgeschaltet | `_scheduler/docs` aus Abschnitt 7 prüfen; `[bbs]`, `[checklist]`, `[inventory]` in `config.ini` vergleichen |
| Meldung „Replikation fehlgeschlagen“ beim Autorisieren | CouchDB hat die Replikationseinträge abgelehnt | Log der Master-CouchDB ansehen, URL und Zugangsdaten prüfen |
| Replikation steht auf `crashing` | Master erreicht die Slave-CouchDB nicht | `COUCHDB_BIND` am Slave und die Verbindung prüfen: `curl http://10.8.0.2:5984/` vom Master-Rechner |
| Slave steht in der Liste auf „noch nie“ | Er hat seit dem Start des Masters keinen Heartbeat geschickt, oder er kennt die Node-ID seines Funkgeräts noch nicht | Log des Slaves prüfen; die Node-ID in der Liste mit der des Funkgeräts vergleichen |
| Eine BBS-DM wird nicht zugestellt | Im Normalbetrieb stellt nur der Master zu, und er hört den Empfänger nicht | Abschnitt 1, „Wer BBS-DMs zustellt“ |
| Cluster-Seite leitet auf die Übersicht um | Konto ist kein Administrator | Mit einem Administrator-Konto anmelden |
| Bot-Container startet nicht, Fehler zu `/dev/ttyACM0` | Funkgerät nicht angeschlossen oder anderer Pfad | `MESHTASTIC_SERIAL_DEVICE` anpassen |
| Keine Ansage im Kanal | Kanal-Index existiert auf dem Funkgerät nicht | `HESSENBOT_STANDALONE_ANNOUNCE_CHANNEL` auf einen vorhandenen Index setzen |

## 11. Sicherheit

- `.env.master` und `.env.slave` enthalten Passwörter und das Token. Sie stehen in `.gitignore` und `.dockerignore` und gehören nicht ins Repository.
- Der Port 8421 des Masters führt auf das vollständige Web-Admin samt Anmeldeseite. Er sollte nur im VPN erreichbar sein (`HESSENBOT_MASTER_API_BIND`).
- Das Token gilt auch für die Service-API (`/api/v1/dm`), die im Cluster-Betrieb auf jedem Bot eingeschaltet ist. Wer das Token kennt und das Web-Admin erreicht, kann darüber DMs ins Mesh senden. Alle Zugriffe stehen im Web-Admin unter „API“.
- Heartbeat und Replikation laufen über HTTP. Ohne VPN gehen Token und CouchDB-Passwörter im Klartext über das Netz.
- Die Zugangsdaten der Slave-CouchDB stehen in den Replikationseinträgen der Master-CouchDB.
- Alle Standorte sehen die geteilten Daten vollständig, auch nicht öffentliche BBS-DMs und private Orte.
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
| `HESSENBOT_HEARTBEAT_INTERVAL` | beide | `30` | Sekunden zwischen zwei Heartbeats. Der Master nutzt den Wert für die Anzeige „keine Meldung“. |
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
