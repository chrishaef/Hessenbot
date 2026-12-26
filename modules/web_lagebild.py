# Public Lagebild radar page + JSON API (mesh_store-backed).
from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional

from modules.log import logger

PORTAL_AREA_LAGEBILD = "lagebild"
_ROUTER_ROLES = frozenset({2, 3, 4, 11})  # ROUTER, ROUTER_CLIENT, REPEATER, ROUTER_LATE
_CENTER_TTL_S = 45.0
_NODES_ROW_CAP = 500
_UNPOSITIONED_CAP = 40
_COORD_DECIMALS = 5  # full precision, logged-in viewers only
_DIST_DECIMALS = 1  # distance to the bot in the public JSON: 0.1 km
_center_cache: Dict[str, Any] = {"ts": 0.0, "value": None}


def _round_coord(value: Optional[float], digits: int = _COORD_DECIMALS) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), int(digits))


def _coord_decimals(precise: bool) -> tuple[int, int]:
    """(digits for nodes, digits for the bot's own position) in the Lagebild JSON."""
    try:
        from modules.admin_web_ops import public_coord_decimals

        return public_coord_decimals(viewer_authenticated=bool(precise))
    except Exception:
        return (_COORD_DECIMALS, _COORD_DECIMALS) if precise else (3, 2)


def public_view_center(mode: Optional[str] = None, *, precise: bool = False) -> Dict[str, Any]:
    """View centre for the public JSON; a bot-centred view is rounded like the bot position."""
    node_digits, bot_digits = _coord_decimals(precise)
    center = resolve_view_center(mode)
    digits = bot_digits if center.get("mode") == "bot" else node_digits
    return {
        "lat": _round_coord(float(center["lat"]), digits),
        "lon": _round_coord(float(center["lon"]), digits),
        "node_id": center.get("node_id", 0),
        "mode": center.get("mode", "bot"),
    }


def reset_bot_center_cache_for_tests() -> None:
    _center_cache["ts"] = 0.0
    _center_cache["value"] = None


def lagebild_enabled(settings: Any = None) -> bool:
    if settings is None:
        import modules.settings as settings  # noqa: A001
    return bool(getattr(settings, "lagebild_enabled", True))


def lagebild_access_mode(settings: Any = None) -> str:
    if settings is None:
        import modules.settings as settings  # noqa: A001
    mode = str(getattr(settings, "lagebild_access", "public") or "public").strip().lower()
    return mode if mode in ("public", "users") else "public"


def lagebild_access_allowed(*, current_user: Any = None, settings: Any = None) -> bool:
    """Default public. When access=users, require login + lagebild permission (admins yes)."""
    if not lagebild_enabled(settings):
        return False
    if lagebild_access_mode(settings) == "public":
        return True
    try:
        if current_user is None or not getattr(current_user, "is_authenticated", False):
            return False
        if getattr(current_user, "is_bootstrap_admin", False) or getattr(
            current_user, "role", ""
        ) == "administrator":
            return True
        can = getattr(current_user, "can_access", None)
        if callable(can):
            return bool(can(PORTAL_AREA_LAGEBILD))
        perms = getattr(current_user, "permissions", None) or {}
        return str(perms.get(PORTAL_AREA_LAGEBILD) or "") in ("ro", "rw")
    except Exception:
        return False


def show_lagebild_nav(*, current_user: Any = None, settings: Any = None) -> bool:
    return lagebild_access_allowed(current_user=current_user, settings=settings)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _bbox_around(clat: float, clon: float, radius_km: float) -> tuple[float, float, float, float]:
    """Lat/lon box with ~15% pad so Haversine edge cases stay inside SQL prefilter."""
    pad_km = max(1.0, float(radius_km) * 1.15)
    dlat = pad_km / 111.32
    cos_lat = max(0.2, abs(math.cos(math.radians(clat))))
    dlon = pad_km / (111.32 * cos_lat)
    return clat - dlat, clat + dlat, clon - dlon, clon + dlon


def resolve_bot_center() -> Dict[str, Any]:
    """Center of the radar: live radio position, else config lat/lon.

    ``fetch_local_node_settings`` returns ``(err, dict)`` — never treat the
    tuple as a settings dict. Result is cached briefly to avoid radio I/O on
    every public API poll.
    """
    import modules.settings as st

    now = time.time()
    cached = _center_cache.get("value")
    if cached is not None and (now - float(_center_cache.get("ts") or 0.0)) < _CENTER_TTL_S:
        return dict(cached)

    lat = float(getattr(st, "latitudeValue", 50.0) or 50.0)
    lon = float(getattr(st, "longitudeValue", 9.0) or 9.0)
    node_id = 0
    try:
        from modules.admin_web_ops import fetch_local_node_settings

        err, info = fetch_local_node_settings(1)
        if not err and isinstance(info, dict):
            if info.get("latitude") is not None:
                lat = float(info["latitude"])
            if info.get("longitude") is not None:
                lon = float(info["longitude"])
            node_id = int(info.get("node_num") or 0)
        else:
            import modules.system as sm

            node_id = int(sm.__dict__.get("myNodeNum1") or 0)
    except Exception:
        logger.debug("System: lagebild center fallback to config lat/lon", exc_info=True)
        try:
            import modules.system as sm

            node_id = int(sm.__dict__.get("myNodeNum1") or 0)
        except Exception:
            node_id = 0
    result = {"lat": lat, "lon": lon, "node_id": node_id}
    _center_cache["ts"] = now
    _center_cache["value"] = dict(result)
    return result


def resolve_view_center(mode: Optional[str] = None) -> Dict[str, Any]:
    """Mittelpunkt der Ansicht — nicht zwingend der Bot.

    ``region`` (Default): fester Mittelpunkt aus ``[lagebild] viewLat/viewLon``
    (Hessen-Mitte), damit das ganze Land den Scope füllt. ``bot``: Radar um den Bot.
    ``node_id`` ist immer die Bot-Node (Frontend erkennt daran den Bot).
    """
    import modules.settings as st

    bot = resolve_bot_center()
    m = str(mode or getattr(st, "lagebild_view_center", "region") or "region").strip().lower()
    if m != "bot":
        try:
            lat = float(getattr(st, "lagebild_view_lat", 50.53))
            lon = float(getattr(st, "lagebild_view_lon", 9.15))
            return {"lat": lat, "lon": lon, "node_id": bot.get("node_id", 0), "mode": "region"}
        except (TypeError, ValueError):
            pass
    return {"lat": bot["lat"], "lon": bot["lon"], "node_id": bot.get("node_id", 0), "mode": "bot"}


TILE_REGION_RADIUS_KM = 180


def tile_anchor(z: int, x: int, y: int) -> Dict[str, Any]:
    """Kachel-Region: 180 km um den Bot ODER um das Regionszentrum.

    Die Karte muss beide Ansichten bedienen (Bot- und Hessen-zentriert), bleibt
    aber auf diese zwei Kreise begrenzt (kein offener Tile-Proxy).
    """
    from modules.lagebild_tiles import tile_in_bot_region

    bot = resolve_bot_center()
    region = resolve_view_center("region")
    for anchor in (bot, region):
        try:
            if tile_in_bot_region(
                z, x, y,
                lat=float(anchor["lat"]),
                lon=float(anchor["lon"]),
                radius_km=float(TILE_REGION_RADIUS_KM),
            ):
                return {"lat": float(anchor["lat"]), "lon": float(anchor["lon"])}
        except Exception:
            continue
    return {"lat": float(bot["lat"]), "lon": float(bot["lon"])}


def _clamp_radius_km(raw: Any, default: int = 75) -> int:
    # 180 km from a central-Hessen bot covers the whole state (N tip ~175 km).
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = default
    return max(30, min(180, val))


def _parse_window_seconds(*, window_min: Any = None, window_s: Any = None) -> int:
    from modules.lagebild_radar_geo import parse_window_seconds

    return parse_window_seconds(window_min=window_min, window_s=window_s)


def _active_mesh_store():
    try:
        import modules.settings as st
        from modules.mesh_store.ingest import _active_store
        from modules.mesh_store.store import MeshStore, MeshStoreConfig, config_from_module_settings

        store = _active_store()
        if store is not None:
            return store
        if not getattr(st, "mesh_store_enabled", False):
            return None
        # Read-only open even if writer not started in this process (e.g. tests).
        cfg = config_from_module_settings(st)
        if not cfg.enabled:
            return None
        path_store = MeshStore(cfg)
        return path_store
    except Exception:
        logger.debug("System: lagebild mesh_store unavailable", exc_info=True)
        return None


def _mqtt_listener_status() -> Dict[str, Any]:
    """Zustand des MQTT-Mithörers für die Statuszeile (ohne Zugangsdaten)."""
    try:
        from modules.mqtt_listener import status

        info = status()
        return {
            "enabled": bool(info.get("enabled")),
            "connected": bool(info.get("connected")),
            "last_traceroute_ts": info.get("last_traceroute_ts"),
        }
    except Exception:
        return {"enabled": False, "connected": False, "last_traceroute_ts": None}


def collect_lagebild_payload(
    *,
    window_s: int = 3600,
    window_min: Optional[int] = None,
    radius_km: int = 75,
    include_mqtt: bool = False,
    detail: int = 100,
    live: bool = True,  # ignored; kept for call-site compatibility
    center_mode: Optional[str] = None,
    precise: bool = False,
) -> Dict[str, Any]:
    """Lagebild JSON. ``precise`` (logged-in viewer) keeps 5 decimals; the default
    public view rounds coordinates (3 decimals, bot per fuzz settings) and
    gives distances in 0.1 km steps."""
    import modules.settings as st

    _ = live
    node_digits, bot_digits = _coord_decimals(precise)
    window_s = _parse_window_seconds(
        window_min=window_min,
        window_s=window_s if window_min is None else None,
    )
    radius_km = _clamp_radius_km(radius_km, int(getattr(st, "lagebild_radius_km", 75) or 75))
    detail = max(0, min(100, int(detail)))
    include_mqtt = bool(include_mqtt)
    # center = Ansichtsmittelpunkt (Region oder Bot); bot = echte Bot-Position.
    bot = resolve_bot_center()
    center = resolve_view_center(center_mode)
    bot_public = {
        "lat": _round_coord(float(bot["lat"]), bot_digits),
        "lon": _round_coord(float(bot["lon"]), bot_digits),
        "node_id": bot.get("node_id", 0),
    }
    center_digits = bot_digits if center.get("mode") == "bot" else node_digits
    opacity = int(getattr(st, "lagebild_map_opacity_default", 45) or 45)
    opacity = max(0, min(100, opacity))
    now = time.time()
    cut = now - float(window_s)

    center_public = {
        "lat": _round_coord(float(center["lat"]), center_digits),
        "lon": _round_coord(float(center["lon"]), center_digits),
        "node_id": center.get("node_id", 0),
    }
    from modules.lagebild_tiles import map_payload_fields

    map_info = map_payload_fields(
        center=center_public,
        radius_km=radius_km,
        detail=detail,
        opacity=opacity,
        settings=st,
    )
    empty = {
        "ts": now,
        "live": True,
        "window_s": window_s,
        "window_min": int(round(window_s / 60)),
        "radius_km": radius_km,
        "include_mqtt": include_mqtt,
        "detail": detail,
        "center": center_public,
        "center_mode": center.get("mode", "bot"),
        "bot": bot_public,
        "nodes": [],
        "nodes_unpositioned": [],
        "events": [],
        "stats": {
            "nodes_on_map": 0,
            "nodes_unpositioned": 0,
            "last_packet_ts": None,
            "packets_without_position": 0,
            "store_enabled": bool(getattr(st, "mesh_store_enabled", False)),
        },
        "map": map_info,
    }

    store = _active_mesh_store()
    if store is None:
        return empty

    try:
        conn = store.connect_readonly()
    except Exception:
        logger.debug("System: lagebild DB open failed", exc_info=True)
        return empty

    try:
        mqtt_clause = "" if include_mqtt else " AND o.via_mqtt = 0"
        # Packets without position: always total in window (plan recommendation).
        without_pos = conn.execute(
            "SELECT COUNT(*) AS c FROM packet_observations o "
            "LEFT JOIN nodes n ON n.node_id = o.from_id "
            "WHERE o.ts >= ? AND NOT ("
            "  (o.from_lat IS NOT NULL AND o.from_lon IS NOT NULL) "
            "  OR (n.lat IS NOT NULL AND n.lon IS NOT NULL)"
            ")",
            (cut,),
        ).fetchone()["c"]
        last_row = conn.execute(
            "SELECT MAX(ts) AS t FROM packet_observations WHERE ts >= ?",
            (cut,),
        ).fetchone()
        last_packet_ts = float(last_row["t"]) if last_row and last_row["t"] is not None else None

        clat, clon = float(center["lat"]), float(center["lon"])
        lat_min, lat_max, lon_min, lon_max = _bbox_around(clat, clon, radius_km)

        from modules.lagebild_lines import (
            OVERHEARD_DETAIL_MIN,
            TR_ROW_LIMIT,
            TR_SESSION_LIMIT_BOT,
            TR_SESSION_LIMIT_OVERHEARD,
            assign_tr_colors,
            build_tr_sessions,
            event_station_ids,
            latest_tr_sessions,
            line_class,
            tr_session_segments,
        )
        from modules.mesh_store.ingest import local_bot_node_ids

        bot_ids = local_bot_node_ids()
        try:
            cid = int(center.get("node_id") or 0)
        except (TypeError, ValueError):
            cid = 0
        if cid:
            bot_ids.add(cid)
        blat, blon = float(bot["lat"]), float(bot["lon"])
        bot_center = {"lat": blat, "lon": blon}

        def _pub(value: Any, node_id: Any = None) -> Optional[float]:
            # Die eigene Position des Bots wird überall gleich grob ausgegeben,
            # auch wenn er als Node, Absender oder Traceroute-Ecke auftaucht.
            if value is None:
                return None
            is_bot = False
            try:
                is_bot = node_id is not None and int(node_id) in bot_ids
            except (TypeError, ValueError):
                is_bot = False
            return _round_coord(float(value), bot_digits if is_bot else node_digits)

        def _dist_to_bot(lat_v: float, lon_v: float, node_id: Any = None) -> float:
            # Abstand aus den ausgegebenen (gerundeten) Koordinaten: genaue Abstände
            # zu mehreren Nodes würden die unscharfe Bot-Position wieder verraten.
            if precise:
                return round(_haversine_km(blat, blon, lat_v, lon_v), 2)
            return round(
                _haversine_km(
                    float(bot_public["lat"]),
                    float(bot_public["lon"]),
                    float(_pub(lat_v, node_id)),
                    float(_pub(lon_v, node_id)),
                ),
                _DIST_DECIMALS,
            )

        event_limit = 80 + int(detail) * 4  # 80–480 non-TR
        # Pos + BBox in SQL so LIMIT applies after discarding null/far rows (W2).
        # Traceroutes come from traceroute_paths (no from_lat drop).
        obs_cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
        }
        ack_sel = "o.ack_state, " if "ack_state" in obs_cols else "NULL AS ack_state, "
        obs_rows = conn.execute(
            "SELECT o.id, o.ts, o.from_id, o.to_id, o.port, o.hops, o.via_mqtt, "
            f"{ack_sel}"
            "o.direct_rf, o.directed, "
            "o.from_lat, o.from_lon, o.to_lat, o.to_lon, "
            "COALESCE(o.from_lat, fn.lat) AS eff_from_lat, "
            "COALESCE(o.from_lon, fn.lon) AS eff_from_lon, "
            "COALESCE(o.to_lat, tn.lat) AS eff_to_lat, "
            "COALESCE(o.to_lon, tn.lon) AS eff_to_lon "
            f"FROM packet_observations o "
            "LEFT JOIN nodes fn ON fn.node_id = o.from_id "
            "LEFT JOIN nodes tn ON tn.node_id = o.to_id "
            f"WHERE o.ts >= ?{mqtt_clause} "
            "AND o.port != 'TRACEROUTE' "
            "AND COALESCE(o.from_lat, fn.lat) IS NOT NULL "
            "AND COALESCE(o.from_lon, fn.lon) IS NOT NULL "
            "AND COALESCE(o.from_lat, fn.lat) BETWEEN ? AND ? "
            "AND COALESCE(o.from_lon, fn.lon) BETWEEN ? AND ? "
            "ORDER BY o.ts DESC LIMIT ?",
            (cut, lat_min, lat_max, lon_min, lon_max, event_limit),
        ).fetchall()

        # Traceroutes: alle Beobachtungen im Fenster, vom Funk-Node und vom MQTT-Mithörer.
        # Nicht nach obs.via_mqtt filtern — welche Abschnitte gezeichnet werden,
        # entscheidet tr_session_segments(include_mqtt=…) je Kante.
        tr_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(traceroute_paths)").fetchall()
        }

        def _tr_col(name: str, fallback: str) -> str:
            return f"t.{name}" if name in tr_cols else f"{fallback} AS {name}"

        tr_raw_rows = conn.execute(
            "SELECT t.id, t.obs_id, t.ts, t.from_id, t.to_id, t.route_json, t.route_back_json, "
            "t.snr_towards_json, t.snr_back_json, "
            f"{_tr_col('packet_id', 'NULL')}, {_tr_col('request_id', 'NULL')}, "
            f"{_tr_col('gateway_id', 'NULL')}, {_tr_col('source', chr(39) + 'radio' + chr(39))}, "
            "o.via_mqtt, o.last_hop_mqtt, o.hops, o.direct_rf "
            "FROM traceroute_paths t "
            "LEFT JOIN packet_observations o ON o.id = t.obs_id "
            "WHERE t.ts >= ? ORDER BY t.ts DESC LIMIT ?",
            (cut, TR_ROW_LIMIT),
        ).fetchall()
        # Dieselbe Strecke mehrfach geprüft: gezeigt wird je Richtung die neueste Traceroute.
        tr_all = latest_tr_sessions(build_tr_sessions(tr_raw_rows, bot_ids=bot_ids))
        oh_limit = 0 if detail < OVERHEARD_DETAIL_MIN else TR_SESSION_LIMIT_OVERHEARD
        tr_sessions = [s for s in tr_all if s["scope"] == "bot"][:TR_SESSION_LIMIT_BOT]
        tr_sessions += [s for s in tr_all if s["scope"] != "bot"][:oh_limit]
        tr_row_by_session: Dict[str, Any] = {}
        for raw in tr_raw_rows:
            # Hop-Zahl und Direktfunk-Flag stammen von der Funk-Beobachtung (falls vorhanden)
            if raw["obs_id"] is None:
                continue
            for sess in tr_sessions:
                fid, tid = int(raw["from_id"]), int(raw["to_id"] or 0)
                if {fid, tid} == {sess["requester"], sess["target"]}:
                    tr_row_by_session.setdefault(sess["key"], raw)

        # Dual-path: RF in window → green; else MQTT in window → purple.
        # MQTT-off still shows Dual-Nodes that were heard on Funk in the window.
        # Prefer bare `>= ?` (NULL fails the compare) so indexes stay usable (K1).
        # Router sind Infrastruktur und bleiben dauerhaft sichtbar — unabhängig
        # vom Anzeigefenster (solange die Node-Zeile existiert, s. nodeRetainDays).
        if include_mqtt:
            node_window_sql = (
                "AND (last_heard_rf >= ? OR last_heard_mqtt >= ? "
                "OR role IN (2, 3, 4, 11))"
            )
            node_params: tuple = (cut, cut, lat_min, lat_max, lon_min, lon_max, _NODES_ROW_CAP)
        else:
            node_window_sql = (
                "AND (last_heard_rf >= ? "
                "OR role IN (2, 3, 4, 11))"
            )
            node_params = (cut, lat_min, lat_max, lon_min, lon_max, _NODES_ROW_CAP)
        node_rows = conn.execute(
            "SELECT node_id, short_name, role, lat, lon, via_mqtt, last_heard, "
            "last_heard_rf, last_heard_mqtt "
            "FROM nodes "
            "WHERE lat IS NOT NULL AND lon IS NOT NULL "
            f"{node_window_sql} "
            "AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
            "ORDER BY CASE WHEN role IN (2, 3, 4, 11) THEN 0 ELSE 1 END, "
            "last_heard DESC LIMIT ?",
            node_params,
        ).fetchall()

        nodes_out: List[Dict[str, Any]] = []
        for n in node_rows:
            nlat, nlon = float(n["lat"]), float(n["lon"])
            dist = _haversine_km(clat, clon, nlat, nlon)
            if dist > radius_km + 0.05:
                continue
            role = int(n["role"]) if n["role"] is not None else None
            is_router = role in _ROUTER_ROLES
            heard_rf = float(n["last_heard_rf"]) if n["last_heard_rf"] is not None else 0.0
            heard_mqtt = (
                float(n["last_heard_mqtt"]) if n["last_heard_mqtt"] is not None else 0.0
            )
            rf_in_window = heard_rf >= cut
            mqtt_in_window = heard_mqtt >= cut
            if not include_mqtt and not rf_in_window and not is_router:
                continue
            if include_mqtt and not rf_in_window and not mqtt_in_window and not is_router:
                continue
            # Green when Funk in window; purple only when MQTT-only in window.
            via = 0 if rf_in_window else 1
            display_heard = heard_rf if rf_in_window else (
                heard_mqtt if mqtt_in_window else float(n["last_heard"] or 0)
            )
            nodes_out.append(
                {
                    "id": int(n["node_id"]),
                    "lat": _pub(nlat, n["node_id"]),
                    "lon": _pub(nlon, n["node_id"]),
                    "role": role,
                    "short_name": n["short_name"] or "",
                    "via_mqtt": via,
                    # Dual-transport flags for split markers (both within window).
                    "rf": rf_in_window,
                    "mqtt": mqtt_in_window,
                    # False nur bei Routern, die außerhalb des Fensters gehört wurden
                    "in_window": bool(rf_in_window or mqtt_in_window),
                    "last_heard": display_heard,
                    "is_router": is_router,
                    "dist_km": _dist_to_bot(nlat, nlon, n["node_id"]),
                }
            )

        events_out: List[Dict[str, Any]] = []
        for row in obs_rows:
            flat, flon = row["eff_from_lat"], row["eff_from_lon"]
            if flat is None or flon is None:
                continue
            flat_f, flon_f = float(flat), float(flon)
            if _haversine_km(clat, clon, flat_f, flon_f) > radius_km + 0.05:
                continue
            via = int(row["via_mqtt"] or 0)
            port = str(row["port"] or "")
            to_lat = (
                float(row["eff_to_lat"]) if row["eff_to_lat"] is not None else None
            )
            to_lon = (
                float(row["eff_to_lon"]) if row["eff_to_lon"] is not None else None
            )
            from_id = int(row["from_id"])
            to_id = int(row["to_id"]) if row["to_id"] is not None else None
            directed_flag = int(row["directed"] or 0)
            lclass = line_class(
                port=port,
                from_id=from_id,
                to_id=to_id,
                directed=directed_flag,
                bot_ids=bot_ids,
            )
            direction = None
            if lclass == "directed":
                if from_id in bot_ids:
                    direction = "out"
                else:
                    direction = "in"
            ev: Dict[str, Any] = {
                "ts": float(row["ts"]),
                "from_id": from_id,
                "to_id": to_id,
                "port": port,
                "ack_state": row["ack_state"],
                "via_mqtt": via,
                "from_lat": _pub(flat_f, from_id),
                "from_lon": _pub(flon_f, from_id),
                "to_lat": _pub(to_lat, to_id),
                "to_lon": _pub(to_lon, to_id),
                "hops": int(row["hops"]) if row["hops"] is not None else None,
                "direct_rf": bool(int(row["direct_rf"] or 0)),
                "directed": lclass == "directed",
                "dir": direction,
                "line_class": lclass,
            }
            if detail < 40 and port == "TEXT_MESSAGE" and via == 1 and include_mqtt:
                if lclass != "directed":
                    continue
            events_out.append(ev)

        pos_by_id: Dict[int, tuple] = {}
        hop_ids: set[int] = set()
        for sess in tr_sessions:
            hop_ids.add(int(sess["requester"]))
            hop_ids.add(int(sess["target"]))
            for leg in sess["legs"]:
                hop_ids.update(int(n) for n in leg["nodes"] if n is not None)
        hop_ids.discard(0)
        if hop_ids:
            placeholders = ",".join("?" * len(hop_ids))
            for nr in conn.execute(
                f"SELECT node_id, lat, lon FROM nodes WHERE node_id IN ({placeholders})",
                tuple(hop_ids),
            ).fetchall():
                pos_by_id[int(nr["node_id"])] = (nr["lat"], nr["lon"])
            from modules.mesh_store.ingest import lookup_radio_nodedb

            for nid in hop_ids:
                pos = pos_by_id.get(nid)
                if pos and pos[0] is not None and pos[1] is not None:
                    continue
                ndb = lookup_radio_nodedb(nid)
                nlat, nlon = ndb.get("lat"), ndb.get("lon")
                if nlat is not None and nlon is not None:
                    pos_by_id[nid] = (float(nlat), float(nlon))

        def _vertex(v: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "id": v["id"],
                "lat": _pub(v["lat"], v["id"]),
                "lon": _pub(v["lon"], v["id"]),
            }

        def _chain(segments: List[Dict[str, Any]], direction: str) -> List[Dict[str, Any]]:
            # Eckpunkte einer Richtung in Zeichenreihenfolge (für Marker und Tooltips).
            out_v: List[Dict[str, Any]] = []
            seen_v: set[int] = set()
            for seg in segments:
                if seg["dir"] != direction:
                    continue
                for end, via in ((seg["a"], None), (seg["b"], seg["via"])):
                    if end["id"] in seen_v:
                        continue
                    seen_v.add(end["id"])
                    row_v = _vertex(end)
                    if via and out_v:
                        row_v["edge_via"] = via
                    out_v.append(row_v)
            return out_v

        shown: List[tuple] = []
        for sess in tr_sessions:
            segs = tr_session_segments(
                sess,
                pos_by_id=pos_by_id,
                bot_ids=bot_ids,
                bot_center=bot_center,
                include_mqtt=include_mqtt,
            )
            if segs:
                shown.append((sess, segs))
        assign_tr_colors(
            [sess for sess, _segs in shown],
            edges_by_key={
                sess["key"]: {
                    (min(int(seg["a"]["id"]), int(seg["b"]["id"])), max(int(seg["a"]["id"]), int(seg["b"]["id"])))
                    for seg in segs
                }
                for sess, segs in shown
            },
        )

        tr_events: List[Dict[str, Any]] = []
        hop_via_override: Dict[int, int] = {}
        # Teilen sich mehrere Traceroutes eine Strecke, bekommt jede eine eigene Spur.
        lanes: Dict[tuple, int] = {}
        for sess, segs in sorted(shown, key=lambda item: (item[0]["ts_first"], item[0]["key"])):
            taken: Dict[tuple, int] = {}
            seg_out: List[Dict[str, Any]] = []
            crosses_mqtt = False
            has_gap = False
            for seg in segs:
                a_id, b_id = int(seg["a"]["id"]), int(seg["b"]["id"])
                pair = (a_id, b_id) if a_id < b_id else (b_id, a_id)
                if pair not in taken:
                    taken[pair] = lanes.get(pair, 0)
                    lanes[pair] = taken[pair] + 1
                if seg["via"] == "mqtt":
                    crosses_mqtt = True
                    for hid in (a_id, b_id):
                        if hid not in bot_ids:
                            hop_via_override[hid] = 1
                if seg["via"] == "gap":
                    has_gap = True
                seg_out.append(
                    {
                        "dir": seg["dir"],
                        "via": seg["via"],
                        "lane": taken[pair],
                        "a": _vertex(seg["a"]),
                        "b": _vertex(seg["b"]),
                    }
                )
            requester, target = int(sess["requester"]), int(sess["target"])

            def _latlon(nid: int) -> tuple:
                if nid in bot_ids:
                    return (blat, blon)
                pos = pos_by_id.get(nid)
                if not pos or pos[0] is None or pos[1] is None:
                    return (None, None)
                return (float(pos[0]), float(pos[1]))

            req_lat, req_lon = _latlon(requester)
            tgt_lat, tgt_lon = _latlon(target)
            radio_row = tr_row_by_session.get(sess["key"])
            hops_val = None
            direct_val = False
            if radio_row is not None:
                hops_val = int(radio_row["hops"]) if radio_row["hops"] is not None else None
                direct_val = bool(int(radio_row["direct_rf"] or 0))
            any_mqtt_leg = any("mqtt" in leg["vias"] for leg in sess["legs"])
            tr_events.append(
                {
                    "ts": float(sess["ts_last"]),
                    "from_id": requester,
                    "to_id": target,
                    "port": "TRACEROUTE",
                    "via_mqtt": 0,
                    "from_lat": _pub(req_lat, requester),
                    "from_lon": _pub(req_lon, requester),
                    "to_lat": _pub(tgt_lat, target),
                    "to_lon": _pub(tgt_lon, target),
                    "hops": hops_val,
                    "direct_rf": direct_val,
                    "directed": False,
                    "dir": None,
                    "line_class": "tr",
                    "tr_scope": sess["scope"],
                    "tr_key": sess["key"],
                    "tr_color": int(sess.get("color", 0)),
                    "tr_reply": bool(sess["has_reply"]),
                    "tr_complete": bool(sess["fwd_complete"] and sess["back_complete"]),
                    "tr_parts": int(sess["observations"]),
                    "tr_repeats": int(sess.get("repeats", 1)),
                    "tr_sources": list(sess["sources"]),
                    "tr_mqtt": bool(any_mqtt_leg),
                    "tr_mqtt_shown": bool(crosses_mqtt),
                    "tr_gap": bool(has_gap),
                    "tr_ts_first": float(sess["ts_first"]),
                    "segments": seg_out,
                    "route": _chain(segs, "fwd"),
                    "route_back": _chain(segs, "back"),
                }
            )
        bot_tr = [e for e in tr_events if e.get("tr_scope") == "bot"]
        oh_tr = [e for e in tr_events if e.get("tr_scope") != "bot"]
        # Overheard first (under), Bot last (on top) — plan Z-order.
        events_out.extend(oh_tr)
        events_out.extend(bot_tr)

        by_id: Dict[int, Dict[str, Any]] = {int(n["id"]): n for n in nodes_out}
        for nid, via_f in hop_via_override.items():
            if nid in by_id and via_f:
                by_id[nid]["via_mqtt"] = 1
        needed: set[int] = set()
        for ev in events_out:
            for nid in event_station_ids(ev, bot_ids):
                if nid not in by_id:
                    needed.add(nid)
        if needed:
            placeholders = ",".join("?" * len(needed))
            extra = conn.execute(
                "SELECT node_id, short_name, role, lat, lon, via_mqtt, last_heard, "
                "last_heard_rf, last_heard_mqtt "
                f"FROM nodes WHERE node_id IN ({placeholders}) "
                "AND lat IS NOT NULL AND lon IS NOT NULL",
                tuple(needed),
            ).fetchall()
            extra_map = {int(n["node_id"]): n for n in extra}
            for ev in events_out:
                for nid in event_station_ids(ev, bot_ids):
                    if nid in by_id:
                        continue
                    n = extra_map.get(nid)
                    lat_v = lon_v = None
                    short = ""
                    role = None
                    via = int(hop_via_override.get(nid) or ev.get("via_mqtt") or 0)
                    if n is not None:
                        lat_v, lon_v = float(n["lat"]), float(n["lon"])
                        short = n["short_name"] or ""
                        role = int(n["role"]) if n["role"] is not None else None
                    elif ev.get("from_id") == nid:
                        lat_v, lon_v = ev.get("from_lat"), ev.get("from_lon")
                    elif ev.get("to_id") == nid:
                        lat_v, lon_v = ev.get("to_lat"), ev.get("to_lon")
                    else:
                        for hop in list(ev.get("route") or []) + list(ev.get("route_back") or []):
                            if isinstance(hop, dict) and hop.get("id") == nid:
                                lat_v, lon_v = hop.get("lat"), hop.get("lon")
                                break
                    if lat_v is None or lon_v is None:
                        continue
                    dist = _haversine_km(clat, clon, float(lat_v), float(lon_v))
                    if dist > radius_km + 0.05:
                        continue
                    is_router = role in _ROUTER_ROLES if role is not None else False
                    by_id[nid] = {
                        "id": nid,
                        "lat": _pub(lat_v, nid),
                        "lon": _pub(lon_v, nid),
                        "role": role,
                        "short_name": short,
                        "via_mqtt": via,
                        "last_heard": float(ev.get("ts") or now),
                        "is_router": is_router,
                        "dist_km": _dist_to_bot(float(lat_v), float(lon_v), nid),
                    }
            nodes_out = list(by_id.values())
        else:
            nodes_out = list(by_id.values())

        # Gehört, aber ohne Position: fürs Rand-Radar. Kein BBox-Filter möglich.
        if include_mqtt:
            unpos_window_sql = "(last_heard_rf >= ? OR last_heard_mqtt >= ?)"
            unpos_params: tuple = (cut, cut, _UNPOSITIONED_CAP)
        else:
            unpos_window_sql = "last_heard_rf >= ?"
            unpos_params = (cut, _UNPOSITIONED_CAP)
        unpos_rows = conn.execute(
            "SELECT node_id, short_name, long_name, role, hops_away, last_heard, "
            "last_heard_rf, last_heard_mqtt FROM nodes "
            "WHERE (lat IS NULL OR lon IS NULL) "
            f"AND {unpos_window_sql} "
            "ORDER BY last_heard DESC LIMIT ?",
            unpos_params,
        ).fetchall()
        unpositioned_out: List[Dict[str, Any]] = []
        for n in unpos_rows:
            heard_rf = float(n["last_heard_rf"]) if n["last_heard_rf"] is not None else 0.0
            heard_mqtt = (
                float(n["last_heard_mqtt"]) if n["last_heard_mqtt"] is not None else 0.0
            )
            rf_w = heard_rf >= cut
            mqtt_w = heard_mqtt >= cut
            role = int(n["role"]) if n["role"] is not None else None
            unpositioned_out.append(
                {
                    "id": int(n["node_id"]),
                    "short_name": n["short_name"] or "",
                    "long_name": n["long_name"] or "",
                    "hops_away": int(n["hops_away"]) if n["hops_away"] is not None else None,
                    "role": role,
                    "is_router": role in _ROUTER_ROLES,
                    "rf": rf_w,
                    "mqtt": mqtt_w,
                    "via_mqtt": 0 if rf_w else 1,
                    "last_heard": float(n["last_heard"] or 0),
                }
            )

        return {
            "ts": now,
            "live": True,
            "window_s": window_s,
            "window_min": int(round(window_s / 60)),
            "radius_km": radius_km,
            "include_mqtt": include_mqtt,
            "detail": detail,
            "center": center_public,
            "center_mode": center.get("mode", "bot"),
            "bot": bot_public,
            "nodes": nodes_out,
            "nodes_unpositioned": unpositioned_out,
            "events": events_out,
            "stats": {
                "nodes_on_map": len(nodes_out),
                "nodes_unpositioned": len(unpositioned_out),
                "last_packet_ts": last_packet_ts,
                "packets_without_position": int(without_pos),
                "store_enabled": True,
                "traceroutes": len(tr_events),
                "mqtt_listener": _mqtt_listener_status(),
            },
            "map": map_info,
        }
    finally:
        try:
            conn.close()
        except Exception:
            pass


def render_lagebild_page(*, settings: Any = None) -> str:
    import modules.settings as st

    settings = settings or st
    radius = _clamp_radius_km(getattr(settings, "lagebild_radius_km", 135), 135)
    opacity = max(0, min(100, int(getattr(settings, "lagebild_map_opacity_default", 45) or 45)))
    center_bot_chk = (
        " checked"
        if str(getattr(settings, "lagebild_view_center", "region")).lower() == "bot"
        else ""
    )
    return f"""
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css" crossorigin="">
<link rel="stylesheet" href="/static/vendor/maplibre/maplibre-gl.css">
<link rel="stylesheet" href="/static/portal/lagebild.css?v=25">
<div class="lagebild" id="lagebild-root"
     data-api="/api/public/lagebild"
     data-radius="{radius}"
     data-opacity="{opacity}">
  <div class="lagebild-controls" role="toolbar" aria-label="Lagebild Steuerung">
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-window" id="lagebild-window-label">Anzeige 60 min</label>
      <input type="range" id="lagebild-window" min="1" max="90" step="1" value="60">
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-map-opacity" id="lagebild-map-label">Karte {opacity} %</label>
      <input type="range" id="lagebild-map-opacity" min="0" max="100" step="5" value="{opacity}">
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-radius" id="lagebild-radius-label">Radius {radius} km</label>
      <input type="range" id="lagebild-radius" min="30" max="180" step="5" value="{radius}">
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--checks">
      <div class="form-check">
        <input class="form-check-input" type="checkbox" id="lagebild-mqtt">
        <label class="form-check-label" for="lagebild-mqtt">MQTT einbeziehen</label>
      </div>
      <div class="form-check">
        <input class="form-check-input" type="checkbox" id="lagebild-center-bot"{center_bot_chk}>
        <label class="form-check-label" for="lagebild-center-bot">Auf Bot zentrieren</label>
      </div>
    </div>
  </div>
  <div class="lagebild-scope-wrap">
    <div class="lagebild-basemap" id="lagebild-basemap" aria-hidden="true"
         data-opacity="{opacity / 100:.2f}"></div>
    <canvas id="lagebild-canvas" width="900" height="900" aria-label="Lagebild Radar"></canvas>
    <div class="lagebild-n" aria-hidden="true">N</div>
  </div>
  <div class="lagebild-tooltip" id="lagebild-tooltip" role="tooltip" hidden></div>
  <section class="lagebild-unpos lagebild-trlist" aria-labelledby="lagebild-tr-title">
    <h3 class="lagebild-unpos-title" id="lagebild-tr-title">
      Traceroutes <span class="lagebild-unpos-count" id="lagebild-tr-count">0</span>
    </h3>
    <div class="lagebild-unpos-scroll">
      <table class="lagebild-unpos-table lagebild-tr-table" id="lagebild-tr-table" hidden>
        <thead>
          <tr><th>Farbe</th><th>Von → Nach</th><th>Stand</th><th>Weg</th><th>Pakete</th><th>Zuletzt</th></tr>
        </thead>
        <tbody id="lagebild-tr-body"></tbody>
      </table>
    </div>
    <p class="lagebild-unpos-empty" id="lagebild-tr-empty">Keine Traceroutes im Fenster.</p>
  </section>
  <section class="lagebild-unpos" aria-labelledby="lagebild-unpos-title">
    <h3 class="lagebild-unpos-title" id="lagebild-unpos-title">
      Gehört · ohne Position <span class="lagebild-unpos-count" id="lagebild-unpos-count">0</span>
    </h3>
    <div class="lagebild-unpos-scroll">
      <table class="lagebild-unpos-table" id="lagebild-unpos-table" hidden>
        <thead>
          <tr><th>Node</th><th>ID</th><th>Typ</th><th>Weg</th><th>Hops</th><th>Zuletzt gehört</th></tr>
        </thead>
        <tbody id="lagebild-unpos-body"></tbody>
      </table>
    </div>
    <p class="lagebild-unpos-empty" id="lagebild-unpos-empty">Keine Nodes ohne Position im Fenster.</p>
  </section>
  <ul class="lagebild-legend" aria-label="Legende">
    <li><svg class="lagebild-leg-tower" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 5v10M8 6l-4 9M8 6l4 9M5.6 11.5h4.8" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><circle cx="8" cy="4" r="1.5" fill="currentColor"/><path d="M4.6 1.6a4.6 4.6 0 0 0 0 4.8M11.4 1.6a4.6 4.6 0 0 1 0 4.8" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round"/></svg> Bot</li>
    <li><span class="lagebild-leg-node" aria-hidden="true"></span> Node (HF)</li>
    <li><span class="lagebild-leg-router" aria-hidden="true"></span> Router (dauerhaft)</li>
    <li><span class="lagebild-leg-router lagebild-leg-router--late" aria-hidden="true"></span> Router Late</li>
    <li><span class="lagebild-leg-mqtt" aria-hidden="true"></span> MQTT</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--msg" aria-hidden="true"></span> Verkehr mit dem Bot</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--tr-multi" aria-hidden="true"></span> Traceroute über Funk (gestrichelt, je Traceroute eine Farbe)</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--tr-mqtt" aria-hidden="true"></span> Traceroute-Abschnitt über MQTT</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--tr-heard" aria-hidden="true"></span> Von einem Gateway gehört (Weiterleitung nicht belegt)</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--tr-gap" aria-hidden="true"></span> Lücke: Hop unbekannt oder ohne Position</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--tr-oh" aria-hidden="true"></span> Mitgehörte Traceroute (dünner)</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--direct" aria-hidden="true"></span> Direktverbindung Funk</li>
    <li><span class="lagebild-leg-pulse" aria-hidden="true"></span> Gehört</li>
    <li><span class="lagebild-leg-node lagebild-leg-node--dual" aria-hidden="true"></span> Funk + MQTT</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--ack" aria-hidden="true"></span> Zustellung bestätigt</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--nak" aria-hidden="true"></span> Zustellung fehlgeschlagen</li>
    <li><span class="lagebild-leg-cluster" aria-hidden="true"></span> Cluster (Region · Anzahl)</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--border" aria-hidden="true"></span> Landesgrenze Hessen</li>
  </ul>
  <p class="lagebild-status" id="lagebild-status" role="status">
    0 Nodes auf dem Lagebild · Letztes Paket — · 0 Pakete ohne Standort
  </p>
  <p class="lagebild-attribution" id="lagebild-attribution" hidden></p>
</div>
<script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script src="/static/vendor/maplibre/maplibre-gl.js"></script>
<script src="/static/portal/lagebild-geo.js?v=16"></script>
<script src="/static/portal/lagebild-hessen.js?v=1"></script>
<script src="/static/portal/lagebild-map-life.js?v=14"></script>
<script src="/static/portal/lagebild-vector-layers.js?v=15"></script>
<script src="/static/portal/lagebild-radar.js?v=33"></script>
"""
