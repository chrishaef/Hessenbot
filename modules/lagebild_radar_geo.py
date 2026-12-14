# Shared Lagebild radar / Mercator geometry (mirrored in static/portal/lagebild-geo.js).
from __future__ import annotations

import math
from typing import Any

MERCATOR_MPP_Z0 = 156543.03392
RADAR_RADIUS_FRAC = 0.46
# 5: auch ein 280-px-Scope (Handy) zeigt 180 km Radius maßstabsgetreu (z ≈ 6,15).
VIEW_ZOOM_MIN = 5.0
VIEW_ZOOM_MAX = 14.0
# MapLibre rechnet mit 512-px-Kacheln: gleicher Maßstab = Leaflet-Zoom − 1.
GL_ZOOM_OFFSET = 1.0
# Äquatorradius, passend zu MERCATOR_MPP_Z0 (2π·R/256).
EARTH_RADIUS_KM = 6378.137
NATIVE_ZOOM_MIN = 8
NATIVE_ZOOM_MAX = 11
WINDOW_MIN_MIN = 1
WINDOW_MIN_MAX = 90
WINDOW_MIN_DEFAULT = 60


def radar_radius_px(canvas_w: float, canvas_h: float | None = None) -> float:
    h = canvas_h if canvas_h is not None else canvas_w
    return max(1.0, min(float(canvas_w), float(h)) * RADAR_RADIUS_FRAC)


def zoom_for_radar_scale(radius_km: float, lat: float, radius_px: float) -> float:
    r_px = max(1.0, float(radius_px))
    r_km = max(1.0, float(radius_km))
    desired_mpp = (r_km * 1000.0) / r_px
    cos_lat = max(0.2, abs(math.cos(math.radians(float(lat)))))
    return math.log2((MERCATOR_MPP_Z0 * cos_lat) / desired_mpp)


def clamp_view_zoom(z: float, zmin: float, zmax_view: float) -> float:
    if not math.isfinite(z):
        return zmin
    return max(zmin, min(zmax_view, z))


def gl_zoom_for_view(view_zoom: float) -> float:
    """MapLibre zoom that shows the same scale as Leaflet ``view_zoom``."""
    return float(view_zoom) - GL_ZOOM_OFFSET


def _mercator_y(lat_deg: float) -> float:
    p = math.radians(max(-85.0, min(85.0, float(lat_deg))))
    return math.log(math.tan(math.pi / 4.0 + p / 2.0))


def mercator_offset_km(
    lat: float, lon: float, center_lat: float, center_lon: float
) -> tuple[float, float]:
    """(east, north) in km on the basemap's Web-Mercator plane, scale taken at the center."""
    cos_c = math.cos(math.radians(center_lat))
    east = math.radians(lon - center_lon) * cos_c * EARTH_RADIUS_KM
    north = (_mercator_y(lat) - _mercator_y(center_lat)) * cos_c * EARTH_RADIUS_KM
    return east, north


def mercator_meters_per_pixel(lat: float, zoom: float) -> float:
    cos_lat = max(0.2, abs(math.cos(math.radians(float(lat)))))
    return MERCATOR_MPP_Z0 * cos_lat / (2.0 ** float(zoom))


def geo_radius_km_at_view(lat: float, view_zoom: float, radius_px: float) -> float:
    """Geographic span (km) represented by ``radius_px`` at ``view_zoom``."""
    mpp = mercator_meters_per_pixel(lat, view_zoom)
    return (mpp * float(radius_px)) / 1000.0


def clamp_window_minutes(raw: Any) -> int:
    try:
        val = int(float(raw))
    except (TypeError, ValueError):
        val = WINDOW_MIN_DEFAULT
    return max(WINDOW_MIN_MIN, min(WINDOW_MIN_MAX, val))


def parse_window_seconds(*, window_min: Any = None, window_s: Any = None) -> int:
    """API window: prefer ``window_min`` (1–90); legacy ``window_s`` (seconds) capped to 90 min."""
    if window_min is not None and str(window_min).strip() != "":
        return clamp_window_minutes(window_min) * 60
    try:
        sec = int(float(window_s))
    except (TypeError, ValueError):
        sec = WINDOW_MIN_DEFAULT * 60
    if sec > WINDOW_MIN_MAX * 60:
        return WINDOW_MIN_MAX * 60
    if sec < 60:
        return 60
    return min(WINDOW_MIN_MAX * 60, sec)


def detail_native_zoom_tier(detail: int) -> int:
    """Discrete native tile ceiling for Detail-% (matches lagebild_tiles.detail_max_zoom bands)."""
    d = max(0, min(100, int(detail)))
    if d < 35:
        return 9
    if d < 70:
        return 10
    return 11


def detail_visual_tier(detail: int) -> int:
    """0=coarse … 2=sharp — CSS class suffix on basemap."""
    d = max(0, min(100, int(detail)))
    if d < 35:
        return 0
    if d < 70:
        return 1
    return 2


def project_radar_px(
    lat: float,
    lon: float,
    center_lat: float,
    center_lon: float,
    radius_km: float,
    radius_px: float,
) -> tuple[float, float]:
    """Radar plane offset in px from center (matches lagebild-radar.js project)."""
    east_km, north_km = mercator_offset_km(lat, lon, center_lat, center_lon)
    scale = radius_px / max(1.0, float(radius_km))
    return east_km * scale, north_km * scale


# Alter Name (die Projektion war früher äquirektangulär).
project_equirect_km = project_radar_px
