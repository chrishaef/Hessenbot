# Live link status for the admin overview: Meshtastic interface (hardware / meshtasticd)
# and MQTT data flow. Uses in-memory runtime state only (no shelling out, no secrets).
#
# Signals:
#   hardware  -> interfaceN object, iface.isConnected (threading.Event), retry_intN flag,
#                last packet timestamp per interface (record_rx from mesh_bot.onReceive)
#   MQTT      -> localNode.moduleConfig.mqtt.enabled (node-side flag, no broker credentials)
#                + last packet that arrived via MQTT transport (transport_mechanism / viaMqtt)

from __future__ import annotations

import logging
import threading
import time
from html import escape as html_escape
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

MQTT_FLOW_WINDOW_SEC = 600
NODE_TRANSPORT_MAX = 4000
RATE_BUCKET_SEC = 300
RATE_BUCKET_COUNT = 12
RATE_WINDOW_SEC = RATE_BUCKET_SEC * RATE_BUCKET_COUNT
RATE_MIN_OBSERVED_SEC = RATE_BUCKET_SEC

_lock = threading.Lock()
_started_ts = time.time()
_last_rx: Dict[int, float] = {}
_last_mqtt_rx: Dict[int, float] = {}
_mqtt_rx_count = 0
_lora_rx_count = 0
_mqtt_tx_count = 0
_lora_tx_count = 0
# LocalStats baselines per interface (cumulative since radio/meshtasticd boot).
_last_lora_tx_total: Dict[int, int] = {}
_last_lora_rx_total: Dict[int, int] = {}
_last_lora_uptime: Dict[int, int] = {}
# Completed LocalStats observations per iface (building until >= 2).
_lora_stats_samples: Dict[int, int] = {}
# Last time observe_local_stats accepted a baseline/delta (not identical cache).
_last_lora_observe_ts: Dict[int, float] = {}
# Active LocalStats API poll (own node, no LoRa).
_last_local_stats_request_ts: Dict[int, float] = {}
_pending_local_stats_request: Dict[int, float] = {}
_last_local_stats_fail_log_ts: Dict[int, float] = {}
LOCAL_STATS_REPLY_TIMEOUT_SEC = 45.0
LOCAL_STATS_FAIL_LOG_SEC = 600.0
# bucket key ("lora_in" | "lora_out" | "mqtt_in" | "mqtt_out") -> {bucket id: count}
_rate_buckets: Dict[str, Dict[int, int]] = {
    "lora_in": {},
    "lora_out": {},
    "mqtt_in": {},
    "mqtt_out": {},
}
# (interface index, node num) -> (last packet arrived via MQTT, timestamp)
_node_transport: Dict[Tuple[int, int], Tuple[bool, float]] = {}

_INTERFACE_TYPE_LABELS = {
    "serial": "Serial (USB)",
    "tcp": "TCP (meshtasticd)",
    "ble": "Bluetooth (BLE)",
}


def packet_transport_mechanism(packet: Any) -> str:
    """Raw transport_mechanism string from a MeshPacket dict (may be empty)."""
    if not isinstance(packet, dict):
        return ""
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    return str(
        packet.get("transport_mechanism")
        or packet.get("transportMechanism")
        or decoded.get("transport_mechanism")
        or decoded.get("transportMechanism")
        or ""
    )


def packet_crossed_mqtt(packet: Any) -> bool:
    """True when MeshPacket.via_mqtt is set — MQTT somewhere on the path.

    Meshtastic: ViaMQTT travels in the unencrypted LoRa header, so a packet can
    arrive over Funk (TRANSPORT_LORA) while still having via_mqtt=true after an
    earlier MQTT bridge hop. Distinct from ``packet_via_mqtt_transport`` (last hop).
    """
    if not isinstance(packet, dict):
        return False
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    return bool(
        packet.get("viaMqtt")
        or packet.get("via_mqtt")
        or decoded.get("viaMqtt")
        or decoded.get("via_mqtt")
    )


def packet_via_mqtt_transport(packet: Any) -> bool:
    """True when the packet's *last* hop into this node was MQTT/Gateway (UDP).

    Prefer ``transport_mechanism`` (TRANSPORT_MQTT / UDP). Only fall back to
    via_mqtt when transport is unknown/internal — a LoRa RX with via_mqtt=true
    is still Funk last hop. Matches ``system.is_tunneled_mesh_packet``.
    """
    if not isinstance(packet, dict):
        return False
    tm = packet_transport_mechanism(packet).lower()
    if "mqtt" in tm or "udp" in tm:
        return True
    if not tm or tm in ("unknown", "internal", "transport_internal", "0"):
        return packet_crossed_mqtt(packet)
    return False


def packet_rx_via(packet: Any) -> str:
    """Stable last-hop RX path for logs/UI: ``mqtt`` or ``radio`` (Funk / LoRa)."""
    return "mqtt" if packet_via_mqtt_transport(packet) else "radio"


def rx_via_log_token(packet: Any) -> str:
    """Suffix for meshbot/messages.log lines, e.g. `` Via:MQTT`` / `` Via:Funk``.

    Last hop only. When Funk arrived but ViaMQTT was set along the path, append
    ``+MQTT`` so Statistik/Admin can still see the bridge (`` Via:Funk+MQTT``).
    """
    if packet_rx_via(packet) == "mqtt":
        return " Via:MQTT"
    if packet_crossed_mqtt(packet):
        return " Via:Funk+MQTT"
    return " Via:Funk"


def _bump_rate_bucket(bucket_key: str, ts: float, count: int = 1) -> None:
    """Add ``count`` to one rate bucket. Caller holds _lock."""
    n = int(count)
    if n <= 0:
        return
    buckets = _rate_buckets[bucket_key]
    bid = int(ts // RATE_BUCKET_SEC)
    buckets[bid] = buckets.get(bid, 0) + n
    _prune_buckets(buckets, bid)


def record_rx(packet: Any, iface_idx: Optional[int], now: Optional[float] = None) -> None:
    """Track last RX and count MQTT-In for *all* last-hop MQTT/UDP deliveries.

    Counts every mesh packet meshtasticd delivers (any portnum / encrypted /
    undecoded) when the last hop is MQTT or UDP. No portnum/channel filter.
    Called from ``onReceive`` *before* packet_dedup so duplicates from other
    transports still register once per MQTT delivery.

    LoRa In/Out come from LocalStats deltas (``observe_local_stats``), not from
    per-packet classification here. There is no bot-side paho MQTT client —
    MQTT arrives only as MeshPackets via the meshtastic interface.
    """
    global _mqtt_rx_count
    if not isinstance(packet, dict):
        return
    ts = time.time() if now is None else now
    idx = int(iface_idx) if iface_idx else 0
    mqtt = packet_via_mqtt_transport(packet)
    try:
        from_num = int(packet.get("from") or 0)
    except (TypeError, ValueError):
        from_num = 0
    with _lock:
        if from_num > 0:
            _node_transport[(idx, from_num)] = (mqtt, ts)
            if len(_node_transport) > NODE_TRANSPORT_MAX:
                oldest = sorted(_node_transport.items(), key=lambda kv: kv[1][1])
                for key, _ in oldest[: len(_node_transport) - NODE_TRANSPORT_MAX]:
                    _node_transport.pop(key, None)
        _last_rx[idx] = ts
        if mqtt:
            _last_mqtt_rx[idx] = ts
            _mqtt_rx_count += 1
            _bump_rate_bucket("mqtt_in", ts, 1)


def record_tx(kind: str, now: Optional[float] = None, *, count: int = 1) -> None:
    """Count outbound packet(s) for kind ``mqtt`` (bot publish path).

    ``lora`` is accepted for tests/compat but LoRa Out in production comes from
    LocalStats.numPacketsTx via ``observe_local_stats``.
    """
    global _mqtt_tx_count, _lora_tx_count
    key = str(kind or "").lower()
    if key not in ("lora", "mqtt"):
        return
    n = int(count)
    if n <= 0:
        return
    ts = time.time() if now is None else now
    with _lock:
        if key == "mqtt":
            _mqtt_tx_count += n
            _bump_rate_bucket("mqtt_out", ts, n)
        else:
            _lora_tx_count += n
            _bump_rate_bucket("lora_out", ts, n)


def _stats_int(stats: Dict[str, Any], *keys: str) -> Optional[int]:
    for key in keys:
        if key not in stats or stats[key] is None:
            continue
        try:
            return int(stats[key])
        except (TypeError, ValueError):
            continue
    return None


def _local_stats_tx_total(stats: Any) -> Optional[int]:
    """Extract cumulative RF TX count from a LocalStats dict (camelCase or snake_case)."""
    if not isinstance(stats, dict):
        return None
    return _stats_int(stats, "numPacketsTx", "num_packets_tx")


def _local_stats_rx_total(stats: Any) -> Optional[int]:
    if not isinstance(stats, dict):
        return None
    return _stats_int(stats, "numPacketsRx", "num_packets_rx")


def _local_stats_uptime(stats: Any) -> Optional[int]:
    if not isinstance(stats, dict):
        return None
    return _stats_int(stats, "uptimeSeconds", "uptime_seconds")


def _is_placeholder_local_stats(tx: Optional[int], rx: Optional[int], uptime: Optional[int]) -> bool:
    """True for initialize_telemetryData zeros (no uptime) — must not become a baseline."""
    return uptime is None and (tx or 0) == 0 and (rx or 0) == 0


def observe_lora_tx_total(
    iface_idx: Optional[int],
    total: Any,
    now: Optional[float] = None,
) -> int:
    """Compat: feed LoRa Out from a bare numPacketsTx value via ``observe_local_stats``."""
    try:
        value = int(total)
    except (TypeError, ValueError):
        return 0
    if value < 0:
        return 0
    return observe_local_stats(iface_idx, {"numPacketsTx": value}, now=now)


def observe_local_stats(
    iface_idx: Optional[int],
    stats: Any,
    now: Optional[float] = None,
) -> int:
    """Apply LocalStats (TELEMETRY_APP / poll) to LoRa In/Out rate buckets.

    Rate source: deltas of ``numPacketsRx`` / ``numPacketsTx`` between real samples.
    First sighting baselines only. Counter drop or ``uptimeSeconds`` drop → radio /
    meshtasticd restart → new baseline. Placeholder ``numPackets*: 0`` without uptime
    (from ``initialize_telemetryData``) is ignored so the first lifetime total is not
    mistaken for a burst (the #110 Out≈116 000/h bug). Identical re-observations of the
    same cached totals (watchdog/dashboard) do not increment the sample count (#111).

    Returns counted Out delta (Tx); In deltas are applied the same way.
    """
    global _lora_tx_count, _lora_rx_count
    if not isinstance(stats, dict):
        return 0
    tx = _local_stats_tx_total(stats)
    rx = _local_stats_rx_total(stats)
    uptime = _local_stats_uptime(stats)
    if tx is None and rx is None:
        return 0
    idx = int(iface_idx) if iface_idx else 0
    ts = time.time() if now is None else now
    with _lock:
        prev_tx = _last_lora_tx_total.get(idx)
        prev_rx = _last_lora_rx_total.get(idx)
        prev_up = _last_lora_uptime.get(idx)
        baselined = prev_tx is not None or prev_rx is not None

        if not baselined:
            if _is_placeholder_local_stats(tx, rx, uptime):
                return 0
            if tx is not None:
                _last_lora_tx_total[idx] = tx
            if rx is not None:
                _last_lora_rx_total[idx] = rx
            if uptime is not None:
                _last_lora_uptime[idx] = uptime
            _lora_stats_samples[idx] = 1
            _last_lora_observe_ts[idx] = ts
            _pending_local_stats_request.pop(idx, None)
            logger.debug(
                "link_status: LocalStats baseline iface=%s tx=%s rx=%s uptime=%s",
                idx,
                tx,
                rx,
                uptime,
            )
            return 0

        # Watchdog/dashboard re-poll the same cached LocalStats every ~20s. Identical
        # totals must not count as a new sample (that flipped building→ready with rate 0).
        # Missing fields in this observation are ignored; a newly appearing field counts.
        def _field_unchanged(new: Optional[int], old: Optional[int]) -> bool:
            if new is None:
                return True
            if old is None:
                return False
            return new == old

        if (
            _field_unchanged(tx, prev_tx)
            and _field_unchanged(rx, prev_rx)
            and _field_unchanged(uptime, prev_up)
        ):
            return 0

        reboot = False
        if tx is not None and prev_tx is not None and tx < prev_tx:
            reboot = True
        if rx is not None and prev_rx is not None and rx < prev_rx:
            reboot = True
        if uptime is not None and prev_up is not None and uptime < prev_up:
            reboot = True
        if reboot:
            if tx is not None:
                _last_lora_tx_total[idx] = tx
            else:
                _last_lora_tx_total.pop(idx, None)
            if rx is not None:
                _last_lora_rx_total[idx] = rx
            else:
                _last_lora_rx_total.pop(idx, None)
            if uptime is not None:
                _last_lora_uptime[idx] = uptime
            else:
                _last_lora_uptime.pop(idx, None)
            _lora_stats_samples[idx] = 1
            _last_lora_observe_ts[idx] = ts
            _pending_local_stats_request.pop(idx, None)
            logger.debug(
                "link_status: LocalStats reboot-baseline iface=%s tx=%s rx=%s uptime=%s",
                idx,
                tx,
                rx,
                uptime,
            )
            return 0

        d_tx = 0
        d_rx = 0
        if tx is not None and prev_tx is not None:
            d_tx = max(0, tx - prev_tx)
            _last_lora_tx_total[idx] = tx
        elif tx is not None:
            _last_lora_tx_total[idx] = tx
        if rx is not None and prev_rx is not None:
            d_rx = max(0, rx - prev_rx)
            _last_lora_rx_total[idx] = rx
        elif rx is not None:
            _last_lora_rx_total[idx] = rx
        if uptime is not None:
            _last_lora_uptime[idx] = uptime

        _lora_stats_samples[idx] = int(_lora_stats_samples.get(idx, 1)) + 1
        _last_lora_observe_ts[idx] = ts
        _pending_local_stats_request.pop(idx, None)

        if d_rx > 0:
            _lora_rx_count += d_rx
            _bump_rate_bucket("lora_in", ts, d_rx)
        if d_tx > 0:
            _lora_tx_count += d_tx
            _bump_rate_bucket("lora_out", ts, d_tx)
        logger.debug(
            "link_status: LocalStats iface=%s tx=%s rx=%s uptime=%s d_tx=%s d_rx=%s samples=%s",
            idx,
            tx,
            rx,
            uptime,
            d_tx,
            d_rx,
            _lora_stats_samples.get(idx),
        )
    return d_tx


def record_outbound(iface_idx: Optional[int] = None, now: Optional[float] = None) -> None:
    """Count a bot-originated send for MQTT Out when the node MQTT module is on.

    LoRa Out comes from LocalStats.numPacketsTx (includes firmware TX/relays), not from
    bot send hooks — calling this for LoRa would under-count radio traffic.
    """
    mqtt_on = False
    try:
        import modules.system as sm

        idx = int(iface_idx) if iface_idx else 1
        iface = getattr(sm, f"interface{idx}", None)
        if iface is not None:
            mqtt_on = _node_mqtt_enabled(iface) is True
    except Exception:
        mqtt_on = False
    if mqtt_on:
        record_tx("mqtt", now)


def _prune_buckets(buckets: Dict[int, int], current_bid: int) -> None:
    """Drop buckets older than the window or from the future (clock jumps). Caller holds _lock."""
    oldest = current_bid - RATE_BUCKET_COUNT + 1
    for bid in [b for b in buckets if b < oldest or b > current_bid]:
        del buckets[bid]


def _direction_rate(
    buckets: Dict[int, int],
    *,
    first: int,
    bid_now: int,
    total: int,
) -> Dict[str, Any]:
    """One In or Out rate block (series + per_hour). Caller holds _lock.

    ``per_hour`` is the packet count in the sliding ≤1 h window (bucket sum),
    not an extrapolation from short uptime — bursts must not invent huge rates.
    """
    _prune_buckets(buckets, bid_now)
    series = [int(buckets.get(b, 0)) for b in range(first, bid_now + 1)]
    count = sum(series)
    return {
        "series": series,
        "per_hour": count,
        "total_since_start": total,
    }


def _lora_stats_ready_locked() -> bool:
    """True once any interface has ≥2 real LocalStats samples (second enables deltas)."""
    return any(n >= 2 for n in _lora_stats_samples.values())


def packet_rate_series(now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """In/Out packets per kind ("lora" | "mqtt") over the last hour in 5-minute buckets.

    Each kind has ``in`` / ``out`` with ``series`` (RATE_BUCKET_COUNT ints, oldest -> newest)
    and ``per_hour`` (sum of packets in the sliding ≤1 h window — no short-interval
    extrapolation). ``building`` hides numbers in the UI (shows —):
      - LoRa: until two LocalStats samples exist (no delta yet)
      - MQTT: until bot uptime ≥ RATE_MIN_OBSERVED_SEC
    LoRa In/Out: LocalStats ``numPacketsRx`` / ``numPacketsTx`` deltas.
    MQTT In: last-hop MQTT/UDP packets in ``record_rx`` (no bot paho client).
    MQTT Out: bot-originated sends while node MQTT is enabled.
    """
    ts = time.time() if now is None else now
    bid_now = int(ts // RATE_BUCKET_SEC)
    first = bid_now - RATE_BUCKET_COUNT + 1
    out: Dict[str, Dict[str, Any]] = {}
    with _lock:
        observed = max(0.0, min(ts - _started_ts, float(RATE_WINDOW_SEC)))
        partial = observed < RATE_WINDOW_SEC
        mqtt_building = observed < RATE_MIN_OBSERVED_SEC
        lora_building = not _lora_stats_ready_locked()
        observed_sec = int(observed)
        totals = {
            "lora_in": _lora_rx_count,
            "lora_out": _lora_tx_count,
            "mqtt_in": _mqtt_rx_count,
            "mqtt_out": _mqtt_tx_count,
        }
        for kind in ("lora", "mqtt"):
            out[kind] = {
                "in": _direction_rate(
                    _rate_buckets[f"{kind}_in"],
                    first=first,
                    bid_now=bid_now,
                    total=totals[f"{kind}_in"],
                ),
                "out": _direction_rate(
                    _rate_buckets[f"{kind}_out"],
                    first=first,
                    bid_now=bid_now,
                    total=totals[f"{kind}_out"],
                ),
                "partial": partial,
                "building": lora_building if kind == "lora" else mqtt_building,
                "observed_sec": observed_sec,
            }
    return out


def last_node_transport(iface_idx: Optional[int], node_num: Any) -> Optional[Tuple[bool, float]]:
    """(via_mqtt, timestamp) of the last packet heard from a node on this interface, if any."""
    try:
        num = int(node_num)
    except (TypeError, ValueError):
        return None
    with _lock:
        return _node_transport.get((int(iface_idx) if iface_idx else 0, num))


def reset_for_tests() -> None:
    global _mqtt_rx_count, _lora_rx_count, _mqtt_tx_count, _lora_tx_count, _started_ts
    with _lock:
        for buckets in _rate_buckets.values():
            buckets.clear()
        _lora_rx_count = 0
        _lora_tx_count = 0
        _last_lora_tx_total.clear()
        _last_lora_rx_total.clear()
        _last_lora_uptime.clear()
        _lora_stats_samples.clear()
        _last_lora_observe_ts.clear()
        _last_local_stats_request_ts.clear()
        _pending_local_stats_request.clear()
        _last_local_stats_fail_log_ts.clear()
        _node_transport.clear()
        _last_rx.clear()
        _last_mqtt_rx.clear()
        _mqtt_rx_count = 0
        _mqtt_tx_count = 0
        _started_ts = time.time()


def sample_lora_tx_from_system(system_mod: Any = None, now: Optional[float] = None) -> int:
    """Poll cached LocalStats / node localStats for LoRa In/Out (watchdog / dashboard).

    Skips ``initialize_telemetryData`` placeholder zeros (no uptime). Prefer the full
    slot dict so Rx/Tx/uptime reach ``observe_local_stats``.
    """
    if system_mod is None:
        import modules.system as system_mod
    counted = 0
    local_tel = getattr(system_mod, "localTelemetryData", None) or {}
    for i in range(1, 10):
        if not getattr(system_mod, f"interface{i}_enabled", False):
            continue
        stats: Optional[Dict[str, Any]] = None
        slot = local_tel.get(i) if isinstance(local_tel, dict) else None
        if isinstance(slot, dict):
            stats = slot
        if stats is not None and _is_placeholder_local_stats(
            _local_stats_tx_total(stats),
            _local_stats_rx_total(stats),
            _local_stats_uptime(stats),
        ):
            stats = None
        if stats is None:
            iface = getattr(system_mod, f"interface{i}", None)
            my = getattr(system_mod, f"myNodeNum{i}", None)
            if my is not None and iface is not None:
                try:
                    mid = int(my)
                except (TypeError, ValueError):
                    mid = None
                    node = None
                else:
                    node = None
                    # python-meshtastic stores LocalStats via _getOrCreateByNum → nodesByNum
                    by_num = getattr(iface, "nodesByNum", None) or {}
                    if isinstance(by_num, dict):
                        node = by_num.get(mid)
                    if not isinstance(node, dict):
                        nodes = getattr(iface, "nodes", None) or {}
                        if isinstance(nodes, dict):
                            node = (
                                nodes.get(f"!{mid:08x}")
                                or nodes.get(f"{mid:08x}")
                                or nodes.get(mid)
                            )
                if isinstance(node, dict):
                    raw = node.get("localStats") or node.get("local_stats")
                    if isinstance(raw, dict):
                        stats = raw
        if not isinstance(stats, dict):
            continue
        if _is_placeholder_local_stats(
            _local_stats_tx_total(stats),
            _local_stats_rx_total(stats),
            _local_stats_uptime(stats),
        ):
            continue
        counted += observe_local_stats(i, stats, now=now)
    return counted


def _local_stats_poll_sec() -> int:
    try:
        import modules.settings as st

        return int(getattr(st, "local_stats_poll_sec", 60))
    except Exception:
        return 60


def _throttle_local_stats_fail_log(idx: int, msg: str, now: float) -> None:
    """Log at most once per LOCAL_STATS_FAIL_LOG_SEC per interface."""
    last = _last_local_stats_fail_log_ts.get(idx, 0.0)
    if now - last < LOCAL_STATS_FAIL_LOG_SEC:
        return
    _last_local_stats_fail_log_ts[idx] = now
    logger.warning(msg)


def _check_pending_local_stats_timeouts(now: float) -> None:
    """If a poll reply never arrives, log (throttled) and keep last rates (no zeroing)."""
    expired: list[int] = []
    with _lock:
        pending = dict(_pending_local_stats_request)
    for idx, req_ts in pending.items():
        if now - req_ts < LOCAL_STATS_REPLY_TIMEOUT_SEC:
            continue
        observe_ts = _last_lora_observe_ts.get(idx, 0.0)
        if observe_ts >= req_ts:
            with _lock:
                _pending_local_stats_request.pop(idx, None)
            continue
        expired.append(idx)
        with _lock:
            _pending_local_stats_request.pop(idx, None)
        _throttle_local_stats_fail_log(
            idx,
            f"link_status: LocalStats-Antwort ausbleibend iface={idx} "
            f"(>{int(LOCAL_STATS_REPLY_TIMEOUT_SEC)}s) — letzter Stand bleibt",
            now,
        )


def request_local_stats_poll(
    system_mod: Any = None,
    now: Optional[float] = None,
    *,
    poll_sec: Optional[int] = None,
) -> int:
    """Non-blocking LocalStats request to the *own* node over TCP/Serial/BLE.

    Destination = ``myNodeNum`` / self → firmware ``Router::sendLocal`` + ``isToUs``
    enqueues locally (no ``RadioInterface::send`` / no LoRa). Reply arrives as
    ``TELEMETRY_APP`` ``localStats`` via ``meshtastic.receive`` → ``consumeMetadata``
    → ``observe_local_stats``. Does not call blocking ``waitForTelemetry``.

    On send failure or missing reply: throttled warning only; existing rate buckets
    and baselines are left unchanged (no fake 0).

    ``localStatsPollSec`` (config): seconds between requests; ``0`` disables.
    Returns number of interfaces a request was sent on.
    """
    ts = time.time() if now is None else now
    _check_pending_local_stats_timeouts(ts)
    interval = _local_stats_poll_sec() if poll_sec is None else int(poll_sec)
    if interval <= 0:
        return 0
    if system_mod is None:
        import modules.system as system_mod
    try:
        from meshtastic.protobuf import mesh_pb2, portnums_pb2, telemetry_pb2
    except Exception as e:
        _throttle_local_stats_fail_log(
            0,
            f"link_status: LocalStats-Poll übersprungen (meshtastic protobuf: {e})",
            ts,
        )
        return 0

    sent = 0
    for i in range(1, 10):
        if not getattr(system_mod, f"interface{i}_enabled", False):
            continue
        iface = getattr(system_mod, f"interface{i}", None)
        my = getattr(system_mod, f"myNodeNum{i}", None)
        if iface is None or my is None:
            continue
        try:
            mid = int(my)
        except (TypeError, ValueError):
            continue
        if mid <= 0 or mid == 777:
            continue
        if not _iface_connected(iface):
            continue
        last_req = _last_local_stats_request_ts.get(i, 0.0)
        if ts - last_req < float(interval):
            continue
        if not callable(getattr(iface, "sendData", None)):
            continue
        telem = telemetry_pb2.Telemetry()
        telem.local_stats.CopyFrom(telemetry_pb2.LocalStats())
        try:
            # wantResponse → firmware DeviceTelemetry::allocReply(local_stats);
            # hopLimit=0 + dest=self → sendLocal/isToUs, no RF.
            iface.sendData(
                telem,
                destinationId=mid,
                portNum=portnums_pb2.PortNum.TELEMETRY_APP,
                wantAck=False,
                wantResponse=True,
                hopLimit=0,
                priority=mesh_pb2.MeshPacket.Priority.BACKGROUND,
            )
        except Exception as e:
            _throttle_local_stats_fail_log(
                i,
                f"link_status: LocalStats-Anfrage fehlgeschlagen iface={i}: {e} "
                f"— letzter Stand bleibt",
                ts,
            )
            with _lock:
                _last_local_stats_request_ts[i] = ts
            continue
        with _lock:
            _last_local_stats_request_ts[i] = ts
            _pending_local_stats_request[i] = ts
        sent += 1
        logger.debug(
            "link_status: LocalStats-Anfrage gesendet iface=%s dest=%s (API, kein LoRa)",
            i,
            mid,
        )
    return sent


def format_age(age_sec: Optional[float]) -> str:
    if age_sec is None:
        return "—"
    s = max(0, int(age_sec))
    if s < 60:
        return f"vor {s} s"
    if s < 3600:
        return f"vor {s // 60} min"
    if s < 86400:
        return f"vor {s // 3600} h {(s % 3600) // 60} min"
    return f"vor {s // 86400} d"


def _clock(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def _iface_connected(iface: Any) -> bool:
    ev = getattr(iface, "isConnected", None)
    if ev is None:
        return True
    is_set = getattr(ev, "is_set", None)
    if callable(is_set):
        return bool(is_set())
    return bool(ev)


def _node_mqtt_enabled(iface: Any) -> Optional[bool]:
    """Node MQTT module on/off from the cached module config; None if not loaded."""
    try:
        local = getattr(iface, "localNode", None)
        mc = getattr(local, "moduleConfig", None) if local is not None else None
        if mc is None:
            return None
        has = getattr(mc, "HasField", None)
        if callable(has) and not has("mqtt"):
            return None
        mqtt = getattr(mc, "mqtt", None)
        if mqtt is None:
            return None
        enabled = getattr(mqtt, "enabled", None)
        if enabled is None:
            return None
        return bool(enabled)
    except Exception:
        return None


def _node_lora_tx_enabled(iface: Any) -> Optional[bool]:
    """config.lora.tx_enabled from the cached localConfig; None if not loaded."""
    try:
        local = getattr(iface, "localNode", None)
        lc = getattr(local, "localConfig", None) if local is not None else None
        if lc is None:
            return None
        has = getattr(lc, "HasField", None)
        if callable(has) and not has("lora"):
            return None
        lora = getattr(lc, "lora", None)
        if lora is None:
            return None
        enabled = getattr(lora, "tx_enabled", None)
        if enabled is None:
            return None
        return bool(enabled)
    except Exception:
        return None


def _node_short_name(iface: Any) -> str:
    try:
        return str(((iface.getMyNodeInfo() or {}).get("user") or {}).get("shortName") or "")
    except Exception:
        return ""


def _hardware_entries(sm: Any, now: float) -> list[Dict[str, Any]]:
    out = []
    with _lock:
        last_rx = dict(_last_rx)
    for i in range(1, 10):
        if not getattr(sm, f"interface{i}_enabled", False):
            continue
        itype = str(getattr(sm, f"interface{i}_type", "") or "").lower()
        label = _INTERFACE_TYPE_LABELS.get(itype, itype or "?")
        iface = getattr(sm, f"interface{i}", None)
        retry = bool(getattr(sm, f"retry_int{i}", False))
        reconnecting = i in getattr(sm, "_interface_reconnecting", ())
        rx_ts = last_rx.get(i)
        rx_age = None if rx_ts is None else now - rx_ts

        mqtt_enabled: Optional[bool] = None
        tx_enabled: Optional[bool] = None
        if iface is None:
            state = "down"
            text = "Nicht verbunden"
            if reconnecting:
                detail = "Reconnect läuft …"
            elif retry:
                detail = "Reconnect geplant (Watchdog)"
            else:
                detail = ""
            connected = False
        elif not _iface_connected(iface):
            state = "warn"
            text = "Verbindung wird aufgebaut"
            detail = ""
            connected = False
        else:
            state = "ok"
            connected = True
            mqtt_enabled = _node_mqtt_enabled(iface)
            tx_enabled = _node_lora_tx_enabled(iface)
            if tx_enabled is False:
                text = "TX aus"
            elif mqtt_enabled is False:
                text = "Verbunden HF-Only"
            else:
                text = "Verbunden"
            name = _node_short_name(iface)
            detail = f"Node {name}" if name else ""
        out.append(
            {
                "interface": i,
                "type": itype,
                "type_label": label,
                "state": state,
                "text": text,
                "detail": detail,
                "connected": connected,
                "last_rx_ts": rx_ts,
                "last_rx_age_sec": rx_age,
                "mqtt_enabled": mqtt_enabled,
                "tx_enabled": tx_enabled,
            }
        )
    return out


def _mqtt_entry(hw: list[Dict[str, Any]], now: float) -> Dict[str, Any]:
    with _lock:
        last_ts = max(_last_mqtt_rx.values()) if _last_mqtt_rx else None
        count = _mqtt_rx_count
        started = _started_ts
    age = None if last_ts is None else now - last_ts
    flowing = age is not None and age <= MQTT_FLOW_WINDOW_SEC
    connected_hw = [h for h in hw if h["connected"]]
    node_flags = [h["mqtt_enabled"] for h in connected_hw if h["mqtt_enabled"] is not None]
    node_enabled: Optional[bool]
    if any(node_flags):
        node_enabled = True
    elif node_flags:
        node_enabled = False
    else:
        node_enabled = None

    # Node MQTT module off: HF-Only — ignore stale/flowing MQTT RX (no warn/error).
    # Checked before ``flowing`` so disable is visible immediately (not after MQTT_FLOW_WINDOW_SEC).
    if connected_hw and node_enabled is False:
        return {
            "state": "unknown",
            "text": "Deaktiviert",
            "detail": "",
            "node_enabled": False,
            "last_rx_ts": None,
            "last_rx_age_sec": None,
            "packet_count": count,
            "window_sec": MQTT_FLOW_WINDOW_SEC,
        }

    if flowing:
        state = "ok"
        text = "Daten fließen"
    elif not connected_hw:
        state = "unknown"
        text = "Unbekannt (Hardware nicht verbunden)"
    elif last_ts is None:
        state = "warn"
        text = "Keine MQTT-Pakete seit Bot-Start"
    else:
        state = "warn"
        text = f"Keine MQTT-Pakete seit {int(MQTT_FLOW_WINDOW_SEC / 60)} min"

    parts = []
    if node_enabled is True:
        parts.append("MQTT am Node aktiv")
    if count:
        parts.append(f"{count} MQTT-Pakete seit Bot-Start")
    elif connected_hw:
        parts.append(f"Beobachtung seit {format_age(now - started)[4:]}")
    return {
        "state": state,
        "text": text,
        "detail": " · ".join(parts),
        "node_enabled": node_enabled,
        "last_rx_ts": last_ts,
        "last_rx_age_sec": age,
        "packet_count": count,
        "window_sec": MQTT_FLOW_WINDOW_SEC,
    }


def _controls_snapshot(hw: list[Dict[str, Any]], mqtt: Dict[str, Any]) -> Dict[str, Any]:
    connected = [h for h in hw if h.get("connected")]
    iface = connected[0]["interface"] if connected else None
    tx_vals = [h.get("tx_enabled") for h in connected if h.get("tx_enabled") is not None]
    return {
        "iface": iface,
        "lora_tx_enabled": None if not tx_vals else all(tx_vals),
        "mqtt_enabled": mqtt.get("node_enabled"),
    }


def collect_link_status(
    system_mod: Any = None,
    now: Optional[float] = None,
    *,
    can_control: bool = False,
) -> Dict[str, Any]:
    """Snapshot for the admin overview (JSON-safe, no secrets)."""
    ts = time.time() if now is None else now
    if system_mod is None:
        import modules.system as system_mod
    hw = _hardware_entries(system_mod, ts)
    mqtt = _mqtt_entry(hw, ts)
    rates = packet_rate_series(ts)
    link = {"hardware": hw, "mqtt": mqtt, "rates": rates}
    controls = _controls_snapshot(hw, mqtt)
    return {
        "ts": ts,
        "hardware": hw,
        "mqtt": mqtt,
        "rates": rates,
        "controls": controls,
        "can_control": bool(can_control),
        "html": render_link_status_rows(link, can_control=can_control),
    }


def _switch_item(label: str, kind: str, enabled: Optional[bool], *, can_control: bool) -> str:
    checked = " checked" if enabled is True else ""
    disabled = "" if can_control and enabled is not None else " disabled"
    return (
        f'<div class="admin-link-switch" data-link-head="{html_escape(kind)}">'
        f'<span class="head-label">{html_escape(label)}</span>'
        f'<div class="form-check form-switch mb-0">'
        f'<input class="form-check-input link-control-switch" type="checkbox" role="switch"'
        f' data-link-control="{html_escape(kind)}" aria-label="{html_escape(label)}"'
        f"{checked}{disabled}>"
        f"</div></div>"
    )


def render_link_controls_bar(
    controls: Optional[Dict[str, Any]] = None,
    *,
    can_control: bool = False,
    extra_html: str = "",
) -> str:
    """Compact LoRa TX / MQTT switches for the System section (not above the tiles)."""
    ctrl = controls if isinstance(controls, dict) else {}
    return (
        '<div class="admin-link-controls" data-link-controls>'
        '<div class="admin-link-switches">'
        + _switch_item("LoRa TX", "lora_tx", ctrl.get("lora_tx_enabled"), can_control=can_control)
        + _switch_item("MQTT", "mqtt", ctrl.get("mqtt_enabled"), can_control=can_control)
        + "</div>"
        + (extra_html or "")
        + "</div>"
    )


def render_link_status_rows(
    link: Dict[str, Any],
    *,
    can_control: bool = False,
) -> str:
    """KPI-style LoRa/MQTT tiles (with packetrate sparklines); switches live in System."""
    from modules.web_dashboard import _hardware_status_card, _mqtt_status_card

    _ = can_control  # kept for API compat; control UI is render_link_controls_bar
    lora_card = _hardware_status_card(link)
    mqtt_card = _mqtt_status_card(link)
    return (
        '<div class="row g-2 link-status-kpi">'
        f'<div class="col-md-6">{lora_card}</div>'
        f'<div class="col-md-6">{mqtt_card}</div>'
        "</div>"
    )


def render_link_status_html(*, can_control: bool = False, control_api: str = "") -> str:
    """Overview section: server-rendered tiles, refreshed by static/portal/link-status.js."""
    try:
        data = collect_link_status(can_control=can_control)
        rows = data["html"]
    except Exception:
        from modules.web_dashboard import _status_card

        rows = _status_card("Status", "—", "Nicht verfügbar", "unknown")
    ctrl = f' data-control-api="{html_escape(control_api)}"' if control_api else ""
    can = "1" if can_control else "0"
    return f"""
<div id="link-status" data-api="/api/admin/link-status" data-can-control="{can}"{ctrl}>
  <div data-link-rows>{rows}</div>
  <div class="form-text text-danger mb-0" data-link-error hidden></div>
</div>
<script src="/static/portal/link-status.js?v=8"></script>
"""


def render_system_link_controls_html(
    *,
    can_control: bool = False,
    control_api: str = "/api/admin/link-control",
    extra_actions_html: str = "",
    action_panels_html: str = "",
) -> str:
    """System-section switches; state refreshed by link-status.js via the shared API.

    Layout: fixed toolbar row (switches + action buttons), then a full-width
    slot below for password/log panels so opening a panel never reflows the row.
    """
    try:
        data = collect_link_status(can_control=can_control)
        controls = data.get("controls") or {}
    except Exception:
        controls = {}
    bar = render_link_controls_bar(
        controls, can_control=can_control, extra_html=extra_actions_html
    )
    ctrl = f' data-control-api="{html_escape(control_api)}"' if control_api else ""
    can = "1" if can_control else "0"
    panels = action_panels_html or ""
    return f"""
<div id="link-controls" class="admin-system-block" data-can-control="{can}"{ctrl}>
  {bar}
  <div class="admin-system-action-slot" data-host-action-slot>{panels}</div>
  <div class="form-text text-danger mb-0" data-link-control-error hidden></div>
</div>
"""
