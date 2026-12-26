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
# Empty tile URLs = radar-only (no silent default upstream).
DEFAULT_UPSTREAM = ""
# Neutral fallback; production UA belongs in ACP/config.ini (not a repo secret).
# Upstream ACL expects prefix "hessenbot-v" + version (case-insensitive).
DEFAULT_USER_AGENT = "hessenbot-v1.0"
STYLE_LIGHT = "light"
STYLE_DARK = "dark"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_TILE_BYTES = 512 * 1024  # hard cap per upstream body (W1)
FETCH_TIMEOUT_S = 4.0
# Courtesy rate limit toward upstream (not a bulk downloader).
MIN_FETCH_INTERVAL_S = 0.12
BACKOFF_429_S = 30.0
BACKOFF_5XX_S = 10.0
# Obergrenze für Retry-After der Quelle: eine einzelne Antwort darf die Karte
# nicht für Stunden einfrieren.
BACKOFF_MAX_S = 60.0
UPSTREAM_FAIL_LOG_INTERVAL_S = 60.0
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
_warn_upstream_fail_last = 0.0
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lagebild-tile")


def clamp_cache_mb(raw: Any, default: int = DEFAULT_CACHE_MB) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = default
    return max(16, min(512, val))


def normalize_style(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return STYLE_DARK if s == STYLE_DARK else STYLE_LIGHT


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


def upstream_template(settings: Any = None, style: Any = STYLE_LIGHT) -> str:
    """Configured upstream URL for light/dark. Empty → no tiles for that style."""
    sty = normalize_style(style)
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            return DEFAULT_UPSTREAM
    if sty == STYLE_DARK:
        return str(getattr(settings, "lagebild_tile_url_dark", "") or "").strip()
    return str(getattr(settings, "lagebild_tile_url_light", "") or "").strip()


def _template_is_http(tmpl: str) -> bool:
    """True when template is http(s) with a host and {z}/{x}/{y} (W4)."""
    if not tmpl or "{z}" not in tmpl or "{x}" not in tmpl or "{y}" not in tmpl:
        return False
    try:
        parsed = urlparse(tmpl.replace("{z}", "0").replace("{x}", "0").replace("{y}", "0").replace("{s}", "a"))
    except Exception:
        return False
    return parsed.scheme in ("https", "http") and bool(parsed.netloc)


def tiles_configured(settings: Any = None, style: Any = None) -> bool:
    """True if the given style (or any style when style is None) has a valid http(s) template."""
    if style is None:
        return tiles_configured(settings, STYLE_LIGHT) or tiles_configured(settings, STYLE_DARK)
    return _template_is_http(upstream_template(settings, style))


def sanitize_user_agent(raw: Any, *, max_len: int = 200) -> str:
    """Strip CR/LF/controls and cap length; empty → default (W3)."""
    text = str(raw or "")
    # Ban header injection and other controls.
    cleaned = "".join(ch for ch in text if ch >= " " and ch != "\x7f")
    cleaned = cleaned.strip()
    if not cleaned:
        return DEFAULT_USER_AGENT
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned or DEFAULT_USER_AGENT


def tile_user_agent(settings: Any = None) -> str:
    env = (os.environ.get("HESSENBOT_TILE_USER_AGENT") or "").strip()
    if env:
        return sanitize_user_agent(env)
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            settings = None
    if settings is not None:
        raw = str(getattr(settings, "lagebild_tile_user_agent", "") or "").strip()
        if raw:
            return sanitize_user_agent(raw)
    return DEFAULT_USER_AGENT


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
    if not tiles_configured(settings):
        return ""
    return ATTRIBUTION


def proxy_tile_url_template(style: Any = STYLE_LIGHT) -> str:
    """Browser-facing URL (same-origin) — keeps CSP img-src 'self'."""
    sty = normalize_style(style)
    return f"/api/public/lagebild/tiles/{{z}}/{{x}}/{{y}}.png?style={sty}"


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


def cache_file_path(
    z: int, x: int, y: int, *, root: Optional[str] = None, style: Any = STYLE_LIGHT
) -> str:
    sty = normalize_style(style)
    base = root or cache_root()
    zs, xs, yname = _tile_rel_parts(z, x, y)
    # Normpath + containment check against traversal (style is a fixed enum).
    candidate = os.path.normpath(os.path.join(base, sty, zs, xs, yname))
    base_abs = os.path.abspath(base)
    if not candidate.startswith(base_abs + os.sep) and candidate != base_abs:
        raise ValueError("tile path escapes cache root")
    return candidate


# Web-Mercator meters/pixel at zoom 0 (256px tiles), equator.
_MERCATOR_MPP_Z0 = 156543.03392
# Reference canvas radius (px) when the API suggests an integer zoom hint.
_REF_RADIUS_PX = 350.0


def mercator_meters_per_pixel(lat: float, zoom: float) -> float:
    """Horizontal meters per pixel at ``lat`` for Web-Mercator zoom level."""
    cos_lat = max(0.2, abs(math.cos(math.radians(float(lat)))))
    return _MERCATOR_MPP_Z0 * cos_lat / (2.0 ** float(zoom))


def zoom_for_radar_scale(radius_km: float, lat: float, radius_px: float) -> float:
    """Continuous Mercator zoom so ``radius_km`` spans ``radius_px`` at ``lat``.

    Matches the radar canvas convention (circle edge = selected radius).
    """
    r_px = max(1.0, float(radius_px))
    r_km = max(1.0, float(radius_km))
    desired_mpp = (r_km * 1000.0) / r_px
    cos_lat = max(0.2, abs(math.cos(math.radians(float(lat)))))
    return math.log2((_MERCATOR_MPP_Z0 * cos_lat) / desired_mpp)


def region_pad_km(radius_km: float, zoom: Optional[int] = None) -> float:
    """Pad beyond the radar circle so edge/corner tiles are not clipped by the proxy."""
    r = max(30.0, float(radius_km))
    # Half-diagonal of one tile at zoom (fallback z=ZOOM_MIN) in km, plus 15%.
    z = int(zoom) if zoom is not None else ZOOM_MIN
    z = max(ZOOM_MIN, min(ZOOM_MAX, z))
    # Equator tile width scaled by cos≈1 upper bound; use mid-latitude ~0.7.
    tile_km = (40075.016686 * 0.75) / float(1 << z)
    return r * 1.15 + tile_km * 0.75 + 5.0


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
    pad_km = region_pad_km(radius_km, z)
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


def zoom_for_radius_km(radius_km: float, lat: float = 50.0, radius_px: float = _REF_RADIUS_PX) -> int:
    """Integer zoom hint for API payloads (client applies continuous radar zoom)."""
    z = zoom_for_radar_scale(radius_km, lat, radius_px)
    # Prefer covering the circle: round down so tiles are slightly zoomed-out, then
    # the client overscales. Clamp to native tile range.
    zi = int(math.floor(z))
    return max(ZOOM_MIN, min(ZOOM_MAX, zi))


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
    """Delete oldest tiles by mtime until under max_mb (shared across styles)."""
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


def read_cached_tile(
    z: int, x: int, y: int, *, root: Optional[str] = None, style: Any = STYLE_LIGHT
) -> Optional[bytes]:
    try:
        path = cache_file_path(z, x, y, root=root, style=style)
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
    actual = _dir_size_bytes(root)
    _cache_bytes_est = actual
    if actual > limit:
        trim_cache(root, max_mb=limit_mb)


def write_cached_tile(
    z: int,
    x: int,
    y: int,
    data: bytes,
    *,
    root: Optional[str] = None,
    max_mb: Optional[int] = None,
    style: Any = STYLE_LIGHT,
) -> None:
    if not data:
        return
    base = root or cache_root()
    path = cache_file_path(z, x, y, root=base, style=style)
    ensure_parent_dir(path)
    _chmod_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    _chmod_file(path)
    _maybe_trim_after_write(base, len(data), max_mb)


def _request_headers(settings: Any = None) -> Dict[str, str]:
    return {
        "User-Agent": tile_user_agent(settings),
        "Accept": "image/png,image/*;q=0.8,*/*;q=0.5",
    }


def _apply_backoff(seconds: float) -> None:
    global _backoff_until
    until = time.time() + max(0.0, float(seconds))
    if until > _backoff_until:
        _backoff_until = until


def _log_upstream_fail(status: int, *, reason: str = "") -> None:
    """Throttled warning: HTTP status only (no UA, URL, host, or secrets)."""
    global _warn_upstream_fail_last
    now = time.time()
    if now - _warn_upstream_fail_last < UPSTREAM_FAIL_LOG_INTERVAL_S:
        return
    _warn_upstream_fail_last = now
    extra = f" ({reason})" if reason else ""
    logger.warning("System: lagebild tile upstream HTTP %s%s", status, extra)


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
    with _fetch_gate:
        now = time.time()
        if now < _backoff_until:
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
                _log_upstream_fail(status, reason="redirect-ignored")
                return None
            if status == 429:
                retry_after = resp.headers.get("Retry-After")
                backoff = BACKOFF_429_S
                if retry_after:
                    try:
                        backoff = min(BACKOFF_MAX_S, max(backoff, float(retry_after)))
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
                _log_upstream_fail(status)
                return None
            if status != 200:
                _log_upstream_fail(status)
                return None
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "html" in ctype or "json" in ctype or ("image/" in ctype and "png" not in ctype):
                _log_upstream_fail(status, reason="bad-content-type")
                return None
            body = _read_body_capped(resp)
            if body is None:
                _log_upstream_fail(status, reason="body-cap-or-not-png")
            return body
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
    style: Any = STYLE_LIGHT,
) -> Optional[bytes]:
    tmpl = template if template is not None else upstream_template(settings, style)
    if not tmpl or "{z}" not in tmpl or "{x}" not in tmpl or "{y}" not in tmpl:
        return None
    fut = _executor.submit(
        _fetch_upstream_http, z, x, y, template=tmpl, settings=settings
    )
    try:
        return fut.result(timeout=FETCH_TIMEOUT_S + 3.0)
    except Exception:
        logger.debug("System: lagebild tile fetch wait failed", exc_info=True)
        return None


def _tile_key(z: int, x: int, y: int, style: str) -> str:
    return f"{normalize_style(style)}/{z}/{x}/{y}"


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
    style: Any = STYLE_LIGHT,
) -> Optional[bytes]:
    """Cache-first tile. Fail-soft: None → caller returns 404 (radar grid remains)."""
    sty = normalize_style(style)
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
        cached = read_cached_tile(zi, xi, yi, root=root, style=sty)
        if cached is not None:
            return cached
    if not allow_upstream:
        return None
    if not tiles_configured(settings, sty):
        return None
    # Singleflight per style/z/x/y (W3).
    key = _tile_key(zi, xi, yi, sty)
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
        if cache_ok:
            return read_cached_tile(zi, xi, yi, root=root, style=sty)
        return None
    try:
        if cache_ok:
            cached = read_cached_tile(zi, xi, yi, root=root, style=sty)
            if cached is not None:
                entry["result"] = cached
                return cached
        data = fetch_upstream_tile(zi, xi, yi, settings=settings, style=sty)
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
                write_cached_tile(zi, xi, yi, data, root=root, max_mb=max_mb, style=sty)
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
    detail: int = 100,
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
    # Integer hint only — client sets continuous zoom from canvas px × radius.
    z = zoom_for_radius_km(radius_km, lat)
    z = max(ZOOM_MIN, min(ZOOM_MAX, z))
    native_max = min(ZOOM_MAX, detail_max_zoom(detail))
    light_ok = bool(enabled) and tiles_configured(settings, STYLE_LIGHT)
    dark_ok = bool(enabled) and tiles_configured(settings, STYLE_DARK)
    from modules.lagebild_vector import (
        proxy_vector_style_url,
        vector_attribution,
        vector_configured,
    )

    vector_ok = bool(enabled) and vector_configured(settings)
    ready = vector_ok or light_ok or dark_ok
    light_url = proxy_tile_url_template(STYLE_LIGHT) if light_ok else ""
    dark_url = proxy_tile_url_template(STYLE_DARK) if dark_ok else ""
    attr = ""
    if vector_ok:
        attr = vector_attribution(settings)
    elif ready:
        attr = map_attribution(settings)
    return {
        "opacity_default": opacity,
        "tile_url": light_url or dark_url,
        "tile_url_light": light_url,
        "tile_url_dark": dark_url,
        "vector_ready": vector_ok,
        "vector_style_light": proxy_vector_style_url("phosphor-light") if vector_ok else "",
        "vector_style_dark": proxy_vector_style_url("phosphor-dark") if vector_ok else "",
        "tile_ready": ready,
        "attribution": attr,
        "zoom": z,
        "zoom_min": ZOOM_MIN,
        # Native tile ceiling; client may overscale above this to match radar km/px.
        "zoom_max": native_max,
        "zoom_max_native": native_max,
        "center_lat": lat,
        "center_lon": lon,
        "radius_km": int(radius_km),
        "upstream_configured": tiles_configured(settings),
    }


def reset_rate_limit_for_tests() -> None:
    global _next_fetch_ts, _backoff_until, _cache_bytes_est, _cache_bytes_root
    global _writes_since_trim, _warn_429_last, _warn_upstream_fail_last
    with _fetch_gate:
        _next_fetch_ts = 0.0
        _backoff_until = 0.0
    with _inflight_lock:
        _inflight.clear()
    _cache_bytes_est = 0
    _cache_bytes_root = None
    _writes_since_trim = 0
    _warn_429_last = 0.0
    _warn_upstream_fail_last = 0.0
