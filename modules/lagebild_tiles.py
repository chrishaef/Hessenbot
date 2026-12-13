# Lagebild tile proxy/cache — on-demand fetch, small LRU under data/maptiles/.
from __future__ import annotations

import math
import os
import threading
import time
from typing import Any, Optional, Tuple

from modules.log import logger
from modules.paths import ensure_parent_dir, path_in_repo

# Few fixed zooms for 30–100 km radar circles (plan PR-4).
ZOOM_MIN = 8
ZOOM_MAX = 11
DEFAULT_CACHE_DIR = "data/maptiles"
DEFAULT_CACHE_MB = 100
DEFAULT_UPSTREAM = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
# OSM Tile Usage Policy: identify the application; on-demand only (no bulk seed).
USER_AGENT = "HessenbotLagebild/1.0 (+https://github.com/chrishaef/Hessenbot; tile-cache)"
FETCH_TIMEOUT_S = 4.0
# Courtesy rate limit toward upstream (not a bulk downloader).
MIN_FETCH_INTERVAL_S = 0.12
ATTRIBUTION = "© OpenStreetMap contributors"

_lock = threading.Lock()
_last_fetch_ts = 0.0
_fetch_lock = threading.Lock()


def clamp_cache_mb(raw: Any, default: int = DEFAULT_CACHE_MB) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = default
    return max(16, min(512, val))


def cache_root(settings: Any = None) -> str:
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            settings = None
    rel = DEFAULT_CACHE_DIR
    if settings is not None:
        rel = str(getattr(settings, "lagebild_tile_cache_dir", DEFAULT_CACHE_DIR) or DEFAULT_CACHE_DIR).strip()
        if not rel:
            rel = DEFAULT_CACHE_DIR
    return path_in_repo(rel)


def upstream_template(settings: Any = None) -> str:
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            return DEFAULT_UPSTREAM
    raw = str(getattr(settings, "lagebild_tile_url", "") or "").strip()
    return raw or DEFAULT_UPSTREAM


def proxy_tile_url_template() -> str:
    """Browser-facing URL (same-origin) — keeps CSP img-src 'self'."""
    return "/api/public/lagebild/tiles/{z}/{x}/{y}.png"


def map_attribution(settings: Any = None) -> str:
    tmpl = upstream_template(settings)
    if "openstreetmap.org" in tmpl.lower():
        return ATTRIBUTION
    # Still credit OSM geography when using a compatible raster style.
    return ATTRIBUTION


def validate_tile_xyz(z: Any, x: Any, y: Any) -> Optional[Tuple[int, int, int]]:
    try:
        zi = int(z)
        xi = int(x)
        yi = int(y)
    except (TypeError, ValueError):
        return None
    if zi < ZOOM_MIN or zi > ZOOM_MAX:
        return None
    n = 1 << zi
    if xi < 0 or yi < 0 or xi >= n or yi >= n:
        return None
    return zi, xi, yi


def _tile_rel_parts(z: int, x: int, y: int) -> Tuple[str, str, str]:
    return str(z), str(x), f"{y}.png"


def cache_file_path(z: int, x: int, y: int, *, root: Optional[str] = None) -> str:
    base = root or cache_root()
    zs, xs, yname = _tile_rel_parts(z, x, y)
    # Normpath + containment check against traversal.
    candidate = os.path.normpath(os.path.join(base, zs, xs, yname))
    base_abs = os.path.abspath(base)
    if not candidate.startswith(base_abs + os.sep) and candidate != base_abs:
        raise ValueError("tile path escapes cache root")
    return candidate


def tile_in_bot_region(
    z: int,
    x: int,
    y: int,
    *,
    lat: float,
    lon: float,
    radius_km: float,
) -> bool:
    """True if tile intersects bot circle + pad (reject open-proxy abuse)."""
    pad_km = max(float(radius_km) * 1.25, 40.0)
    # Tile NW / SE corners in lat/lon (Web Mercator).
    n = float(1 << z)
    lon_w = x / n * 360.0 - 180.0
    lon_e = (x + 1) / n * 360.0 - 180.0

    def _lat(y_tile: float) -> float:
        y_n = 1.0 - (2.0 * y_tile) / n
        return math.degrees(math.atan(math.sinh(math.pi * y_n)))

    lat_n = _lat(float(y))
    lat_s = _lat(float(y + 1))
    lat_min, lat_max = min(lat_s, lat_n), max(lat_s, lat_n)
    lon_min, lon_max = min(lon_w, lon_e), max(lon_w, lon_e)
    # Expand bot bbox.
    dlat = pad_km / 111.32
    cos_lat = max(0.2, abs(math.cos(math.radians(lat))))
    dlon = pad_km / (111.32 * cos_lat)
    b_lat_min, b_lat_max = lat - dlat, lat + dlat
    b_lon_min, b_lon_max = lon - dlon, lon + dlon
    if lat_max < b_lat_min or lat_min > b_lat_max:
        return False
    if lon_max < b_lon_min or lon_min > b_lon_max:
        return False
    return True


def zoom_for_radius_km(radius_km: float, lat: float = 50.0) -> int:
    """Pick a fixed zoom so ~2.2×radius fits the viewport width."""
    target = max(30.0, float(radius_km) * 2.2)
    cos_lat = max(0.2, abs(math.cos(math.radians(lat))))
    for z in range(ZOOM_MAX, ZOOM_MIN - 1, -1):
        width_km = 40075.016686 * cos_lat / float(1 << z)
        if width_km >= target:
            return z
    return ZOOM_MIN


def detail_max_zoom(detail: int) -> int:
    d = max(0, min(100, int(detail)))
    if d < 35:
        return min(ZOOM_MAX, 9)
    if d < 70:
        return min(ZOOM_MAX, 10)
    return ZOOM_MAX


def _upstream_url(template: str, z: int, x: int, y: int) -> str:
    # Quote numeric path segments only; keep scheme/host intact.
    return (
        template.replace("{z}", str(z))
        .replace("{x}", str(x))
        .replace("{y}", str(y))
        .replace("{s}", "a")
    )


def _dir_size_bytes(root: str) -> int:
    total = 0
    if not os.path.isdir(root):
        return 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                continue
    return total


def _chmod_file(path: str) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _chmod_dir(path: str) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def ensure_cache_dir(root: Optional[str] = None) -> str:
    base = root or cache_root()
    os.makedirs(base, exist_ok=True)
    _chmod_dir(base)
    return base


def trim_cache(root: Optional[str] = None, *, max_mb: Optional[int] = None) -> int:
    """Delete oldest tiles by mtime until under max_mb. Returns bytes removed."""
    base = root or cache_root()
    if max_mb is None:
        try:
            import modules.settings as st

            max_mb = clamp_cache_mb(getattr(st, "lagebild_tile_cache_mb", DEFAULT_CACHE_MB))
        except Exception:
            max_mb = DEFAULT_CACHE_MB
    limit = int(max_mb) * 1024 * 1024
    if not os.path.isdir(base):
        return 0
    files: list[Tuple[float, int, str]] = []
    for dirpath, _dirnames, filenames in os.walk(base):
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                st_ = os.stat(path)
            except OSError:
                continue
            files.append((st_.st_mtime, st_.st_size, path))
    total = sum(sz for _m, sz, _p in files)
    if total <= limit:
        return 0
    files.sort(key=lambda t: t[0])  # oldest first
    removed = 0
    for _mtime, size, path in files:
        if total - removed <= limit:
            break
        try:
            os.remove(path)
            removed += size
        except OSError:
            continue
    # Drop empty dirs (best-effort).
    for dirpath, dirnames, filenames in os.walk(base, topdown=False):
        if dirpath == base:
            continue
        if not dirnames and not filenames:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
    return removed


def read_cached_tile(z: int, x: int, y: int, *, root: Optional[str] = None) -> Optional[bytes]:
    try:
        path = cache_file_path(z, x, y, root=root)
    except ValueError:
        return None
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        # Touch for LRU.
        try:
            os.utime(path, None)
        except OSError:
            pass
        return data if data else None
    except OSError:
        return None


def write_cached_tile(
    z: int, x: int, y: int, data: bytes, *, root: Optional[str] = None, max_mb: Optional[int] = None
) -> None:
    if not data:
        return
    path = cache_file_path(z, x, y, root=root)
    ensure_parent_dir(path)
    _chmod_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    _chmod_file(path)
    trim_cache(root or os.path.dirname(os.path.dirname(os.path.dirname(path))), max_mb=max_mb)


def _rate_limit_wait() -> bool:
    """Return False if we should skip upstream fetch (too soon / contended)."""
    global _last_fetch_ts
    with _fetch_lock:
        now = time.time()
        wait = MIN_FETCH_INTERVAL_S - (now - _last_fetch_ts)
        if wait > 0.5:
            return False
        if wait > 0:
            time.sleep(wait)
        _last_fetch_ts = time.time()
        return True


def fetch_upstream_tile(
    z: int,
    x: int,
    y: int,
    *,
    template: Optional[str] = None,
    settings: Any = None,
) -> Optional[bytes]:
    tmpl = template if template is not None else upstream_template(settings)
    if not tmpl or "{z}" not in tmpl or "{x}" not in tmpl or "{y}" not in tmpl:
        return None
    if not _rate_limit_wait():
        return None
    url = _upstream_url(tmpl, z, x, y)
    # Safety: only http(s).
    if not (url.startswith("https://") or url.startswith("http://")):
        logger.debug("System: lagebild tile rejected non-http URL")
        return None
    try:
        import requests

        resp = requests.get(
            url,
            timeout=FETCH_TIMEOUT_S,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "image/png,image/*;q=0.8,*/*;q=0.5",
            },
        )
        if resp.status_code != 200:
            logger.debug(
                "System: lagebild tile upstream HTTP %s for z=%s x=%s y=%s",
                resp.status_code,
                z,
                x,
                y,
            )
            return None
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "html" in ctype or "json" in ctype:
            return None
        data = resp.content
        if not data or len(data) < 32:
            return None
        return data
    except Exception:
        logger.debug("System: lagebild tile fetch failed", exc_info=True)
        return None


def get_tile_bytes(
    z: Any,
    x: Any,
    y: Any,
    *,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_km: float = 75.0,
    settings: Any = None,
    allow_upstream: bool = True,
) -> Optional[bytes]:
    """Cache-first tile. Fail-soft: None → caller returns 404 (radar grid remains)."""
    xyz = validate_tile_xyz(z, x, y)
    if xyz is None:
        return None
    zi, xi, yi = xyz
    if lat is not None and lon is not None:
        if not tile_in_bot_region(zi, xi, yi, lat=float(lat), lon=float(lon), radius_km=float(radius_km)):
            return None
    root = cache_root(settings)
    cache_ok = True
    try:
        ensure_cache_dir(root)
    except OSError:
        cache_ok = False
        logger.debug("System: lagebild tile cache dir unavailable", exc_info=True)
    if cache_ok:
        cached = read_cached_tile(zi, xi, yi, root=root)
        if cached is not None:
            return cached
    if not allow_upstream:
        return None
    data = fetch_upstream_tile(zi, xi, yi, settings=settings)
    if data is None:
        return None
    if cache_ok:
        try:
            max_mb = clamp_cache_mb(
                getattr(settings, "lagebild_tile_cache_mb", DEFAULT_CACHE_MB)
                if settings is not None
                else DEFAULT_CACHE_MB
            )
            write_cached_tile(zi, xi, yi, data, root=root, max_mb=max_mb)
        except Exception:
            logger.debug("System: lagebild tile cache write failed", exc_info=True)
    return data


def map_payload_fields(
    *,
    center: dict,
    radius_km: int,
    detail: int = 50,
    opacity: int = 45,
    settings: Any = None,
) -> dict:
    """Fields for collect_lagebild_payload map section."""
    if settings is None:
        import modules.settings as st

        settings = st
    enabled = bool(getattr(settings, "lagebild_enabled", True))
    lat = float(center.get("lat") or 50.0)
    lon = float(center.get("lon") or 9.0)
    z = zoom_for_radius_km(radius_km, lat)
    z = min(z, detail_max_zoom(detail))
    z = max(ZOOM_MIN, min(ZOOM_MAX, z))
    # tile_ready when Lagebild on — Leaflet uses same-origin proxy; miss → empty tile.
    return {
        "opacity_default": opacity,
        "tile_url": proxy_tile_url_template() if enabled else "",
        "tile_ready": bool(enabled),
        "attribution": map_attribution(settings),
        "zoom": z,
        "zoom_min": ZOOM_MIN,
        "zoom_max": min(ZOOM_MAX, detail_max_zoom(detail)),
        "center_lat": lat,
        "center_lon": lon,
        "radius_km": int(radius_km),
        "upstream_configured": bool(upstream_template(settings)),
    }


def reset_rate_limit_for_tests() -> None:
    global _last_fetch_ts
    with _fetch_lock:
        _last_fetch_ts = 0.0
