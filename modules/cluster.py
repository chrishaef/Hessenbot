"""
Hessenbot Cluster Manager
=========================
Roles
-----
  STANDALONE  Current single-bot behaviour; no cluster connectivity.
              All existing storage (pkl/SQLite) used unchanged.
  MASTER      Serves the sync REST-API and CouchDB replication endpoint.
              Owns the MQTT connection.  Manages the slave registry.
  SLAVE       Connects to master over HTTPS/CouchDB.  Monitors heartbeat.
              Switches to STANDALONE_ACTIVE mode when master unreachable.

Standalone-Active mode (slave failover)
-----------------------------------------
  • Announces itself in the configured Meshtastic channel.
  • Intercepts Meshtastic DMs addressed to the master node-ID,
    decrypts them with the (pre-distributed) master private key,
    and responds FROM ITS OWN identity — no impersonation.
  • Reduces features to whatever local services are reachable
    (see service_health.py).
  • On reconnect: pushes offline changes to master → returns to SLAVE mode.

All configuration is ENV-driven (see .env.*.template).

Status
------
  Setup and the current state of each feature: docs/cluster-setup.md.
  DMs to the master do not arrive as received packets: the radio hands
  only broadcasts and packets addressed to its own node to the client API.
  A slave reads them from meshtasticd's packet trace or from MQTT. See
  handle_raw_packet().
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

import requests

from modules.log import logger


# ---------------------------------------------------------------------------
# Role / Mode
# ---------------------------------------------------------------------------

class ClusterRole(str, Enum):
    STANDALONE        = "standalone"   # default — no cluster
    MASTER            = "master"
    SLAVE             = "slave"


class ClusterMode(str, Enum):
    """Runtime operating mode (can differ from role during failover)."""
    NORMAL            = "normal"           # slave: connected to master
    STANDALONE_ACTIVE = "standalone_active"  # slave: master unreachable


# ---------------------------------------------------------------------------
# Config (all from ENV)
# ---------------------------------------------------------------------------

@dataclass
class ClusterConfig:
    role: ClusterRole = ClusterRole.STANDALONE

    # Identity
    node_name: str = "Hessenbot"           # e.g. "Hessenbot FFM"

    # Master connection (slave only)
    master_url: str = ""                   # https://bunker-rz.example.com
    master_api_port: int = 8421            # REST API port on master
    master_couch_port: int = 5984          # CouchDB port on master
    master_user: str = ""
    master_pass: str = ""

    # Master identity (slave only — for DM interception)
    master_node_id: int = 0                # master's Meshtastic node ID (int)
    master_private_key_b64: str = ""       # base64-encoded; set after key-transfer

    # CouchDB (local, both master and slave)
    couch_url: str = "http://localhost:5984"
    couch_user: str = "admin"
    couch_pass: str = "admin"

    # Heartbeat / failover (slave)
    heartbeat_interval: int = 30           # seconds between pings
    failover_threshold: int = 3            # missed pings before standalone-active

    # Mesh announce
    standalone_announce_channel: int = 2   # Meshtastic channel number
    key_announce_interval: int = 3600      # seconds between key announces

    # Service health cache TTL
    service_check_ttl: int = 60

    # Master API auth token (shared secret, slaves present this header)
    api_token: str = ""

    # MQTT monitoring (slave checks broker independently + master reports status)
    mqtt_broker_url: str = ""          # e.g. mqtt://broker.example.com:1883
    mqtt_check_enabled: bool = False   # probe MQTT independently on slave

    # Packet trace written by meshtasticd (Logging.TraceFile) — slave reads
    # DMs to the master from it, see cluster_trace.py
    radio_trace_file: str = ""

    # Second heartbeat channel: the master also announces itself on MQTT.
    # "{root}" is the mesh root topic of the bot's MQTT connection.
    mqtt_heartbeat_topic: str = "{root}/hessenbot/cluster"

    @classmethod
    def from_env(cls) -> "ClusterConfig":
        cfg = cls()
        cfg.role = ClusterRole(
            os.environ.get("HESSENBOT_ROLE", "standalone").lower()
        )
        cfg.node_name = os.environ.get("HESSENBOT_NODE_NAME", "Hessenbot")
        cfg.master_url = os.environ.get("HESSENBOT_MASTER_URL", "")
        cfg.master_api_port = int(os.environ.get("HESSENBOT_MASTER_API_PORT", "8421"))
        cfg.master_couch_port = int(os.environ.get("HESSENBOT_MASTER_COUCH_PORT", "5984"))
        cfg.master_user = os.environ.get("HESSENBOT_MASTER_USER", "")
        cfg.master_pass = os.environ.get("HESSENBOT_MASTER_PASS", "")

        raw_node_id = os.environ.get("HESSENBOT_MASTER_NODE_ID", "0").strip()
        if raw_node_id.startswith("!"):
            cfg.master_node_id = int(raw_node_id[1:], 16)
        elif raw_node_id.startswith("0x"):
            cfg.master_node_id = int(raw_node_id, 16)
        else:
            cfg.master_node_id = int(raw_node_id) if raw_node_id else 0

        cfg.master_private_key_b64 = os.environ.get("HESSENBOT_MASTER_PRIVATE_KEY", "")
        cfg.couch_url = os.environ.get("COUCHDB_URL", "http://localhost:5984")
        cfg.couch_user = os.environ.get("COUCHDB_USER", "admin")
        cfg.couch_pass = os.environ.get("COUCHDB_PASS", "admin")
        cfg.heartbeat_interval = int(os.environ.get("HESSENBOT_HEARTBEAT_INTERVAL", "30"))
        cfg.failover_threshold = int(os.environ.get("HESSENBOT_FAILOVER_THRESHOLD", "3"))
        cfg.standalone_announce_channel = int(
            os.environ.get("HESSENBOT_STANDALONE_ANNOUNCE_CHANNEL", "2")
        )
        cfg.key_announce_interval = int(
            os.environ.get("HESSENBOT_KEY_ANNOUNCE_INTERVAL", "3600")
        )
        cfg.service_check_ttl = int(
            os.environ.get("HESSENBOT_SERVICE_CHECK_TTL", "60")
        )
        cfg.api_token = os.environ.get("HESSENBOT_API_TOKEN", "")
        cfg.mqtt_broker_url = os.environ.get("HESSENBOT_MQTT_BROKER_URL", "")
        cfg.mqtt_check_enabled = os.environ.get(
            "HESSENBOT_MQTT_CHECK", "false"
        ).lower() in ("1", "true", "yes")
        cfg.radio_trace_file = os.environ.get("HESSENBOT_RADIO_TRACE_FILE", "").strip()
        cfg.mqtt_heartbeat_topic = (
            os.environ.get("HESSENBOT_MQTT_HEARTBEAT_TOPIC", "").strip()
            or cfg.mqtt_heartbeat_topic
        )
        return cfg

    @property
    def master_api_base(self) -> str:
        return f"{self.master_url}:{self.master_api_port}"

    @property
    def master_private_key(self) -> Optional[bytes]:
        if not self.master_private_key_b64:
            return None
        try:
            return base64.b64decode(self.master_private_key_b64)
        except Exception:
            return None

    def is_cluster(self) -> bool:
        return self.role != ClusterRole.STANDALONE


# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------

config: ClusterConfig = ClusterConfig()          # loaded in init()
mode: ClusterMode = ClusterMode.NORMAL            # current runtime mode
_missed_heartbeats: int = 0
_heartbeat_thread: Optional[threading.Thread] = None
_key_announce_thread: Optional[threading.Thread] = None
_mode_change_callbacks: List[Callable[[ClusterMode], None]] = []
_send_fn: Optional[Callable] = None              # injected from mesh_bot
_master_dm_fn: Optional[Callable] = None         # injected from mesh_bot
_seen_master_dms: "OrderedDict[tuple, float]" = OrderedDict()
_seen_master_dms_lock = threading.Lock()
# Slave: last valid heartbeat of the master received over MQTT
_mqtt_heartbeat: Dict[str, Any] = {"at": 0.0, "ts": 0.0, "link_ok": True}
_master_via_mqtt_only = False
_slave_registry: Dict[str, Dict] = {}            # master side: node_id → info
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Local radio interface
# ---------------------------------------------------------------------------

def local_interface() -> Any:
    """Radio interface 1 of the running bot, or None.

    The interfaces are globals of modules.system. That module opens the radio
    connections on import, so it is only looked up when the bot has already
    loaded it — never imported from here (tests, tools).
    """
    system = sys.modules.get("modules.system")
    return getattr(system, "interface1", None) if system is not None else None


def _mqtt_listener_down() -> bool:
    """True when the bot's own MQTT connection ([mqttListener]) is on but lost."""
    listener = sys.modules.get("modules.mqtt_listener")
    if listener is None:
        return False
    try:
        st = listener.status()
    except Exception:
        return False
    return bool(st.get("enabled") and st.get("running") and not st.get("connected"))


def local_link_ok() -> bool:
    """True when the master's links are up.

    Reported by the master as ``mqtt_ok`` in /cluster/ping. Checked are the
    connection to radio interface 1 and, if the bot keeps its own MQTT
    connection ([mqttListener]), that connection to the broker.
    """
    iface = local_interface()
    if iface is None:
        return False
    connected = getattr(iface, "isConnected", None)
    is_set = getattr(connected, "is_set", None)
    if callable(is_set) and not is_set():
        return False
    return not _mqtt_listener_down()


def local_node_num() -> int:
    """Node number of interface 1, or 0 when unknown."""
    iface = local_interface()
    try:
        return int(getattr(getattr(iface, "localNode", None), "nodeNum", 0) or 0)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------

def init(
    send_message_fn: Optional[Callable] = None,
    master_dm_fn: Optional[Callable] = None,
) -> None:
    """
    Call once at bot startup.
    send_message_fn(msg, channel) — injects the Meshtastic send function so
    cluster can broadcast without importing mesh_bot.
    master_dm_fn(from_id, text) — answers a DM that was addressed to the
    master and decrypted here (slave, standalone-active).
    """
    global config, _send_fn, _master_dm_fn
    config = ClusterConfig.from_env()
    _send_fn = send_message_fn
    _master_dm_fn = master_dm_fn

    if not config.is_cluster():
        logger.info("Cluster: role=standalone — cluster features disabled")
        return

    # Register master URL as a health-check service
    if config.master_url:
        from modules.service_health import register_service, set_ttl
        register_service("master", f"{config.master_api_base}/cluster/ping")
        set_ttl(config.service_check_ttl)

    logger.info(
        f"Cluster: starting — role={config.role.value} "
        f"node='{config.node_name}'"
    )

    if config.role == ClusterRole.SLAVE:
        _start_heartbeat()
        _register_mqtt_hook()
        if config.radio_trace_file:
            from modules import cluster_trace
            cluster_trace.start(config.radio_trace_file, handle_raw_packet)

    if config.role == ClusterRole.MASTER:
        _load_slave_registry()
        _start_mqtt_heartbeat()

    _start_key_announce()


# ---------------------------------------------------------------------------
# Heartbeat (slave)
# ---------------------------------------------------------------------------

def _start_heartbeat() -> None:
    global _heartbeat_thread
    _heartbeat_thread = threading.Thread(
        target=_heartbeat_loop, daemon=True, name="cluster-heartbeat"
    )
    _heartbeat_thread.start()
    logger.info(
        f"Cluster: heartbeat started — interval={config.heartbeat_interval}s "
        f"threshold={config.failover_threshold}"
    )


def _heartbeat_loop() -> None:
    global _missed_heartbeats, mode
    while True:
        time.sleep(config.heartbeat_interval)
        master_ok, mqtt_ok = _ping_master()
        cluster_ok = master_ok and mqtt_ok

        if cluster_ok:
            if mode == ClusterMode.STANDALONE_ACTIVE:
                _switch_mode(ClusterMode.NORMAL)
            _missed_heartbeats = 0
        else:
            _missed_heartbeats += 1
            reason = []
            if not master_ok:
                reason.append("master nicht erreichbar")
            if not mqtt_ok:
                reason.append("MQTT ausgefallen")
            logger.warning(
                f"Cluster: {', '.join(reason)} "
                f"({_missed_heartbeats}/{config.failover_threshold})"
            )
            if (
                _missed_heartbeats >= config.failover_threshold
                and mode == ClusterMode.NORMAL
            ):
                _switch_mode(ClusterMode.STANDALONE_ACTIVE)


# ---------------------------------------------------------------------------
# Heartbeat over MQTT — second channel next to the HTTP ping
# ---------------------------------------------------------------------------
# The HTTP ping runs over the link between the sites (VPN). When only that
# link breaks, the master is still alive and acting. So the master also
# announces itself on the MQTT broker; a slave that still hears it there
# does not take over. The message is signed with the cluster token.

def _mqtt_heartbeat_topic() -> str:
    listener = sys.modules.get("modules.mqtt_listener")
    root_fn = getattr(listener, "root_topic", None)
    root = root_fn() if callable(root_fn) else ""
    topic = config.mqtt_heartbeat_topic
    if "{root}" in topic:
        return topic.format(root=root) if root else ""
    return topic


def _heartbeat_signature(node: str, ts: float, link_ok: bool) -> str:
    message = f"{node}|{ts!r}|{int(bool(link_ok))}".encode("utf-8")
    return hmac.new(config.api_token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def build_mqtt_heartbeat(now: Optional[float] = None) -> Optional[bytes]:
    """Master: its signed heartbeat message, or None without token or node id."""
    num = local_node_num()
    if not config.api_token or not num:
        return None
    ts = time.time() if now is None else float(now)
    node, link_ok = f"!{num:08x}", local_link_ok()
    return json.dumps({
        "v": 1, "node": node, "name": config.node_name, "ts": ts, "link_ok": link_ok,
        "sig": _heartbeat_signature(node, ts, link_ok),
    }).encode("utf-8")


def publish_mqtt_heartbeat() -> bool:
    listener = sys.modules.get("modules.mqtt_listener")
    publish = getattr(listener, "publish", None)
    topic = _mqtt_heartbeat_topic()
    payload = build_mqtt_heartbeat()
    if not (callable(publish) and topic and payload):
        return False
    return bool(publish(topic, payload))


def _start_mqtt_heartbeat() -> None:
    def loop() -> None:
        while True:
            time.sleep(max(config.heartbeat_interval, 5))
            try:
                publish_mqtt_heartbeat()
            except Exception as e:
                logger.debug(f"Cluster: MQTT heartbeat failed: {e}")

    threading.Thread(target=loop, daemon=True, name="cluster-mqtt-heartbeat").start()


def accept_mqtt_heartbeat(payload: bytes, now: Optional[float] = None) -> bool:
    """Slave: check and note a heartbeat message. True when it was valid.

    Rejected: wrong signature, a timestamp that is not newer than the last
    one (replay) or far from this node's clock, a master other than the
    configured one.
    """
    if not config.api_token:
        return False
    now = time.time() if now is None else float(now)
    try:
        msg = json.loads(payload)
        node, ts, link_ok = str(msg["node"]), float(msg["ts"]), bool(msg["link_ok"])
        expected = _heartbeat_signature(node, ts, link_ok)
        if not hmac.compare_digest(expected, str(msg.get("sig", ""))):
            return False
    except (ValueError, KeyError, TypeError):
        return False
    if config.master_node_id and normalize_node_id(node) != f"!{config.master_node_id:08x}":
        return False
    if ts <= _mqtt_heartbeat["ts"] or abs(now - ts) > 300:
        return False
    _mqtt_heartbeat.update(at=now, ts=ts, link_ok=link_ok)
    return True


def mqtt_heartbeat_fresh(now: Optional[float] = None) -> Optional[bool]:
    """Slave: the master's link state from a recent MQTT heartbeat, or None
    when none arrived within two and a half intervals."""
    now = time.time() if now is None else float(now)
    if not _mqtt_heartbeat["at"] or now - _mqtt_heartbeat["at"] > 2.5 * config.heartbeat_interval:
        return None
    return bool(_mqtt_heartbeat["link_ok"])


def _ping_master() -> tuple[bool, bool]:
    """
    Returns (master_reachable, mqtt_ok).
    master_reachable: REST API ping succeeded, or the master's heartbeat
        still arrives over MQTT.
    mqtt_ok: master reports MQTT up, or slave's own MQTT probe passes.
    If MQTT monitoring is disabled, mqtt_ok is always True.
    """
    global _master_via_mqtt_only
    master_ok = False
    mqtt_ok = True  # assume ok unless we can check

    try:
        url = f"{config.master_api_base}/cluster/ping"
        r = requests.get(
            url,
            headers={**_auth_headers(), **_identity_headers()},
            timeout=max(config.heartbeat_interval // 2, 5),
        )
        if r.status_code == 200:
            master_ok = True
            try:
                data = r.json()
                # Master reports its own MQTT status in the ping response
                if "mqtt_ok" in data:
                    mqtt_ok = bool(data["mqtt_ok"])
            except Exception:
                pass
    except Exception:
        master_ok = False

    # The link between the sites may be down while the master is alive
    via_mqtt = None if master_ok else mqtt_heartbeat_fresh()
    if via_mqtt is not None:
        master_ok, mqtt_ok = True, via_mqtt
    if (via_mqtt is not None) != _master_via_mqtt_only:
        _master_via_mqtt_only = via_mqtt is not None
        if _master_via_mqtt_only:
            logger.warning(
                "Cluster: Master per HTTP nicht erreichbar, sein Heartbeat kommt aber "
                "über MQTT — keine Übernahme"
            )
        elif master_ok:
            logger.info("Cluster: Master wieder per HTTP erreichbar")

    # Independent MQTT probe on slave side (optional)
    if config.mqtt_check_enabled and config.mqtt_broker_url:
        mqtt_ok = mqtt_ok and _probe_mqtt()

    return master_ok, mqtt_ok


def _probe_mqtt() -> bool:
    """
    Lightweight TCP connectivity check to the MQTT broker.
    Parses mqtt[s]://host:port or tcp://host:port.
    """
    import socket
    url = config.mqtt_broker_url
    try:
        # Strip scheme
        if "://" in url:
            url = url.split("://", 1)[1]
        if "/" in url:
            url = url.split("/")[0]
        host, _, port_str = url.partition(":")
        port = int(port_str) if port_str else 1883
        with socket.create_connection((host, port), timeout=5):
            return True
    except Exception:
        logger.debug(f"Cluster: MQTT probe failed ({config.mqtt_broker_url})")
        return False


# ---------------------------------------------------------------------------
# Mode switching
# ---------------------------------------------------------------------------

def _switch_mode(new_mode: ClusterMode) -> None:
    global mode
    with _lock:
        if mode == new_mode:
            return
        old_mode = mode
        mode = new_mode

    logger.warning(
        f"Cluster: mode change {old_mode.value} → {new_mode.value}"
    )

    if new_mode == ClusterMode.STANDALONE_ACTIVE:
        _announce_standalone()
    elif new_mode == ClusterMode.NORMAL:
        _announce_reconnected()
        _push_offline_delta()

    for cb in _mode_change_callbacks:
        try:
            cb(new_mode)
        except Exception as e:
            logger.error(f"Cluster: mode callback error: {e}")


def register_mode_callback(fn: Callable[[ClusterMode], None]) -> None:
    """Register a function called on every mode change."""
    _mode_change_callbacks.append(fn)


def is_standalone_active() -> bool:
    return mode == ClusterMode.STANDALONE_ACTIVE


def is_acting_node() -> bool:
    """Whether this node acts for the cluster: delivers queued DMs and
    group DMs, sends Blitzwatch alerts, answers commands in channels.

    All nodes hold the same queues and settings. While the master is up it
    alone acts; a slave takes over when it runs in standalone-active mode.
    """
    if config.role != ClusterRole.SLAVE:
        return True
    return mode == ClusterMode.STANDALONE_ACTIVE


def delivers_bbs_dm() -> bool:
    return is_acting_node()


def is_normal() -> bool:
    return mode == ClusterMode.NORMAL or config.role == ClusterRole.STANDALONE


# ---------------------------------------------------------------------------
# Mesh announcements
# ---------------------------------------------------------------------------

def _announce_standalone() -> None:
    msg = (
        f"📡 {config.node_name} läuft im Standalone-Modus "
        f"(Master nicht erreichbar). Ich beantworte Anfragen stellvertretend."
    )
    _send(msg, channel=config.standalone_announce_channel)


def _announce_reconnected() -> None:
    msg = (
        f"✅ {config.node_name} wieder mit Master verbunden. "
        f"Normalbetrieb."
    )
    _send(msg, channel=config.standalone_announce_channel)


def _send(msg: str, channel: int = 0) -> None:
    if _send_fn:
        try:
            _send_fn(msg, channel)
        except Exception as e:
            logger.error(f"Cluster: mesh send failed: {e}")


# ---------------------------------------------------------------------------
# Key announce
# ---------------------------------------------------------------------------

def _start_key_announce() -> None:
    global _key_announce_thread
    if config.key_announce_interval <= 0:
        logger.info("Cluster: key announce disabled (interval 0)")
        return
    _key_announce_thread = threading.Thread(
        target=_key_announce_loop, daemon=True, name="cluster-key-announce"
    )
    _key_announce_thread.start()


def _key_announce_loop() -> None:
    # Wait a bit before first announce so the interface is ready
    time.sleep(60)
    while True:
        _do_key_announce()
        time.sleep(config.key_announce_interval)


def _do_key_announce() -> None:
    try:
        iface = local_interface()
        info = iface.getMyNodeInfo() if iface is not None else None
        pub_key_b64 = ((info or {}).get("user") or {}).get("publicKey", "")
        if not pub_key_b64:
            logger.debug("Cluster: key announce skipped (own public key unknown)")
            return
        msg = (
            f"🔑 {config.node_name} · PublicKey: {pub_key_b64[:24]}…"
        )
        _send(msg, channel=config.standalone_announce_channel)
        logger.debug(f"Cluster: key announced on ch{config.standalone_announce_channel}")
    except Exception as e:
        logger.debug(f"Cluster: key announce failed: {e}")


# ---------------------------------------------------------------------------
# Master DM interception (slave standalone-active mode)
# ---------------------------------------------------------------------------

def own_private_key_b64() -> str:
    """Master: its radio's private key, base64 ("" when unknown).

    HESSENBOT_MASTER_PRIVATE_KEY wins; otherwise the key is read from the
    radio, which hands its security config to a locally connected client.
    """
    if config.master_private_key_b64:
        return config.master_private_key_b64
    try:
        local_config = getattr(getattr(local_interface(), "localNode", None), "localConfig", None)
        key = bytes(local_config.security.private_key)
        return base64.b64encode(key).decode("ascii") if len(key) == 32 else ""
    except Exception:
        return ""


def refresh_master_key() -> bool:
    """Slave: take the master's key from the local CouchDB once it has been
    replicated ("Key senden" on the master). Returns True when a key is set.

    Values from the environment are kept; the document only fills gaps.
    """
    if config.role != ClusterRole.SLAVE:
        return False
    if config.master_private_key is not None and config.master_node_id:
        return True
    num = local_node_num()
    if not num:
        return config.master_private_key is not None
    try:
        from modules.cluster_store import fetch_master_key_doc
        doc = fetch_master_key_doc(f"!{num:08x}")
    except Exception as e:
        logger.debug(f"Cluster: master key lookup failed: {e}")
        doc = None
    if doc:
        had_key = config.master_private_key is not None
        if not had_key and doc.get("key_b64"):
            config.master_private_key_b64 = str(doc["key_b64"])
        if not config.master_node_id and doc.get("master_node_id"):
            config.master_node_id = int(doc["master_node_id"])
        if not had_key and config.master_private_key is not None:
            logger.info("Cluster: master key received — DMs to the master can be read here")
    return config.master_private_key is not None


def decrypt_pki_payload(
    private_key: bytes,
    sender_public_key: bytes,
    from_node: int,
    packet_id: int,
    payload: bytes,
) -> Optional[bytes]:
    """Decrypt the payload of a PKI-encrypted Meshtastic DM.

    Same scheme as the firmware (CryptoEngine::decryptCurve25519): X25519
    shared secret, hashed with SHA-256, AES-256-CCM with an 8-byte tag. The
    payload ends with the tag and a 4-byte extra nonce. Returns None when
    the packet does not authenticate (wrong keys, not PKI).
    """
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey,
            X25519PublicKey,
        )
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        if len(payload) <= 12:
            return None
        ciphertext, tag, extra = payload[:-12], payload[-12:-4], payload[-4:]
        shared = X25519PrivateKey.from_private_bytes(private_key).exchange(
            X25519PublicKey.from_public_bytes(sender_public_key)
        )
        key = hashlib.sha256(shared).digest()
        nonce = bytearray(
            (int(packet_id) & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little")
            + (int(from_node) & 0xFFFFFFFF).to_bytes(4, "little")
            + b"\x00"
        )
        if any(extra):
            nonce[4:8] = extra
        return AESCCM(key, tag_length=8).decrypt(bytes(nonce), ciphertext + tag, None)
    except Exception:
        return None


def decrypt_master_dm(from_node: int, packet_id: int, payload: bytes) -> Optional[str]:
    """Text of a DM that was sent to the master, or None.

    Needs the master's private key and the sender's public key (NodeDB).
    Anything but a text message is ignored.
    """
    master_key = config.master_private_key
    if not master_key:
        return None
    sender_key_b64 = _get_node_public_key(from_node)
    if not sender_key_b64:
        logger.debug(f"Cluster: no public key for sender {int(from_node):x}")
        return None
    try:
        sender_key = base64.b64decode(sender_key_b64)
    except Exception:
        return None
    plain = decrypt_pki_payload(master_key, sender_key, from_node, packet_id, payload)
    if plain is None:
        logger.debug(f"Cluster: DM to master from {int(from_node):x} did not decrypt")
        return None
    try:
        from meshtastic.protobuf import mesh_pb2, portnums_pb2

        data = mesh_pb2.Data()
        data.ParseFromString(plain)
        if data.portnum != portnums_pb2.PortNum.TEXT_MESSAGE_APP:
            return None
        return data.payload.decode("utf-8", errors="replace")
    except Exception as e:
        logger.debug(f"Cluster: decrypted DM to master is not readable: {e}")
        return None


def interception_status() -> tuple[bool, List[str]]:
    """Slave: can it read DMs to the master? Returns (ready, what is missing)."""
    missing: List[str] = []
    if config.role != ClusterRole.SLAVE:
        return False, ["nur auf Slaves"]
    if not config.master_node_id:
        missing.append("Node-ID des Masters unbekannt")
    if config.master_private_key is None:
        missing.append("Master-Key fehlt")
    listener = sys.modules.get("modules.mqtt_listener")
    try:
        st = listener.status() if listener is not None else {}
    except Exception:
        st = {}
    # Two ways in: the own radio's packet trace (no network needed) or the
    # broker (bot's own MQTT connection).
    trace = sys.modules.get("modules.cluster_trace")
    trace_open = bool(trace.status().get("open")) if trace is not None else False
    if not trace_open and not (st.get("enabled") and st.get("connected")):
        if config.radio_trace_file:
            missing.append(f"Trace-Datei des Funkgeräts nicht lesbar ({config.radio_trace_file})")
        else:
            missing.append(
                "kein Empfangsweg: weder Trace-Datei des Funkgeräts "
                "(HESSENBOT_RADIO_TRACE_FILE) noch MQTT-Mithörer"
            )
    return not missing, missing


def _master_dm_is_new(from_node: int, packet_id: int) -> bool:
    """Several gateways upload the same packet; answer it once."""
    key = (int(from_node), int(packet_id))
    with _seen_master_dms_lock:
        if key in _seen_master_dms:
            return False
        _seen_master_dms[key] = time.time()
        while len(_seen_master_dms) > 500:
            _seen_master_dms.popitem(last=False)
    return True


def _answer_master_dm(from_node: int, text: str) -> None:
    logger.info(f"Cluster: answering DM to master from {int(from_node):x} (standalone-active)")
    if _master_dm_fn is None:
        return
    try:
        _master_dm_fn(int(from_node), text)
    except Exception as e:
        logger.error(f"Cluster: answering DM to master failed: {e}")


def _takeover_armed() -> bool:
    """Only a slave in standalone-active mode that holds the master's key
    reads DMs to the master. In normal operation the key is not touched."""
    return bool(
        config.role == ClusterRole.SLAVE
        and mode == ClusterMode.STANDALONE_ACTIVE
        and config.master_node_id
        and config.master_private_key is not None
    )


def handle_raw_packet(
    from_node: int, to_node: int, packet_id: int, payload: bytes, channel: int = 0
) -> bool:
    """A still-encrypted packet as the radio received it. True when it was a
    DM to the master and was answered.

    The radio never passes packets for other nodes to a connected client.
    They reach the bot from the radio's packet trace (cluster_trace.py) or
    from MQTT (handle_mqtt_message). The answer goes out from this node.
    """
    if not _takeover_armed():
        return False
    if int(to_node) != config.master_node_id or not payload:
        return False
    if not _master_dm_is_new(from_node, packet_id):
        return False
    text = decrypt_master_dm(from_node, packet_id, bytes(payload))
    if text is None:
        return False
    _answer_master_dm(from_node, text)
    return True


def handle_mqtt_message(topic: str, payload: bytes) -> bool:
    """Hook of the bot's MQTT listener. True when a DM to the master was answered.

    Gateways upload encrypted DMs between other nodes to MQTT (channel
    "PKI"); see handle_raw_packet().
    """
    if config.role == ClusterRole.SLAVE and topic and topic == _mqtt_heartbeat_topic():
        accept_mqtt_heartbeat(payload)
        return False
    if not _takeover_armed():
        return False
    try:
        from meshtastic.protobuf import mqtt_pb2

        envelope = mqtt_pb2.ServiceEnvelope()
        envelope.ParseFromString(bytes(payload))
        if not envelope.HasField("packet"):
            return False
        packet = envelope.packet
        if packet.WhichOneof("payload_variant") != "encrypted":
            return False
        return handle_raw_packet(
            int(getattr(packet, "from")), int(packet.to), int(packet.id),
            bytes(packet.encrypted), int(packet.channel),
        )
    except Exception as e:
        logger.debug(f"Cluster: MQTT packet for master not usable: {e}")
        return False


def _register_mqtt_hook() -> None:
    try:
        from modules import mqtt_listener

        if handle_mqtt_message not in mqtt_listener.message_hooks:
            mqtt_listener.message_hooks.append(handle_mqtt_message)
        if config.mqtt_heartbeat_topic not in mqtt_listener.extra_topics:
            mqtt_listener.extra_topics.append(config.mqtt_heartbeat_topic)
    except Exception as e:
        logger.debug(f"Cluster: MQTT hook not registered: {e}")


def should_intercept(packet: Dict[str, Any]) -> bool:
    """
    True if this radio packet is a DM addressed to the master and this
    slave may answer it. Current firmware never hands such packets to the
    bot (see handle_mqtt_message); kept for radios that do.
    """
    if not is_standalone_active():
        return False
    if config.master_node_id == 0:
        return False
    if config.master_private_key is None:
        return False
    to_id = packet.get("to", 0)
    return int(to_id) == config.master_node_id


def decrypt_master_packet(packet: Dict[str, Any]) -> Optional[str]:
    """Text of a radio packet addressed to the master, or None."""
    raw = packet.get("raw")
    payload = bytes(getattr(raw, "encrypted", b"") or b"")
    if not payload:
        return None
    return decrypt_master_dm(packet.get("from", 0), packet.get("id", 0), payload)


def _get_node_public_key(node_id: int) -> Optional[str]:
    try:
        # Persistent NodeDB first
        from modules.nodedb import get_node_pubkey
        key = get_node_pubkey(node_id)
        if key:
            return key
        # Fallback: node list of the radio
        nodes = getattr(local_interface(), "nodesByNum", None) or {}
        node = nodes.get(int(node_id)) or {}
        return (node.get("user") or {}).get("publicKey") or None
    except Exception:
        pass
    return None


def proxy_response(original_text: str, from_id: int) -> str:
    """
    Wraps a command response to clearly mark it as a proxy/stellvertreter reply.
    The slave answers with its own key — NOT impersonating the master.
    """
    return f"📡 {config.node_name} (Stellvertreter):\n{original_text}"


# ---------------------------------------------------------------------------
# Slave registry (master side)
# ---------------------------------------------------------------------------

def normalize_node_id(value: Any) -> str:
    """Canonical node id ``!aabbccdd`` from !hex, 0xhex, 8-digit hex or decimal.

    Anything else is returned stripped, so odd registry keys keep working.
    """
    raw = str(value or "").strip()
    text = raw.lower()
    try:
        if text.startswith("!"):
            num = int(text[1:], 16)
        elif text.startswith("0x"):
            num = int(text, 16)
        elif len(text) == 8 and all(c in "0123456789abcdef" for c in text):
            num = int(text, 16)
        else:
            num = int(text)
    except ValueError:
        return raw
    return f"!{num:08x}" if 0 < num <= 0xFFFFFFFF else raw


def _identity_headers() -> Dict[str, str]:
    """Who is pinging: lets the master show this slave as seen."""
    headers = {"X-Cluster-Mode": mode.value}
    num = local_node_num()
    if num:
        headers["X-Cluster-Node"] = f"!{num:08x}"
    if config.node_name:
        # HTTP headers are latin-1; names may contain umlauts or emoji
        headers["X-Cluster-Name"] = base64.b64encode(
            config.node_name.encode("utf-8")
        ).decode("ascii")
    return headers


def decode_name_header(value: str) -> str:
    try:
        return base64.b64decode(value or "", validate=True).decode("utf-8")[:64]
    except Exception:
        return ""


def _load_slave_registry() -> None:
    global _slave_registry
    try:
        from modules.cluster_store import load_slave_registry
        _slave_registry = {
            normalize_node_id(node_id): record
            for node_id, record in load_slave_registry().items()
        }
        logger.info(
            f"Cluster: loaded {len(_slave_registry)} slave(s) from registry"
        )
    except Exception as e:
        logger.warning(f"Cluster: could not load slave registry: {e}")
        _slave_registry = {}


def authorize_slave(
    node_id: str,
    name: str,
    public_key_b64: str = "",
    transfer_master_key: bool = False,
) -> Dict:
    """Authorize a slave at runtime. Returns the slave record."""
    node_id = normalize_node_id(node_id)
    with _lock:
        previous = _slave_registry.get(node_id) or {}
        record = {
            "node_id": node_id,
            "name": name or previous.get("name") or node_id,
            "public_key": public_key_b64 or previous.get("public_key", ""),
            "authorized": True,
            "authorized_at": time.time(),
            # Keep what the heartbeat already told us about this slave
            "last_seen": previous.get("last_seen"),
            "mode": previous.get("mode", "unknown"),
            "master_key_transferred": bool(previous.get("master_key_transferred")),
        }
        if transfer_master_key:
            # Key is stored separately in hessenbot_keys via store_master_key_for_slave()
            # — never put the private key into the registry record itself.
            record["master_key_transferred"] = True
        _slave_registry[node_id] = record
    try:
        from modules.cluster_store import save_slave_registry
        save_slave_registry(_slave_registry)
    except Exception as e:
        logger.error(f"Cluster: could not persist slave registry: {e}")
    logger.info(f"Cluster: slave '{name}' ({node_id}) authorized")
    return record


def deauthorize_slave(node_id: str) -> bool:
    node_id = normalize_node_id(node_id)
    with _lock:
        if node_id not in _slave_registry:
            return False
        _slave_registry[node_id]["authorized"] = False
    try:
        from modules.cluster_store import save_slave_registry
        save_slave_registry(_slave_registry)
    except Exception as e:
        logger.error(f"Cluster: could not persist slave registry: {e}")
    logger.info(f"Cluster: slave {node_id} deauthorized")
    return True


def get_slave_registry() -> Dict[str, Dict]:
    """Copy of the registry; callers may add display fields to the records."""
    with _lock:
        return {node_id: dict(record) for node_id, record in _slave_registry.items()}


def update_slave_heartbeat(node_id: str, slave_mode: str, name: str = "") -> None:
    """Master side: note that a slave pinged.

    A slave that is not in the registry yet is listed as not authorized, so
    it shows up on the cluster page and can be authorized there.
    """
    node_id = normalize_node_id(node_id)
    if not node_id:
        return
    created = False
    with _lock:
        record = _slave_registry.get(node_id)
        if record is None:
            record = {
                "node_id": node_id,
                "name": name or node_id,
                "public_key": "",
                "authorized": False,
                "authorized_at": None,
                "master_key_transferred": False,
            }
            _slave_registry[node_id] = record
            created = True
        record["last_seen"] = time.time()
        record["mode"] = slave_mode or "unknown"
        snapshot = {node_id: dict(record)}
    if created:
        # Only new entries are written; last_seen changes every heartbeat
        # and stays in memory.
        try:
            from modules.cluster_store import save_slave_registry
            save_slave_registry(snapshot)
        except Exception as e:
            logger.debug(f"Cluster: could not persist new slave {node_id}: {e}")
        logger.info(f"Cluster: unknown slave '{name or node_id}' ({node_id}) pinged — listed as not authorized")


def is_slave_authorized(node_id: str) -> bool:
    with _lock:
        rec = _slave_registry.get(normalize_node_id(node_id))
        return bool(rec and rec.get("authorized"))


# ---------------------------------------------------------------------------
# Sync (slave → master delta push on reconnect)
# ---------------------------------------------------------------------------

def _push_offline_delta() -> None:
    """
    Spawns a background thread so the heartbeat loop is not blocked
    during network I/O (outbox push + immediate sync bridge cycle).
    """
    t = threading.Thread(target=_do_push_offline_delta, daemon=True, name="cluster-resync")
    t.start()


def _do_push_offline_delta() -> None:
    try:
        from modules.cluster_store import push_outbox, sync_all

        pushed = push_outbox()
        if pushed:
            logger.info(f"Cluster: pushed {pushed} outbox entry/entries to master")
        # Immediate bridge cycle — don't wait for the 60 s timer
        sync_all()
        logger.info("Cluster: resync complete after reconnect")
    except Exception as e:
        logger.warning(f"Cluster: offline delta push failed: {e}")


# ---------------------------------------------------------------------------
# REST API helpers (slave → master)
# ---------------------------------------------------------------------------

def _auth_headers() -> Dict[str, str]:
    # Unified auth: the cluster API uses the same Service-API token model
    # (modules.service_api — hash/env token, audit log) as /api/v1/*.
    headers: Dict[str, str] = {}
    if config.api_token:
        headers["Authorization"] = f"Bearer {config.api_token}"
    return headers


def master_get(path: str, **kwargs) -> Optional[requests.Response]:
    try:
        url = f"{config.master_api_base}{path}"
        return requests.get(url, headers=_auth_headers(), timeout=10, **kwargs)
    except Exception as e:
        logger.debug(f"Cluster: GET {path} failed: {e}")
        return None


def master_post(path: str, json: Any = None, **kwargs) -> Optional[requests.Response]:
    try:
        url = f"{config.master_api_base}{path}"
        return requests.post(
            url, json=json, headers=_auth_headers(), timeout=10, **kwargs
        )
    except Exception as e:
        logger.debug(f"Cluster: POST {path} failed: {e}")
        return None
