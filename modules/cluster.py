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
  The DM interception described above does not work: the radio hands only
  broadcasts and packets addressed to its own node to the client API, and
  decrypt_master_packet() does not match the firmware's PKI scheme
  (X25519 + SHA-256 + AES-CCM).
"""
from __future__ import annotations

import base64
import os
import sys
import threading
import time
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

def init(send_message_fn: Optional[Callable] = None) -> None:
    """
    Call once at bot startup.
    send_message_fn(msg, channel, interface_num) — injects the Meshtastic
    send function so cluster can broadcast without importing mesh_bot.
    """
    global config, _send_fn
    config = ClusterConfig.from_env()
    _send_fn = send_message_fn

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

    if config.role == ClusterRole.MASTER:
        _load_slave_registry()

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


def _ping_master() -> tuple[bool, bool]:
    """
    Returns (master_reachable, mqtt_ok).
    master_reachable: REST API ping succeeded.
    mqtt_ok: master reports MQTT up, or slave's own MQTT probe passes.
    If MQTT monitoring is disabled, mqtt_ok is always True.
    """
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


def delivers_bbs_dm() -> bool:
    """Whether this node delivers queued BBS DMs.

    The queue is shared by all nodes. While the master is up it alone
    delivers; a slave takes over when it runs in standalone-active mode.
    """
    if config.role != ClusterRole.SLAVE:
        return True
    return mode == ClusterMode.STANDALONE_ACTIVE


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

def should_intercept(packet: Dict[str, Any]) -> bool:
    """
    Returns True if this packet is a DM addressed to the master node
    and we have the master private key.
    Only active when slave is in STANDALONE_ACTIVE mode.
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
    """
    Attempts to decrypt a packet addressed to master using master's private key.
    Returns the plaintext message string, or None on failure.

    NOTE: Meshtastic PKI uses Curve25519/ECDH. The Python meshtastic library
    performs decryption internally using the radio's stored key. To decrypt
    foreign packets in software, we must replicate the key-exchange here.
    Implementation uses the meshtastic mesh_pb2 protobuf + cryptography library.
    """
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey,
            X25519PublicKey,
        )
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        # Only handle PKI-encrypted packets
        if not packet.get("pkiEncrypted"):
            return None

        encrypted_payload = packet.get("encrypted", b"")
        if not encrypted_payload:
            return None

        master_priv_bytes = config.master_private_key
        if not master_priv_bytes:
            return None

        from_id = packet.get("from", 0)
        sender_pub_b64 = _get_node_public_key(from_id)
        if not sender_pub_b64:
            logger.debug(f"Cluster: no public key for sender {from_id:x}")
            return None

        # Reconstruct keys
        priv_key = X25519PrivateKey.from_private_bytes(master_priv_bytes)
        sender_pub = X25519PublicKey.from_public_bytes(base64.b64decode(sender_pub_b64))

        # ECDH — raw 32-byte shared secret IS the AES-256 key (no hashing)
        aes_key = priv_key.exchange(sender_pub)  # 32 bytes → AES-256

        # Nonce: packet_id (4 bytes LE) + 12 zero bytes = 16 bytes for AES-CTR
        packet_id = packet.get("id", 0)
        nonce = packet_id.to_bytes(4, "little") + b"\x00" * 12

        cipher = Cipher(algorithms.AES(aes_key), modes.CTR(nonce))
        plaintext_bytes = cipher.decryptor().update(encrypted_payload)

        # Parse decrypted bytes as Meshtastic Data protobuf
        from meshtastic import mesh_pb2
        data = mesh_pb2.Data()
        data.ParseFromString(plaintext_bytes)
        return data.payload.decode("utf-8", errors="replace")

    except Exception as e:
        logger.debug(f"Cluster: master packet decrypt failed: {e}")
        return None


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
        from modules.cluster_store import (
            push_outbox,
            _sync_bbs,
            _sync_bbs_dm,
            _sync_locations,
            _sync_checklist,
            _sync_inventory,
        )
        pushed = push_outbox()
        if pushed:
            logger.info(f"Cluster: pushed {pushed} outbox entry/entries to master")
        # Immediate bridge cycle — don't wait for the 60 s timer
        for fn in (_sync_bbs, _sync_bbs_dm, _sync_locations, _sync_checklist, _sync_inventory):
            try:
                fn()
            except Exception as e:
                logger.debug(f"Cluster: resync bridge step failed: {e}")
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
