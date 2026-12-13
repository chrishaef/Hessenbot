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
_COORD_DECIMALS = 5  # public Lagebild JSON only (NodeDB JSON unchanged)
_center_cache: Dict[str, Any] = {"ts": 0.0, "value": None}


def _round_coord(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), _COORD_DECIMALS)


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


def _clamp_radius_km(raw: Any, default: int = 75) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = default
    return max(30, min(100, val))


def _clamp_window_s(raw: Any, *, live: bool) -> int:
    try:
        val = int(float(raw))
    except (TypeError, ValueError):
        val = 60 if live else 3600
    if live:
        return max(30, min(300, val))
    return max(3600, min(86400, val))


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


def collect_lagebild_payload(
    *,
    window_s: int = 60,
    radius_km: int = 75,
    include_mqtt: bool = False,
    live: bool = True,
    detail: int = 50,
) -> Dict[str, Any]:
    import modules.settings as st

    live = bool(live)
    window_s = _clamp_window_s(window_s, live=live)
    radius_km = _clamp_radius_km(radius_km, int(getattr(st, "lagebild_radius_km", 75) or 75))
    detail = max(0, min(100, int(detail)))
    include_mqtt = bool(include_mqtt)
    center = resolve_bot_center()
    opacity = int(getattr(st, "lagebild_map_opacity_default", 45) or 45)
    opacity = max(0, min(100, opacity))
    now = time.time()
    cut = now - float(window_s)

    center_public = {
        "lat": _round_coord(float(center["lat"])),
        "lon": _round_coord(float(center["lon"])),
        "node_id": center.get("node_id", 0),
    }
    from modules.lagebild_tiles import map_payload_fields

    map_info = map_payload_fields(
        center=center,
        radius_km=radius_km,
        detail=detail,
        opacity=opacity,
        settings=st,
    )
    empty = {
        "ts": now,
        "live": live,
        "window_s": window_s,
        "radius_km": radius_km,
        "include_mqtt": include_mqtt,
        "detail": detail,
        "center": center_public,
        "nodes": [],
        "events": [],
        "stats": {
            "nodes_on_map": 0,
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

        event_limit = 80 + int(detail) * 4  # 80–480
        # Pos + BBox in SQL so LIMIT applies after discarding null/far rows (W2).
        obs_rows = conn.execute(
            "SELECT o.id, o.ts, o.from_id, o.to_id, o.port, o.hops, o.via_mqtt, "
            "o.from_lat, o.from_lon, o.to_lat, o.to_lon, "
            "COALESCE(o.from_lat, fn.lat) AS eff_from_lat, "
            "COALESCE(o.from_lon, fn.lon) AS eff_from_lon, "
            "COALESCE(o.to_lat, tn.lat) AS eff_to_lat, "
            "COALESCE(o.to_lon, tn.lon) AS eff_to_lon "
            f"FROM packet_observations o "
            "LEFT JOIN nodes fn ON fn.node_id = o.from_id "
            "LEFT JOIN nodes tn ON tn.node_id = o.to_id "
            f"WHERE o.ts >= ?{mqtt_clause} "
            "AND COALESCE(o.from_lat, fn.lat) IS NOT NULL "
            "AND COALESCE(o.from_lon, fn.lon) IS NOT NULL "
            "AND COALESCE(o.from_lat, fn.lat) BETWEEN ? AND ? "
            "AND COALESCE(o.from_lon, fn.lon) BETWEEN ? AND ? "
            "ORDER BY o.ts DESC LIMIT ?",
            (cut, lat_min, lat_max, lon_min, lon_max, event_limit),
        ).fetchall()

        tr_by_obs: Dict[int, Any] = {}
        tr_limit = max(50, event_limit // 4)
        if include_mqtt:
            tr_rows = conn.execute(
                "SELECT obs_id, ts, from_id, to_id, route_json, route_back_json, positions_json "
                "FROM traceroute_paths WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
                (cut, tr_limit),
            ).fetchall()
        else:
            # Strict MQTT-off: only traceroutes linked to a non-MQTT observation (K2/W3).
            tr_rows = conn.execute(
                "SELECT t.obs_id, t.ts, t.from_id, t.to_id, t.route_json, t.route_back_json, "
                "t.positions_json FROM traceroute_paths t "
                "INNER JOIN packet_observations o ON o.id = t.obs_id "
                "WHERE t.ts >= ? AND o.via_mqtt = 0 "
                "ORDER BY t.ts DESC LIMIT ?",
                (cut, tr_limit),
            ).fetchall()

        for tr in tr_rows:
            oid = tr["obs_id"]
            if oid is not None:
                tr_by_obs[int(oid)] = tr

        # Dual-path: RF in window → green; else MQTT in window → purple.
        # MQTT-off still shows Dual-Nodes that were heard on Funk in the window.
        # Prefer bare `>= ?` (NULL fails the compare) so indexes stay usable (K1).
        if include_mqtt:
            node_window_sql = (
                "AND (last_heard_rf >= ? OR last_heard_mqtt >= ? "
                "OR (role IN (2, 3, 4, 11) AND last_heard >= ?))"
            )
            node_params: tuple = (cut, cut, cut, lat_min, lat_max, lon_min, lon_max, _NODES_ROW_CAP)
        else:
            node_window_sql = (
                "AND (last_heard_rf >= ? "
                "OR (role IN (2, 3, 4, 11) AND last_heard >= ?))"
            )
            node_params = (cut, cut, lat_min, lat_max, lon_min, lon_max, _NODES_ROW_CAP)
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
                    "lat": _round_coord(nlat),
                    "lon": _round_coord(nlon),
                    "role": role,
                    "short_name": n["short_name"] or "",
                    "via_mqtt": via,
                    "last_heard": display_heard,
                    "is_router": is_router,
                    "dist_km": round(dist, 2),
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
            ev: Dict[str, Any] = {
                "ts": float(row["ts"]),
                "from_id": int(row["from_id"]),
                "to_id": int(row["to_id"]) if row["to_id"] is not None else None,
                "port": port,
                "via_mqtt": via,
                "from_lat": _round_coord(flat_f),
                "from_lon": _round_coord(flon_f),
                "to_lat": _round_coord(to_lat),
                "to_lon": _round_coord(to_lon),
                "hops": int(row["hops"]) if row["hops"] is not None else None,
            }
            tr = tr_by_obs.get(int(row["id"]))
            if tr is not None and port == "TRACEROUTE":
                try:
                    ev["route"] = json.loads(tr["route_json"] or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    ev["route"] = []
                try:
                    ev["route_back"] = json.loads(tr["route_back_json"] or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    ev["route_back"] = []
            # Detail filter: drop fine Nodeinfo lines when detail low.
            if detail < 25 and port == "NODEINFO":
                continue
            if detail < 40 and port == "TEXT_MESSAGE" and via == 1 and include_mqtt:
                # Prefer HF text at low detail.
                continue
            events_out.append(ev)

        return {
            "ts": now,
            "live": live,
            "window_s": window_s,
            "radius_km": radius_km,
            "include_mqtt": include_mqtt,
            "detail": detail,
            "center": {
                "lat": _round_coord(clat),
                "lon": _round_coord(clon),
                "node_id": center.get("node_id", 0),
            },
            "nodes": nodes_out,
            "events": events_out,
            "stats": {
                "nodes_on_map": len(nodes_out),
                "last_packet_ts": last_packet_ts,
                "packets_without_position": int(without_pos),
                "store_enabled": True,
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
    radius = _clamp_radius_km(getattr(settings, "lagebild_radius_km", 75))
    opacity = max(0, min(100, int(getattr(settings, "lagebild_map_opacity_default", 45) or 45)))
    return f"""
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css" crossorigin="">
<link rel="stylesheet" href="/static/portal/lagebild.css?v=7">
<div class="lagebild" id="lagebild-root"
     data-api="/api/public/lagebild"
     data-radius="{radius}"
     data-opacity="{opacity}">
  <div class="lagebild-controls" role="toolbar" aria-label="Lagebild Steuerung">
    <div class="lagebild-ctrl">
      <label for="lagebild-mode">Modus</label>
      <select id="lagebild-mode" class="form-select form-select-sm">
        <option value="live" selected>Live</option>
        <option value="history">Historie</option>
      </select>
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-window" id="lagebild-window-label">Anzeige 60 s</label>
      <input type="range" id="lagebild-window" min="30" max="300" step="30" value="60">
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-map-opacity" id="lagebild-map-label">Karte {opacity} %</label>
      <input type="range" id="lagebild-map-opacity" min="0" max="100" step="5" value="{opacity}">
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-detail" id="lagebild-detail-label">Detail 50 %</label>
      <input type="range" id="lagebild-detail" min="0" max="100" step="5" value="50">
    </div>
    <div class="lagebild-ctrl lagebild-ctrl--grow">
      <label for="lagebild-radius" id="lagebild-radius-label">Radius {radius} km</label>
      <input type="range" id="lagebild-radius" min="30" max="100" step="5" value="{radius}">
    </div>
    <div class="lagebild-ctrl form-check">
      <input class="form-check-input" type="checkbox" id="lagebild-mqtt">
      <label class="form-check-label" for="lagebild-mqtt">MQTT einbeziehen</label>
    </div>
  </div>
  <div class="lagebild-scope-wrap">
    <div class="lagebild-basemap" id="lagebild-basemap" aria-hidden="true"
         data-opacity="{opacity / 100:.2f}"></div>
    <canvas id="lagebild-canvas" width="900" height="900" aria-label="Lagebild Radar"></canvas>
    <div class="lagebild-n" aria-hidden="true">N</div>
  </div>
  <ul class="lagebild-legend" aria-label="Legende">
    <li><span class="lagebild-leg-bot" aria-hidden="true"></span> Bot</li>
    <li><span class="lagebild-leg-node" aria-hidden="true"></span> Node (HF)</li>
    <li><span class="lagebild-leg-router" aria-hidden="true"></span> Router</li>
    <li><span class="lagebild-leg-mqtt" aria-hidden="true"></span> MQTT</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--msg" aria-hidden="true"></span> Nachricht</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--tr" aria-hidden="true"></span> Traceroute</li>
    <li><span class="lagebild-leg-line lagebild-leg-line--ni" aria-hidden="true"></span> Nodeinfo</li>
  </ul>
  <p class="lagebild-status" id="lagebild-status" role="status">
    0 Nodes auf dem Lagebild · Letztes Paket — · 0 Pakete ohne Standort
  </p>
  <p class="lagebild-attribution" id="lagebild-attribution" hidden></p>
</div>
<script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script src="/static/portal/lagebild-geo.js?v=7"></script>
<script src="/static/portal/lagebild-radar.js?v=7"></script>
"""
