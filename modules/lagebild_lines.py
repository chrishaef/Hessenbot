# Lagebild line classes and traceroute hop vertices (keep in sync with canvas).
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

BROADCAST_IDS = frozenset({0, 0xFFFFFFFF})
TR_LIMIT_BOT = 48
TR_LIMIT_OVERHEARD = 48
OVERHEARD_DETAIL_MIN = 35

# Firmware RouteDiscovery SNR: int8 quarter-dB. MQTT RX leaves rx_snr=0 → list 0.
# INT8_MIN pads unknown hops. Raw 0 is ambiguous (MQTT or real RF ≈0 dB) — heuristic.
SNR_UNKNOWN_RAW = -128
SNR_MQTT_HEURISTIC_RAW = 0

_PORT_NO_LINE = frozenset({"POSITION", "TELEMETRY"})


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_id_list(raw: Any) -> List[int]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        seq = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            seq = json.loads(s)
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
    else:
        return []
    out: List[int] = []
    if not isinstance(seq, list):
        return out
    for item in seq:
        nid = _as_int(item)
        if nid is None or nid in BROADCAST_IDS:
            continue
        out.append(nid)
    return out


def parse_snr_list(raw: Any) -> List[int]:
    """Raw quarter-dB int8 values from RouteDiscovery (as stored in mesh_store)."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        seq = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            seq = json.loads(s)
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
    else:
        return []
    out: List[int] = []
    if not isinstance(seq, list):
        return out
    for item in seq:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


def classify_snr_raw(raw: Optional[int]) -> str:
    """Heuristic hop transport from firmware SNR list entry.

    ``mqtt`` = raw 0 (MQTT RX zeros rx_snr; also legitimate RF 0 dB).
    ``unknown`` = INT8_MIN padding. ``rf`` = any other recorded SNR.
    """
    if raw is None:
        return "unknown"
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return "unknown"
    if v == SNR_UNKNOWN_RAW:
        return "unknown"
    if v == SNR_MQTT_HEURISTIC_RAW:
        return "mqtt"
    return "rf"


def snr_aligned_for_route(route: Sequence[int], snr: Sequence[int]) -> bool:
    """python-meshtastic / DM formatter: len(snr) == len(route) + 1."""
    return len(snr) == len(route) + 1


def edge_transports_for_path(
    hop_ids: Sequence[int],
    *,
    route_ids: Sequence[int],
    snr_raw: Sequence[int],
) -> List[str]:
    """One transport label per consecutive hop edge (len = max(0, len(hop_ids)-1))."""
    ids = _dedupe_hop_ids(hop_ids)
    n_edges = max(0, len(ids) - 1)
    if n_edges == 0:
        return []
    if snr_aligned_for_route(route_ids, snr_raw):
        return [classify_snr_raw(snr_raw[i] if i < len(snr_raw) else None) for i in range(n_edges)]
    return ["unknown"] * n_edges


def _bot_edge_is_mqtt(
    hop_ids: Sequence[int],
    transports: Sequence[str],
    bots: Set[int],
) -> bool:
    """True if the first hop leaving a bot or the last hop arriving at a bot is mqtt."""
    ids = _dedupe_hop_ids(hop_ids)
    if len(ids) < 2 or not transports:
        return False
    if ids[0] in bots and transports[0] == "mqtt":
        return True
    last_i = len(ids) - 2
    if ids[-1] in bots and last_i < len(transports) and transports[last_i] == "mqtt":
        return True
    return False


def traceroute_should_display(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    route: Sequence[int],
    route_back: Sequence[int],
    snr_towards: Sequence[int],
    snr_back: Sequence[int],
    bot_ids: Optional[Set[int]] = None,
    last_hop_mqtt: int = 0,
    include_mqtt: bool = False,
) -> bool:
    """Whether a stored traceroute belongs on the Lagebild.

    - Bot-originated request (from in bot_ids): **no line** until a reply is stored
      (even if the TX row already carries a filled ``route``).
    - Empty route+back: only a dest→bot 0-hop reply with RF SNR draws a line.
    - ``include_mqtt=True`` (Checkbox an): show answered traces including MQTT
      first/last bot edges and ``last_hop_mqtt`` arrivals (segment colours still apply).
    - ``include_mqtt=False`` (Checkbox aus): hide MQTT last-hop arrivals, hide when
      the first hop away from the bot or the last hop into the bot is mqtt-heuristic,
      and hide traces with only mqtt/unknown SNR samples (no RF evidence).
    """
    bots = bot_ids or set()
    route_l = list(route or [])
    back_l = list(route_back or [])
    snr_t = list(snr_towards or [])
    snr_b = list(snr_back or [])
    fid = _as_int(from_id)
    tid = _as_int(to_id)
    # W2: unanswered Bot TX / request — never draw, even with a filled route.
    if fid is not None and fid in bots:
        return False
    if not route_l and not back_l:
        # Only a dest→bot 0-hop reply with RF SNR counts as completed hop data.
        if fid is None or tid is None:
            return False
        if tid not in bots:
            return False
        if not snr_t and not snr_b:
            return False
        samples0 = list(snr_t) + list(snr_b)
        has_rf = any(classify_snr_raw(s) == "rf" for s in samples0)
        if include_mqtt:
            return True
        return has_rf
    if include_mqtt:
        return True
    if int(last_hop_mqtt or 0):
        return False
    samples = []
    if snr_aligned_for_route(route_l, snr_t):
        samples.extend(snr_t)
    if snr_aligned_for_route(back_l, snr_b):
        samples.extend(snr_b)
    if samples and not any(classify_snr_raw(s) == "rf" for s in samples):
        return False
    fwd_ids, back_ids = traceroute_hop_ids(
        from_id=fid, to_id=tid, route=route_l, route_back=back_l, bot_ids=bots
    )
    fwd_tr = edge_transports_for_path(fwd_ids, route_ids=route_l, snr_raw=snr_t)
    back_tr = edge_transports_for_path(back_ids, route_ids=back_l, snr_raw=snr_b)
    if _bot_edge_is_mqtt(fwd_ids, fwd_tr, bots) or _bot_edge_is_mqtt(
        back_ids, back_tr, bots
    ):
        return False
    return True


def path_edge_payload(
    hop_vertices: Sequence[Dict[str, Any]],
    transports: Sequence[str],
) -> List[Dict[str, Any]]:
    """Attach per-edge transport onto the hop list for the canvas (edge i → i+1)."""
    out: List[Dict[str, Any]] = []
    for i, hop in enumerate(hop_vertices):
        row = dict(hop)
        if i > 0:
            t = transports[i - 1] if i - 1 < len(transports) else "unknown"
            row["edge_via"] = t
        out.append(row)
    return out


def hop_marker_via_mqtt(
    hop_id: int,
    *,
    fwd_ids: Sequence[int],
    fwd_transport: Sequence[str],
    back_ids: Sequence[int] = (),
    back_transport: Sequence[str] = (),
) -> int:
    """Marker purple if any incident traceroute edge is mqtt-heuristic."""
    nid = _as_int(hop_id)
    if nid is None:
        return 0

    def _touch(ids: Sequence[int], transports: Sequence[str]) -> bool:
        seq = _dedupe_hop_ids(ids)
        for i in range(1, len(seq)):
            if seq[i - 1] != nid and seq[i] != nid:
                continue
            t = transports[i - 1] if i - 1 < len(transports) else "unknown"
            if t == "mqtt":
                return True
        return False

    if _touch(fwd_ids, fwd_transport) or _touch(back_ids, back_transport):
        return 1
    return 0


def line_class(
    *,
    port: str,
    from_id: Optional[int],
    to_id: Optional[int],
    directed: int = 0,
    bot_ids: Optional[Set[int]] = None,
) -> str:
    p = str(port or "")
    if p == "TRACEROUTE":
        return "tr"
    if p in _PORT_NO_LINE:
        return "heard"
    bots = bot_ids or set()
    fid = _as_int(from_id)
    tid = _as_int(to_id)
    if directed:
        return "directed"
    if fid in bots and tid is not None and tid not in BROADCAST_IDS:
        return "directed"
    if tid in bots:
        return "directed"
    return "heard"


def tr_scope(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    route: Sequence[int],
    route_back: Sequence[int] = (),
    bot_ids: Optional[Set[int]] = None,
) -> str:
    bots = bot_ids or set()
    ids: Set[int] = set()
    for raw in (from_id, to_id, *route, *route_back):
        nid = _as_int(raw)
        if nid is not None:
            ids.add(nid)
    if ids & bots:
        return "bot"
    return "overheard"


def tr_is_reply(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    route_back: Sequence[int] = (),
    bot_ids: Optional[Set[int]] = None,
) -> bool:
    """Completed RouteDiscovery: dest answered with routeBack (not a request *to* the bot)."""
    bots = bot_ids or set()
    fid = _as_int(from_id)
    if route_back and fid is not None and fid not in bots:
        return True
    return False


def _dedupe_hop_ids(raw_ids: Sequence[Any]) -> List[int]:
    out: List[int] = []
    for raw in raw_ids:
        nid = _as_int(raw)
        if nid is None or nid in BROADCAST_IDS:
            continue
        if out and out[-1] == nid:
            continue
        out.append(nid)
    return out


def traceroute_hop_ids(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    route: Sequence[int],
    route_back: Sequence[int] = (),
    bot_ids: Optional[Set[int]] = None,
) -> tuple[List[int], List[int]]:
    """Hin/Zurück like the DM text, not naive from→route→to.

    python-meshtastic reply: from=dest, to=requester, route=[hops towards dest]
    (same order as the request). Hin = to + route + from; Zurück = from + routeBack + to.
    If Zurück is the reverse of Hin, back is empty so the canvas draws one path.
    """
    bots = bot_ids or set()
    fid = _as_int(from_id)
    tid = _as_int(to_id)
    route_l = list(route or [])
    back_l = list(route_back or [])
    reply = tr_is_reply(from_id=fid, to_id=tid, route_back=back_l, bot_ids=bots)
    if reply:
        fwd = _dedupe_hop_ids([tid, *route_l, fid])
        back = _dedupe_hop_ids([fid, *back_l, tid]) if back_l else []
    else:
        fwd = _dedupe_hop_ids([fid, *route_l, tid])
        back = _dedupe_hop_ids([tid, *back_l, fid]) if back_l else []
    if back and fwd and back == list(reversed(fwd)):
        back = []
    return fwd, back


def undirected_hop_edges(ids: Sequence[int]) -> List[tuple[int, int]]:
    """Consecutive pairs, undirected, no self-loops — the edges the canvas must draw."""
    seq = _dedupe_hop_ids(ids)
    seen: Set[tuple[int, int]] = set()
    out: List[tuple[int, int]] = []
    for a, b in zip(seq, seq[1:]):
        if a == b:
            continue
        key = (a, b) if a < b else (b, a)
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def extra_return_edges(
    fwd_ids: Sequence[int], back_ids: Sequence[int]
) -> List[tuple[int, int]]:
    """Return-path edges that are not already on Hin (identical Hin/Zurück → empty)."""
    have = set(undirected_hop_edges(fwd_ids))
    extra: List[tuple[int, int]] = []
    for edge in undirected_hop_edges(back_ids):
        if edge in have:
            continue
        extra.append(edge)
        have.add(edge)
    return extra


def traceroute_pair_key(from_id: Optional[int], to_id: Optional[int]) -> tuple[int, int]:
    a = _as_int(from_id) or 0
    b = _as_int(to_id) or 0
    return (a, b) if a <= b else (b, a)


def merge_traceroute_rows(
    rows: Sequence[Any], bot_ids: Optional[Set[int]] = None
) -> List[Any]:
    """One row per unordered from/to pair; prefer hop-rich reply over empty TX request."""
    bots = bot_ids or set()
    best: Dict[tuple[int, int], tuple[int, bool, Any]] = {}
    order: List[tuple[int, int]] = []
    for tr in rows:
        fid = int(tr["from_id"])
        tid = int(tr["to_id"] or 0)
        key = traceroute_pair_key(fid, tid)
        back_ids = parse_id_list(tr["route_back_json"])
        score = len(parse_id_list(tr["route_json"])) + len(back_ids)
        reply = tr_is_reply(
            from_id=fid, to_id=tid, route_back=back_ids, bot_ids=bots
        )
        prev = best.get(key)
        if prev is None:
            best[key] = (score, reply, tr)
            order.append(key)
            continue
        ps, pr, _pt = prev
        if score > ps or (score == ps and reply and not pr):
            best[key] = (score, reply, tr)
    return [best[k][2] for k in order]


def hop_vertices(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    route: Sequence[int],
    pos_by_id: Dict[int, tuple],
    bot_ids: Set[int],
    bot_center: Dict[str, float],
    route_back: Sequence[int] = (),
    ids: Optional[Sequence[int]] = None,
) -> List[Dict[str, Any]]:
    """Resolve hop ids to coordinates; skip unknown (not bot-center fallback)."""
    if ids is None:
        ids, _ = traceroute_hop_ids(
            from_id=from_id,
            to_id=to_id,
            route=route,
            route_back=route_back,
            bot_ids=bot_ids,
        )
    out: List[Dict[str, Any]] = []
    clat = float(bot_center.get("lat") or 0)
    clon = float(bot_center.get("lon") or 0)
    for nid in _dedupe_hop_ids(ids):
        if nid in bot_ids:
            out.append({"id": nid, "lat": clat, "lon": clon})
            continue
        pos = pos_by_id.get(nid)
        if not pos or pos[0] is None or pos[1] is None:
            continue
        out.append({"id": nid, "lat": float(pos[0]), "lon": float(pos[1])})
    return out


def event_station_ids(ev: Dict[str, Any], bot_ids: Set[int]) -> Iterable[int]:
    """Node ids that must get a marker when this event is drawn."""
    seen: Set[int] = set()
    for key in ("from_id", "to_id"):
        nid = _as_int(ev.get(key))
        if nid is None or nid in BROADCAST_IDS or nid in bot_ids:
            continue
        if nid not in seen:
            seen.add(nid)
            yield nid
    for hop in ev.get("hops_out") or ev.get("route") or []:
        if isinstance(hop, dict):
            nid = _as_int(hop.get("id"))
        else:
            nid = _as_int(hop)
        if nid is None or nid in BROADCAST_IDS or nid in bot_ids:
            continue
        if nid not in seen:
            seen.add(nid)
            yield nid
    for hop in ev.get("route_back") or []:
        if isinstance(hop, dict):
            nid = _as_int(hop.get("id"))
        else:
            nid = _as_int(hop)
        if nid is None or nid in BROADCAST_IDS or nid in bot_ids:
            continue
        if nid not in seen:
            seen.add(nid)
            yield nid
