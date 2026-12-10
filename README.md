# Hessenbot

**Hessenbot** ist ein Meshtastic-Autoresponder für [Meshhessen](https://meshhessen.de) — ein mittlerweile weit entfernter Fork von [SpudGunMan/meshing-around](https://github.com/SpudGunMan/meshing-around) (`main`).

Der Bot antwortet auf Mesh-Befehle (meist mit `!` am Anfang, per DM), bietet BBS, Wetter, Blitz/Unwetter, NINA/Katwarn-Warnungen, Traceroute, DM-Zustellüberwachung, ein Web-Dashboard und Werkzeuge für Netz und Community. Der Fokus liegt auf **EU/DE** und dem Flask-Portal unter `static/portal/`.

## Screenshots

### Web-Portal

![Statistik-Dashboard — Metriken, Aktivität, Top-Befehle, DM-Zustellung](docs/screenshots/dashboard.png)

| `/befehle` | `/nodedb` | `/faq` | `/bbs` |
|:---:|:---:|:---:|:---:|
| ![Befehlsliste](docs/screenshots/befehle.png) | ![NodeDB — 543 Knoten](docs/screenshots/nodedb.png) | ![FAQ & PKI-Check](docs/screenshots/faq.png) | ![BBS öffentlich & DM-Warteschlange](docs/screenshots/bbs.png) |

Öffentlich unter `/`, `/befehle`, `/mein-blitzwatch`, `/faq`, `/impressum`, `/datenschutz` — Admin-Login unter `/admin`.

### Mesh: Befehle & Trace

Screenshots aus dem **[Meshhessen Windows Client](https://github.com/SMLunchen/mh_windowsclient)** (Community-Meshtastic-Client für Windows) bzw. der **Meshtastic-App** (Android) — jeweils per DM.

![!ping, !loc, !whois, !blitz — QSL mit 1 Hop MQTT](docs/screenshots/mesh-befehle-web.png)

`!ping`, `!loc`, `!whois`, `!blitz` im Meshhessen Windows Client — inkl. Hop-Anzeige bei MQTT-Gateways.

| Meshtastic-App (Android, DM) | Meshhessen Windows Client (DM) |
|:---:|:---:|
| ![!trace BS1 — Hin/Zurück, 1 Hop](docs/screenshots/trace-dm-app.png) | ![!trace SKCR — Route über GWCR, BS1](docs/screenshots/trace-dm-web.png) |
| `!trace` + `!bbspost` | `!trace` |

```mermaid
flowchart LR
  subgraph Mesh["Meshtastic-Mesh"]
    Radio["Funk-Nodes"]
    GW["MQTT-Gateway"]
  end
  subgraph Bot["Hessenbot"]
    Flask["Web-Portal\n/ · /befehle · /admin"]
    Core["mesh_bot.py\nBefehle · BBS · Wetter"]
  end
  MD["meshtasticd\n(TCP)"]
  Radio <-- LoRa --> GW
  GW <-- MQTT --> MD
  MD <--> Core
  Core --> Flask
```

## Danksagung / Acknowledgements

Dieses Projekt wäre ohne **Kelly Keeton (K7MHI)** und alle Mitwirkenden an [**meshing-around**](https://github.com/SpudGunMan/meshing-around) nicht entstanden.

- Upstream: https://github.com/SpudGunMan/meshing-around  
- Fork-Basis: Branch `main` von meshing-around

Weitere Credits unten unter [Credits (Upstream)](#credits-upstream).

## Schnellstart

| Thema | Link |
|--------|------|
| Installation | [INSTALL.md](INSTALL.md) |
| Konfiguration | [config.template](config.template) → `config.ini` |
| Modul-Details | [modules/README.md](modules/README.md) |
| Mitwirken | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Sicherheit | [SECURITY.md](SECURITY.md) |
| Änderungen | [CHANGELOG.md](CHANGELOG.md) |
| Befehlsreferenz (Web) | `/befehle` am laufenden Portal |
| FAQ | `/faq` am laufenden Portal |

**Raspberry Pi 4 + RAK6421/RAK13302 (nativ, ein Befehl)** — Raspberry Pi OS Lite 64-bit (Debian 13 Trixie):

```sh
curl -fsSL https://raw.githubusercontent.com/chrishaef/Hessenbot/main/bootstrap.sh -o /tmp/hb-bootstrap.sh
sudo bash /tmp/hb-bootstrap.sh
```

Der Assistent fragt Preset, Kanäle, Standort und Web-Admin ab, installiert `meshtasticd` und den Bot als systemd-Dienste. Senden (TX) bleibt aus, bis die Antenne bestätigt ist. Details, `--dry-run` und `--revert`: [INSTALL.md](INSTALL.md#raspberry-pi--rak6421rak13302-native-one-command-install).

Manuell / andere Systeme:

```sh
git clone https://github.com/chrishaef/Hessenbot.git
cd Hessenbot
cp config.template config.ini
# config.ini anpassen (UTF-8), dann:
./bootstrap.sh --legacy   # oder install.sh — siehe INSTALL.md
./launch.sh mesh
```

**Wichtig für Meshhessen:** Der Bot ignoriert in der Regel den öffentlichen Standardkanal (ShortSlow). Befehle im **regionalen Kanal 1** (`#1MeshHessen`) senden oder als **DM** an den Bot.

## Was dieser Fork auszeichnet

### Meshhessen / Deutschland

- Betrieb im regionalen Kanal **1**; `defaultChannel` (oft 0 = ShortSlow) wird typischerweise **nicht** bedient (`ignoreDefaultChannel = True` in `config.template`)
- **NINA / Katwarn / DWD**: `!warning` für den **Standort** (Node-GPS oder Ort/Coords); `!dealert` für **ganz Hessen** (kein GPS). Quellen: [warnung.bund.de](https://warnung.bund.de) + DWD WarnWetter ([dwd.api.bund.dev](https://dwd.api.bund.dev/)); optional Auto-Broadcast
- **Wetter** über **Open-Meteo**: `!wx`, `!wxc`, `!uv`, `!regen`, `!blitz`
- **METAR** (`!metar`, optional ICAO): nächstgelegener Flughafen
- **Standort**: `!whereami`, `!loc` (mit Höhe), `!howfar`, `!map`, Repeater (`!rlist`)
- **Standort-Auflösung** (für Wetter, `!warning`, Blitz, METAR ohne ICAO, … — **nicht** für `!dealert`):
  1. Ort / Koordinaten / Maidenhead in der Nachricht (z. B. `!wx Fulda`)
  2. sonst frische NodeDB-Position (≤ 24 h) oder [Mesh-Karte](https://map.meshhessen.de)
  3. fehlt alles → **Positionsanfrage** an die Node (`Standort angefragt – kurz warten…`); bei Erfolg wird der Befehl automatisch nachgeholt
  4. Timeout → Hinweis, Ort/Koordinaten mitzuschicken (z. B. `!wx 50.34 8.76`) — **kein** stiller Bot-Standort-Fallback
- **Optional Ort/Koordinaten/Maidenhead-Grid**: z. B. `!wx Fulda`, `!blitz Friedberg`, `!regen 50.55 9.68` (auch `50,55 9,68`), `!wx JO40AA`, `!warning Fulda`. Ohne Angabe: NodeDB/Karte bzw. Positionsanfrage. Ausnahme: `!metar EDDF` (ICAO), `!loc` (andere Node), `!dealert` (immer Hessen)
- **Befehle per DM**: mit oder ohne `!`, wenn der Befehl das erste Wort ist (`ping`, `wx`, …). Im **Kanal** nur mit `!` (Ausnahme Channel-Test: nacktes `test`/`Test`)

### Ping, Trace & DM-Zustellung

- **`!ping` / `!ack` / `!cq`**: QSL-Antwort in mehreren Zeilen mit Ort, optional Maidenhead-Grid, Hops und SNR bzw. MQTT
- **`test` / `!test`**: vier Zeilen — `🎙 QSL - {Absender}`, `📍 {Ort} · {Maidenhead}`, `📡 Funk` / `☁️ MQTT` · `direkt` / `N Hops`, `📶 SNR … dB · RSSI … dBm` (Signalzeile entfällt, wenn keine Messwerte vorliegen, typisch MQTT). Lange Absendernamen werden gekürzt, damit die Antwort ein Paket bleibt.
- **Hop-Anzeige bei MQTT-Gateways:** Für über MQTT getunnelte Pakete werden Hops aus NodeDB, Trace-Cache und Paket-Metadaten aufgelöst — nicht mehr pauschal „0 Hops MQTT“.
- **`!trace` / `!trace MHH` / `!trace !604f8594`**: Meshtastic-Traceroute zum Bot bzw. Ziel; Ergebnis (Hin- und Rückweg) per **DM**. Globale Warteschlange (ein Trace gleichzeitig), ~65 s Abstand pro Funk-Interface.
- **Channel-Test** (optional): Auf konfigurierten Kanälen antwortet der Bot auf ein nacktes **`test`** / **`Test`** (ohne `!`) **direkt im Kanal** — gleiche Antwort wie `!test` (Absender, Bot-Standort + Maidenhead, MQTT/Funk + Hops, SNR/RSSI nur mit Messwerten). Pro Kanal alternativ eine Emoji-Reaction: 📡 bei Funk, ☁️ bei MQTT (im Web-Admin je Kanal wählbar). Ein-/Aus-Schaltung und Kanalauswahl im Web-Admin (Tab **Channel-Test**). Alle anderen Befehle bleiben unverändert (DM und/oder `!`).
- **`wantAckOnDm`**: Mesh-ACK auf DM-Antworten; Fehlzustellungen (inkl. PKI) werden geloggt und im Admin/Dashboard ausgewertet
- Konfiguration: `[messagingSettings]` in `config.ini` (`wantAckOnDm`, `dmDeliveryFailAlertThreshold`)

### Blitz (`!blitz`) und Blitzwatch

- Live-Einschläge (DMI, optional Blitzortung.org) + kurze Modell-Vorhersage (Open-Meteo)
- Ausgabe: Anzahl Einschläge, **Nächster**, **Weitester** und **Letzter** (zeitlich neuester) mit Distanz und Himmelsrichtung
- Standort der anfragenden Station oder optional `!blitz <Ort|Coords>`; in der Antwort wird die Standortquelle angezeigt
- **Blitzwatch** (automatisch, wenn `blitzWatchEnabled = True`):
  - prüft alle paar Minuten Live-Blitze gegen **Home** (frisches GPS ≤ 24 h oder Fix-Standort) und bis zu **3 Zusatzorte** (z. B. Relais/Equipment)
  - Standortangaben wie bei Wetter/`!blitz`: Ort, Koordinaten, Maidenhead-Grid
  - Warnung per **DM** (pro Treffer-Punkt) und **eine** Kanalnachricht (Kurzname + Distanz + Label)
  - Standard: aktiv (Opt-out), Home-Radius **8 km** (1–10 km), Cooldown **60 min** **pro Watch-Punkt** (+ Kanal), Bot-Node ausgeschlossen
  - Steuerung nur für die eigene Node:
    - `!blitzwatch` — Status; `!blitzwatch?` — Einstell-Hilfe
    - `on` / `off` — alle Warnungen
    - `5km` — Home-Radius (Default für neue Zusatzorte)
    - `home <Ort|Coords|Grid>` / `home gps` — Home Fix bzw. wieder GPS
    - `add [Nkm] <…>` — Zusatzort (max. 3); `N 5km` — Radius Slot N; `del N` — löschen
    - **`!blitzwatch web`** (Alias `set`) — nur per **DM**: 5-stelliger Code (ca. 15 Min., einmalig) für die Web-Einstellungen
  - **Web:** öffentliches Menü **Blitzwatch** (`/mein-blitzwatch`) — Code eingeben, dann Home/Radius/Zusatzorte im Browser setzen
  - Admin: Tab **Blitzwatch** (NodeDB-Liste, Suche, Editor); optional `[webAdmin] publicUrl` für den Link in der DM
  - Nutzerhilfe: **`/mein-blitzwatch#blitzwatch`** (auch verlinkt unter `/befehle` → Wetter & Warnungen)
  - Status in der NodeDB (Admin/öffentlich): z. B. **an 8km** / **an 8km+2** / **bereit 8km** / **aus**
  - Config: `[location]` `blitzWatchEnabled` und zugehörige Parameter (siehe `config.template`)

### Admin Mesh-Chat (DM & Kanal)

- **Mesh-DM**: Feed scrollt nur nach unten, wenn du schon unten bist, der Peer gewechselt wird oder du selbst sendest — Hochscrollen bleibt stehen. Suche findet bisherige Chats **und** Nodes aus der NodeDB (neue DM starten). Manager/Administrator können optional als BBS-DM (Zustellung sobald Node erreichbar, optional Lesebestätigung) einreihen — gleiche Warteschlange wie unter BBS → DMs; Verlauf zeigt die Nachricht und BBS-Systemstatus (Polling). Keine Interface-Auswahl (ein Radio).
- **Group-DM** (Admin-Tab): eine Nachricht an mehrere Nodes (Default max. 20, Pause 5 s, Config `bbsGroupDmMaxRecipients` / `bbsGroupDmSendGapSeconds`); immer BBS-Zustellung, optional Lesebestätigung/Alarmglocke/Öffentlich; speicherbare Gruppen-Presets; Status je Empfänger unter BBS und (wenn öffentlich) im Portal mit Kurzname+Status.
- **Kanal**: Dropdown mit allen Kanälen der verbundenen Meshtastic-Instanz (`get_channels_with_hash` beim Bot-Start, Refresh beim Öffnen der Seite); Umschalten von Feed und Sendeziel; Startkanal = `messagesChannel` (typisch `#1 MeshHessen`, `#0` oft ShortSlow). Keine Interface-Auswahl (ein Radio).

### Web-UI (Flask)

| URL | Inhalt |
|-----|--------|
| `/` | Öffentliches Statistik-Dashboard (Charts, BBS, NodeDB, Leaderboard 24h, DM-Zustellung 24h) |
| `/befehle` | Befehlsliste inkl. `!trace`; Link zur Blitzwatch-Erklärung |
| `/mein-blitzwatch` | Blitzwatch-Einstellungen per DM-Code + ausführliche Hilfe (`#blitzwatch`) |
| `/faq` | Hilfe & PKI-Check |
| `/impressum` | Impressum (Angaben aus `[webAdmin]`) |
| `/datenschutz` | Datenschutzhinweise |
| `/admin` | Login: BBS, DM, Logs, MOTD, Scheduler, News, NodeDB, Node Settings, Channel-Test, Blitzwatch, Einstellungen, **API**, **Benutzer**, … |
| `/admin/api` | Service-API: einschalten, API-Key einmalig erzeugen, Doku, Request-Log |
| `/admin/users` | ACP-Benutzer (Rollen + optionale Rechte pro Bereich; nur Administrator) |
| `/api/v1/dm` | Service-API (Token): Text-DM an eine Node senden — für externe Dienste wie das MQTT-Webadmin (Watchcat) |
| `/api/v1/whoami` | Service-API (Token): verbundene Bot-Radios / Node-IDs |

**Öffentliches Dashboard:** Metriken, Aktivitätscharts, Leaderboard (24-Stunden-Ansicht), BBS, NodeDB — ohne interne Log-Warnungen/Fehler-Kacheln.

**Admin-Bereich** (Tabs): Übersicht, DM, News, Kanal, NodeDB, **Node Settings**, Admin, MOTD, Scheduler, **Channel-Test**, **Blitzwatch**, BBS, Umfragen, Einstellungen, **API**, Banliste, Limits, Logs, **Benutzer**. Sichtbarkeit und Schreibrechte hängen von der ACP-Rolle ab (Administrator / Manager / Benutzer); optional können Administratoren im Tab **Benutzer** pro Account Bereichsrechte (Zugang / nur lesen) setzen, die die Rollen-Vorgabe überschreiben. Bootstrap-Login bleibt `[webAdmin] username`/`password` bzw. Env (immer voller Zugriff); zusätzliche Accounts in SQLite (`users_db`).

- **Übersicht / Host**: Uptime, RAM, Disk, Netz (Monat/Gesamt, Online-Check `hostNetCheckTarget`), CPU inkl. Pi-Throttle; Gesamt-Netzzähler für Administratoren zurücksetzbar
- **Übersicht / System**: Mit den Bereichsrechten **Software Update** / **Neustarten** / **Herunterfahren** / **LoRa TX / MQTT** (Default: nur Administrator) erscheinen die jeweiligen Buttons bzw. sind die Schalter bedienbar (sonst disabled); **Software Update** bei installiertem Root-Helper (auch wenn Ahead-Check unsicher ist); ohne Helper disabled mit Hinweis auf einmaliges `sudo ./update.sh`; Live-Log während des Updates; ohne systemd (z. B. Docker) kein aktiver Update-Button
- **MOTD** und **News**: Text bearbeiten plus automatischer Versand — Zeitplan mit klarer UI; Kanalwahl aus der Meshtastic-Instanz
- **Scheduler**: geplante Nachrichten oder Aktionen (Wetter, News, Sysinfo, …) mit derselben Intervall-UI und Kanalwahl vom Radio
- **Node Settings**: Einstellungen der verbundenen Meshtastic-Node als Unter-Tabs (`/node-settings?tab=…`), ohne Interface-Umschalter (ein Radio):
  - **Radio-Konfiguration**: Übersicht (Name, Rolle, Intervalle, feste Position — kein GPS am Bot), Benutzer (inkl. HAM-Modus, „nicht anschreibbar“), **Kanäle** (Name, Rolle, PSK, Up-/Downlink, Positionsgenauigkeit, stumm je Slot 0–7), Gerät, LoRa (inkl. Region, Preset, Sendeleistung), Position, Energie, Sicherheit (Schlüssel, Admin-Keys, Managed Mode), Display, Bluetooth
  - **Module**: MQTT, Ext. Benachrichtigung (+ Klingelton), Telemetrie, Neighbor Info, Range Test sowie — je nach installierter `meshtastic`-Version — Statusnachricht, Traffic Management, TAK
  - **Administration**: Uhrzeit setzen, Neustart, Herunterfahren, NodeDB-Reset, Werksreset (Konfiguration / Gerät)
  - Gefährliche Änderungen (Region, Preset/Frequenz, Sendeleistung über 14 dBm oder 0 = Regionsmaximum, TX aus, Duty-Cycle, Rollen außer CLIENT/CLIENT_MUTE/TAK/CLIENT_BASE, neuer privater Schlüssel, Managed Mode, Verbindung kappende Schalter, Resets) brauchen eine Bestätigung; HAM-Modus zusätzlich das Wort „HAM“ (die Firmware löscht dabei die PSKs aller Kanäle). Werte werden nie still begrenzt, ungültige Eingaben lehnen den ganzen Bereich ab
  - Vor dem Schreiben liest der Bot den Bereich frisch von der Node; hat er sich seit dem Laden der Seite geändert, wird nichts gespeichert. „Neu von der Node laden“ aktualisiert die Anzeige. Klingelton wird erst auf Klick gelesen
  - Alle Formulare tragen ein Sitzungs-Token (CSRF), das Login-Cookie ist `SameSite=Lax`
- **Blitzwatch (Admin):** NodeDB-Liste mit Suche; Nutzer-Einstellungen (Home, Radius, Zusatzorte)
- Einheitliche **Top-Navigation** (Statistik, Befehle, Blitzwatch, BBS, NodeDB, FAQ); Footer: Impressum · Datenschutz · GitHub
- Aktivierung: `[webAdmin] enabled = True` (siehe [config.template](config.template)); optional `publicUrl`, Impressumsfelder
- **Service-API** (optional, Tab **API**): `POST /api/v1/dm` sendet eine Text-DM (`{"node_id": "!aabbccdd", "text": "…"}`, optional `channel`/`interface`), `GET /api/v1/whoami` liefert Bot-Node-IDs. Auth per `Authorization: Bearer <token>` (oder `X-Api-Token`). Key wird im Admin zufällig erzeugt und **nur einmal** angezeigt; in der Config liegt der SHA-256-Hash (`api_token_hash`), Schalter `api_enabled`. Optional Env `HESSENBOT_API_TOKEN`. Ohne aktiven Token: `503`. Rate-Limit 30/min; Request-Audit in `logs/service_api.log`. Lange Texte chunkt der Bot wie gewohnt; DM-Zustell-ACKs über die bestehende DM-Statistik


### Kernfunktionen (aus meshing-around, beibehalten)

- Keyword-Responder, Notfall-Stichwörter (112, …)
- **BBS** (Posten, Lesen, DM, Link zwischen Bots; optional DM-Lesebestätigung `bbspost ack` / `ack <id>`)
- **LLM** (Ollama / OpenWebUI, optional)
- **Solar / HF** (`!solar`, `!hfcond`, `!sun`, `!moon`, `!howtall`)
- Scheduler, File-Monitor (`!readnews`), Sentry-Nähe, QRZ-Begrüßung, Inventar/Checklist (optional)
- Multi-Interface (bis zu 9 Radios), Nachrichten-Chunking (160 Zeichen)
- **Store & Forward**: `!messages` — letzte Nachrichten von Kanal 1 (`messagesChannel`, `messagesLimit` in `[general]`)
- **Umfragen** (`!poll`, Web-Admin)

## Wichtige Mesh-Befehle (Auswahl)

| Befehl | Beschreibung |
|--------|----------------|
| `!cmd` | Kurze Befehlsliste (aktivierte Traps) |
| `!ping` / `!test` | QSL mit Ort, optional Grid, Hops, SNR/MQTT |
| `!trace` / `!trace MHH` | Traceroute zu dir bzw. Ziel-Station (Ergebnis per DM, Warteschlange) |
| `!trace?` | Kurzhilfe zu `!trace` |
| `test` (ohne `!`) | Nur auf aktivierten Kanälen (Channel-Test): Antwort wie `!test`, direkt im Kanal |
| `!ack` | Wie Ping; bei wartender ACK-DM: Nutzer-Lesebestätigung (`ack <id>`) |
| `!bbspost ack @Node #Text` | BBS-DM mit Lesebestätigung (Config `bbsDmUserAckEnabled`) |
| `!warning` / `!warning Fulda` | NINA/Katwarn/DWD für Standort oder angegebenen Ort |
| `!dealert` | Warnungen für ganz Hessen (kein Node-GPS) |
| `!wx` / `!wx Fulda` / `!wx JO40AA` | Wetter (Open-Meteo); ohne Ort: Node-GPS bzw. Positionsanfrage |
| `!uv` / `!regen` / `!blitz` | UV, Regen, Blitz — optional Ort/Koordinaten; sonst wie `!wx` |
| `!blitzwatch` / `?` / `on` / `off` / `home` / `add` / `del` | Blitz-Nähe: Home + bis 3 Zusatzorte |
| `!blitzwatch web` | DM: Code für Web-Einstellungen (`/mein-blitzwatch`) |
| `!metar` / `!metar EDDF` | METAR nächster Flughafen bzw. ICAO |
| `!whereami` | Adresse der eigenen Node; ohne GPS: Positionsanfrage, sonst Hinweis |
| `!loc` | Letzte Position eines Knotens (NodeDB / Mesh-Karte) inkl. Höhe |
| `!howfar` / `!howfar reset` | Zurückgelegte Strecke seit letztem Aufruf (braucht GPS) |
| `!howtall <Schatten>` | Höhe per Sonnenwinkel (Schattenlänge in m/ft) |
| `!messages` | Letzte Nachrichten von Kanal 1 (ohne Bot-Befehle) |
| `!readnews` | News aus `data/news.txt` (oder `{quelle}_news.txt`) |
| `!bbslist`, `!bbspost`, … | Bulletin Board |
| `!poll` | Umfragen |

Voraussetzungen in `config.ini` (Auszug):

```ini
[general]
defaultChannel = 0
ignoreDefaultChannel = True
messagesChannel = 1
messagesLimit = 5
cmdBang = True

[location]
enabled = True
enableDEalerts = True
UseMeteoWxAPI = True
# Positionsanfrage wenn Node-GPS fehlt (Timeout/Cooldown siehe config.template)
locationRequestEnabled = True
locationRequestTimeoutSec = 25
locationRequestCooldownSec = 60

[messagingSettings]
wantAckOnDm = True
dmDeliveryFailAlertThreshold = 3

[channelTest]
enabled = False
channels =

[motdBroadcast]
enabled = False

[newsBroadcast]
enabled = False

[fileMon]
enable_read_news = True
news_file_path = data/news.txt

[webAdmin]
enabled = True
```

`cmdBang = True` — im Kanal beginnen Befehle mit `!`. Per DM auch ohne `!`, wenn der Befehl das erste Wort ist. Weitere Ausnahme: **Channel-Test** (nacktes `test`/`Test`). Unbekannte DMs: einmal Welcome, danach kurzer Hinweis max. alle 5 Min. (mit Link zu `/befehle` wenn `publicUrl` gesetzt).

## Entwicklung & Plattform

Entwicklung und Betrieb typischerweise auf **Linux** (z. B. Raspberry Pi) mit aktueller **Meshtastic-Firmware**. Python **3.8+**; Abhängigkeiten: [requirements.txt](requirements.txt).

`config.ini` muss **UTF-8** sein (keine Windows-1252-Kommentare), sonst bricht der Start ab.

Bitte verantwortungsvoll nutzen und lokale Vorschriften für Funk/Meshtastic beachten. Der Bot protokolliert Traffic und kann Positionsdaten verarbeiten.

### Docker

Siehe [script/docker/README.md](script/docker/README.md).

### MQTT

Wie im Upstream: kein dedizierter MQTT-Code; Betrieb über `meshtasticd` + MQTT-verknüpfte Software-Nodes ist möglich. Siehe [Meshtastic MQTT-Doku](https://meshtastic.org/docs/software/integrations/mqtt/mosquitto/).

### Firmware: DM-Keys & Favoriten

Ab Firmware 2.6: PKC/DM-Keys — Favoriten für BBS-Admins (`script/addFav.py`, `favoriteNodeList`). Details in [INSTALL.md](INSTALL.md) und `/faq` (PKI-Check).

## Tests

```sh
python3 modules/test_bot.py
# Optionale API-Tests (Netzwerk):
touch .checkall && python3 modules/test_bot.py
```

## Lizenz & Haftung

**Lizenz:** [GNU GPL v3](LICENSE).

Meshtastic® ist eine eingetragene Marke von Meshtastic LLC. Die Meshtastic-Softwarekomponenten stehen unter verschiedenen Lizenzen — siehe GitHub. **Keine Gewährleistung — Nutzung auf eigenes Risiko.**

Sicherheitsmeldungen: siehe [SECURITY.md](SECURITY.md).

## Credits (Upstream)

### Inspiration



### Tools

