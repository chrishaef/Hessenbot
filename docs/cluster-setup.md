# Hessenbot-Cluster einrichten

Diese Anleitung beschreibt, wie ein Master und ein oder mehrere Slaves des Hessenbot aufgesetzt werden. Sie gilt für den Branch `clusterbot`. Wozu der Cluster dient und wie er arbeitet, steht in [cluster-konzept.md](cluster-konzept.md), Hardware und Funkgerät-Einstellungen in [cluster-hardware.md](cluster-hardware.md).

## 1. Was der Cluster kann

Jeder Standort betreibt einen vollständigen Bot mit eigenem Funkgerät und eigener Node-ID. Der Cluster ergänzt das um drei Dinge: einen gemeinsamen Datenbestand, eine Überwachung des Masters und die Übernahme durch die Slaves, wenn der Master ausfällt.

| Funktion | Stand |
|---|---|
| Rollen Master, Slave, Standalone über Umgebungsvariablen | funktioniert |
| Gemeinsamer Datenbestand: BBS, DMs, Group-DMs, Umfragen, Orte, Checkliste, Inventar, NodeDB, Blitzwatch, News | funktioniert |
| Slave überwacht Master und MQTT und meldet einen Ausfall im Kanal | funktioniert |
| Slave übernimmt im Standalone-Modus Zustellung und Blitzwatch-Alarme | funktioniert |
| Slave beantwortet im Standalone-Modus DMs an die Node-ID des Masters | funktioniert über MQTT, siehe unten |
| Cluster-Seite im Web-Admin (`/cluster`) mit Slave-Liste, nur für Administratoren | funktioniert |
| Gemeinsames Lagebild | nicht Teil des Clusters; jeder Standort hat sein eigenes |

### Gemeinsamer Datenbestand

Jeder Bot gleicht seine Daten einmal pro Minute mit seiner CouchDB ab. Die CouchDBs replizieren untereinander über den Master. Eine Änderung ist nach etwa ein bis zwei Minuten an allen Standorten.

| Daten | Was übertragen wird |
|---|---|
| BBS-Beiträge | neue Beiträge und Löschungen |
| BBS-DMs | wartende DMs und ihr Zustellstand, einschließlich Lesebestätigung |
| Group-DMs | Group-DMs mit dem Zustellstand je Empfänger, Abbruch, Löschung; Empfängergruppen |
| Umfragen | Umfragen und jede einzelne Stimme |
| Orte | gespeicherte Orte, Änderungen und Löschungen |
| Checkliste | Check-ins, Check-outs, Freigaben, Intervalle, Löschungen |
| Inventar | Artikel mit Preis und Bestand, Verkäufe, Leihen, Rückgaben, Warenkörbe |
| NodeDB | Langname, Kurzname und öffentlicher Schlüssel der bekannten Nodes |
| Blitzwatch | Einstellungen je Node, zusätzliche Orte, Zeitpunkt des letzten Alarms |
| News | die News-Datei und die Dateien `data/<Quelle>_news.txt` |

Dabei gilt:

- Eine Datenart wird nur an Standorten abgeglichen, an denen die Funktion in `config.ini` eingeschaltet ist (`[bbs]`, `[checklist]`, `[inventory]`).
- Ändern zwei Standorte denselben Datensatz innerhalb derselben ein bis zwei Minuten, bleibt die später abgeglichene Fassung. Beim Inventar heißt das: Verkaufen zwei Standorte gleichzeitig denselben Artikel, stimmt der Bestand danach nicht.
- Zwei BBS-Beiträge mit gleichem Betreff und Text gelten als derselbe Beitrag. So verhält sich das BBS auch an einem einzelnen Bot.
- Die Nummern der BBS-Beiträge sind je Standort verschieden. `bbsread 3` zeigt an zwei Standorten nicht unbedingt denselben Beitrag.
- Umfragen behalten ihre Nummer, wenn sie an einem Standort angelegt werden. Legen zwei Standorte gleichzeitig Umfragen an, unterscheiden sich deren Nummern je Standort. Stimmen von verschiedenen Standorten zählen zusammen.
- Von der NodeDB wird geteilt, was an einem Node gleich bleibt: Namen und Schlüssel. Wann ein Standort einen Node zuletzt gehört hat und über wie viele Hops, bleibt dort. Räumt ein Standort alte Einträge auf, bleiben sie an den anderen erhalten.
- News-Dateien über 64 KB werden nicht übertragen.
- Nicht abgeglichen werden das Lagebild, die Einmal-Codes der Blitzwatch-Webseite, `config.ini` und die Benutzer des Web-Admin.

Das Lagebild zeigt, was der eigene Bot empfängt: jedes Paket mit Signalstärke und Hops aus Sicht dieses Standorts. Diese Beobachtungen lassen sich nicht einfach zusammenlegen, ohne dass die Darstellung falsch wird. Jeder Standort hat deshalb weiter sein eigenes Lagebild.

### Wer zustellt und alarmiert

Alle Standorte halten dieselben Warteschlangen und Einstellungen. Damit nichts doppelt gesendet wird, handelt immer nur ein Bot:

- Im Normalbetrieb der Master. Er stellt BBS-DMs und Group-DMs zu, übernimmt Wiederholungen und das Ablaufen von DMs mit Lesebestätigung, sendet die Blitzwatch-Alarme und beantwortet Befehle in den Kanälen. Slaves nehmen DMs an und reichen sie weiter; Befehle in Kanälen übergehen sie.
- Im Standalone-Modus der Slave. Kommt der Master zurück, übernimmt er den Stand der Slaves und sendet bereits Zugestelltes nicht noch einmal. Die Blitzwatch-Wartezeit nach einem Alarm gilt über den Wechsel hinweg.

Eine DM, die ein Nutzer direkt an einen Slave schickt, beantwortet dieser Slave immer selbst.

Folgen dieser Regel:

- Der Master muss den Empfänger erreichen, über Funk oder über MQTT. Eine DM an einen Node, den nur ein Slave per Funk hört, wird im Normalbetrieb nicht zugestellt.
- Der Master muss die Kanäle hören, in denen Befehle gestellt werden. Einen Befehl in einem Kanal, den nur ein Slave per Funk hört, beantwortet im Normalbetrieb niemand.
- Fällt der Master aus, erreichen sich auch die Slaves nicht mehr, weil die Replikation über ihn läuft. Hören mehrere Slaves denselben Empfänger, kann jeder von ihnen zustellen.

### DMs an den Master bei einem Ausfall

Schreibt ein Nutzer den Master an, während dessen Bot ausgefallen ist, kann ein Slave die DM lesen und an seiner Stelle antworten. Dafür braucht der Slave den privaten Schlüssel des Master-Funkgeräts.

Ein Funkgerät gibt empfangene Pakete an fremde Node-IDs nicht an den Bot weiter. Der Slave-Bot bekommt sie auf einem von zwei Wegen:

| Weg | Was nötig ist | Wann er trägt |
|---|---|---|
| Trace-Datei des Funkgeräts | Das Funkgerät läuft als `meshtasticd` auf dem Pi und schreibt jedes empfangene Paket roh in eine Datei. Der Bot liest sie mit. | Auch ohne Internet und ohne Broker. Das Funkgerät muss die DM selbst über LoRa hören. |
| MQTT-Broker | Am Slave der MQTT-Mithörer (`[mqttListener]`). Irgendein Gateway hört die DM und lädt sie verschlüsselt hoch. | Solange der Broker vom Slave-Standort aus erreichbar ist |

Die Trace-Datei ist der vorgesehene Weg für den Betrieb auf dem Raspberry Pi. MQTT am Funkgerät bleibt dabei unverändert eingeschaltet; die Datei ist eine zusätzliche Ausgabe von `meshtasticd`. Beide Wege lassen sich zugleich nutzen. Kommt dieselbe DM über beide, wird sie einmal beantwortet.

Die Trace-Datei gibt es nur bei `meshtasticd`, also bei einem LoRa-Modul direkt am Pi. Ein eigenständiges Funkgerät am USB-Anschluss hat keine solche Ausgabe; dort bleibt der Weg über den Broker.

So läuft es ab:

1. Der Nutzer sendet die DM an den Master.
2. Der Slave-Bot bekommt sie über einen der beiden Wege, erkennt die Node-ID des Masters als Empfänger und entschlüsselt sie mit dem Master-Schlüssel.
3. Der Slave beantwortet die DM von seiner eigenen Node-ID aus. Die Antwort beginnt mit „📡 <Name des Slaves> (Stellvertreter):“.

Voraussetzungen für beide Wege:

- Der Slave ist im Standalone-Modus. Im Normalbetrieb antwortet der Master selbst.
- Der Master-Schlüssel ist an den Slave übertragen, siehe Abschnitt 7.
- Der Slave kennt den öffentlichen Schlüssel des Absenders. Die NodeDB wird dafür zwischen den Standorten abgeglichen.
- Die DM erreicht per Funk das Funkgerät des Slaves (Trace-Datei) oder ein Gateway mit Internet (Broker).

Beantwortet werden Textnachrichten. Sind mehrere Slaves im Standalone-Modus und haben den Schlüssel, antwortet jeder von ihnen. Die Cluster-Seite des Slaves zeigt, ob er bereit ist und was gegebenenfalls fehlt.

Der Slave tritt dabei nie mit der Identität des Masters auf:

- Der Master-Schlüssel wird nur im Bot-Prozess des Slaves benutzt, und nur zum Lesen. Er wird in kein Slave-Funkgerät geladen. Jedes Funkgerät meldet sich im Mesh immer mit seiner eigenen Node-ID und seinem eigenen Schlüssel.
- Im Normalbetrieb benutzt der Slave den Master-Schlüssel gar nicht. Er liest DMs an den Master erst im Standalone-Modus.
- Antworten gehen von der Node-ID des Slaves aus und sind mit dessen eigenem Schlüssel verschlüsselt. Der Nutzer bekommt die Antwort deshalb als neue Unterhaltung mit dem Slave, nicht als Antwort des Masters.

Für den Weg über den Broker muss dieser von den Slave-Standorten aus erreichbar bleiben, wenn der Standort des Masters ausfällt. Ein Broker, der nur am Master-Standort läuft, fällt mit ihm aus. Dann bleibt die Trace-Datei.

### Was nicht geht

- **Gemeinsames Lagebild.** Bewusst nicht Teil des Clusters, siehe oben.
- **Eigene Aussendungen je Standort.** Zeitgesteuerte Aussendungen wie MOTD, News und Warnmeldungen richten sich nach der `config.ini` des Standorts. Sie laufen an jedem Standort, an dem sie eingeschaltet sind.

Geprüft wurden Datenabgleich, Zustellregel und Schlüsselübergabe mit einem Master, zwei Slaves und drei CouchDB-3.3-Containern. Die Entschlüsselung ist gegen den Testvektor aus den Tests der Firmware geprüft. Das Lesen der Trace-Datei ist mit nachgebildeten Zeilen im Format der Firmware getestet. Heartbeat und Cluster-Seite laufen in automatischen Tests. Nicht geprüft ist alles, was ein echtes Funkgerät braucht: der vollständige Compose-Stack, das Auslesen des Schlüssels aus dem Funkgerät und die Übernahme einer DM aus der Trace-Datei eines echten `meshtasticd` oder über einen echten Broker.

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

Zwischen den Standorten gibt es zwei direkte Verbindungen, beide laufen unverschlüsselt über HTTP:

| Von | Nach | Port | Zweck |
|---|---|---|---|
| Slave-Bot | Master, Web-Admin | 8421 | Heartbeat alle 30 Sekunden |
| Master-CouchDB | Slave-CouchDB | 5984 | Replikation in beide Richtungen |

Dazu kommt ein zweiter Heartbeat über den MQTT-Broker: Der Master meldet sich alle 30 Sekunden auf einem eigenen Topic, signiert mit dem Cluster-Token. Ein Slave übernimmt erst, wenn beide Heartbeats ausbleiben. Fällt nur die direkte Verbindung aus, etwa das VPN, läuft der Master weiter und der Slave bleibt im Normalbetrieb. Der Datenabgleich ruht in dieser Zeit und holt danach auf.

Für den zweiten Heartbeat muss an Master und Slaves der MQTT-Mithörer eingeschaltet sein (`[mqttListener]` in `config.ini`), und das verwendete Konto muss am Broker auf `<Root-Topic>/hessenbot/cluster` senden und lesen dürfen. Ohne das gilt nur der direkte Heartbeat.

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
| `HESSENBOT_MASTER_PRIVATE_KEY` | leer lassen; der Bot liest den Schlüssel aus dem Funkgerät |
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
| `HESSENBOT_MASTER_PRIVATE_KEY` | leer lassen; der Schlüssel kommt vom Master, siehe Abschnitt 7 |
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

An Master und Slaves den MQTT-Mithörer einschalten, damit der zweite Heartbeat läuft (Abschnitt 2):

```ini
[mqttListener]
enabled = True
```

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

Für jeden Slave erscheinen 21 Einträge. Jeder muss `"state": "running"` zeigen. Steht dort `crashing`, erreicht der Master die CouchDB des Slaves nicht oder die Zugangsdaten stimmen nicht. Der Grund steht im Feld `info`.

Der Heartbeat hängt nicht vom Eintrag in der Liste ab: Jeder Slave mit gültigem Token kann den Master abfragen.

Slaves, die schon vor einem Update eingetragen waren, müssen nicht neu eingetragen werden. Kommen mit einem Update weitere Datenarten hinzu, ergänzt der Master die Replikation beim Start selbst.

### Master-Schlüssel an den Slave geben

Damit ein Slave bei einem Ausfall DMs an den Master beantworten kann (Abschnitt 1), in der Slave-Liste „Key senden“ wählen. Der Master liest den privaten Schlüssel aus seinem Funkgerät und legt ihn für diesen Slave in der CouchDB ab. Die Replikation überträgt ihn nur an diesen Slave. Der Slave übernimmt ihn nach ein bis zwei Minuten, zusammen mit der Node-ID des Masters. Seine Cluster-Seite zeigt danach „DMs an den Master übernehmen: bereit“, sofern auch der MQTT-Mithörer läuft.

Liefert das Funkgerät den Schlüssel nicht, meldet die Seite das. Dann den Schlüssel am Master in `HESSENBOT_MASTER_PRIVATE_KEY` eintragen (Base64, aus `meshtastic --export-config`) und den Bot neu starten.

Am Slave zusätzlich einen Empfangsweg einrichten (Abschnitt 1, „DMs an den Master bei einem Ausfall“).

### Empfangsweg Trace-Datei (meshtasticd auf dem Pi)

1. Ein Verzeichnis anlegen, in das `meshtasticd` schreiben darf. Der Benutzer des Dienstes steht in `systemctl show meshtasticd -p User`; ist die Ausgabe leer, läuft er als `root`.

   ```bash
   sudo install -d -o meshtasticd -g meshtasticd -m 750 /var/log/meshtasticd
   ```

2. In `/etc/meshtasticd/config.yaml` die Trace-Datei eintragen und den Dienst neu starten:

   ```yaml
   Logging:
     TraceFile: /var/log/meshtasticd/packets.json
   ```

   ```bash
   sudo systemctl restart meshtasticd
   ```

   Die Datei wächst mit jedem empfangenen Paket um eine Zeile.

3. Die Datei begrenzen, sonst füllt sie auf Dauer die Karte. `/etc/logrotate.d/meshtasticd-trace` anlegen:

   ```
   /var/log/meshtasticd/packets.json {
       size 20M
       rotate 1
       copytruncate
       missingok
       notifempty
   }
   ```

   `copytruncate` ist nötig, weil `meshtasticd` die Datei offen hält.

4. Dem Bot die Datei nennen. In `.env.slave`:

   ```
   HESSENBOT_RADIO_TRACE_FILE=/radio-trace/packets.json
   RADIO_TRACE_DIR=/var/log/meshtasticd
   ```

   `RADIO_TRACE_DIR` ist das Verzeichnis auf dem Pi; die Compose-Datei bindet es nur lesend als `/radio-trace` in den Container ein. Läuft der Bot ohne Docker, steht in `HESSENBOT_RADIO_TRACE_FILE` direkt der Pfad auf dem Pi, und der Benutzer des Bots braucht Leserecht auf die Datei.

5. Den Slave neu starten. Im Log erscheint:

   ```
   ClusterTrace: following radio trace /radio-trace/packets.json
   ```

Der Bot liest nur, was nach seinem Start in die Datei geschrieben wird. Er wertet die Zeilen ausschließlich im Standalone-Modus aus und nur für DMs an den Master.

Die Datei enthält alle empfangenen Pakete, die entschlüsselbaren zusätzlich im Klartext. Sie sollte deshalb nur für `meshtasticd` und den Bot lesbar sein.

Läuft `meshtasticd` auf dem Pi und der Bot im Container, verbindet sich der Bot per TCP mit dem Funkgerät: in `config.ini` `type = tcp` und `hostname = host.docker.internal`, und in `docker-compose.slave.yml` den Block `devices:` entfernen.

### Empfangsweg MQTT-Broker

Den MQTT-Mithörer einschalten:

```ini
[mqttListener]
enabled = True
```

Ohne weitere Angaben nutzt er die MQTT-Zugangsdaten des eigenen Funkgeräts. Ein eigenes, nur lesendes Konto am Broker ist die sauberere Lösung; die Felder dafür stehen in `config.template`.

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

Das dauert anderthalb bis zwei Minuten. Wird statt des Bots nur die Verbindung zwischen den Standorten getrennt, bleibt der Wechsel aus, solange der Heartbeat über MQTT ankommt; im Log steht dann `Master per HTTP nicht erreichbar, sein Heartbeat kommt aber über MQTT — keine Übernahme`. Im Ansage-Kanal sendet der Slave:

> 📡 Hessenbot FFM läuft im Standalone-Modus (Master nicht erreichbar). Ich beantworte Anfragen stellvertretend.

Ab jetzt stellt der Slave wartende DMs selbst zu, sendet Blitzwatch-Alarme und beantwortet Befehle in den Kanälen.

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
| Slave übernimmt, obwohl nur das VPN ausgefallen ist | Der zweite Heartbeat über MQTT kommt nicht an | `[mqttListener]` an Master und Slave prüfen; am Broker das Topic `<Root-Topic>/hessenbot/cluster` für das Konto freigeben; das Token muss an beiden Standorten gleich sein |
| Slave antwortet nicht auf Befehle im Kanal | Im Normalbetrieb antwortet nur der Master | Abschnitt 1, „Wer zustellt und alarmiert“ |
| `curl` auf `/cluster/ping` bekommt keine Verbindung | Web-Admin am Master aus, falscher Port oder kein Passwort gesetzt | `[webAdmin]` in `config.ini` und `HESSENBOT_WEB_PASSWORD` prüfen, Log nach `Web admin:` durchsuchen |
| `ClusterStore: CouchDB not reachable` | CouchDB-Container läuft nicht oder Passwort passt nicht | `docker compose … ps` und `COUCHDB_PASS` prüfen |
| `ClusterStore: … sync failed` | Der Bot erreicht seine CouchDB nicht oder ein lokaler Datenbestand ist nicht lesbar. Die Meldung erscheint einmal je Fehler, nicht jede Minute. | Text der Meldung lesen, CouchDB-Container prüfen |
| Daten kommen am anderen Standort nicht an | Replikation läuft nicht, oder die Funktion ist dort ausgeschaltet | `_scheduler/docs` aus Abschnitt 7 prüfen; `[bbs]`, `[checklist]`, `[inventory]` in `config.ini` vergleichen |
| Meldung „Replikation fehlgeschlagen“ beim Autorisieren | CouchDB hat die Replikationseinträge abgelehnt | Log der Master-CouchDB ansehen, URL und Zugangsdaten prüfen |
| Replikation steht auf `crashing` | Master erreicht die Slave-CouchDB nicht | `COUCHDB_BIND` am Slave und die Verbindung prüfen: `curl http://10.8.0.2:5984/` vom Master-Rechner |
| Slave steht in der Liste auf „noch nie“ | Er hat seit dem Start des Masters keinen Heartbeat geschickt, oder er kennt die Node-ID seines Funkgeräts noch nicht | Log des Slaves prüfen; die Node-ID in der Liste mit der des Funkgeräts vergleichen |
| Eine BBS-DM wird nicht zugestellt | Im Normalbetrieb stellt nur der Master zu, und er hört den Empfänger nicht | Abschnitt 1, „Wer zustellt und alarmiert“ |
| Slave beantwortet DMs an den Master nicht | Er ist nicht im Standalone-Modus, oder eine Voraussetzung fehlt | Cluster-Seite des Slaves öffnen: Sie nennt, was fehlt. Im Log des Slaves steht bei Erfolg `Cluster: answering DM to master`. |
| Cluster-Seite meldet „Trace-Datei des Funkgeräts nicht lesbar“ | Datei fehlt, falscher Pfad oder kein Leserecht | Prüfen, ob `meshtasticd` die Datei schreibt (`tail -f`), `RADIO_TRACE_DIR` und Rechte prüfen |
| „Master-Key nicht verfügbar“ bei „Key senden“ | Das Funkgerät gibt den Schlüssel nicht heraus | Schlüssel in `HESSENBOT_MASTER_PRIVATE_KEY` am Master eintragen, Abschnitt 7 |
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
- Der Master-Schlüssel liegt nach „Key senden“ unverschlüsselt in der CouchDB des Masters und des Slaves. Wer eine dieser Datenbanken lesen kann, kann alle DMs an den Master entschlüsseln. Den Schlüssel deshalb nur an Slaves geben, deren Standort und CouchDB-Zugang vertrauenswürdig sind, und die CouchDBs nur im VPN erreichbar machen. Wird ein Slave aufgegeben, hilft nur ein neues Schlüsselpaar am Master-Funkgerät.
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
| `HESSENBOT_MASTER_NODE_ID` | Slave | `0` | Node-ID des Master-Funkgeräts. Kann leer bleiben: Der Slave bekommt sie mit dem Master-Schlüssel. |
| `HESSENBOT_MASTER_PRIVATE_KEY` | beide | leer | Privater Schlüssel des Master-Funkgeräts, Base64. Normalerweise leer: Der Master liest ihn aus dem Funkgerät, der Slave bekommt ihn über „Key senden“. Ein eingetragener Wert hat Vorrang. |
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
| `HESSENBOT_MQTT_HEARTBEAT_TOPIC` | beide | `{root}/hessenbot/cluster` | Topic für den zweiten Heartbeat. `{root}` steht für das Root-Topic des Mesh. An allen Standorten gleich. |
| `HESSENBOT_RADIO_TRACE_FILE` | Slave | leer | Trace-Datei von `meshtasticd`, aus Sicht des Bots. Leer = dieser Empfangsweg ist aus. |
| `RADIO_TRACE_DIR` | Slave | `./data/radio-trace` | Verzeichnis der Trace-Datei auf dem Pi; wird als `/radio-trace` in den Container eingebunden |
| `HESSENBOT_WEB_PASSWORD` | beide | leer | Passwort des Web-Admin, hat Vorrang vor `config.ini` |
| `HESSENBOT_WEB_SECRET` | beide | leer | Schlüssel für die Sitzungen des Web-Admin |
| `WEB_ADMIN_BIND`, `WEB_ADMIN_PORT` | beide | `127.0.0.1`, `8420` | Adresse und Port, unter denen das Web-Admin am Rechner erreichbar ist |
| `MESHTASTIC_SERIAL_DEVICE` | beide | `/dev/ttyACM0` | Gerätepfad des Funkgeräts |

`HESSENBOT_MASTER_USER`, `HESSENBOT_MASTER_PASS` und am Slave `HESSENBOT_MASTER_COUCH_PORT` stehen in den Vorlagen, werden vom Code aber nicht ausgewertet.
