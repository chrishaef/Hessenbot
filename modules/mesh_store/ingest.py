# RX ingest into mesh_store: observations, nodes, traceroute, telemetry.
# Fail-soft on the hot path — never block the asyncio loop (enqueue only).
from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional

from modules.log import logger
from modules.mesh_store.store import (
    AckRecord,
    MeshStore,
    NodeRecord,
    ObservationRecord,
    TelemetryRecord,
    TracerouteRecord,
    get_or_create_store,
    reset_default_store_for_tests,
)

# Locally heard positions only (POSITION_APP). Never filled from nodes.json dumps;
# MAP_REPORT_APP packets the bot itself receives (usually via MQTT) go to the
# nodes table as position_src='map_report' but not into this live cache.
_local_positions: dict[int, tuple[float, float, float]] = {}
_local_pos_lock = threading.Lock()
# Short-TTL caches so RX ingest does not scan NodeDB / open SQLite every packet (W1).
_NODEDB_CACHE_TTL_S = 8.0
_STORE_POS_CACHE_TTL_S = 30.0
_nodedb_cache: dict[int, tuple[float, dict[str, Any]]] = {}
_nodedb_cache_lock = threading.Lock()
_store_pos_cache: dict[int, tuple[float, Optional[tuple[float, float]]]] = {}
_store_pos_cache_lock = threading.Lock()
_last_retention_monotonic: float = 0.0
_store_holder: Optional[MeshStore] = None

_PORT_LABELS = {
    "TEXT_MESSAGE_APP": "TEXT_MESSAGE",
    "NODEINFO_APP": "NODEINFO",
    "POSITION_APP": "POSITION",
    "TELEMETRY_APP": "TELEMETRY",
    "TRACEROUTE_APP": "TRACEROUTE",
    "MAP_REPORT_APP": "MAP_REPORT",
}

_DEVICE_METRICS = (
    ("batteryLevel", "battery_level", "%"),
    ("battery_level", "battery_level", "%"),
    ("voltage", "voltage", "V"),
    ("channelUtilization", "channel_utilization", "%"),
    ("channel_utilization", "channel_utilization", "%"),
    ("airUtilTx", "air_util_tx", "%"),
    ("air_util_tx", "air_util_tx", "%"),
    ("uptimeSeconds", "uptime_seconds", "s"),
    ("uptime_seconds", "uptime_seconds", "s"),
)

_ENV_METRICS = (
    ("temperature", "temperature", "C"),
    ("relativeHumidity", "relative_humidity", "%"),
    ("relative_humidity", "relative_humidity", "%"),
    ("barometricPressure", "barometric_pressure", "hPa"),
    ("barometric_pressure", "barometric_pressure", "hPa"),
    ("iaq", "iaq", None),
)

# Config.DeviceConfig.Role names from MessageToDict (see admin_web_ops._NODE_ROLE_LABELS).
_ROLE_NAME_TO_INT: dict[str, int] = {
    "CLIENT": 0,
    "CLIENT_MUTE": 1,
    "ROUTER": 2,
    "ROUTER_CLIENT": 3,
    "REPEATER": 4,
    "TRACKER": 5,
    "SENSOR": 6,
    "TAK": 7,
    "CLIENT_HIDDEN": 8,
    "LOST_AND_FOUND": 9,
    "TAK_TRACKER": 10,
    "ROUTER_LATE": 11,
    "CLIENT_BASE": 12,
}

# Common HardwareModel names when meshtastic is unavailable in tests.
_HW_MODEL_FALLBACK: dict[str, int] = {
    "UNSET": 0,
    "TBEAM": 4,
    "TBEAM_V0P7": 11,
    "T_DECK": 40,
    "HELTEC_V2_0": 5,
    "HELTEC_V2_1": 6,
    "HELTEC_V3": 43,
    "RAK4631": 13,
    "RAK11200": 15,
    "NANO_G1": 18,
    "STATION_G1": 25,
    "LORA_PICO": 59,
}


def reset_ingest_state_for_tests() -> None:
    """Clear process-local ingest caches and store singleton (unit tests)."""
    global _store_holder, _last_retention_monotonic
    with _local_pos_lock:
        _local_positions.clear()
    with _nodedb_cache_lock:
        _nodedb_cache.clear()
    with _store_pos_cache_lock:
        _store_pos_cache.clear()
    # K2: do not treat 0.0 as "due immediately" on the next tick.
    _last_retention_monotonic = time.monotonic()
    _store_holder = None
    reset_default_store_for_tests()


def bind_store(store: Optional[MeshStore]) -> None:
    """Bind the process store used by ingest (tests / startup)."""
    global _store_holder
    _store_holder = store


def _active_store() -> Optional[MeshStore]:
    store = _store_holder
    if store is not None and store.cfg.enabled and store.is_started:
        return store
    return None


def start_from_settings(settings: Any) -> Optional[MeshStore]:
    """Start the singleton writer when ``mesh_store_enabled``; bind for ingest."""
    global _last_retention_monotonic
    from modules.mesh_store.store import config_from_module_settings

    cfg = config_from_module_settings(settings)
    if not cfg.enabled:
        bind_store(None)
        return None
    store = get_or_create_store(cfg)
    bind_store(store if store.is_started else None)
    _last_retention_monotonic = time.monotonic()
    return store


def stop_bound_store(timeout: float = 10.0) -> None:
    """Flush and stop the bound writer (bot shutdown / exit_handler)."""
    store = _store_holder
    if store is None:
        return
    try:
        store.stop(timeout=timeout)
    except Exception:
        logger.debug("System: mesh_store stop on shutdown failed", exc_info=True)


def remember_local_position(node_id: int, lat: float, lon: float, ts: Optional[float] = None) -> None:
    """Cache a position heard via POSITION_APP (local knowledge only)."""
    nid = int(node_id)
    with _local_pos_lock:
        _local_positions[nid] = (float(lat), float(lon), float(ts if ts is not None else time.time()))
    # Keep store-pos cache coherent so we skip SQLite after a fresh POSITION.
    with _store_pos_cache_lock:
        _store_pos_cache[nid] = (time.monotonic(), (float(lat), float(lon)))


def lookup_local_position(node_id: int) -> Optional[tuple[float, float]]:
    with _local_pos_lock:
        hit = _local_positions.get(int(node_id))
    if not hit:
        return None
    return hit[0], hit[1]


def lookup_store_position(node_id: int) -> Optional[tuple[float, float]]:
    """Persisted coords from mesh_store.nodes — TTL-cached (no SQLite on every RX)."""
    nid = int(node_id)
    now = time.monotonic()
    with _store_pos_cache_lock:
        cached = _store_pos_cache.get(nid)
        if cached is not None and (now - cached[0]) < _STORE_POS_CACHE_TTL_S:
            return cached[1]
    store = _active_store()
    if store is None:
        with _store_pos_cache_lock:
            _store_pos_cache[nid] = (now, None)
        return None
    result: Optional[tuple[float, float]] = None
    try:
        conn = store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT lat, lon FROM nodes WHERE node_id=? "
                "AND lat IS NOT NULL AND lon IS NOT NULL",
                (nid,),
            ).fetchone()
            if row is not None:
                result = (float(row["lat"]), float(row["lon"]))
        finally:
            conn.close()
    except Exception:
        result = None
    with _store_pos_cache_lock:
        _store_pos_cache[nid] = (now, result)
    return result


def _nodedb_entry_from_node(node: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    user = node.get("user") if isinstance(node.get("user"), dict) else {}
    short = (user.get("shortName") or user.get("short_name") or "").strip()
    long_n = (user.get("longName") or user.get("long_name") or "").strip()
    if short:
        out["short_name"] = short
    if long_n:
        out["long_name"] = long_n
    role = parse_node_role(user.get("role"))
    if role is not None:
        out["role"] = role
    pos = node.get("position") if isinstance(node.get("position"), dict) else {}
    lat, lon, alt = _coords_from_position_dict(pos)
    if lat is not None and lon is not None:
        out["lat"] = lat
        out["lon"] = lon
        if alt is not None:
            out["alt"] = alt
    return out


def _lookup_radio_nodedb_uncached(node_id: int) -> dict[str, Any]:
    """Scan live interfaces once (prefer nodesByNum). Never mesh-map dumps."""
    out: dict[str, Any] = {}
    try:
        import modules.system as sysmod

        nid = int(node_id)
        try:
            fresh = sysmod._nodedb_fresh_position(nid, nodeInt=1, round_digits=5)
        except Exception:
            fresh = None
        if fresh:
            out["lat"] = float(fresh[0])
            out["lon"] = float(fresh[1])
            if fresh[2] is not None:
                out["alt"] = float(fresh[2])
        for iface_num in getattr(sysmod, "_enabled_interface_order", lambda _n: (1, 2))(1):
            interface = getattr(sysmod, f"interface{iface_num}", None)
            if interface is None:
                continue
            node = None
            by_num = getattr(interface, "nodesByNum", None)
            if isinstance(by_num, dict):
                node = by_num.get(nid)
            if node is None and getattr(interface, "nodes", None):
                for candidate in interface.nodes.values():
                    if candidate.get("num") == nid:
                        node = candidate
                        break
            if not isinstance(node, dict):
                continue
            bits = _nodedb_entry_from_node(node)
            for key, val in bits.items():
                out.setdefault(key, val)
            return out
    except Exception:
        logger.debug("System: mesh_store NodeDB lookup failed", exc_info=True)
    return out


def lookup_radio_nodedb(node_id: int) -> dict[str, Any]:
    """Local radio NodeDB with short TTL cache (W1)."""
    nid = int(node_id)
    now = time.monotonic()
    with _nodedb_cache_lock:
        cached = _nodedb_cache.get(nid)
        if cached is not None and (now - cached[0]) < _NODEDB_CACHE_TTL_S:
            return dict(cached[1])
    out = _lookup_radio_nodedb_uncached(nid)
    with _nodedb_cache_lock:
        _nodedb_cache[nid] = (now, dict(out))
    return out


def _packet_ts(packet: dict) -> float:
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    for key in ("rxTime", "rx_time"):
        raw = packet.get(key)
        if raw is None:
            raw = decoded.get(key) if isinstance(decoded, dict) else None
        if raw is not None:
            try:
                val = float(raw)
                if val > 1e12:  # ms
                    val /= 1000.0
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
    return time.time()


def _via_mqtt_int(packet: dict) -> int:
    """Observation flag: MQTT somewhere on the path (ViaMQTT bit), not last-hop only."""
    try:
        from modules.link_status import packet_crossed_mqtt

        return 1 if packet_crossed_mqtt(packet) else 0
    except Exception:
        return 0


def _node_via_mqtt_int(packet: dict) -> int:
    """Node-row flag: last-hop transport only (LoRa+ViaMQTT-bit → HF / 0)."""
    try:
        from modules.link_status import packet_via_mqtt_transport

        return 1 if packet_via_mqtt_transport(packet) else 0
    except Exception:
        return 0


def _port_label(portnum: Any) -> str:
    raw = str(portnum or "")
    return _PORT_LABELS.get(raw, raw.replace("_APP", "") or "UNKNOWN")


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return int(s, 10)
        except ValueError:
            return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_enum_name(value: str) -> str:
    name = value.strip().upper().replace("-", "_").replace(" ", "_")
    # Drop parenthetical suffixes from human labels ("ROUTER_CLIENT (veraltet)").
    if "(" in name:
        name = name.split("(", 1)[0].rstrip("_")
    return name


def parse_node_role(value: Any) -> Optional[int]:
    """Accept role int or MessageToDict enum name (e.g. ``ROUTER`` → 2)."""
    as_int = _as_int(value)
    if as_int is not None:
        return as_int
    if not isinstance(value, str):
        return None
    return _ROLE_NAME_TO_INT.get(_normalize_enum_name(value))


def parse_hw_model(value: Any) -> Optional[int]:
    """Accept hwModel int or HardwareModel enum name (e.g. ``TBEAM``)."""
    as_int = _as_int(value)
    if as_int is not None:
        return as_int
    if not isinstance(value, str):
        return None
    name = _normalize_enum_name(value)
    try:
        from meshtastic import mesh_pb2

        enum_cls = mesh_pb2.HardwareModel
        try:
            return int(enum_cls.Value(name))
        except ValueError:
            if hasattr(enum_cls, name):
                return int(getattr(enum_cls, name))
    except Exception:
        pass
    return _HW_MODEL_FALLBACK.get(name)


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compute_direct_rf(packet: dict, hops: Optional[int]) -> int:
    """LoRa last hop from the sender itself (0 mesh hops). Never MQTT, never TX-only."""
    if hops is None:
        return 0
    try:
        if int(hops) != 0:
            return 0
    except (TypeError, ValueError):
        return 0
    if _via_mqtt_int(packet) or _node_via_mqtt_int(packet):
        return 0
    relay = packet.get("relayNode", packet.get("relay_node"))
    if relay is not None:
        try:
            if int(relay) != 0:
                return 0
        except (TypeError, ValueError):
            return 0
    return 1


def local_bot_node_ids() -> set[int]:
    ids: set[int] = set()
    try:
        import modules.system as sm

        for i in range(1, 10):
            raw = sm.__dict__.get(f"myNodeNum{i}")
            if raw:
                ids.add(int(raw))
    except Exception:
        pass
    return ids


def _broadcast_to(to_id: Optional[int]) -> bool:
    return to_id is None or int(to_id) in (0, 0xFFFFFFFF)


def compute_directed(
    *,
    port: str,
    from_id: Optional[int],
    to_id: Optional[int],
    override: Optional[int] = None,
    bot_ids: Optional[set[int]] = None,
) -> int:
    if override is not None:
        return 1 if override else 0
    if port in ("POSITION", "TELEMETRY", "TRACEROUTE"):
        return 0
    bots = bot_ids if bot_ids is not None else local_bot_node_ids()
    if not bots:
        return 0
    fid = int(from_id) if from_id is not None else None
    tid = int(to_id) if to_id is not None else None
    if fid in bots and not _broadcast_to(tid):
        return 1
    if tid in bots:
        return 1
    return 0


def _bot_center_latlon() -> tuple[Optional[float], Optional[float]]:
    try:
        import modules.settings as st

        lat = float(getattr(st, "latitudeValue", 0) or 0)
        lon = float(getattr(st, "longitudeValue", 0) or 0)
        if lat or lon:
            return lat, lon
    except Exception:
        pass
    return None, None


def upsert_bot_node(store: MeshStore, node_id: int) -> None:
    """Touch bot last_heard; keep radio names/GPS via COALESCE (no BOT overwrite)."""
    ts = time.time()
    store.enqueue_upsert_node(
        NodeRecord(
            node_id=int(node_id),
            via_mqtt=0,
            last_heard=ts,
        )
    )


def ingest_own_tx(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    port: str,
    packet_id: Optional[int] = None,
    node_int: int = 1,
    traceroute: Optional[dict] = None,
    want_response: Optional[int] = None,
    ts: Optional[float] = None,
    directed: Optional[int] = None,
) -> bool:
    """Record a successful radio send (sendData/sendText return). ACK is not required.

    Never raises. Dedup vs later RX echo is ``packet_id`` unique on the writer.
    TX is never ``direct_rf``.
    """
    try:
        store = _active_store()
        if store is None or from_id is None:
            return False
        now = float(ts) if ts is not None else time.time()
        upsert_bot_node(store, int(from_id))
        from_lat, from_lon = _bot_center_latlon()
        hit = lookup_local_position(int(from_id))
        if hit:
            from_lat, from_lon = hit[0], hit[1]
        to_lat = to_lon = None
        dest = _as_int(to_id)
        if dest is not None and not _broadcast_to(dest):
            hit_to = lookup_local_position(dest)
            if hit_to:
                to_lat, to_lon = hit_to[0], hit_to[1]
        directed = compute_directed(
            port=port,
            from_id=int(from_id),
            to_id=dest,
            override=directed,
            bot_ids={int(from_id)} | local_bot_node_ids(),
        )
        ok = store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=int(from_id),
                to_id=dest,
                port=str(port),
                hops=None,
                via_mqtt=0,
                packet_id=_as_int(packet_id),
                want_response=want_response,
                is_reply=None,
                from_lat=from_lat,
                from_lon=from_lon,
                to_lat=to_lat,
                to_lon=to_lon,
                direct_rf=0,
                directed=directed,
            )
        )
        if port == "TRACEROUTE":
            route_json = route_back_json = None
            if isinstance(traceroute, dict):
                route_json = _json_list(traceroute.get("route"))
                route_back_json = _json_list(
                    traceroute.get("routeBack") or traceroute.get("route_back")
                )
            store.enqueue_traceroute(
                TracerouteRecord(
                    ts=now,
                    from_id=int(from_id),
                    to_id=int(dest or 0),
                    route_json=route_json,
                    route_back_json=route_back_json,
                    packet_id=_as_int(packet_id),
                    request_id=0,
                )
            )
        _ = node_int
        return ok
    except Exception:
        logger.debug("System: mesh_store TX ingest failed", exc_info=True)
        return False


def record_ack_outcome(
    packet_id: Any, *, ok: bool, pki: bool = False, ts: Optional[float] = None
) -> bool:
    """Mesh-ACK/NAK for an own send → ack_state on the TX observation.

    Never raises (called from the onResponse callback path).
    """
    try:
        store = _active_store()
        pid = _as_int(packet_id)
        if store is None or pid is None:
            return False
        state = "delivered" if ok else ("pki" if pki else "failed")
        return store.enqueue_ack(
            AckRecord(packet_id=pid, state=state, ts=float(ts) if ts else time.time())
        )
    except Exception:
        logger.debug("System: mesh_store ack ingest failed", exc_info=True)
        return False


def _hops_from_packet(packet: dict, hop_count: Optional[int] = None) -> Optional[int]:
    if hop_count is not None:
        try:
            return int(hop_count)
        except (TypeError, ValueError):
            pass
    hops_away = packet.get("hopsAway", packet.get("hops_away"))
    hop_start = packet.get("hopStart", packet.get("hop_start"))
    hop_limit = packet.get("hopLimit", packet.get("hop_limit"))
    try:
        from modules.system import mesh_hops_consumed

        ha = int(hops_away or 0)
        hs = int(hop_start) if hop_start is not None else 0
        hl = int(hop_limit) if hop_limit is not None else 0
        return int(mesh_hops_consumed(ha, hs, hl))
    except Exception:
        try:
            return int(hops_away) if hops_away is not None else None
        except (TypeError, ValueError):
            return None


def _coords_from_position_dict(position: dict) -> tuple[Optional[float], Optional[float], Optional[float]]:
    lat = _as_float(position.get("latitude"))
    lon = _as_float(position.get("longitude"))
    if lat is None:
        lat_i = position.get("latitudeI", position.get("latitude_i"))
        if lat_i is not None:
            try:
                lat = int(lat_i) / 1e7
            except (TypeError, ValueError):
                lat = None
    if lon is None:
        lon_i = position.get("longitudeI", position.get("longitude_i"))
        if lon_i is not None:
            try:
                lon = int(lon_i) / 1e7
            except (TypeError, ValueError):
                lon = None
    alt = _as_float(position.get("altitude"))
    if lat is not None and (lat < -90 or lat > 90):
        lat = None
    if lon is not None and (lon < -180 or lon > 180):
        lon = None
    return lat, lon, alt


def _observation_geo(from_id: int) -> tuple[Optional[float], Optional[float]]:
    """Attach lat/lon from local knowledge only (never mesh-map dumps).

    Order: process POSITION_APP cache → mesh_store.nodes → live radio NodeDB.
    """
    hit = lookup_local_position(from_id)
    if hit:
        return hit[0], hit[1]
    hit = lookup_store_position(from_id)
    if hit:
        remember_local_position(from_id, hit[0], hit[1])
        return hit[0], hit[1]
    ndb = lookup_radio_nodedb(from_id)
    lat, lon = ndb.get("lat"), ndb.get("lon")
    if lat is not None and lon is not None:
        remember_local_position(from_id, float(lat), float(lon))
        return float(lat), float(lon)
    return None, None


def _touch_node_heard(
    store: MeshStore,
    packet: dict,
    *,
    via: int,
    hops: Optional[int] = None,
    short_name: Optional[str] = None,
    long_name: Optional[str] = None,
    role: Optional[int] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    alt: Optional[float] = None,
    position_src: Optional[str] = None,
) -> None:
    """Update nodes row on ingest; NodeDB only when shortname/coords still missing (W1)."""
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return
    ts = _packet_ts(packet)
    need_ndb = not short_name or not long_name or role is None or lat is None or lon is None
    if need_ndb:
        # Prefer in-process position before NodeDB/SQLite.
        if lat is None or lon is None:
            hit = lookup_local_position(from_id)
            if hit:
                lat, lon = hit[0], hit[1]
                if position_src is None:
                    position_src = "cache"
        still_need = not short_name or not long_name or role is None or lat is None or lon is None
        if still_need:
            ndb = lookup_radio_nodedb(from_id)
            if not short_name:
                short_name = ndb.get("short_name")
            if not long_name:
                long_name = ndb.get("long_name")
            if role is None:
                role = ndb.get("role")
            if lat is None or lon is None:
                nlat, nlon = ndb.get("lat"), ndb.get("lon")
                if nlat is not None and nlon is not None:
                    lat, lon = float(nlat), float(nlon)
                    if alt is None and ndb.get("alt") is not None:
                        alt = float(ndb["alt"])
                    if position_src is None:
                        position_src = "nodedb"
                    remember_local_position(from_id, lat, lon, ts)
    store.enqueue_upsert_node(
        NodeRecord(
            node_id=from_id,
            short_name=short_name,
            long_name=long_name,
            role=role,
            lat=lat,
            lon=lon,
            alt=alt,
            position_src=position_src,
            position_ts=ts if lat is not None and lon is not None else None,
            hops_away=hops,
            via_mqtt=via,
            last_heard=ts,
        )
    )


def _enqueue_observation(
    store: MeshStore,
    packet: dict,
    *,
    port: str,
    hop_count: Optional[int] = None,
    from_lat: Optional[float] = None,
    from_lon: Optional[float] = None,
    directed: Optional[int] = None,
) -> bool:
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    if from_lat is None and from_lon is None:
        from_lat, from_lon = _observation_geo(from_id)
    to_id = _as_int(packet.get("to"))
    to_lat = to_lon = None
    if to_id is not None and to_id not in (0, 0xFFFFFFFF):
        to_lat, to_lon = _observation_geo(to_id)
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    want = decoded.get("wantResponse", decoded.get("want_response"))
    reply = decoded.get("replyId", decoded.get("reply_id"))
    hops = _hops_from_packet(packet, hop_count)
    return store.enqueue_observation(
        ObservationRecord(
            ts=_packet_ts(packet),
            from_id=from_id,
            to_id=to_id,
            port=port,
            hops=hops,
            via_mqtt=_via_mqtt_int(packet),
            last_hop_mqtt=_node_via_mqtt_int(packet),
            packet_id=_as_int(packet.get("id")),
            want_response=1 if want else (0 if want is not None else None),
            is_reply=1 if reply else (0 if reply is not None else None),
            from_lat=from_lat,
            from_lon=from_lon,
            to_lat=to_lat,
            to_lon=to_lon,
            direct_rf=compute_direct_rf(packet, hops),
            directed=compute_directed(
                port=port, from_id=from_id, to_id=to_id, override=directed
            ),
        )
    )


def _user_dict_from_packet(packet: dict) -> dict:
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    user = decoded.get("user")
    if isinstance(user, dict):
        return user
    # Rare: library may attach user at packet top-level after expand.
    user = packet.get("user")
    return user if isinstance(user, dict) else {}


def ingest_nodeinfo(packet: dict) -> bool:
    store = _active_store()
    if store is None:
        return False
    user = _user_dict_from_packet(packet)
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    role_i = parse_node_role(user.get("role"))
    hw_i = parse_hw_model(user.get("hwModel", user.get("hw_model")))
    via_node = _node_via_mqtt_int(packet)
    hops = _hops_from_packet(packet)
    short = user.get("shortName") or user.get("short_name")
    long_n = user.get("longName") or user.get("long_name")
    # Fill lat from cache/store/NodeDB so NODEINFO-only RF nodes appear on the map.
    lat, lon = _observation_geo(from_id)
    store.enqueue_upsert_node(
        NodeRecord(
            node_id=from_id,
            short_name=short,
            long_name=long_n,
            role=role_i,
            hw_model=hw_i,
            lat=lat,
            lon=lon,
            position_src="nodedb" if lat is not None else None,
            position_ts=_packet_ts(packet) if lat is not None else None,
            hops_away=hops,
            via_mqtt=via_node,
            last_heard=_packet_ts(packet),
            public_key=user.get("publicKey") or user.get("public_key"),
        )
    )
    return _enqueue_observation(
        store, packet, port="NODEINFO", hop_count=hops, from_lat=lat, from_lon=lon
    )


def _map_report_dict(packet: dict) -> dict:
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    for key in ("mapreport", "mapReport", "map_report"):
        mr = decoded.get(key)
        if isinstance(mr, dict):
            return mr
    return {}


def ingest_map_report(packet: dict) -> bool:
    """MAP_REPORT_APP (meist via MQTT): Name/Rolle/Position als Kartenquelle.

    Coarse position (positionPrecision), stored with position_src='map_report'.
    A locally heard POSITION_APP fix later overwrites it (same upsert path).
    """
    store = _active_store()
    if store is None:
        return False
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    mr = _map_report_dict(packet)
    lat, lon, alt = _coords_from_position_dict(mr)
    ts = _packet_ts(packet)
    via_node = _node_via_mqtt_int(packet)
    role_i = parse_node_role(mr.get("role"))
    hw_i = parse_hw_model(mr.get("hwModel", mr.get("hw_model")))
    short = mr.get("shortName") or mr.get("short_name")
    long_n = mr.get("longName") or mr.get("long_name")
    store.enqueue_upsert_node(
        NodeRecord(
            node_id=from_id,
            short_name=short,
            long_name=long_n,
            role=role_i,
            hw_model=hw_i,
            lat=lat,
            lon=lon,
            alt=alt,
            position_src="map_report" if lat is not None and lon is not None else None,
            position_ts=ts if lat is not None and lon is not None else None,
            via_mqtt=via_node,
            last_heard=ts,
        )
    )
    if lat is None or lon is None:
        lat, lon = _observation_geo(from_id)
    return _enqueue_observation(
        store, packet, port="MAP_REPORT", from_lat=lat, from_lon=lon
    )


def ingest_position(packet: dict) -> bool:
    store = _active_store()
    if store is None:
        return False
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    position = decoded.get("position") if isinstance(decoded.get("position"), dict) else {}
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    lat, lon, alt = _coords_from_position_dict(position)
    ts = _packet_ts(packet)
    via_node = _node_via_mqtt_int(packet)
    hops = _hops_from_packet(packet)
    short = long_n = None
    role_i = None
    # NodeDB only when we still need identity bits (W1).
    ndb = lookup_radio_nodedb(from_id)
    short = ndb.get("short_name")
    long_n = ndb.get("long_name")
    role_i = ndb.get("role")
    if lat is not None and lon is not None:
        remember_local_position(from_id, lat, lon, ts)
        store.enqueue_upsert_node(
            NodeRecord(
                node_id=from_id,
                short_name=short,
                long_name=long_n,
                role=role_i,
                lat=lat,
                lon=lon,
                alt=alt,
                position_src="position_app",
                position_ts=ts,
                hops_away=hops,
                via_mqtt=via_node,
                last_heard=ts,
            )
        )
    else:
        # No coords in packet — try NodeDB before leaving geo empty.
        _touch_node_heard(store, packet, via=via_node, hops=hops)
        lat, lon = _observation_geo(from_id)
    return _enqueue_observation(
        store,
        packet,
        port="POSITION",
        hop_count=hops,
        from_lat=lat,
        from_lon=lon,
    )


def ingest_text(
    packet: dict, *, hop_count: Optional[int] = None, directed: Optional[int] = None
) -> bool:
    store = _active_store()
    if store is None:
        return False
    via_node = _node_via_mqtt_int(packet)
    hops = _hops_from_packet(packet, hop_count)
    # Last-hop for node color; NodeDB only on cache miss inside touch (W1/W2).
    _touch_node_heard(store, packet, via=via_node, hops=hops)
    # Message body is intentionally not stored (schema has no text column).
    return _enqueue_observation(
        store, packet, port="TEXT_MESSAGE", hop_count=hop_count, directed=directed
    )


def ingest_telemetry(packet: dict) -> bool:
    store = _active_store()
    if store is None:
        return False
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    telemetry = decoded.get("telemetry") if isinstance(decoded.get("telemetry"), dict) else {}
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    ts = _packet_ts(packet)
    enqueued = False
    device = telemetry.get("deviceMetrics") or telemetry.get("device_metrics")
    if isinstance(device, dict):
        seen: set[str] = set()
        for src_key, metric, unit in _DEVICE_METRICS:
            if metric in seen:
                continue
            if src_key not in device or device[src_key] is None:
                continue
            val = _as_float(device[src_key])
            if val is None:
                continue
            seen.add(metric)
            if store.enqueue_telemetry(
                TelemetryRecord(ts=ts, node_id=from_id, metric=metric, value=val, unit=unit)
            ):
                enqueued = True
    env = telemetry.get("environmentMetrics") or telemetry.get("environment_metrics")
    if isinstance(env, dict):
        seen_env: set[str] = set()
        for src_key, metric, unit in _ENV_METRICS:
            if metric in seen_env:
                continue
            if src_key not in env or env[src_key] is None:
                continue
            val = _as_float(env[src_key])
            if val is None:
                continue
            seen_env.add(metric)
            if store.enqueue_telemetry(
                TelemetryRecord(ts=ts, node_id=from_id, metric=metric, value=val, unit=unit)
            ):
                enqueued = True
    # localStats is own-radio counters — not node telemetry for Lagebild/monitoring.
    via_node = _node_via_mqtt_int(packet)
    hops = _hops_from_packet(packet)
    _touch_node_heard(store, packet, via=via_node, hops=hops)
    obs = _enqueue_observation(store, packet, port="TELEMETRY")
    return enqueued or obs


def _json_list(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        try:
            return json.dumps(list(value), separators=(",", ":"))
        except (TypeError, ValueError):
            return None
    return None


def _traceroute_dict(packet: dict) -> Optional[dict]:
    """Prefer library-decoded ``decoded.traceroute``; optionally ParseFromString.

    Avoids importing ``modules.trace`` (protobuf-heavy) on the hot path when the
    meshtastic handler already attached a traceroute map.
    """
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    pre = decoded.get("traceroute")
    if isinstance(pre, dict):
        return {k: v for k, v in pre.items() if k != "raw"}
    payload = decoded.get("payload")
    if payload is None:
        return None
    try:
        if isinstance(payload, str):
            import base64

            payload = base64.b64decode(payload.strip(), validate=True)
        if not isinstance(payload, (bytes, bytearray, memoryview)) or not payload:
            return None
        from google.protobuf.json_format import MessageToDict
        from meshtastic import mesh_pb2

        route_discovery = mesh_pb2.RouteDiscovery()
        route_discovery.ParseFromString(bytes(payload))
        return MessageToDict(route_discovery)
    except Exception:
        return None


def ingest_traceroute(packet: dict) -> bool:
    store = _active_store()
    if store is None:
        return False
    from_id = _as_int(packet.get("from"))
    to_id = _as_int(packet.get("to"))
    if from_id is None:
        return False
    if to_id is None:
        to_id = 0
    route_json = route_back_json = snr_t_json = snr_b_json = None
    as_dict = _traceroute_dict(packet)
    if as_dict:
        route_json = _json_list(as_dict.get("route"))
        route_back_json = _json_list(
            as_dict.get("routeBack") or as_dict.get("route_back")
        )
        snr_t_json = _json_list(
            as_dict.get("snrTowards") or as_dict.get("snr_towards")
        )
        snr_b_json = _json_list(as_dict.get("snrBack") or as_dict.get("snr_back"))
    ts = _packet_ts(packet)
    via_node = _node_via_mqtt_int(packet)
    hops = _hops_from_packet(packet)
    _touch_node_heard(store, packet, via=via_node, hops=hops)
    # Observation first so the writer can link traceroute.obs_id → lastrowid
    # (production order; enqueueing traceroute before observation left obs_id NULL).
    ok = _enqueue_observation(store, packet, port="TRACEROUTE")
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    store.enqueue_traceroute(
        TracerouteRecord(
            ts=ts,
            from_id=from_id,
            to_id=to_id,
            route_json=route_json,
            route_back_json=route_back_json,
            snr_towards_json=snr_t_json,
            snr_back_json=snr_b_json,
            packet_id=_as_int(packet.get("id")),
            # 0 = Anfrage; gesetzt = Antwort auf die Anfrage mit dieser Paket-ID
            request_id=_as_int(decoded.get("requestId", decoded.get("request_id"))) or 0,
        )
    )
    return ok


def try_ingest_after_dedup(
    packet: dict, *, hop_count: Optional[int] = None, directed: Optional[int] = None
) -> bool:
    """Ingest one RX packet after unwrap+dedup. Never raises into onReceive."""
    try:
        if _active_store() is None:
            return False
        if not isinstance(packet, dict):
            return False
        decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
        portnum = decoded.get("portnum", "")
        # MessageToDict uses names; tolerate raw PortNum ints from alternate paths.
        if isinstance(portnum, int):
            _PORT_INT = {
                1: "TEXT_MESSAGE_APP",
                3: "POSITION_APP",
                4: "NODEINFO_APP",
                70: "TRACEROUTE_APP",
                67: "TELEMETRY_APP",
                73: "MAP_REPORT_APP",
            }
            portnum = _PORT_INT.get(portnum, str(portnum))
        else:
            portnum = str(portnum or "")
        if portnum == "NODEINFO_APP":
            return ingest_nodeinfo(packet)
        if portnum == "TEXT_MESSAGE_APP":
            return ingest_text(packet, hop_count=hop_count, directed=directed)
        if portnum == "POSITION_APP":
            return ingest_position(packet)
        if portnum == "TELEMETRY_APP":
            return ingest_telemetry(packet)
        if portnum == "TRACEROUTE_APP":
            return ingest_traceroute(packet)
        if portnum == "MAP_REPORT_APP":
            return ingest_map_report(packet)
        return False
    except Exception:
        logger.debug("System: mesh_store ingest failed", exc_info=True)
        return False


def retention_interval_seconds(settings: Any = None) -> int:
    if settings is None:
        try:
            import modules.settings as settings_mod

            settings = settings_mod
        except Exception:
            return 3600
    raw = getattr(settings, "mesh_store_retention_interval_seconds", 3600)
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = 3600
    return max(60, min(val, 86400 * 7))


def retention_tick(settings: Any = None, *, force: bool = False, now: Optional[float] = None) -> bool:
    """Enqueue retention when due. Called from the persistence loop (N4)."""
    global _last_retention_monotonic
    store = _active_store()
    if store is None:
        return False
    mono = float(now if now is not None else time.monotonic())
    interval = retention_interval_seconds(settings)
    if not force and _last_retention_monotonic and (mono - _last_retention_monotonic) < interval:
        return False
    ok = store.enqueue_retention()
    if ok:
        _last_retention_monotonic = mono
    return ok


async def mesh_store_retention_loop(settings: Any = None) -> None:
    """Periodic retention when mesh_store is enabled (mirrors dataPersistenceLoop)."""
    import asyncio

    interval = retention_interval_seconds(settings)
    logger.debug("System: mesh_store retention loop started interval=%ss", interval)
    while True:
        await asyncio.sleep(float(interval))
        try:
            retention_tick(settings, force=True)
        except Exception:
            logger.debug("System: mesh_store retention tick failed", exc_info=True)
