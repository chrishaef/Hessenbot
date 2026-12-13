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


def hop_vertices(
    *,
    from_id: Optional[int],
    to_id: Optional[int],
    route: Sequence[int],
    pos_by_id: Dict[int, tuple],
    bot_ids: Set[int],
    bot_center: Dict[str, float],
) -> List[Dict[str, Any]]:
    """from → route[] → to; skip hops without coordinates (client default)."""
    seq: List[int] = []
    for raw in (from_id, *list(route), to_id):
        nid = _as_int(raw)
        if nid is None or nid in BROADCAST_IDS:
            continue
        seq.append(nid)
    out: List[Dict[str, Any]] = []
    clat = float(bot_center.get("lat") or 0)
    clon = float(bot_center.get("lon") or 0)
    for nid in seq:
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
