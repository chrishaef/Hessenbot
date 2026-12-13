# Lagebild tile proxy/cache — on-demand fetch, small LRU under data/maptiles/.
from __future__ import annotations

import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from modules.log import logger
from modules.paths import ensure_parent_dir, path_in_repo

# Few fixed zooms for 30–100 km radar circles (plan PR-4).
ZOOM_MIN = 8
ZOOM_MAX = 11
DEFAULT_CACHE_DIR = "data/maptiles"
DEFAULT_CACHE_MB = 100
# Empty tileUrl = radar-only (no silent OSM). Operators set OSM or Meshhessen explicitly.
DEFAULT_UPSTREAM = ""
DEFAULT_USER_AGENT = (
    "Hessenbot/2.0.0 (+https://github.com/chrishaef/Hessenbot; tile-cache)"
)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_TILE_BYTES = 512 * 1024  # hard cap per upstream body (W1)
FETCH_TIMEOUT_S = 4.0
# Courtesy rate limit toward upstream (not a bulk downloader).
MIN_FETCH_INTERVAL_S = 0.12
BACKOFF_429_S = 30.0
BACKOFF_5XX_S = 10.0
TRIM_CHECK_EVERY_N_WRITES = 32
ATTRIBUTION = "© OpenStreetMap contributors"

_inflight_lock = threading.Lock()
_inflight: Dict[str, Dict[str, Any]] = {}
_fetch_gate = threading.Lock()
_next_fetch_ts = 0.0
_backoff_until = 0.0
_cache_bytes_est = 0
_cache_bytes_root: Optional[str] = None
_writes_since_trim = 0
_warn_429_last = 0.0
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lagebild-tile")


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
    """Configured upstream URL template. Empty → no tiles (radar only)."""
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            return DEFAULT_UPSTREAM
    raw = str(getattr(settings, "lagebild_tile_url", "") or "").strip()
    return raw


def tiles_configured(settings: Any = None) -> bool:
    tmpl = upstream_template(settings)
    return bool(tmpl) and "{z}" in tmpl and "{x}" in tmpl and "{y}" in tmpl


def tile_user_agent(settings: Any = None) -> str:
    env = (os.environ.get("HESSENBOT_TILE_USER_AGENT") or "").strip()
    if env:
        return env
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            settings = None
    if settings is not None:
        raw = str(getattr(settings, "lagebild_tile_user_agent", "") or "").strip()
        if raw:
            return raw
    return DEFAULT_USER_AGENT


def tile_auth_header(settings: Any = None) -> str:
    """Optional Authorization (or other) header value. Prefer env; never log."""
    env = (os.environ.get("HESSENBOT_TILE_AUTH") or "").strip()
    if env:
        return env
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            settings = None
    if settings is None:
        return ""
    return str(getattr(settings, "lagebild_tile_auth", "") or "").strip()


def tile_attribution(settings: Any = None) -> str:
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            settings = None
    if settings is not None:
        custom = str(getattr(settings, "lagebild_tile_attribution", "") or "").strip()
        if custom:
            return custom
    tmpl = upstream_template(settings)
    if not tmpl:
        return ""
    if "openstreetmap.org" in tmpl.lower() or "osm" in tmpl.lower():
        return ATTRIBUTION
    # Own/Meshhessen styles usually still use OSM geography.
    return ATTRIBUTION


def proxy_tile_url_template() -> str:
    """Browser-facing URL (same-origin) — keeps CSP img-src 'self'."""
    return "/api/public/lagebild/tiles/{z}/{x}/{y}.png"


def map_attribution(settings: Any = None) -> str:
    return tile_attribution(settings)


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
    global _cache_bytes_est, _cache_bytes_root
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
        _cache_bytes_est = total
        _cache_bytes_root = base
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
    _cache_bytes_est = max(0, total - removed)
    _cache_bytes_root = base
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


def _maybe_trim_after_write(root: str, added: int, max_mb: Optional[int]) -> None:
    """Trim only when estimated size exceeds cap (or every N writes as safety)."""
    global _cache_bytes_est, _cache_bytes_root, _writes_since_trim
    if _cache_bytes_root != root:
        _cache_bytes_est = _dir_size_bytes(root)
        _cache_bytes_root = root
    else:
        _cache_bytes_est += max(0, int(added))
    _writes_since_trim += 1
    limit_mb = clamp_cache_mb(max_mb if max_mb is not None else DEFAULT_CACHE_MB)
    limit = limit_mb * 1024 * 1024
    over = _cache_bytes_est > limit
    periodic = _writes_since_trim >= TRIM_CHECK_EVERY_N_WRITES
    if not over and not periodic:
        return
    _writes_since_trim = 0
    # Recalculate from disk when over estimate or every N writes (W5).
    actual = _dir_size_bytes(root)
    _cache_bytes_est = actual
    if actual > limit:
        trim_cache(root, max_mb=limit_mb)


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
    base = root or os.path.dirname(os.path.dirname(os.path.dirname(path)))
    _maybe_trim_after_write(base, len(data), max_mb)


def _request_headers(settings: Any = None) -> Dict[str, str]:
    headers = {
        "User-Agent": tile_user_agent(settings),
        "Accept": "image/png,image/*;q=0.8,*/*;q=0.5",
    }
    auth = tile_auth_header(settings)
    if auth:
        # Accept full "Bearer …" or raw token → Authorization: Bearer …
        if ":" in auth and not auth.lower().startswith("bearer "):
            # "Header-Name: value" form
            name, _, value = auth.partition(":")
            name, value = name.strip(), value.strip()
            if name and value:
                headers[name] = value
            else:
                headers["Authorization"] = auth
        elif auth.lower().startswith("bearer ") or " " in auth:
            headers["Authorization"] = auth
        else:
            headers["Authorization"] = f"Bearer {auth}"
    return headers


def _apply_backoff(seconds: float) -> None:
    global _backoff_until
    until = time.time() + max(0.0, float(seconds))
    if until > _backoff_until:
        _backoff_until = until


def _read_body_capped(resp: Any, cap: int = MAX_TILE_BYTES) -> Optional[bytes]:
    """Stream response body with hard size cap (W1)."""
    cl = resp.headers.get("Content-Length")
    if cl is not None:
        try:
            if int(cl) > cap:
                return None
        except (TypeError, ValueError):
            pass
    buf = bytearray()
    try:
        for chunk in resp.iter_content(chunk_size=8192):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > cap:
                return None
    except Exception:
        return None
    if not buf or len(buf) < 32:
        return None
    if not bytes(buf).startswith(PNG_MAGIC):
        return None
    return bytes(buf)


def _fetch_upstream_http(
    z: int,
    x: int,
    y: int,
    *,
    template: str,
    settings: Any = None,
) -> Optional[bytes]:
    """Serialized upstream GET with rate limit + 429 backoff. Runs in worker pool."""
    global _next_fetch_ts, _warn_429_last
    url = _upstream_url(template, z, x, y)
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        logger.debug("System: lagebild tile rejected non-http URL")
        return None
    # Prefer https; allow http only for local/dev templates.
    with _fetch_gate:
        now = time.time()
        if now < _backoff_until:
            # Cool-down after 429/5xx — do not hammer upstream; caller gets 404 (radar ok).
            return None
        wait = _next_fetch_ts - now
        if wait > 0:
            time.sleep(wait)
        _next_fetch_ts = time.time() + MIN_FETCH_INTERVAL_S
        try:
            import requests

            resp = requests.get(
                url,
                timeout=FETCH_TIMEOUT_S,
                headers=_request_headers(settings),
                stream=True,
                allow_redirects=False,
            )
        except Exception:
            logger.debug("System: lagebild tile fetch failed", exc_info=True)
            return None
        try:
            status = int(resp.status_code)
            if status in (301, 302, 303, 307, 308):
                # Do not follow redirects (W2) — host must stay pinned to template.
                logger.debug(
                    "System: lagebild tile upstream redirect %s ignored for z=%s x=%s y=%s",
                    status,
                    z,
                    x,
                    y,
                )
                return None
            if status == 429:
                retry_after = resp.headers.get("Retry-After")
                backoff = BACKOFF_429_S
                if retry_after:
                    try:
                        backoff = max(backoff, float(retry_after))
                    except (TypeError, ValueError):
                        pass
                _apply_backoff(backoff)
                now_w = time.time()
                if now_w - _warn_429_last > 60.0:
                    _warn_429_last = now_w
                    logger.warning(
                        "System: lagebild tile upstream 429 — backing off %.0fs",
                        backoff,
                    )
                return None
            if status >= 500:
                _apply_backoff(BACKOFF_5XX_S)
                logger.debug(
                    "System: lagebild tile upstream HTTP %s for z=%s x=%s y=%s",
                    status,
                    z,
                    x,
                    y,
                )
                return None
            if status != 200:
                logger.debug(
                    "System: lagebild tile upstream HTTP %s for z=%s x=%s y=%s",
                    status,
                    z,
                    x,
                    y,
                )
                return None
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "html" in ctype or "json" in ctype or ("image/" in ctype and "png" not in ctype):
                return None
            return _read_body_capped(resp)
        finally:
            try:
                resp.close()
            except Exception:
                pass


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
    # Run HTTP+sleep off the Flask request thread (W3).
    fut = _executor.submit(
        _fetch_upstream_http, z, x, y, template=tmpl, settings=settings
    )
    try:
        return fut.result(timeout=FETCH_TIMEOUT_S + 3.0)
    except Exception:
        logger.debug("System: lagebild tile fetch wait failed", exc_info=True)
        return None


def _tile_key(z: int, x: int, y: int) -> str:
    return f"{z}/{x}/{y}"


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
    # Empty / invalid tileUrl → radar only (W4); no silent OSM fallback.
    if not tiles_configured(settings):
        return None
    # Singleflight per z/x/y (W3): one upstream fetch, waiters share result.
    key = _tile_key(zi, xi, yi)
    leader = False
    with _inflight_lock:
        entry = _inflight.get(key)
        if entry is None:
            entry = {"event": threading.Event(), "result": None}
            _inflight[key] = entry
            leader = True
    if not leader:
        entry["event"].wait(timeout=FETCH_TIMEOUT_S + 4.0)
        result = entry.get("result")
        if result is not None:
            return result
        # Leader may have failed; try cache once more (another write).
        if cache_ok:
            return read_cached_tile(zi, xi, yi, root=root)
        return None
    try:
        # Re-check cache after winning the race (another leader may have finished).
        if cache_ok:
            cached = read_cached_tile(zi, xi, yi, root=root)
            if cached is not None:
                entry["result"] = cached
                return cached
        data = fetch_upstream_tile(zi, xi, yi, settings=settings)
        if data is None:
            entry["result"] = None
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
        entry["result"] = data
        return data
    finally:
        entry["event"].set()
        with _inflight_lock:
            cur = _inflight.get(key)
            if cur is entry:
                _inflight.pop(key, None)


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
    # tile_ready only when Lagebild on AND an upstream template is configured (W4).
    ready = bool(enabled) and tiles_configured(settings)
    return {
        "opacity_default": opacity,
        "tile_url": proxy_tile_url_template() if ready else "",
        "tile_ready": ready,
        "attribution": map_attribution(settings) if ready else "",
        "zoom": z,
        "zoom_min": ZOOM_MIN,
        "zoom_max": min(ZOOM_MAX, detail_max_zoom(detail)),
        "center_lat": lat,
        "center_lon": lon,
        "radius_km": int(radius_km),
        "upstream_configured": tiles_configured(settings),
    }


def reset_rate_limit_for_tests() -> None:
    global _next_fetch_ts, _backoff_until, _cache_bytes_est, _cache_bytes_root
    global _writes_since_trim, _warn_429_last
    with _fetch_gate:
        _next_fetch_ts = 0.0
        _backoff_until = 0.0
    with _inflight_lock:
        _inflight.clear()
    _cache_bytes_est = 0
    _cache_bytes_root = None
    _writes_since_trim = 0
    _warn_429_last = 0.0
