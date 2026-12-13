# Shared Lagebild radar / Mercator geometry (mirrored in static/portal/lagebild-geo.js).
from __future__ import annotations

import math

MERCATOR_MPP_Z0 = 156543.03392
RADAR_RADIUS_FRAC = 0.46
VIEW_ZOOM_MIN = 7.0
VIEW_ZOOM_MAX = 14.0
NATIVE_ZOOM_MIN = 8
NATIVE_ZOOM_MAX = 11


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


def mercator_meters_per_pixel(lat: float, zoom: float) -> float:
    cos_lat = max(0.2, abs(math.cos(math.radians(float(lat)))))
    return MERCATOR_MPP_Z0 * cos_lat / (2.0 ** float(zoom))


def geo_radius_km_at_view(lat: float, view_zoom: float, radius_px: float) -> float:
    """Geographic span (km) represented by ``radius_px`` at ``view_zoom``."""
    mpp = mercator_meters_per_pixel(lat, view_zoom)
    return (mpp * float(radius_px)) / 1000.0


def project_equirect_km(
    lat: float,
    lon: float,
    center_lat: float,
    center_lon: float,
    radius_km: float,
    radius_px: float,
) -> tuple[float, float]:
    """Radar plane offset in px from center (matches lagebild-radar.js project)."""
    d_lat = math.radians(lat - center_lat)
    d_lon = math.radians(lon - center_lon)
    cos_c = math.cos(math.radians(center_lat))
    north_km = d_lat * 6371.0
    east_km = d_lon * cos_c * 6371.0
    scale = radius_px / max(1.0, float(radius_km))
    return east_km * scale, north_km * scale