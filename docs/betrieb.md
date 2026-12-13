# Voraussetzungen, Hardware & Deployment

Ergänzung zur [README](../README.md) — Kapitel 2 im Detail. Installer-Feinheiten und TX-Sicherheit: [INSTALL.md](../INSTALL.md).

## Empfohlene Hardware (Meshhessen-Referenz)

| Teil | Spezifikation |
|------|----------------|
| Rechner | Raspberry Pi 4B, Raspberry Pi OS Lite 64-bit (Debian 13 Trixie) |
| LoRa-HAT | RAK6421 Pi HAT |
| Modem | RAK13302 (1 W) in Slot 1, SX1262, SPI |
| Region | EU_868 |
| Antenne | Passend zu 868 MHz — **vor dem Einschalten von TX** anschließen (oder 50 Ω-Last) |

Pin-Konfiguration (Auszug aus `script/install/radios.d/lora-hat-rak-6421-pi-hat.yaml`):

- SPI: `spidev0.0`, CS GPIO 8, IRQ 22, Reset 16, Busy 24  
- `Enable_Pins: [12, 13]` — GPIO13 muss HIGH sein (SKY66122 Frontend; sonst kein sinnvolles RX/TX)  
- `TX_GAIN_LORA` — offizielle PA-Kurve; `lora.tx_power` gilt am Antennenanschluss  
- `meshtasticd` ≥ 2.7.20 für `Enable_Pins`

Andere Setups (USB-Dongle, TCP zu remote `meshtasticd`, Docker) sind möglich — siehe `config.template` `[interface]`.

```mermaid
flowchart TB
  Ant["Antenne 868 MHz"] --> RAK["RAK13302\nSX1262 + PA"]
  RAK --> HAT["RAK6421 HAT\nSPI / Enable_Pins"]
  HAT --> Pi["Raspberry Pi 4\nmeshtasticd + Hessenbot"]
  Pi --> Net["LAN / WLAN\nPortal :5000"]
  Pi -. MQTT .-> Meshhessen["Meshhessen MQTT"]
```

Hardware-Grafiken: [`images/hardware-pi-rak-overview.png`](images/hardware-pi-rak-overview.png), [`images/hardware-rak13302.png`](images/hardware-rak13302.png).

## Software-Voraussetzungen

- **Linux** (empfohlen); Python **3.8+** mit venv  
- Pakete aus [`requirements.txt`](../requirements.txt)  
- CLI **`sqlite3`** (apt-Paket `sqlite3`; Installer/`update.sh`) für Mesh-Store-Backups/Diagnose  
- Für Funkbetrieb: **meshtasticd** (oder Serial/TCP zu einem Mesh-Gerät)  
- Optional: systemd (Installer), Docker/Compose, Reverse-Proxy + TLS fürs Portal  
- `config.ini` muss **UTF-8** sein  

## Umgebungsvariablen (Secrets)

| Variable | Zweck |
|----------|--------|
| `HESSENBOT_WEB_PASSWORD` | Admin-Passwort (statt Klartext in `config.ini`) |
| `HESSENBOT_WEB_SECRET` | Flask-Session-Secret |
| `HESSENBOT_API_TOKEN` | Optionaler Klartext-Token für Service-API |
| `HESSENBOT_REPO` / `HESSENBOT_REF` | Bootstrap: Repo-URL / Branch |
| `/etc/hessenbot/env` | Vom Installer angelegt (0600), enthält Web-Secrets |

Weitere Host-Helper-Pfade (`HB_HOSTUPDATE_*`, `HB_HOSTPOWER_*`, …) nur für Admin-Buttons auf dem Pi.

## Installation — empfohlen (ein Befehl)

```sh
curl -fsSL https://raw.githubusercontent.com/chrishaef/Hessenbot/main/bootstrap.sh -o /tmp/hb-bootstrap.sh
sudo bash /tmp/hb-bootstrap.sh
```

Der Wizard klont nach `/opt/Hessenbot`, richtet SPI/`meshtasticd`/venv/systemd ein und fragt Preset, Kanäle, Standort und Web-Admin ab. **TX bleibt aus**, bis eine Antenne bestätigt ist.

Optionen: `--dry-run`, `--yes`, Details in [INSTALL.md](../INSTALL.md).

## Installation — manuell

```sh
git clone https://github.com/chrishaef/Hessenbot.git
cd Hessenbot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp config.template config.ini
# config.ini UTF-8 anpassen: [interface], [general], [webAdmin], …
./launch.sh mesh
```

Oder `./bootstrap.sh --legacy` / `./install.sh` — siehe INSTALL.md.

### Meshhessen-Kanäle (typisch)

```ini
[general]
defaultChannel = 0
ignoreDefaultChannel = True
messagesChannel = 1
cmdBang = True

[webAdmin]
enabled = True
publicUrl = https://bot.example.de
```

Befehle im **regionalen Kanal 1** (`#1MeshHessen`) oder per **DM**. Der öffentliche ShortSlow-Kanal wird meist ignoriert.

## Update

Auf dem Pi (mit Root-Helper auch aus dem Admin-UI):

```sh
sudo ./update.sh
```

Zieht Git-Updates, merged fehlende Config-Keys additiv (`script/configMerge.py`), startet Dienste neu. Logs bleiben erhalten.

## Docker (optional)

```sh
docker network create hessenbot-network
docker compose build hessenbot
# config.ini anpassen, dann:
docker compose run meshtasticd
docker compose run hessenbot
```

Siehe [script/docker/README.md](../script/docker/README.md). Host-Update/Shutdown-Buttons brauchen systemd-Helper und greifen im Container typischerweise nicht.

## Betrieb prüfen

```sh
sudo systemctl status meshtasticd mesh_bot
journalctl -u mesh_bot -f
# Portal: http://<host>:5000/   Admin: http://<host>:5000/admin
```

Tests:

```sh
python3 modules/test_bot.py
```
