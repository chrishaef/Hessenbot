# Hessenbot-Cluster: Hardware und Funkgerät

Diese Seite beschreibt, welche Hardware ein Standort braucht und wie das Funkgerät eingestellt wird. Die Einrichtung von Master und Slaves steht in [cluster-setup.md](cluster-setup.md). Dort steht auch, was der Cluster heute kann und was nicht.

## Übersicht

```
Master                           Slave (z. B. FFM)
─────────────────                ─────────────────
[Server / Pi]                    [Pi / Mini-PC]
  └─ USB oder TCP                  └─ USB oder TCP
       │                                │
  [Meshtastic-Funkgerät]         [Meshtastic-Funkgerät]
       │                                │
       └──────────── LoRa-Mesh ─────────┘
```

Jeder Standort ist ein vollständiger Bot mit eigenem Funkgerät und eigener Node-ID.

## 1. Hardware je Standort

Master und Slave brauchen dasselbe:

| Komponente | Empfehlung |
|---|---|
| Rechner | Raspberry Pi 4 (ab 2 GB) oder ein beliebiger Linux-Server |
| Funkgerät | Meshtastic-Gerät, zum Beispiel LILYGO T-Beam, T-Deck oder RAK4631 |
| Verbindung zum Rechner | USB-Serial oder TCP |
| Betriebssystem | Raspberry Pi OS oder Ubuntu Server |
| Software | Docker Engine mit Compose-Plugin |

Der Rechner braucht außerdem eine Netzwerkverbindung zu den anderen Standorten, siehe [cluster-setup.md](cluster-setup.md), Abschnitt 2.

## 2. Funkgerät einstellen

### 2.1 Gleiche Funkeinstellungen an allen Standorten

- LoRa-Region und Modem-Preset sind auf allen Funkgeräten gleich.
- Die Kanäle sind auf allen Funkgeräten gleich eingerichtet, mit denselben Namen und Schlüsseln und unter denselben Indizes.

```bash
# Primärkanal
meshtastic --ch-set name "MeshHessen" --ch-set psk "EUER_KANAL_PSK" --ch-index 0
```

### 2.2 Kanal für Ansagen

Slaves melden einen Ausfall des Masters in einem Kanal, und jeder Bot sendet dort stündlich eine Key-Ansage. Der Kanal wird über seinen Index gewählt (`HESSENBOT_STANDALONE_ANNOUNCE_CHANNEL`, voreingestellt 2). Er muss auf jedem Funkgerät unter diesem Index existieren.

```bash
# Weiteren Kanal anlegen; er bekommt den nächsten freien Index
meshtastic --ch-add HessenAdmin

# Kanäle und ihre Indizes anzeigen
meshtastic --info
```

### 2.3 Node-ID ablesen

Die Node-ID eines Funkgeräts wird beim Eintragen eines Slaves am Master gebraucht.

```bash
meshtastic --info | grep -E "myNodeNum|Owner"
```

`myNodeNum` ist die Node-ID als Dezimalzahl. In der Meshtastic-App steht sie in der Form `!aabbccdd`.

### 2.4 Schlüssel des Funkgeräts

Jedes Funkgerät behält sein eigenes Schlüsselpaar. In die Funkgeräte der Slaves wird kein fremder Schlüssel geladen.

Der private Schlüssel des Master-Funkgeräts kann an Slaves gegeben werden, damit sie bei einem Ausfall DMs an den Master lesen und beantworten. Der Master-Bot liest ihn dazu selbst aus seinem Funkgerät; exportieren muss man ihn normalerweise nicht. Der Schlüssel wird nur im Bot-Prozess des Slaves benutzt. Ablauf, Voraussetzungen und Risiken stehen in [cluster-setup.md](cluster-setup.md), Abschnitte 1, 7 und 11.

Falls der Bot den Schlüssel nicht auslesen kann, lässt er sich von Hand exportieren und am Master in `HESSENBOT_MASTER_PRIVATE_KEY` eintragen:

```bash
meshtastic --export-config | grep -i privateKey
```

### 2.5 MQTT am Funkgerät (optional)

Hängt ein Funkgerät direkt an einem MQTT-Broker, wird das wie bei einem einzelnen Bot am Funkgerät eingestellt:

```bash
meshtastic --set mqtt.enabled true \
           --set mqtt.address broker.example.com \
           --set mqtt.username mesh \
           --set mqtt.password PASSWORT
```

## 3. Anschluss an den Rechner

Per USB erscheint das Funkgerät meist als `/dev/ttyACM0` oder `/dev/ttyUSB0`. Der Pfad kommt in `MESHTASTIC_SERIAL_DEVICE` der `.env`-Datei, in `config.ini` bleibt `port = /dev/ttyACM0`, weil die Compose-Dateien das Gerät im Container immer unter diesem Namen einbinden:

```ini
[interface]
type = serial
port = /dev/ttyACM0
```

Für ein Funkgerät am Netzwerk:

```ini
[interface]
type = tcp
hostname = 192.168.1.50
```

In diesem Fall den Block `devices:` aus der Compose-Datei entfernen.

Ein LoRa-Modul direkt am Pi läuft als `meshtasticd`. Der Bot verbindet sich dann per TCP damit (`hostname = host.docker.internal` aus dem Container, sonst `127.0.0.1`). Nur in dieser Bauform kann das Funkgerät alle empfangenen Pakete roh in eine Datei schreiben, die ein Slave für die Übernahme von DMs an den Master braucht, wenn kein Internet mehr da ist. Siehe [cluster-setup.md](cluster-setup.md), Abschnitt 7.
