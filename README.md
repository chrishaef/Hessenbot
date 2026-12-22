# Hessenbot

**Hessenbot** ist ein [Meshtastic](https://meshtastic.org)-Autoresponder für das hessische LoRa-Mesh-Netz [Meshhessen](https://meshhessen.de) — ausgerichtet auf **Deutschland / Hessen**, mit öffentlichem Web-Portal und Admin-Bereich.

| | |
|--|--|
| Installation (Detail) | [INSTALL.md](INSTALL.md) · [docs/betrieb.md](docs/betrieb.md) |
| Architektur | [docs/architektur.md](docs/architektur.md) |
| Warnspeicher / DAB+-Warnungen | [docs/dab-warnungen.md](docs/dab-warnungen.md) |
| Module | [modules/README.md](modules/README.md) |
| Konfiguration | [config.template](config.template) → `config.ini` |
| Mitwirken / Sicherheit / Änderungen | [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) · [CHANGELOG.md](CHANGELOG.md) |

---

## 1. Projektübersicht & Einsatzzweck

### Was ist das Projekt?

**Meshtastic** vernetzt kleine LoRa-Funkgeräte zu einem dezentralen Mesh — ohne klassisches Mobilfunknetz. In Hessen betreibt die Community dafür [Meshhessen.de](https://meshhessen.de).

**Hessenbot** ist der dazugehörige Netz-Assistent: Er hängt an einer Meshtastic-Node und antwortet auf Befehle im Mesh (Kanal oder Direktnachricht) — Wetter, Warnungen, Traceroute, Pinnwand und mehr — in kurzen, radio-tauglichen Nachrichten.

Zusätzlich stellt er die **Webseite** für Meshhessen bereit: öffentliche Statistik und Hilfe sowie einen geschützten Admin-Bereich für Betrieb und Netzpflege. Typischer Einsatzort ist ein Raspberry Pi mit LoRa-Modem im Meshhessen-Netz.

### Hauptfunktionen

- **Mesh-Befehle** — Ping/QSL, Trace, Standort, Wetter, Blitz, BBS, Umfragen und mehr, angepasst an kurze Funkpakete
- **Warnungen DE** — `!warning` am Standort (NINA/Katwarn/MoWaS/DWD); `!dealert` für ganz Hessen
- **Blitzwatch** — Nähe-Warnung zu Home und Zusatzorten, Steuerung per Mesh und Web-Code
- **Antennenpflege** — Node-Besitzer tragen Höhe, Gewinn, Art und Platzierung ihrer Antenne ein (DM `ant …` oder Portal `/antenne`); der Bot überträgt sie an den Meshhessen-MQTT-Webadmin für die Reichweiten-Karte
- **Öffentliches Portal** — Dashboard, Befehle, NodeDB, BBS, FAQ, Blitzwatch-Hilfe
- **Admin Control Panel** — Mesh-DM/Group-DM, Node-Einstellungen, Scheduler, Logs, Update/Neustart (mit Rechten)
- **DM-Zustellüberwachung** — Mesh-ACKs, BBS-Warteschlange, Lesebestätigung
- **Service-API** — externe Dienste können Text-DMs auslösen (Token-geschützt)

### Visuelle Tour

#### Web-Portal (öffentlich)

![Statistik-Dashboard — Metriken, Aktivität, Top-Befehle, DM-Zustellung](docs/images/dashboard.png)

| `/faq` | `/bbs` | `/mein-blitzwatch` |
|:---:|:---:|:---:|
| ![FAQ & PKI-Check](docs/images/faq.png) | ![BBS öffentlich & DM-Warteschlange](docs/images/bbs.png) | ![Blitzwatch Web](docs/images/mein-blitzwatch.png) |

Weitere Seiten: `/befehle`, `/nodedb`, `/impressum`, `/datenschutz`. Admin-Login: `/admin`.

![Befehlsliste](docs/images/befehle.png)

![NodeDB](docs/images/nodedb.png)

#### Admin Control Panel

![Admin Übersicht — Verbindung, Host, System, Update](docs/images/admin-uebersicht.png)

| Mesh-DM (BBS-ACK) | Node Settings |
|:---:|:---:|
| ![Mesh-DM mit Lesebestätigung](docs/images/admin-mesh-dm.png) | ![Node Settings Übersicht](docs/images/admin-node-settings.png) |

#### Mesh: Befehle & Antworten

Channel-Test (`test` im Kanal) und kompakte Warnungen:

| QSL / Channel-Test | `!warning` |
|:---:|:---:|
| ![QSL-Antwort im Kanal](docs/images/mesh-channel-test-qsl.png) | ![Kompakte DWD-Warnungen](docs/images/mesh-warning.png) |

BBS-DM Lesebestätigung und weitere Beispiele (Windows Client / App):

![Lesebestätigung ack id](docs/images/mesh-ack-dm.png)

![!ping, !loc, !whois, !blitz](docs/images/mesh-befehle-web.png)

| Meshtastic-App | Meshhessen Windows Client |
|:---:|:---:|
| ![!trace / !bbspost](docs/images/trace-dm-app.png) | ![!trace](docs/images/trace-dm-web.png) |

### Wichtige Mesh-Befehle (Auswahl)

| Befehl | Nutzen |
|--------|--------|
| `!cmd` | Kurze Liste aktiver Befehle |
| `!ping` / `!test` | Erreichbarkeit / QSL mit Ort, Hops, Signal |
| `!trace` / `!trace MHH` | Route zum Bot bzw. Ziel (Antwort per DM) |
| `!wx` / `!uv` / `!regen` / `!blitz` | Wetter & Blitz (optional Ort/Koordinaten) |
| `!warning` / `!dealert` | Standort-Warnungen bzw. ganz Hessen |
| `!blitzwatch` / `web` | Nähe-Warnung konfigurieren / Web-Code |
| `ant h12 g5,5 o` / `ant web` | Antennendaten der eigenen Node pflegen (nur DM) / Web-Code für `/antenne` |
| `!sysinfo` | Kompakte Bot-/Host-Infos (+ Portal-URL) |
| `!bbslist` / `!bbspost` … | Pinnwand / BBS-DM |
| `!messages` | Letzte Kanalnachrichten (Store & Forward) |

Im **Kanal** Befehle mit `!` senden (Ausnahme Channel-Test: nacktes `test`). Per **DM** oft auch ohne `!`, wenn der Befehl das erste Wort ist. Live-Hilfe: `/befehle` am Portal.

---

## 2. Voraussetzungen, Hardware & Deployment

Ausführlich: **[docs/betrieb.md](docs/betrieb.md)** und **[INSTALL.md](INSTALL.md)**.

### Hardware & Aufbau (Referenz)

Für den empfohlenen Meshhessen-Aufbau:

- Raspberry Pi 4 + Raspberry Pi OS Lite 64-bit (Debian 13)
- RAK6421 HAT mit RAK13302 (1 W) in Slot 1, Region EU_868
- Antenne **vor** Freigabe von Sendeleistung anschließen

| Raspberry Pi + RAK6421 | RAK13302 LoRa Boost |
|:---:|:---:|
| ![Pi mit RAK6421 HAT](docs/images/hardware-pi-rak-overview.png) | ![RAK13302 Modul](docs/images/hardware-rak13302.png) |

```mermaid
flowchart LR
  Ant["Antenne"] --> RAK["RAK13302"]
  RAK --> HAT["RAK6421 HAT"]
  HAT --> Pi["Pi 4\nmeshtasticd + Bot"]
  Pi --> Web["Portal :5000"]
  Pi -. MQTT .-> MH["Meshhessen"]
```

Andere Interfaces (USB-LoRa, TCP zu remote `meshtasticd`) sind über `[interface]` in der Config möglich.

### Software-Voraussetzungen

- Python 3.8+ (Installer: venv mit 3.13), Pakete aus [`requirements.txt`](requirements.txt)
- CLI `sqlite3` (apt-Paket `sqlite3`; Installer/`update.sh` stellen es bereit) — Mesh-Store-Backups/Diagnose
- Für Funk: `meshtasticd` (oder angebundenes Mesh-Gerät)
- Optional: systemd, Docker, Reverse-Proxy mit TLS

### Schnellstart — ein Befehl (Pi + RAK)

```sh
curl -fsSL https://raw.githubusercontent.com/chrishaef/Hessenbot/main/bootstrap.sh -o /tmp/hb-bootstrap.sh
sudo bash /tmp/hb-bootstrap.sh
```

Der Assistent richtet SPI, `meshtasticd`, Bot und systemd ein. TX bleibt aus, bis die Antenne bestätigt ist.

### Manuell / andere Systeme

```sh
git clone https://github.com/chrishaef/Hessenbot.git
cd Hessenbot
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
cp config.template config.ini   # UTF-8, Interface & Web-Admin setzen
./launch.sh mesh
```

### Wichtige Konfiguration & Secrets

| Thema | Wo |
|-------|-----|
| Radio / Kanäle / Features | `config.ini` aus `config.template` |
| Portal ein | `[webAdmin] enabled = True`, `host`/`port` (Default `0.0.0.0:5000`) |
| Öffentliche URL | `[webAdmin] publicUrl` (z. B. `https://bot.chrishaef.de`) — u. a. `!sysinfo`, Blitzwatch-Link |
| Admin-Passwort | `HESSENBOT_WEB_PASSWORD` oder `[webAdmin] password` |
| Session-Secret | `HESSENBOT_WEB_SECRET` oder `secret_key` |
| Service-API-Token | Admin → API oder `HESSENBOT_API_TOKEN` |

Meshhessen-typisch: `ignoreDefaultChannel = True`, Befehle auf Kanal **1** oder per DM.

Update auf dem Pi: `sudo ./update.sh` (optional auch Admin-Button mit Root-Helper). Docker: [script/docker/README.md](script/docker/README.md).

---

## 3. Technische Architektur & Entwickler-Details

Ausführlich: **[docs/architektur.md](docs/architektur.md)** · Module: **[modules/README.md](modules/README.md)**.

### Systemarchitektur

```mermaid
flowchart TB
  subgraph Mesh["Meshtastic"]
    Nodes["Funk-Nodes"]
    GW["MQTT-Gateway"]
  end
  subgraph Host["Bot-Host"]
    MD["meshtasticd :4403"]
    Core["mesh_bot.py"]
    Flask["Flask\nstatic/portal/"]
    Store["data/ · logs/ · SQLite"]
  end
  ExtAPI["NINA · DWD · Open-Meteo"]
  Nodes <--> GW
  GW <--> MD
  MD <--> Core
  Core --> Flask
  Core <--> Store
  Core --> ExtAPI
```

Der Bot spricht die Node über die Meshtastic-Python-API (TCP/Serial) an. MQTT läuft über `meshtasticd`/Firmware — kein eigener MQTT-Stack im Repo. Das Web-UI startet im selben Prozess, wenn `[webAdmin]` aktiv ist.

### Verzeichnisstruktur (Kurz)

| Pfad | Bedeutung |
|------|-----------|
| `mesh_bot.py` | Einstieg, Befehlsrouting |
| `modules/` | Mesh-, Web-, Wetter-, BBS-Logik + Tests |
| `static/portal/` | Frontend-Assets |
| `config.template` | Alle Optionen (Vorlage) |
| `data/`, `logs/` | Laufzeitdaten (nicht committen) |
| `script/install/` | Pi-Wizard, LoRa-YAML, Host-Helper |
| `docs/` | Betrieb, Architektur, Bilder |

### Tech-Stack

| Bereich | Technologie |
|---------|-------------|
| Runtime | Python 3.8+ / asyncio + Threads |
| Mesh | `meshtastic`, `PyPubSub`, Daemon `meshtasticd` |
| Web | Flask ≥ 3.1.3, Flask-Login, Flask-Limiter |
| Geo/HTTP | requests, BeautifulSoup, geopy, maidenhead |
| Zeit/Astro | schedule, ephem |
| Persistenz | Dateien/Pickles unter `data/`, SQLite für ACP-User |
| Deploy | systemd (Installer), optional Docker (`Dockerfile`, `compose.yaml`) |

### API / Schnittstellen (Auswahl)

| Schnittstelle | Beschreibung |
|---------------|--------------|
| Meshtastic TCP/Serial | Funkverkehr, Telemetrie, Node-Config |
| `POST /api/v1/dm` | Text-DM an Node (`Bearer` / `X-Api-Token`) |
| `GET /api/v1/whoami` | Verbundene Bot-Node-IDs |
| `GET /api/public/dashboard-live` | Live-Daten öffentliches Dashboard |
| NINA `warnung.bund.de/api31` | Zivilschutz / MoWaS / Katwarn / … |
| DWD WarnWetter CDN | Wetterwarnungen (Fallback) |
| Open-Meteo / DMI | Wetter & Blitze |

Datenmodell und Routenliste: [docs/architektur.md](docs/architektur.md). Sicherheitshinweise: [SECURITY.md](SECURITY.md).

### Entwicklung & Tests

```sh
python3 modules/test_bot.py
# Optionale Netz-Tests:
touch .checkall && python3 modules/test_bot.py
```

---

## Lizenz & Haftung

**GNU GPL v3** — siehe [LICENSE](LICENSE). Meshtastic® ist eine Marke von Meshtastic LLC. **Keine Gewährleistung — Nutzung auf eigenes Risiko.** Bitte lokale Funkvorschriften beachten.

---

## Bilder

Alle Screenshots und Hardware-Grafiken: [`docs/images/`](docs/images/).

---

## Danksagung

Hessenbot hat sich weit vom Ursprung entfernt, aber ohne die Vorarbeit am Upstream-Projekt gäbe es diesen Bot nicht:

- **Kelly Keeton (K7MHI) / [SpudGunMan/meshing-around](https://github.com/SpudGunMan/meshing-around)** — Ursprungs-Repository und Grundlage, auf der Hessenbot aufgebaut hat. Auch wenn kaum noch Code 1:1 übrig ist: Danke für den Startpunkt und die freizügige Freigabe.

Besonderer Dank an die Meshhessen-Community:

- **[SMLunchen](https://github.com/SMLunchen)** — Reviews, Pull Requests, Hardware-/Installer-Unterstützung (u. a. RAK6421) und die vielen hilfreichen Rückmeldungen rund um Meshhessen.
