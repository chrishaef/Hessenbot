# Technische Architektur (Deep Dive)

Ergänzung zur [README](../README.md) — Kapitel 3 im Detail. Alles aus dem aktuellen Code abgeleitet.

## Systemüberblick

```mermaid
flowchart TB
  subgraph Nutzer
    MeshUser["Mesh-Nutzer\nApp / Windows-Client"]
    Browser["Browser\nPortal / Admin"]
    Ext["Externe Dienste\nz. B. Watchcat"]
  end

  subgraph Funk
    Nodes["Meshtastic-Nodes\nLoRa EU868"]
    GW["MQTT-Gateway\nMeshhessen"]
  end

  subgraph Host["Bot-Host (typ. Raspberry Pi)"]
    MD["meshtasticd\nTCP :4403"]
    Bot["mesh_bot.py\nasyncio + Threads"]
    Flask["Flask-Portal\nstatic/portal/"]
    Data["data/ · logs/\nSQLite ACP-User"]
  end

  subgraph Extern
    NINA["warnung.bund.de\nNINA/MoWaS/Katwarn"]
    DWD["DWD WarnWetter CDN"]
    OM["Open-Meteo / DMI"]
    Map["map.meshhessen.de"]
  end

  MeshUser <--> Nodes
  Nodes <--> GW
  GW <--> MD
  Nodes <-. optional SPI .-> MD
  MD <--> Bot
  Bot --> Flask
  Bot <--> Data
  Flask --> Browser
  Ext -->|Bearer Token| Flask
  Bot --> NINA
  Bot --> DWD
  Bot --> OM
  Bot --> Map
```

## Laufzeitpfad

1. `./launch.sh mesh` bzw. systemd `mesh_bot.service` startet `mesh_bot.py`.
2. `modules/settings.py` liest `config.ini` (UTF-8) und Env-Overrides.
3. `modules/system.py` öffnet bis zu 9 Meshtastic-Interfaces (TCP/Serial/BLE).
4. Empfangene Pakete laufen über Dedup (`packet_dedup.py`), Traps/Befehle, BBS, Scheduler.
5. Bei `[webAdmin] enabled = True` startet Flask im Hintergrund (`admin_web.start_admin_web_background`).

Es gibt **keinen** eigenen MQTT-Client im Bot: MQTT-Anbindung läuft über `meshtasticd` bzw. Firmware-MQTT-Modul.

## Verzeichnisstruktur (wichtigste Pfade)

| Pfad | Rolle |
|------|--------|
| `mesh_bot.py` | Einstieg: Befehls-Dispatch, Mesh-Handler |
| `modules/` | Python-Module (Mesh, Web, Wetter, BBS, Tests) |
| `modules/admin_web.py` | Flask-App (öffentlich + `/admin` + Service-API) |
| `modules/system.py` | Interfaces, Senden, Telemetrie, Sysinfo |
| `modules/globalalert.py` | NINA/Katwarn/DWD — `!warning` / `!dealert` |
| `static/portal/` | CSS/JS/Logos fürs Web-UI |
| `config.template` → `config.ini` | Laufzeitkonfiguration (nicht committen) |
| `data/` | Persistenz (NodeDB, BBS, News, ACP-SQLite, …) |
| `logs/` | `meshbot.log`, `messages.log`, `service_api.log` |
| `script/install/` | Pi-Installer, Wizard, LoRa-YAML, Host-Helper |
| `script/sysEnv.sh` | Host-Zeile für `!sysinfo` |
| `docs/images/` | Screenshots für die README |
| `bootstrap.sh` / `install.sh` / `update.sh` / `launch.sh` | Betriebsskripte |

Vollständige Modul-Tabelle: [modules/README.md](../modules/README.md).

## Tech-Stack

| Komponente | Paket / Tool | Hinweis |
|------------|--------------|---------|
| Sprache | Python 3.8+ (Installer: 3.13 venv) | |
| Mesh-API | `meshtastic` | z. B. 2.7.x im Dev-Env |
| Pub/Sub | `PyPubSub` | Meshtastic-Events |
| Web | `flask` ≥ 3.1.3, `flask-login`, `Flask-Limiter` | Portal + Admin |
| HTTP/Geo | `requests`, `beautifulsoup4`, `geopy`, `maidenhead` | Wetter, NINA, Orte |
| Astronomie | `ephem` | Sonne/Mond/`!howtall` |
| Scheduler | `schedule` | Intervall-Jobs |
| Radio-Daemon | `meshtasticd` | OBS Debian, TCP 4403 |
| ACP-User | SQLite | `data/web_admin_users.db` |
| Mesh-Store / Diagnose | CLI `sqlite3` (apt) | Backups z. B. `sqlite3 data/mesh_store.db ".backup …"` |
| MQTT-Mithörer | `paho-mqtt`, `cryptography` | nur für `[mqttListener]`; fehlen sie, bleibt der Mithörer aus |
| Container | Docker / Compose | optional, siehe `Dockerfile` |

Abhängigkeiten: [`requirements.txt`](../requirements.txt). Pinning erfolgt über die installierte Umgebung, nicht über Lockfile.

## Öffentliche & Admin-HTTP-Routen (Auswahl)

| Methode / Pfad | Zweck |
|----------------|--------|
| `GET /` | Statistik-Dashboard |
| `GET /befehle` | Befehlshilfe |
| `GET/POST /mein-blitzwatch` | Blitzwatch per DM-Code |
| `GET/POST /antenne` | Antennenpflege per DM-Code (`[antenna] enabled`) |
| `GET /faq`, `POST /faq/pki-check` | FAQ / PKI |
| `GET /bbs`, `/nodedb`, `/impressum`, `/datenschutz` | Öffentliche Seiten |
| `GET/POST /admin` | ACP-Login / Übersicht |
| `GET /dm`, `/group-dm`, `/node-settings`, … | Admin-Tabs |
| `GET /api/public/dashboard-live` | Live-Metriken Dashboard |
| `POST /api/v1/dm` | Service-API: Text-DM |
| `GET /api/v1/whoami` | Service-API: Bot-Node-IDs |
| `POST /api/v1/warnings/ingest`, `POST /api/v1/warnings/receivers/status`, `GET /api/v1/warnings/health`, `GET /api/v1/warnings/active` | Ingest der Warn-Gateways (DAB+), eigener Token je Gateway; siehe [dab-warnungen.md](dab-warnungen.md) |

Auth Service-API: `Authorization: Bearer <token>` oder `X-Api-Token`. Rate-Limit 30/min. Token-Hash in Config; Klartext nur einmal im Admin oder via `HESSENBOT_API_TOKEN`.

## Daten & Persistenz

| Ablage | Inhalt |
|--------|--------|
| `data/` Pickles/Dateien | BBS, Group-DM, Blitzwatch-Prefs, NodeDB-Snapshots, News/MOTD |
| `data/web_admin_users.db` | ACP-Benutzer, Rollen, Rechte-Overrides |
| `logs/meshbot.log` | Bot-Log inkl. Befehle |
| `logs/messages.log` | Mesh-Nachrichten (Dashboard) |
| `logs/service_api.log` | API-Audit |
| Node-Firmware | Kanäle, LoRa, Schlüssel — über Admin Node Settings |

## Externe Warn-/Wetterquellen

| Quelle | Nutzung |
|--------|---------|
| `https://warnung.bund.de/api31` | NINA-Dashboard je Kreis-ARS (MoWaS, Katwarn, BIWAPP, LHP, …) |
| DWD WarnWetter CDN (+ Fallback JSONP) | Wetterwarnungen, wenn NINA sie weglässt |
| Open-Meteo | `!wx`, UV, Regen, Blitz-Vorhersage |
| DMI / optional Blitzortung | Live-Blitze (`!blitz`, Blitzwatch) |
| `map.meshhessen.de/nodes.json` | Positions-/Leaderboard-Anreicherung |

## Mesh-Kommunikation

- Befehle im Kanal typisch mit `!` (`cmdBang`); per DM oft ohne `!`, wenn erstes Wort.
- Antworten werden in ~160-Zeichen-Chunks gesendet (`splitDelay`).
- DM-Zustellung: optional `wantAckOnDm`; BBS-DM mit Lesebestätigung und Mesh-ACK-Tracking.
- Traceroute: globale Warteschlange, Ergebnis per DM.
- Was der Bot vom Mesh sieht: Der Funk-Node reicht über die Geräteschnittstelle nur Broadcasts und Pakete an den Bot weiter, auch wenn er selbst am MQTT-Broker hängt. Für Traceroutes zwischen fremden Nodes abonniert `modules/mqtt_listener.py` den Broker direkt (nur lesend, `[mqttListener]`). Auf MQTT lädt jedes Gateway jedes Paket hoch, das es über Funk empfängt und entschlüsseln kann, dazu seine eigenen; Pakete aus MQTT lädt die Firmware nicht erneut hoch. Der Bot sieht damit alles, was irgendein Gateway hört. Eine Traceroute erscheint dort als mehrere Zwischenstände, je hörendem Gateway einer. Mit MQTT-Verschlüsselung steht das Gateway selbst nicht in der Route; der Mithörer ergänzt den Empfang aus `gateway_id` und `rx_snr` (`apply_gateway_reception`). `modules/lagebild_lines.py` setzt sie über die Paket-ID der Anfrage zusammen (`build_tr_sessions`) und liefert die zeichenbaren Teilstrecken (`tr_session_segments`).
