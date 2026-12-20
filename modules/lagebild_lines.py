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


# ---------------------------------------------------------------------------
# Traceroute-Sitzungen
#
# Eine Traceroute besteht aus mehreren Beobachtungen: die eigene Anfrage, die Antwort am
# Funk-Node und — mit MQTT-Mithörer — je hörendem Gateway ein Zwischenstand von Anfrage
# und Antwort. Ein Zwischenstand trägt die Route bis zu dem Gateway, das das Paket gehört
# hat. Ob dieses Gateway es auch weitergeleitet hat, zeigt erst ein späterer Stand, in dem
# es mitten in der Route steht; bis dahin ist der letzte Abschnitt nur "gehört". Zusammen
# ergeben die Beobachtungen die Abschnitte, die wirklich gesehen wurden; was dazwischen
# fehlt, bleibt eine Lücke.
# ---------------------------------------------------------------------------

TR_SESSION_LIMIT_BOT = 48
TR_SESSION_LIMIT_OVERHEARD = 48
TR_ROW_LIMIT = 900
# Anzahl der Traceroute-Farben; muss zu TR_COLORS (lagebild-radar.js) und --lb-tr-N (lagebild.css) passen.
TR_COLOR_COUNT = 24

# Reihenfolge = Vertrauen, wenn mehrere Beobachtungen dieselbe Kante melden.
_VIA_RANK = {"rf": 5, "mqtt": 4, "heard": 3, "unknown": 2, "gap": 1}


def parse_hop_list(raw: Any) -> List[Optional[int]]:
    """Route wie im Paket: unbekannte Hops (0xFFFFFFFF) bleiben als None stehen.

    ``parse_id_list`` wirft sie weg und verschiebt damit die Zuordnung der SNR-Werte.
    """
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
    out: List[Optional[int]] = []
    if not isinstance(seq, list):
        return out
    for item in seq:
        nid = _as_int(item)
        if nid is None:
            continue
        out.append(None if nid in BROADCAST_IDS else nid)
    return out


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def tr_row_is_reply(row: Any) -> bool:
    """Antwort (request_id gesetzt). Altbestand ohne IDs: Rückweg-Daten vorhanden."""
    rid = _row_get(row, "request_id")
    if rid is not None:
        return bool(_as_int(rid))
    return bool(
        parse_hop_list(_row_get(row, "route_back_json"))
        or parse_snr_list(_row_get(row, "snr_back_json"))
    )


def tr_session_key(row: Any) -> Optional[tuple]:
    """(Anfragender, Ziel, Paket-ID der Anfrage) oder None für Altbestand ohne IDs."""
    fid = _as_int(_row_get(row, "from_id"))
    tid = _as_int(_row_get(row, "to_id")) or 0
    if fid is None:
        return None
    rid = _as_int(_row_get(row, "request_id"))
    pid = _as_int(_row_get(row, "packet_id"))
    if rid:
        return (tid, fid, rid)
    if pid and _row_get(row, "request_id") is not None:
        return (fid, tid, pid)
    return None


def _leg(
    *,
    direction: str,
    start: Optional[int],
    hops: Sequence[Optional[int]],
    snr: Sequence[int],
    end: Optional[int],
    always_complete: bool,
    delivered_to_bot: bool,
    rf_only: bool,
    last_hop_mqtt: bool,
    heard_by: Optional[int] = None,
) -> Dict[str, Any]:
    """Eine Teilstrecke: Knotenliste und je Kante der Übertragungsweg."""
    n = len(hops)
    aligned = len(snr) in (n, n + 1)
    if always_complete or len(snr) == n + 1:
        complete = True
    elif len(snr) == n:
        complete = False
    else:
        complete = delivered_to_bot
    nodes: List[Optional[int]] = [start, *hops]
    if complete:
        nodes.append(end)
    vias: List[str] = []
    for i in range(len(nodes) - 1):
        raw = snr[i] if aligned and i < len(snr) else None
        via = classify_snr_raw(raw)
        if via == "mqtt" and rf_only:
            via = "rf"
        vias.append(via)
    if last_hop_mqtt and complete and vias:
        # Das Paket kam nachweislich über MQTT beim Bot an; das wiegt schwerer als der SNR-Wert.
        vias[-1] = "mqtt"
    if heard_by and not complete and vias and nodes[-1] == heard_by:
        # Endet am hochladenden Gateway: Es hat das Paket gehört. Ob es weiterging, ist offen.
        vias[-1] = "heard"
    return {"dir": direction, "nodes": nodes, "vias": vias, "complete": complete}


def tr_row_legs(row: Any, bot_ids: Optional[Set[int]] = None) -> List[Dict[str, Any]]:
    """Teilstrecken einer Beobachtung (Hinweg, bei Antworten zusätzlich Rückweg).

    Ein MQTT-Zwischenstand endet an dem Gateway, das das Paket gehört und hochgeladen hat
    (letzte Kante ``heard``); ob und wie es danach weiterging, zeigt er nicht. Was vor dem
    Hochladen lag, lief sicher über Funk — die Firmware lädt Pakete aus MQTT nicht erneut
    hoch (SNR 0 heißt dort also 0 dB).
    """
    bots = bot_ids or set()
    fid = _as_int(_row_get(row, "from_id"))
    tid = _as_int(_row_get(row, "to_id")) or 0
    if fid is None:
        return []
    route = parse_hop_list(_row_get(row, "route_json"))
    back = parse_hop_list(_row_get(row, "route_back_json"))
    snr_t = parse_snr_list(_row_get(row, "snr_towards_json"))
    snr_b = parse_snr_list(_row_get(row, "snr_back_json"))
    from_mqtt = str(_row_get(row, "source", "radio")) == "mqtt"
    gateway = _as_int(_row_get(row, "gateway_id")) if from_mqtt else None
    last_hop = bool(_as_int(_row_get(row, "last_hop_mqtt", 0)))
    dest_is_bot = (not from_mqtt) and tid in bots
    legs: List[Dict[str, Any]] = []
    reply = tr_row_is_reply(row)
    if not reply and not from_mqtt and fid in bots:
        # Eigene Anfrage beim Absenden: noch keine Beobachtung, auch wenn eine Route dransteht.
        return []
    if reply:
        requester, target = tid, fid
        legs.append(
            _leg(
                direction="fwd", start=requester, hops=route, snr=snr_t, end=target,
                always_complete=True, delivered_to_bot=False, rf_only=False, last_hop_mqtt=False,
            )
        )
        legs.append(
            _leg(
                direction="back", start=target, hops=back, snr=snr_b, end=requester,
                always_complete=False, delivered_to_bot=dest_is_bot, rf_only=from_mqtt,
                last_hop_mqtt=last_hop and dest_is_bot, heard_by=gateway,
            )
        )
    else:
        legs.append(
            _leg(
                direction="fwd", start=fid, hops=route, snr=snr_t, end=tid,
                always_complete=False, delivered_to_bot=dest_is_bot, rf_only=from_mqtt,
                last_hop_mqtt=last_hop and dest_is_bot, heard_by=gateway,
            )
        )
    return [leg for leg in legs if len(leg["nodes"]) >= 2]


def _better_via(new: str, old: Optional[str]) -> bool:
    return old is None or _VIA_RANK.get(new, 0) > _VIA_RANK.get(old, 0)


def build_tr_sessions(rows: Sequence[Any], bot_ids: Optional[Set[int]] = None) -> List[Dict[str, Any]]:
    """Beobachtungen zu Traceroutes zusammenfassen, neueste zuerst.

    Altbestand ohne Paket-IDs: wie bisher eine Traceroute je Node-Paar (hop-reichste Zeile).
    """
    bots = bot_ids or set()
    grouped: Dict[tuple, List[Any]] = {}
    order: List[tuple] = []
    legacy: List[Any] = []
    for row in rows:
        key = tr_session_key(row)
        if key is None:
            legacy.append(row)
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)
    for row in merge_traceroute_rows(legacy, bot_ids=bots):
        fid = int(row["from_id"])
        tid = int(row["to_id"] or 0)
        requester, target = (tid, fid) if tr_row_is_reply(row) else (fid, tid)
        key = (requester, target, 0, id(row))
        grouped[key] = [row]
        order.append(key)

    sessions: List[Dict[str, Any]] = []
    for key in order:
        group = grouped[key]
        requester, target, sid = int(key[0]), int(key[1]), int(key[2])
        legs: List[Dict[str, Any]] = []
        seen_legs: Set[tuple] = set()
        has_reply = False
        back_complete = False
        fwd_complete = False
        sources: Set[str] = set()
        gateways: Set[int] = set()
        involved: Set[int] = {requester, target}
        ts_values: List[float] = []
        for row in group:
            ts_values.append(float(_row_get(row, "ts", 0.0)))
            source = str(_row_get(row, "source", "radio"))
            sources.add("mqtt" if source == "mqtt" else "radio")
            gw = _as_int(_row_get(row, "gateway_id"))
            if gw:
                gateways.add(gw)
            if tr_row_is_reply(row):
                has_reply = True
            for leg in tr_row_legs(row, bots):
                for nid in leg["nodes"]:
                    if nid is not None:
                        involved.add(int(nid))
                if leg["dir"] == "fwd" and leg["complete"]:
                    fwd_complete = True
                if leg["dir"] == "back" and leg["complete"]:
                    back_complete = True
                sig = (leg["dir"], tuple(leg["nodes"]), tuple(leg["vias"]))
                if sig in seen_legs:
                    continue
                seen_legs.add(sig)
                legs.append(leg)
        sessions.append(
            {
                "requester": requester,
                "target": target,
                "sid": sid,
                "key": f"{requester:x}-{target:x}-{sid:x}" if sid else f"{requester:x}-{target:x}",
                "ts_first": min(ts_values) if ts_values else 0.0,
                "ts_last": max(ts_values) if ts_values else 0.0,
                "observations": len(group),
                "legs": legs,
                "has_reply": has_reply,
                "fwd_complete": fwd_complete,
                "back_complete": back_complete,
                "sources": sorted(sources),
                "gateways": sorted(gateways),
                "scope": "bot" if (involved & bots) else "overheard",
            }
        )
    sessions.sort(key=lambda s: s["ts_last"], reverse=True)
    return sessions


def tr_session_segments(
    session: Dict[str, Any],
    *,
    pos_by_id: Dict[int, tuple],
    bot_ids: Set[int],
    bot_center: Dict[str, float],
    include_mqtt: bool,
) -> List[Dict[str, Any]]:
    """Zeichenbare Kanten einer Traceroute.

    - ``via`` je Kante: ``rf``, ``mqtt``, ``heard`` (ein Gateway hat das Paket über Funk
      gehört; ob es auf der Route weiterging, ist nicht belegt), ``unknown`` (kein SNR-Wert)
      oder ``gap`` (dazwischen lag mindestens ein Hop, der unbekannt ist oder keine Position hat).
    - Ohne ``include_mqtt`` entfallen die MQTT-Kanten; die Funk-Abschnitte davor und
      danach bleiben als getrennte Teilstrecken stehen.
    - Jede gerichtete Kante einmal; ein Rückweg auf denselben Kanten wie der Hinweg
      wird nicht doppelt gezeichnet.
    """
    clat = float(bot_center.get("lat") or 0)
    clon = float(bot_center.get("lon") or 0)

    def _pos(nid: Optional[int]) -> Optional[tuple]:
        if nid is None:
            return None
        if nid in bot_ids:
            return (clat, clon)
        pos = pos_by_id.get(nid)
        if not pos or pos[0] is None or pos[1] is None:
            return None
        return (float(pos[0]), float(pos[1]))

    best: Dict[tuple, Dict[str, Any]] = {}
    order: List[tuple] = []
    for leg in session.get("legs") or []:
        nodes = leg["nodes"]
        vias = leg["vias"]
        prev: Optional[int] = None
        prev_pos: Optional[tuple] = None
        gap = False
        for i, nid in enumerate(nodes):
            pos = _pos(nid)
            if pos is None:
                if i > 0:
                    gap = True
                continue
            if prev is not None and prev != nid:
                via = "gap" if gap else (vias[i - 1] if i - 1 < len(vias) else "unknown")
                key = (leg["dir"], prev, nid)
                cur = best.get(key)
                if cur is None:
                    order.append(key)
                if _better_via(via, cur["via"] if cur else None):
                    best[key] = {
                        "dir": leg["dir"],
                        "via": via,
                        "a": {"id": prev, "lat": prev_pos[0], "lon": prev_pos[1]},
                        "b": {"id": nid, "lat": pos[0], "lon": pos[1]},
                    }
            prev, prev_pos, gap = nid, pos, False
    fwd_pairs = {
        (min(k[1], k[2]), max(k[1], k[2])) for k in order if k[0] == "fwd"
    }
    out: List[Dict[str, Any]] = []
    for key in order:
        seg = best[key]
        if seg["via"] == "mqtt" and not include_mqtt:
            continue
        if key[0] == "back" and (min(key[1], key[2]), max(key[1], key[2])) in fwd_pairs:
            continue
        out.append(seg)
    return out


def latest_tr_sessions(sessions: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Je Richtung (Anfragender → Ziel) nur die neueste Traceroute behalten.

    Wer dieselbe Strecke mehrfach nacheinander prüft, erzeugt jedes Mal eine neue Traceroute.
    Gezeigt wird der aktuelle Stand; ``repeats`` nennt, wie viele es im Fenster waren.
    Erwartet die Reihenfolge von ``build_tr_sessions`` (neueste zuerst).
    """
    out: List[Dict[str, Any]] = []
    by_pair: Dict[tuple, Dict[str, Any]] = {}
    for session in sessions:
        pair = (int(session["requester"]), int(session["target"]))
        kept = by_pair.get(pair)
        if kept is None:
            session["repeats"] = 1
            by_pair[pair] = session
            out.append(session)
        else:
            kept["repeats"] += 1
    return out


# Einmal vergebene Farben je Richtung (Anfragender → Ziel), damit eine Traceroute ihre Farbe
# über die Abfragen hinweg behält — auch wenn ältere aus dem Fenster fallen oder dieselbe
# Strecke erneut geprüft wird. Nur im Prozess, begrenzt.
_TR_COLOR_MEMORY: "Dict[tuple, int]" = {}
_TR_COLOR_MEMORY_MAX = 512


def reset_tr_color_memory_for_tests() -> None:
    _TR_COLOR_MEMORY.clear()


def assign_tr_colors(
    sessions: Sequence[Dict[str, Any]],
    count: int = TR_COLOR_COUNT,
    edges_by_key: Optional[Dict[str, Set[tuple]]] = None,
) -> None:
    """Jeder Traceroute einen Farbindex geben (``color``).

    Reihenfolge der Wünsche: nicht dieselbe Farbe wie eine Traceroute auf derselben Strecke,
    dann die am wenigsten benutzte Farbe, dann der kleinste Index — die Palette ist nach
    Unterscheidbarkeit sortiert, wenige Traceroutes bekommen also die klarsten Farben. Bis zu
    ``count`` Traceroutes sind damit alle verschieden; darüber wiederholen sich Farben
    gleichmäßig, aber nie nebeneinander auf einer Strecke, solange es sich vermeiden lässt.
    ``edges_by_key``: je Traceroute (``key``) die ungerichteten Kanten, die sie zeichnet.
    """
    edges_by_key = edges_by_key or {}
    usage = [0] * count
    assigned: List[tuple] = []  # (Kanten, Farbe) der bereits versorgten Traceroutes

    def _pair(session: Dict[str, Any]) -> tuple:
        return (int(session.get("requester") or 0), int(session.get("target") or 0))

    def _take(session: Dict[str, Any], idx: int) -> None:
        session["color"] = idx
        usage[idx] += 1
        assigned.append((edges_by_key.get(str(session.get("key")), set()), idx))
        _TR_COLOR_MEMORY[_pair(session)] = idx

    ordered = sorted(sessions, key=lambda s: (s.get("ts_first", 0.0), s.get("key", "")))
    fresh: List[Dict[str, Any]] = []
    for session in ordered:
        known = _TR_COLOR_MEMORY.get(_pair(session))
        if known is not None and 0 <= known < count:
            _take(session, known)
        else:
            fresh.append(session)
    for session in fresh:
        edges = edges_by_key.get(str(session.get("key")), set())

        def _rank(idx: int) -> tuple:
            clashes = sum(1 for other_edges, color in assigned if color == idx and edges & other_edges)
            return (clashes, usage[idx], idx)

        _take(session, min(range(count), key=_rank))
    while len(_TR_COLOR_MEMORY) > _TR_COLOR_MEMORY_MAX:
        _TR_COLOR_MEMORY.pop(next(iter(_TR_COLOR_MEMORY)))
