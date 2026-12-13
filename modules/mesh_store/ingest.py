# RX ingest into mesh_store: observations, nodes, traceroute, telemetry.
# Fail-soft on the hot path — never block the asyncio loop (enqueue only).
from __future__ import annotations

import json
import threading
import time
from typing import Any, Optional

from modules.log import logger
from modules.mesh_store.store import (
    MeshStore,
    NodeRecord,
    ObservationRecord,
    TelemetryRecord,
    TracerouteRecord,
    get_or_create_store,
    reset_default_store_for_tests,
)

# Locally heard positions only (POSITION_APP). Never filled from mesh map / nodes.json.
_local_positions: dict[int, tuple[float, float, float]] = {}
_local_pos_lock = threading.Lock()
_last_retention_monotonic: float = 0.0
_store_holder: Optional[MeshStore] = None

_PORT_LABELS = {
    "TEXT_MESSAGE_APP": "TEXT_MESSAGE",
    "NODEINFO_APP": "NODEINFO",
    "POSITION_APP": "POSITION",
    "TELEMETRY_APP": "TELEMETRY",
    "TRACEROUTE_APP": "TRACEROUTE",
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


def reset_ingest_state_for_tests() -> None:
    """Clear process-local ingest caches and store singleton (unit tests)."""
    global _store_holder, _last_retention_monotonic
    with _local_pos_lock:
        _local_positions.clear()
    _last_retention_monotonic = 0.0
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
    from modules.mesh_store.store import config_from_module_settings

    cfg = config_from_module_settings(settings)
    if not cfg.enabled:
        bind_store(None)
        return None
    store = get_or_create_store(cfg)
    bind_store(store if store.is_started else None)
    return store


def remember_local_position(node_id: int, lat: float, lon: float, ts: Optional[float] = None) -> None:
    """Cache a position heard via POSITION_APP (local knowledge only)."""
    with _local_pos_lock:
        _local_positions[int(node_id)] = (float(lat), float(lon), float(ts if ts is not None else time.time()))


def lookup_local_position(node_id: int) -> Optional[tuple[float, float]]:
    with _local_pos_lock:
        hit = _local_positions.get(int(node_id))
    if not hit:
        return None
    return hit[0], hit[1]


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
    """Lagebild: MQTT somewhere on the path (MeshPacket ViaMQTT), not last-hop only."""
    try:
        from modules.link_status import packet_crossed_mqtt

        return 1 if packet_crossed_mqtt(packet) else 0
    except Exception:
        return 0


def _port_label(portnum: Any) -> str:
    raw = str(portnum or "")
    return _PORT_LABELS.get(raw, raw.replace("_APP", "") or "UNKNOWN")


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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
    """Attach lat/lon only from locally heard positions; else None (packet still counted)."""
    hit = lookup_local_position(from_id)
    if not hit:
        return None, None
    return hit[0], hit[1]


def _enqueue_observation(
    store: MeshStore,
    packet: dict,
    *,
    port: str,
    hop_count: Optional[int] = None,
    from_lat: Optional[float] = None,
    from_lon: Optional[float] = None,
) -> bool:
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    if from_lat is None and from_lon is None:
        from_lat, from_lon = _observation_geo(from_id)
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    want = decoded.get("wantResponse", decoded.get("want_response"))
    reply = decoded.get("replyId", decoded.get("reply_id"))
    return store.enqueue_observation(
        ObservationRecord(
            ts=_packet_ts(packet),
            from_id=from_id,
            to_id=_as_int(packet.get("to")),
            port=port,
            hops=_hops_from_packet(packet, hop_count),
            via_mqtt=_via_mqtt_int(packet),
            packet_id=_as_int(packet.get("id")),
            want_response=1 if want else (0 if want is not None else None),
            is_reply=1 if reply else (0 if reply is not None else None),
            from_lat=from_lat,
            from_lon=from_lon,
        )
    )


def ingest_nodeinfo(packet: dict) -> bool:
    store = _active_store()
    if store is None:
        return False
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    user = decoded.get("user") if isinstance(decoded.get("user"), dict) else {}
    from_id = _as_int(packet.get("from"))
    if from_id is None:
        return False
    role = user.get("role")
    role_i = _as_int(role)
    hw = user.get("hwModel", user.get("hw_model"))
    hw_i = _as_int(hw)
    ts = _packet_ts(packet)
    via = _via_mqtt_int(packet)
    hops = _hops_from_packet(packet)
    store.enqueue_upsert_node(
        NodeRecord(
            node_id=from_id,
            short_name=user.get("shortName") or user.get("short_name"),
            long_name=user.get("longName") or user.get("long_name"),
            role=role_i,
            hw_model=hw_i,
            hops_away=hops,
            via_mqtt=via,
            last_heard=ts,
            public_key=user.get("publicKey") or user.get("public_key"),
        )
    )
    return _enqueue_observation(store, packet, port="NODEINFO", hop_count=hops)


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
    via = _via_mqtt_int(packet)
    hops = _hops_from_packet(packet)
    if lat is not None and lon is not None:
        remember_local_position(from_id, lat, lon, ts)
        store.enqueue_upsert_node(
            NodeRecord(
                node_id=from_id,
                lat=lat,
                lon=lon,
                alt=alt,
                position_src="position_app",
                position_ts=ts,
                hops_away=hops,
                via_mqtt=via,
                last_heard=ts,
            )
        )
    else:
        # Heard without usable coords — still touch last_heard / hops, no fake geo.
        store.enqueue_upsert_node(
            NodeRecord(
                node_id=from_id,
                hops_away=hops,
                via_mqtt=via,
                last_heard=ts,
            )
        )
    return _enqueue_observation(
        store,
        packet,
        port="POSITION",
        hop_count=hops,
        from_lat=lat,
        from_lon=lon,
    )


def ingest_text(packet: dict, *, hop_count: Optional[int] = None) -> bool:
    store = _active_store()
    if store is None:
        return False
    # Message body is intentionally not stored (schema has no text column).
    return _enqueue_observation(
        store, packet, port="TEXT_MESSAGE", hop_count=hop_count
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
    store.enqueue_traceroute(
        TracerouteRecord(
            ts=ts,
            from_id=from_id,
            to_id=to_id,
            route_json=route_json,
            route_back_json=route_back_json,
            snr_towards_json=snr_t_json,
            snr_back_json=snr_b_json,
        )
    )
    return _enqueue_observation(store, packet, port="TRACEROUTE")


def try_ingest_after_dedup(packet: dict, *, hop_count: Optional[int] = None) -> bool:
    """Ingest one RX packet after unwrap+dedup. Never raises into onReceive."""
    try:
        if _active_store() is None:
            return False
        if not isinstance(packet, dict):
            return False
        decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
        portnum = decoded.get("portnum", "")
        if portnum == "NODEINFO_APP":
            return ingest_nodeinfo(packet)
        if portnum == "TEXT_MESSAGE_APP":
            return ingest_text(packet, hop_count=hop_count)
        if portnum == "POSITION_APP":
            return ingest_position(packet)
        if portnum == "TELEMETRY_APP":
            return ingest_telemetry(packet)
        if portnum == "TRACEROUTE_APP":
            return ingest_traceroute(packet)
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
