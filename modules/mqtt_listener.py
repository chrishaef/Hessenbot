# Bot-eigener MQTT-Mithörer (nur lesend) für Traceroutes im Lagebild.
#
# Warum: Der Funk-Node ist zwar am MQTT-Broker angemeldet, die Firmware reicht dem Bot über
# die Geräteschnittstelle aber nur Broadcasts und Pakete an den Bot selbst weiter. Traceroutes
# zwischen fremden Nodes kommen deshalb nie beim Bot an. Dieser Mithörer abonniert den Broker
# direkt, entschlüsselt mit den Kanalschlüsseln des Funk-Nodes und legt jede gesehene
# Traceroute-Beobachtung im Mesh-Store ab.
#
# Was auf MQTT sichtbar ist: Jedes Gateway lädt jedes Paket hoch, das es über Funk empfängt
# und entschlüsseln kann (Router::handleReceived), dazu seine eigenen beim Senden. Pakete,
# die aus MQTT kamen, lädt die Firmware nicht erneut hoch. Der Bot sieht damit alles, was
# irgendein Gateway hört. Eine Traceroute erscheint als mehrere Zwischenstände (je hörendem
# Gateway einer) — Teilstrecken, die das Lagebild zu einer Traceroute zusammensetzt.
#
# Mit MQTT-Verschlüsselung (der Normalfall) lädt das Gateway das Paket so hoch, wie es über
# Funk ankam: ohne sich selbst in der Route. Wer es gehört hat, steht nur im Envelope
# (gateway_id), der Empfangspegel im Paket (rx_snr). apply_gateway_reception() schreibt die
# Route deshalb so fort, wie es die Firmware des Gateways selbst getan hätte.
#
# Der Mithörer sendet nie etwas und wertet nur TRACEROUTE_APP aus; alle anderen Pakete
# werden nach dem Entschlüsseln verworfen.
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from modules.log import logger

# Weitere Abnehmer jeder MQTT-Nachricht: Funktionen (topic, payload). Der
# Cluster hängt sich hier ein, um DMs an den Master zu lesen.
message_hooks: List[Any] = []
# Zusätzliche Abos neben dem Mesh-Verkehr; "{root}" wird durch das Root-Topic
# ersetzt. Der Cluster hört hier den Heartbeat des Masters.
extra_topics: List[str] = []

TRACEROUTE_PORTNUM = 70
BROADCAST_NUM = 0xFFFFFFFF
# Öffentlich bekannter Standardschlüssel der Firmware (Kanal-PSK "AQ==").
DEFAULT_PSK = bytes(
    (0xD4, 0xF1, 0xBB, 0x3A, 0x20, 0x29, 0x07, 0x59, 0xF0, 0xBC, 0xFF, 0xAB, 0xCF, 0x4E, 0x69, 0x01)
)
# Vorgaben der Firmware, wenn im Node kein eigener Broker eingetragen ist.
FIRMWARE_DEFAULT_HOST = "mqtt.meshtastic.org"
FIRMWARE_DEFAULT_USER = "meshdev"
FIRMWARE_DEFAULT_PASSWORD = "large4cats"
FIRMWARE_DEFAULT_ROOT = "msh"

ROUTE_SIZE = 8  # Obergrenze der Firmware für Route und SNR-Liste
SNR_UNKNOWN_RAW = -128
_SEEN_MAX = 4096
_KEY_REFRESH_S = 300.0

_lock = threading.Lock()
_listener: Optional["MqttTracerouteListener"] = None


# ---------------------------------------------------------------------------
# Schlüssel und Entschlüsselung
# ---------------------------------------------------------------------------


def expand_psk(psk: Optional[bytes]) -> Optional[bytes]:
    """Kanal-PSK wie in der Firmware auf einen AES-Schlüssel abbilden (None = unverschlüsselt)."""
    raw = bytes(psk or b"")
    if not raw:
        return None
    if len(raw) == 1:
        index = raw[0]
        if index == 0:
            return None
        key = bytearray(DEFAULT_PSK)
        key[-1] = (key[-1] + index - 1) & 0xFF
        return bytes(key)
    if len(raw) < 16:
        return raw.ljust(16, b"\x00")
    if len(raw) == 16 or len(raw) == 32:
        return raw
    if len(raw) < 32:
        return raw.ljust(32, b"\x00")
    return raw[:32]


def packet_nonce(packet_id: int, from_id: int) -> bytes:
    """AES-CTR-Startblock der Firmware: Paket-ID (64 Bit LE), Absender (32 Bit LE), Zähler 0."""
    return (
        int(packet_id & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little")
        + int(from_id & 0xFFFFFFFF).to_bytes(4, "little")
        + b"\x00\x00\x00\x00"
    )


def decrypt_payload(key: bytes, packet_id: int, from_id: int, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(key), modes.CTR(packet_nonce(packet_id, from_id)))
    decryptor = cipher.decryptor()
    return decryptor.update(bytes(data)) + decryptor.finalize()


def collect_channel_keys() -> List[Tuple[str, bytes]]:
    """(Kanalname, AES-Schlüssel) aller Kanäle der verbundenen Funk-Nodes, plus Standardschlüssel."""
    out: List[Tuple[str, bytes]] = []
    seen: set[bytes] = set()

    def _add(name: str, key: Optional[bytes]) -> None:
        if key is None or key in seen:
            return
        seen.add(key)
        out.append((name, key))

    try:
        import modules.system as sm

        for i in range(1, 10):
            iface = sm.__dict__.get(f"interface{i}")
            if iface is None or not sm.__dict__.get(f"interface{i}_enabled"):
                continue
            node = getattr(iface, "localNode", None)
            channels = getattr(node, "channels", None) if node is not None else None
            primary_key: Optional[bytes] = None
            for ch in list(channels or [])[:8]:
                try:
                    if int(ch.role) == 0:
                        continue
                    settings = ch.settings
                    name = str(getattr(settings, "name", "") or "").strip()
                    key = expand_psk(bytes(getattr(settings, "psk", b"") or b""))
                    if int(ch.role) == 1:
                        primary_key = key
                    elif key is None:
                        # Sekundärkanal ohne eigenen Schlüssel nutzt den des Primärkanals
                        key = primary_key
                    _add(name, key)
                except Exception:
                    continue
    except Exception:
        logger.debug("System: mqtt_listener channel key read failed", exc_info=True)
    _add("", DEFAULT_PSK)
    return out


# ---------------------------------------------------------------------------
# ServiceEnvelope → Traceroute-Beobachtung
# ---------------------------------------------------------------------------


def _node_num(raw: Any) -> Optional[int]:
    """Gateway-ID aus dem Envelope (``!a1b2c3d4``) oder Zahl."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw & 0xFFFFFFFF
    text = str(raw).strip()
    if not text:
        return None
    try:
        if text.startswith("!"):
            return int(text[1:], 16) & 0xFFFFFFFF
        return int(text) & 0xFFFFFFFF
    except ValueError:
        return None


def _decode_data(packet: Any, keys: Iterable[Tuple[str, bytes]], channel_id: str) -> Optional[Any]:
    """``Data`` eines MeshPackets liefern: unverschlüsselt übernommen oder mit Kanalschlüssel geöffnet."""
    from meshtastic.protobuf import mesh_pb2

    which = packet.WhichOneof("payload_variant")
    if which == "decoded":
        return packet.decoded
    if which != "encrypted" or not packet.encrypted:
        return None
    if getattr(packet, "pki_encrypted", False):
        return None
    packet_id = int(packet.id)
    from_id = int(getattr(packet, "from"))
    # Schlüssel des genannten Kanals zuerst, dann die übrigen
    ordered = sorted(keys, key=lambda item: 0 if item[0] == channel_id else 1)
    for _name, key in ordered:
        try:
            plain = decrypt_payload(key, packet_id, from_id, packet.encrypted)
            data = mesh_pb2.Data()
            data.ParseFromString(plain)
        except Exception:
            continue
        # Nur Traceroutes zählen. Ein falscher Schlüssel ergibt Zufallsbytes, die sich nur
        # sehr selten als Traceroute lesen lassen; andere Pakettypen interessieren hier nicht.
        port = int(data.portnum)
        if port == TRACEROUTE_PORTNUM:
            return data
        # Erfolgreich mit diesem Schlüssel geöffnet und kein Traceroute: restliche
        # Kanalschlüssel nicht mehr durchprobieren.
        if port != 0:
            return None
    return None


def decode_traceroute_envelope(
    payload: bytes, keys: Iterable[Tuple[str, bytes]]
) -> Optional[Dict[str, Any]]:
    """Eine MQTT-Nachricht auswerten. Liefert nur für Traceroutes ein Ergebnis, sonst None."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2

    envelope = mqtt_pb2.ServiceEnvelope()
    try:
        envelope.ParseFromString(bytes(payload))
    except Exception:
        return None
    if not envelope.HasField("packet"):
        return None
    packet = envelope.packet
    from_id = int(getattr(packet, "from"))
    if not from_id or not int(packet.id):
        return None
    data = _decode_data(packet, keys, str(envelope.channel_id or ""))
    if data is None or int(data.portnum) != TRACEROUTE_PORTNUM:
        return None
    route = mesh_pb2.RouteDiscovery()
    try:
        route.ParseFromString(bytes(data.payload))
    except Exception:
        return None
    return apply_gateway_reception(
        {
            "from": from_id,
            "to": int(packet.to),
            "id": int(packet.id),
            "request_id": int(data.request_id or 0),
            "route": [int(x) for x in route.route],
            "snr_towards": [int(x) for x in route.snr_towards],
            "route_back": [int(x) for x in route.route_back],
            "snr_back": [int(x) for x in route.snr_back],
            "gateway_id": _node_num(envelope.gateway_id),
            "channel_id": str(envelope.channel_id or ""),
            "hop_start": int(packet.hop_start),
            "hop_limit": int(packet.hop_limit),
        },
        rx_snr=float(packet.rx_snr),
        rx_rssi=int(packet.rx_rssi),
    )


def apply_gateway_reception(
    snap: Dict[str, Any], *, rx_snr: float = 0.0, rx_rssi: int = 0
) -> Dict[str, Any]:
    """Route um den Empfang am hochladenden Gateway ergänzen.

    Entspricht dem, was die Firmware des Gateways selbst mit dem Paket macht
    (TraceRouteModule: insertUnknownHops + appendMyIDandSNR): fehlende Hops laut Hop-Zähler
    als unbekannt einfügen, dann den eigenen Empfangspegel und — wenn das Gateway nicht das
    Ziel des Pakets ist — sich selbst anhängen. Bei Anfragen betrifft das den Hinweg, bei
    Antworten den Rückweg.

    Unverändert bleibt der Stand, wenn das Gateway das Paket selbst abgeschickt hat oder
    (Upload ohne MQTT-Verschlüsselung) bereits in der Route steht.
    """
    gateway = snap.get("gateway_id")
    if not gateway or gateway == snap["from"]:
        return snap
    towards = not snap.get("request_id")
    route_key, snr_key = ("route", "snr_towards") if towards else ("route_back", "snr_back")
    route = list(snap[route_key])
    snr = list(snap[snr_key])
    is_destination = gateway == snap.get("to")
    if route and route[-1] == gateway:
        return snap
    if is_destination and len(snr) == len(route) + 1:
        return snap

    hop_start = int(snap.get("hop_start") or 0)
    hop_limit = int(snap.get("hop_limit") or 0)
    if hop_start and hop_limit <= hop_start:
        for _ in range(max(0, (hop_start - hop_limit) - len(route))):
            if len(route) < ROUTE_SIZE:
                route.append(BROADCAST_NUM)
        while len(snr) < len(route) and len(snr) < ROUTE_SIZE:
            snr.append(SNR_UNKNOWN_RAW)
    if len(snr) < ROUTE_SIZE:
        if not rx_snr and not rx_rssi:
            raw = SNR_UNKNOWN_RAW  # Gateway hat keinen Pegel mitgeschickt
        else:
            raw = max(-127, min(127, int(float(rx_snr) * 4)))
        snr.append(raw)
    if not is_destination and len(route) < ROUTE_SIZE:
        route.append(int(gateway))
    out = dict(snap)
    out[route_key] = route
    out[snr_key] = snr
    return out


def _json(values: List[int]) -> Optional[str]:
    if not values:
        return None
    return json.dumps(list(values), separators=(",", ":"))


def ingest_traceroute_snapshot(snap: Dict[str, Any], *, ts: Optional[float] = None) -> bool:
    """Zwischenstand einer Traceroute in den Mesh-Store schreiben (Quelle ``mqtt``)."""
    try:
        from modules.mesh_store.ingest import _active_store
        from modules.mesh_store.store import TracerouteRecord

        store = _active_store()
        if store is None:
            return False
        to_id = int(snap.get("to") or 0)
        return bool(
            store.enqueue_traceroute(
                TracerouteRecord(
                    ts=float(ts) if ts is not None else time.time(),
                    from_id=int(snap["from"]),
                    to_id=to_id,
                    route_json=_json(snap.get("route") or []),
                    route_back_json=_json(snap.get("route_back") or []),
                    snr_towards_json=_json(snap.get("snr_towards") or []),
                    snr_back_json=_json(snap.get("snr_back") or []),
                    packet_id=int(snap["id"]),
                    request_id=int(snap.get("request_id") or 0),
                    gateway_id=snap.get("gateway_id"),
                    source="mqtt",
                )
            )
        )
    except Exception:
        logger.debug("System: mqtt_listener ingest failed", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------


def _settings():
    import modules.settings as st

    return st


def _split_host_port(address: str, default_port: int) -> Tuple[str, int]:
    text = (address or "").strip()
    for prefix in ("mqtts://", "mqtt://", "tcp://", "ssl://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
    text = text.strip("/")
    if text.count(":") == 1:
        host, _, port = text.partition(":")
        try:
            return host.strip(), int(port)
        except ValueError:
            return host.strip(), default_port
    return text, default_port


def _node_mqtt_settings() -> Optional[Dict[str, Any]]:
    """Broker-Zugang aus der MQTT-Konfiguration des ersten Funk-Nodes mit aktivem MQTT."""
    try:
        import modules.system as sm

        for i in range(1, 10):
            iface = sm.__dict__.get(f"interface{i}")
            if iface is None or not sm.__dict__.get(f"interface{i}_enabled"):
                continue
            node = getattr(iface, "localNode", None)
            module_config = getattr(node, "moduleConfig", None) if node is not None else None
            mqtt = getattr(module_config, "mqtt", None) if module_config is not None else None
            if mqtt is None or not bool(getattr(mqtt, "enabled", False)):
                continue
            tls = bool(getattr(mqtt, "tls_enabled", False))
            address = str(getattr(mqtt, "address", "") or "").strip()
            host, port = _split_host_port(address or FIRMWARE_DEFAULT_HOST, 8883 if tls else 1883)
            username = str(getattr(mqtt, "username", "") or "")
            password = str(getattr(mqtt, "password", "") or "")
            if not address and not username:
                username, password = FIRMWARE_DEFAULT_USER, FIRMWARE_DEFAULT_PASSWORD
            return {
                "host": host,
                "port": port,
                "username": username,
                "password": password,
                "tls": tls,
                "root": str(getattr(mqtt, "root", "") or "").strip() or FIRMWARE_DEFAULT_ROOT,
                "node_int": i,
            }
    except Exception:
        logger.debug("System: mqtt_listener node config read failed", exc_info=True)
    return None


def resolve_connection(settings: Any = None) -> Optional[Dict[str, Any]]:
    """Verbindungsdaten: eigene Angaben aus ``[mqttListener]``, Lücken aus dem Funk-Node.

    None, wenn kein Broker bekannt ist.
    """
    st = settings or _settings()
    host = str(getattr(st, "mqtt_listener_host", "") or "").strip()
    from_node = bool(getattr(st, "mqtt_listener_from_node", True))
    node_cfg = _node_mqtt_settings() if from_node else None
    tls_raw = getattr(st, "mqtt_listener_tls", None)
    if host:
        tls = bool(tls_raw)
        host, port = _split_host_port(host, 8883 if tls else 1883)
        port = int(getattr(st, "mqtt_listener_port", 0) or 0) or port
        cfg = {
            "host": host,
            "port": port,
            "username": str(getattr(st, "mqtt_listener_username", "") or ""),
            "password": str(getattr(st, "mqtt_listener_password", "") or ""),
            "tls": tls,
            "root": str(getattr(st, "mqtt_listener_root", "") or "").strip()
            or (node_cfg or {}).get("root")
            or FIRMWARE_DEFAULT_ROOT,
            "origin": "config",
        }
    elif node_cfg:
        cfg = dict(node_cfg)
        cfg["origin"] = "node"
        root = str(getattr(st, "mqtt_listener_root", "") or "").strip()
        if root:
            cfg["root"] = root
    else:
        return None
    cfg["root"] = str(cfg["root"]).strip().strip("/")
    cfg["client_id"] = str(getattr(st, "mqtt_listener_client_id", "") or "").strip()
    if not cfg["host"] or not cfg["root"]:
        return None
    return cfg


def is_enabled(settings: Any = None) -> bool:
    st = settings or _settings()
    return bool(getattr(st, "mqtt_listener_enabled", False)) and bool(
        getattr(st, "mesh_store_enabled", False)
    )


# ---------------------------------------------------------------------------
# Mithörer
# ---------------------------------------------------------------------------


class MqttTracerouteListener:
    """paho-Client in eigenem Thread; verbindet sich selbst neu."""

    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = dict(cfg)
        self._client: Any = None
        self._keys: List[Tuple[str, bytes]] = []
        self._keys_ts = 0.0
        self._seen: "OrderedDict[tuple, float]" = OrderedDict()
        self._seen_lock = threading.Lock()
        self.stats: Dict[str, Any] = {
            "connected": False,
            "connected_ts": None,
            "last_error": "",
            "messages": 0,
            "traceroutes": 0,
            "stored": 0,
            "last_message_ts": None,
            "last_traceroute_ts": None,
        }

    # -- Schlüssel ---------------------------------------------------------
    def channel_keys(self) -> List[Tuple[str, bytes]]:
        now = time.monotonic()
        if not self._keys or now - self._keys_ts > _KEY_REFRESH_S:
            self._keys = collect_channel_keys()
            self._keys_ts = now
        return self._keys

    # -- Nachrichten ---------------------------------------------------------
    def handle_message(self, topic: str, payload: bytes, *, now: Optional[float] = None) -> bool:
        """Eine MQTT-Nachricht verarbeiten. True, wenn ein neuer Zwischenstand gespeichert wurde."""
        ts = time.time() if now is None else float(now)
        self.stats["messages"] += 1
        self.stats["last_message_ts"] = ts
        for hook in list(message_hooks):
            try:
                hook(topic, payload)
            except Exception as e:
                logger.debug(f"MQTT-Mithörer: Hook fehlgeschlagen: {e}")
        snap = decode_traceroute_envelope(payload, self.channel_keys())
        if snap is None:
            return False
        self.stats["traceroutes"] += 1
        self.stats["last_traceroute_ts"] = ts
        key = (
            snap["from"],
            snap["id"],
            snap.get("gateway_id") or 0,
            tuple(snap["route"]),
            tuple(snap["route_back"]),
        )
        with self._seen_lock:
            if key in self._seen:
                self._seen.move_to_end(key)
                return False
            self._seen[key] = ts
            while len(self._seen) > _SEEN_MAX:
                self._seen.popitem(last=False)
        if ingest_traceroute_snapshot(snap, ts=ts):
            self.stats["stored"] += 1
            return True
        return False

    # -- paho-Callbacks (Signaturen von paho 1.x und 2.x) ------------------------
    def _on_connect(self, client, _userdata, _flags, reason_code, *_rest) -> None:
        failed = getattr(reason_code, "is_failure", None)
        ok = (not failed) if failed is not None else (int(reason_code) == 0)
        if not ok:
            self.stats["connected"] = False
            self.stats["last_error"] = f"Anmeldung abgelehnt ({reason_code})"
            logger.warning(f"System: MQTT-Mithörer: Broker lehnt die Anmeldung ab ({reason_code})")
            return
        topic = f"{self.cfg['root']}/2/e/#"
        client.subscribe(topic, qos=0)
        for extra in list(extra_topics):
            try:
                client.subscribe(extra.format(root=self.cfg["root"]), qos=0)
            except Exception as e:
                logger.debug(f"MQTT-Mithörer: Zusatz-Abo {extra} fehlgeschlagen: {e}")
        self.stats["connected"] = True
        self.stats["connected_ts"] = time.time()
        self.stats["last_error"] = ""
        logger.info(
            f"System: MQTT-Mithörer verbunden mit {self.cfg['host']}:{self.cfg['port']}, "
            f"Abo {topic}"
        )

    def _on_disconnect(self, _client, _userdata, *args) -> None:
        if self.stats["connected"]:
            logger.warning("System: MQTT-Mithörer: Verbindung getrennt, verbinde neu")
        self.stats["connected"] = False

    def _on_message(self, _client, _userdata, message) -> None:
        try:
            self.handle_message(str(message.topic), bytes(message.payload))
        except Exception:
            logger.debug("System: mqtt_listener message failed", exc_info=True)

    # -- Lebenszyklus ----------------------------------------------------------
    def start(self) -> bool:
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            self.stats["last_error"] = "paho-mqtt fehlt"
            logger.warning(
                "System: MQTT-Mithörer aus: Paket paho-mqtt fehlt (pip install -r requirements.txt)"
            )
            return False
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.stats["last_error"] = "cryptography fehlt"
            logger.warning(
                "System: MQTT-Mithörer aus: Paket cryptography fehlt (pip install -r requirements.txt)"
            )
            return False

        client_id = self.cfg.get("client_id") or f"hessenbot-lagebild-{int(time.time()) % 100000}"
        try:
            api = getattr(mqtt, "CallbackAPIVersion", None)
            if api is not None:
                client = mqtt.Client(api.VERSION2, client_id=client_id)
            else:
                client = mqtt.Client(client_id=client_id)
            if self.cfg.get("username"):
                client.username_pw_set(self.cfg["username"], self.cfg.get("password") or None)
            if self.cfg.get("tls"):
                client.tls_set()
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            client.reconnect_delay_set(min_delay=5, max_delay=300)
            client.connect_async(self.cfg["host"], int(self.cfg["port"]), keepalive=60)
            client.loop_start()
            self._client = client
            return True
        except Exception as e:
            self.stats["last_error"] = type(e).__name__
            logger.warning(f"System: MQTT-Mithörer: Start fehlgeschlagen ({type(e).__name__})")
            return False

    def stop(self) -> None:
        client, self._client = self._client, None
        self.stats["connected"] = False
        if client is None:
            return
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:
            pass


def root_topic() -> str:
    """Root-Topic der laufenden Verbindung, sonst leer."""
    listener = _listener
    return str(listener.cfg.get("root") or "") if listener is not None else ""


def publish(topic: str, payload: bytes) -> bool:
    """Eine Nachricht über die Verbindung des Mithörers senden.

    Für Meldungen des Bots selbst (Cluster-Heartbeat) auf einem eigenen
    Topic — nie in die Mesh-Topics, die Funkgeräte abonnieren. False, wenn
    keine Verbindung steht.
    """
    listener = _listener
    client = getattr(listener, "_client", None)
    if client is None or not listener.stats.get("connected"):
        return False
    try:
        client.publish(topic, payload, qos=0, retain=False)
        return True
    except Exception as e:
        logger.debug(f"MQTT-Mithörer: Senden auf {topic} fehlgeschlagen: {e}")
        return False


def start_from_settings(settings: Any = None) -> Optional[MqttTracerouteListener]:
    """Mithörer starten, wenn ``[mqttListener] enabled`` und der Mesh-Store aktiv ist."""
    global _listener
    st = settings or _settings()
    with _lock:
        if _listener is not None:
            _listener.stop()
            _listener = None
        if not is_enabled(st):
            return None
        cfg = resolve_connection(st)
        if cfg is None:
            logger.warning(
                "System: MQTT-Mithörer aus: kein Broker bekannt "
                "([mqttListener] host setzen oder MQTT am Funk-Node aktivieren)"
            )
            return None
        listener = MqttTracerouteListener(cfg)
        if not listener.start():
            return None
        _listener = listener
        return listener


def retry_after_interface_reconnect(settings: Any = None) -> None:
    """Nach Interface-Reconnect den Mithörer starten, wenn ``fromNode`` an ist und er nicht läuft.

    Beim Boot kann ``resolve_connection`` ohne eigenen Host ``None`` liefern, solange das
    Funk-Interface noch fehlt. Der Watchdog-Reconnect holt den Start nach.
    """
    st = settings or _settings()
    if not bool(getattr(st, "mqtt_listener_from_node", True)):
        return
    if _listener is not None:
        return
    if not is_enabled(st):
        return
    start_from_settings(st)


def apply_settings(settings: Any = None) -> None:
    """Nach dem Speichern der Config: nur neu verbinden, wenn sich am Zugang etwas geändert hat."""
    st = settings or _settings()
    wanted = resolve_connection(st) if is_enabled(st) else None
    current = _listener
    if current is None and wanted is None:
        return
    if current is not None and wanted is not None and current.cfg == wanted:
        return
    start_from_settings(st)


def stop() -> None:
    global _listener
    with _lock:
        if _listener is not None:
            _listener.stop()
            _listener = None


def status(settings: Any = None) -> Dict[str, Any]:
    """Zustand für Lagebild/ACP (ohne Zugangsdaten)."""
    st = settings or _settings()
    listener = _listener
    out: Dict[str, Any] = {
        "enabled": bool(getattr(st, "mqtt_listener_enabled", False)),
        "running": listener is not None,
        "connected": False,
        "traceroutes": 0,
        "last_traceroute_ts": None,
        "last_error": "",
    }
    if listener is not None:
        out["connected"] = bool(listener.stats.get("connected"))
        out["traceroutes"] = int(listener.stats.get("traceroutes") or 0)
        out["last_traceroute_ts"] = listener.stats.get("last_traceroute_ts")
        out["last_error"] = str(listener.stats.get("last_error") or "")
    return out
