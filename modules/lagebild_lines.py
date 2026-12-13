# Lagebild line classes and traceroute hop vertices (keep in sync with canvas).
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

BROADCAST_IDS = frozenset({0, 0xFFFFFFFF})
TR_LIMIT_BOT = 48
TR_LIMIT_OVERHEARD = 48
OVERHEARD_DETAIL_MIN = 35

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
    """Completed RouteDiscovery: from=dest, to=requester (trace.py DM formatter)."""
    bots = bot_ids or set()
    fid = _as_int(from_id)
    tid = _as_int(to_id)
    if fid is not None and fid not in bots and tid in bots:
        return True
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
