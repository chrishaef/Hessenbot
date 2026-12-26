# Lagebild MapLibre vector proxy — styles/glyphs/sprites/MVT, same-origin rewrite.
from __future__ import annotations

import json
import os
import re
import threading
import time
import zlib
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

from modules.lagebild_tiles import (
    BACKOFF_429_S,
    BACKOFF_5XX_S,
    BACKOFF_MAX_S,
    DEFAULT_CACHE_MB,
    FETCH_TIMEOUT_S,
    UPSTREAM_FAIL_LOG_INTERVAL_S,
    ZOOM_MAX,
    _executor,
    cache_root,
    clamp_cache_mb,
    ensure_cache_dir,
    tile_in_bot_region,
    tile_user_agent,
    _chmod_dir,
    _chmod_file,
    _maybe_trim_after_write,
)
from modules.log import logger
from modules.paths import ensure_parent_dir

# MapLibre zoom = Leaflet zoom − 1: 180 km on a phone scope needs z5 tiles.
VECTOR_ZOOM_MIN = 5
# Native MVT ceiling matches raster (z8–11). View zoom may overscale in MapLibre.
VECTOR_ZOOM_MAX = ZOOM_MAX
MAX_VECTOR_BYTES = 2 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
ATTRIBUTION_VECTOR = "© OpenMapTiles © OpenStreetMap contributors"
PROXY_TILES = "/api/public/lagebild/vector/tiles/{z}/{x}/{y}"
PROXY_GLYPHS = "/api/public/lagebild/vector/glyphs/{fontstack}/{range}.pbf"
PROXY_SPRITE = "/api/public/lagebild/vector/sprite/{variant}"
_ALLOWED_STYLE_NAMES = frozenset({"osm", "dark", "phosphor-light", "phosphor-dark"})
_COLOR_PAINT_KEYS = (
    "background-color",
    "fill-color",
    "fill-outline-color",
    "fill-extrusion-color",
    "line-color",
    "text-color",
    "text-halo-color",
    "icon-color",
    "icon-halo-color",
    "circle-color",
    "circle-stroke-color",
)
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_FONTSTACK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ,._-]{0,120}$")
_RANGE_RE = re.compile(r"^\d{1,6}-\d{1,6}$")
# MapLibre fragt Glyphen in 256er-Blöcken ab: 0-255, 256-511, … bis 65280-65535.
GLYPH_RANGE_SIZE = 256
GLYPH_RANGE_MAX_START = 65280
# Schrift, die MapLibre nimmt, wenn ein Layer kein text-font nennt.
DEFAULT_FONTSTACK = "Open Sans Regular,Arial Unicode MS Regular"
# Glyphen, die die Quelle nicht liefert: so lange nicht noch einmal anfragen.
GLYPH_MISS_TTL_S = 300.0
_GLYPH_MISS_MAX = 4096
# Ohne geladenen Style gibt es keine Liste erlaubter Schriften; neuer Ladeversuch
# frühestens nach dieser Zeit, sonst löst jede Glyphen-Anfrage einen Abruf aus.
STYLE_RETRY_S = 30.0
_VARIANT_RE = re.compile(r"^[a-z0-9-]{1,32}$")

_inflight_lock = threading.Lock()
_inflight: Dict[str, Dict[str, Any]] = {}
_fetch_gate = threading.Lock()
_next_fetch_ts = 0.0
_backoff_until = 0.0
_warn_fail_last = 0.0
# Captured after a successful style fetch (hosts + templates). Never log these.
_style_meta: Dict[str, Dict[str, Any]] = {}
_meta_lock = threading.Lock()
_glyph_miss: Dict[str, float] = {}
_glyph_miss_lock = threading.Lock()
_style_retry_ts = 0.0


def vector_style_upstream(settings: Any, kind: str) -> str:
    kind = "dark" if kind == "dark" else "osm"
    env_key = "HESSENBOT_VECTOR_STYLE_DARK" if kind == "dark" else "HESSENBOT_VECTOR_STYLE_OSM"
    env = (os.environ.get(env_key) or "").strip()
    if env:
        return env
    if settings is None:
        return ""
    attr = "lagebild_vector_style_dark" if kind == "dark" else "lagebild_vector_style_osm"
    return str(getattr(settings, attr, "") or "").strip()


def _http_url(raw: str) -> bool:
    try:
        p = urlparse(raw)
    except Exception:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def vector_configured(settings: Any = None) -> bool:
    if settings is None:
        try:
            import modules.settings as st

            settings = st
        except Exception:
            return False
    if not bool(getattr(settings, "lagebild_enabled", True)):
        return False
    return _http_url(vector_style_upstream(settings, "osm")) or _http_url(
        vector_style_upstream(settings, "dark")
    )


def vector_attribution(settings: Any = None) -> str:
    if settings is not None:
        custom = str(getattr(settings, "lagebild_tile_attribution", "") or "").strip()
        if custom:
            return custom
    if not vector_configured(settings):
        return ""
    return ATTRIBUTION_VECTOR


def validate_vector_xyz(z: Any, x: Any, y: Any) -> Optional[Tuple[int, int, int]]:
    try:
        zi = int(z)
        xi = int(x)
        yi = int(y)
    except (TypeError, ValueError):
        return None
    if zi < VECTOR_ZOOM_MIN or zi > VECTOR_ZOOM_MAX:
        return None
    n = 1 << zi
    if xi < 0 or yi < 0 or xi >= n or yi >= n:
        return None
    return zi, xi, yi


def _configured_hosts(settings: Any) -> set[str]:
    hosts: set[str] = set()
    for kind in ("osm", "dark"):
        raw = vector_style_upstream(settings, kind)
        if not _http_url(raw):
            continue
        hosts.add(urlparse(raw).netloc.lower())
    return hosts


def _host_allowed(url: str, settings: Any) -> bool:
    try:
        p = urlparse(url)
    except Exception:
        return False
    if p.scheme not in ("http", "https") or not p.netloc:
        return False
    return p.netloc.lower() in _configured_hosts(settings)


def _log_fail(status: int, *, reason: str = "") -> None:
    global _warn_fail_last
    now = time.time()
    if now - _warn_fail_last < UPSTREAM_FAIL_LOG_INTERVAL_S:
        return
    _warn_fail_last = now
    extra = f" ({reason})" if reason else ""
    logger.warning("System: lagebild vector upstream HTTP %s%s", status, extra)


def _request_headers(settings: Any, accept: str) -> Dict[str, str]:
    return {
        "User-Agent": tile_user_agent(settings),
        "Accept": accept,
        "Accept-Encoding": "gzip",
    }


def _apply_backoff(seconds: float) -> None:
    global _backoff_until
    until = time.time() + max(0.0, float(seconds))
    if until > _backoff_until:
        _backoff_until = until


def _inflate_gzip_capped(data: bytes, cap: int) -> Optional[bytes]:
    """Streaming inflate so a tiny gzip cannot expand past ``cap`` in RAM."""
    if len(data) < 2 or data[0] != 0x1F or data[1] != 0x8B:
        if len(data) > cap:
            return None
        return data
    dobj = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    step = 16384
    try:
        for i in range(0, len(data), step):
            out.extend(dobj.decompress(data[i : i + step]))
            if len(out) > cap:
                return None
        out.extend(dobj.flush())
    except Exception:
        return None
    if len(out) > cap:
        return None
    return bytes(out)


def _read_capped(resp: Any, cap: int) -> Optional[bytes]:
    cl = resp.headers.get("Content-Length")
    if cl is not None:
        try:
            if int(cl) > cap:
                return None
        except (TypeError, ValueError):
            pass
    buf = bytearray()
    try:
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > cap:
                return None
    except Exception:
        return None
    if not buf:
        return None
    return _inflate_gzip_capped(bytes(buf), cap)


def _fetch_url(url: str, *, settings: Any, cap: int, accept: str) -> Optional[bytes]:
    """Serialized GET, no redirects. Caller must have checked host allowlist."""
    global _next_fetch_ts
    if not _host_allowed(url, settings):
        logger.debug("System: lagebild vector rejected host")
        return None
    with _fetch_gate:
        now = time.time()
        if now < _backoff_until:
            return None
        wait = _next_fetch_ts - now
        if wait > 0:
            time.sleep(wait)
        _next_fetch_ts = time.time() + 0.08
        try:
            import requests

            resp = requests.get(
                url,
                timeout=FETCH_TIMEOUT_S,
                headers=_request_headers(settings, accept),
                stream=True,
                allow_redirects=False,
            )
        except Exception:
            logger.debug("System: lagebild vector fetch failed", exc_info=True)
            return None
        try:
            status = int(resp.status_code)
            if status in (301, 302, 303, 307, 308):
                _log_fail(status, reason="redirect-ignored")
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
                _log_fail(status, reason="backoff")
                return None
            if status >= 500:
                _apply_backoff(BACKOFF_5XX_S)
                _log_fail(status)
                return None
            if status != 200:
                _log_fail(status)
                return None
            return _read_capped(resp, cap)
        finally:
            try:
                resp.close()
            except Exception:
                pass


def _singleflight(key: str, fn):
    leader = False
    with _inflight_lock:
        entry = _inflight.get(key)
        if entry is None:
            entry = {"event": threading.Event(), "result": None}
            _inflight[key] = entry
            leader = True
    if not leader:
        entry["event"].wait(timeout=FETCH_TIMEOUT_S + 4.0)
        return entry.get("result")
    try:
        result = fn()
        entry["result"] = result
        return result
    finally:
        entry["event"].set()
        with _inflight_lock:
            cur = _inflight.get(key)
            if cur is entry:
                _inflight.pop(key, None)


def _cache_path(rel: str, *, root: str) -> Optional[str]:
    candidate = os.path.normpath(os.path.join(root, "vector", rel))
    base_abs = os.path.abspath(os.path.join(root, "vector"))
    if not candidate.startswith(base_abs + os.sep) and candidate != base_abs:
        return None
    return candidate


def _read_cache(rel: str, *, root: str) -> Optional[bytes]:
    path = _cache_path(rel, root=root)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        try:
            os.utime(path, None)
        except OSError:
            pass
        return data or None
    except OSError:
        return None


def _write_cache(rel: str, data: bytes, *, root: str, max_mb: int) -> None:
    if not data:
        return
    path = _cache_path(rel, root=root)
    if not path:
        return
    ensure_parent_dir(path)
    _chmod_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    _chmod_file(path)
    _maybe_trim_after_write(root, len(data), max_mb)


def _valid_xyz_template(url: str, settings: Any) -> bool:
    if not isinstance(url, str) or not _http_url(url):
        return False
    if "{z}" not in url or "{x}" not in url or "{y}" not in url:
        return False
    return _host_allowed(url, settings)


def _pick_basemap_source(style: dict) -> Optional[dict]:
    sources = style.get("sources")
    if not isinstance(sources, dict):
        return None
    for name in ("basemap", "openmaptiles"):
        src = sources.get(name)
        if isinstance(src, dict) and src.get("type") == "vector":
            return src
    return None


def _templates_from_source(src: dict, *, settings: Any) -> list[str]:
    tiles: list[str] = []
    for t in src.get("tiles") or []:
        if _valid_xyz_template(t, settings):
            tiles.append(t)
    if tiles:
        return tiles[:4]
    url = src.get("url")
    if not isinstance(url, str) or not _host_allowed(url, settings):
        return []
    body = _fetch_url(
        url,
        settings=settings,
        cap=MAX_JSON_BYTES,
        accept="application/json,application/vnd.mapbox.tile+json,*/*;q=0.5",
    )
    if not body:
        return []
    try:
        tilejson = json.loads(body.decode("utf-8"))
    except Exception:
        return []
    if not isinstance(tilejson, dict):
        return []
    for t in tilejson.get("tiles") or []:
        if _valid_xyz_template(t, settings):
            tiles.append(t)
    return tiles[:4]


def _style_fontstacks(style: dict) -> list[str]:
    """Font stacks the style can ask glyphs for (``text-font`` of its layers, joined by comma)."""
    found: set[str] = set()

    def _walk(val: Any) -> None:
        if isinstance(val, list):
            if val and all(isinstance(x, str) for x in val):
                stack = ",".join(x.strip() for x in val if x.strip())
                if _FONTSTACK_RE.match(stack):
                    found.add(stack)
                return
            for item in val:
                _walk(item)
        elif isinstance(val, dict):
            for item in val.values():
                _walk(item)

    layers = style.get("layers")
    if isinstance(layers, list):
        for layer in layers:
            if not isinstance(layer, dict):
                continue
            layout = layer.get("layout")
            if isinstance(layout, dict) and "text-font" in layout:
                _walk(layout["text-font"])
    return sorted(found)


def _glyph_range_ok(range_id: str) -> bool:
    """Only the 256 aligned blocks MapLibre requests: ``0-255``, ``256-511``, …"""
    if not _RANGE_RE.match(range_id or ""):
        return False
    start_s, end_s = range_id.split("-", 1)
    start, end = int(start_s), int(end_s)
    return (
        range_id == f"{start}-{end}"
        and start % GLYPH_RANGE_SIZE == 0
        and start <= GLYPH_RANGE_MAX_START
        and end == start + GLYPH_RANGE_SIZE - 1
    )


def _known_fontstacks() -> set[str]:
    """Font stacks of the styles fetched so far; empty while no style is known."""
    allowed: set[str] = set()
    with _meta_lock:
        for meta in _style_meta.values():
            allowed.update(meta.get("fontstacks") or [])
        if _style_meta:
            allowed.add(DEFAULT_FONTSTACK)
    return allowed


def _fontstack_allowed(stack: str, settings: Any) -> bool:
    """True if a fetched style uses this font stack.

    A configured style that was not fetched yet (bot restart with the page still
    open) is loaded once, at most every ``STYLE_RETRY_S`` seconds.
    """
    global _style_retry_ts
    if stack in _known_fontstacks():
        return True
    with _meta_lock:
        missing = [
            kind
            for kind in ("osm", "dark")
            if kind not in _style_meta and _http_url(vector_style_upstream(settings, kind))
        ]
    now = time.time()
    if not missing or now < _style_retry_ts:
        return False
    _style_retry_ts = now + STYLE_RETRY_S
    for kind in missing:
        _load_upstream_style(settings, kind)
    return stack in _known_fontstacks()


def _glyph_recently_missing(rel: str) -> bool:
    now = time.time()
    with _glyph_miss_lock:
        until = _glyph_miss.get(rel)
        if until is None:
            return False
        if now < until:
            return True
        _glyph_miss.pop(rel, None)
        return False


def _remember_glyph_miss(rel: str) -> None:
    now = time.time()
    with _glyph_miss_lock:
        if len(_glyph_miss) >= _GLYPH_MISS_MAX:
            for key in [k for k, until in _glyph_miss.items() if until <= now]:
                _glyph_miss.pop(key, None)
            if len(_glyph_miss) >= _GLYPH_MISS_MAX:
                _glyph_miss.clear()
        _glyph_miss[rel] = now + GLYPH_MISS_TTL_S


def _extract_hosts_and_templates(
    style: dict, style_url: str, *, settings: Any
) -> Dict[str, Any]:
    """Only basemap/openmaptiles templates on configured style hosts (no extra sources)."""
    tiles: list[str] = []
    src = _pick_basemap_source(style)
    if src is not None:
        tiles = _templates_from_source(src, settings=settings)
    glyphs = str(style.get("glyphs") or "")
    sprite = str(style.get("sprite") or "")
    if glyphs and ("{fontstack}" not in glyphs or "{range}" not in glyphs):
        glyphs = ""
    if glyphs:
        probe = glyphs.replace("{fontstack}", "x").replace("{range}", "0-0")
        if not _host_allowed(probe, settings):
            glyphs = ""
    if sprite and (not sprite.startswith("http") or not _host_allowed(sprite, settings)):
        sprite = ""
    return {
        "tile_templates": tiles,
        "glyphs": glyphs,
        "sprite": sprite,
        "style_url": style_url,
        "fontstacks": _style_fontstacks(style),
    }


def _keep_basemap_sources(style: dict) -> dict:
    sources = style.get("sources")
    if not isinstance(sources, dict):
        return style
    keep: Dict[str, Any] = {}
    for name in ("basemap", "openmaptiles"):
        src = sources.get(name)
        if isinstance(src, dict) and src.get("type") == "vector":
            keep = {name: src}
            break
    style["sources"] = keep
    keep_names = set(keep)
    layers = style.get("layers")
    if isinstance(layers, list):
        out = []
        for layer in layers:
            if not isinstance(layer, dict):
                continue
            if layer.get("type") == "background":
                out.append(layer)
                continue
            if layer.get("source") in keep_names:
                out.append(layer)
        style["layers"] = out
    if "terrain" in style:
        style.pop("terrain", None)
    return style


def _rewrite_to_proxy(style: dict, *, variant: str) -> dict:
    sources = style.get("sources")
    if isinstance(sources, dict):
        for src in sources.values():
            if not isinstance(src, dict):
                continue
            src.pop("url", None)
            src["tiles"] = [PROXY_TILES]
            src["type"] = "vector"
            src["minzoom"] = VECTOR_ZOOM_MIN
            src["maxzoom"] = VECTOR_ZOOM_MAX
    style["glyphs"] = PROXY_GLYPHS
    style["sprite"] = PROXY_SPRITE.format(variant=variant)
    return style


def _parse_rgb(color: str) -> Optional[Tuple[float, float, float, float]]:
    c = color.strip()
    m = _HEX_RE.match(c)
    if m:
        h = m.group(1)
        if len(h) == 3:
            r, g, b = (int(h[i] * 2, 16) for i in range(3))
            a = 1.0
        elif len(h) == 6:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            a = 1.0
        else:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            a = int(h[6:8], 16) / 255.0
        return r / 255.0, g / 255.0, b / 255.0, a
    if c.startswith("rgba(") or c.startswith("rgb("):
        inner = c[c.find("(") + 1 : c.rfind(")")]
        parts = [p.strip() for p in inner.split(",")]
        if len(parts) >= 3:
            try:
                r, g, b = float(parts[0]), float(parts[1]), float(parts[2])
                a = float(parts[3]) if len(parts) > 3 else 1.0
                if r > 1 or g > 1 or b > 1:
                    r, g, b = r / 255.0, g / 255.0, b / 255.0
                return r, g, b, a
            except (TypeError, ValueError):
                return None
    if c.startswith("hsla(") or c.startswith("hsl("):
        inner = c[c.find("(") + 1 : c.rfind(")")]
        parts = [p.strip() for p in inner.split(",")]
        if len(parts) >= 3:
            try:
                h = float(parts[0])
                s = float(parts[1].rstrip("%")) / 100.0
                l = float(parts[2].rstrip("%")) / 100.0
                a = float(parts[3]) if len(parts) > 3 else 1.0
                r, g, b = _hsl_to_rgb(h % 360.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, l)))
                return r, g, b, a
            except (TypeError, ValueError):
                return None
    return None


def _rgb_to_hsl(r: float, g: float, b: float) -> tuple[float, float, float]:
    mx = max(r, g, b)
    mn = min(r, g, b)
    l = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (1.0 - abs(2.0 * l - 1.0)) if (1.0 - abs(2.0 * l - 1.0)) > 1e-9 else 0.0
    if mx == r:
        h = ((g - b) / d) % 6.0
    elif mx == g:
        h = (b - r) / d + 2.0
    else:
        h = (r - g) / d + 4.0
    return h * 60.0, s, l


def _hsl_to_rgb(h: float, s: float, l: float) -> tuple[float, float, float]:
    c = (1.0 - abs(2.0 * l - 1.0)) * s
    x = c * (1.0 - abs((h / 60.0) % 2.0 - 1.0))
    m = l - c / 2.0
    if 0 <= h < 60:
        rp, gp, bp = c, x, 0.0
    elif 60 <= h < 120:
        rp, gp, bp = x, c, 0.0
    elif 120 <= h < 180:
        rp, gp, bp = 0.0, c, x
    elif 180 <= h < 240:
        rp, gp, bp = 0.0, x, c
    elif 240 <= h < 300:
        rp, gp, bp = x, 0.0, c
    else:
        rp, gp, bp = c, 0.0, x
    return rp + m, gp + m, bp + m


# Client Lagebild ramp (RequestEchoWindow.Scope MapToPhosphor), dark → bright.
_PHOSPHOR_RAMP: tuple[tuple[int, int, int], ...] = (
    (0x01, 0x05, 0x03),
    (0x06, 0x24, 0x18),
    (0x0C, 0x44, 0x2E),
    (0x14, 0x6E, 0x4B),
    (0x20, 0xA6, 0x72),
    (0x4A, 0xE8, 0xA8),
)
_PHOS_ROLE_LAND = "land"
_PHOS_ROLE_WATER = "water"
_PHOS_ROLE_ROAD = "road"
_PHOS_ROLE_ROAD_MAJOR = "road_major"
_PHOS_ROLE_LABEL = "label"
_PHOS_ROLE_BOUNDARY = "boundary"
_PHOS_ROLE_MUTE = "mute"
_PHOS_ROLE_AUTO = "auto"


def _ramp_color(level: float, *, alpha: float = 1.0, soft: float = 1.0) -> str:
    """Pick a color on the 6-step client ramp (level 0..1)."""
    n = len(_PHOSPHOR_RAMP) - 1
    t = max(0.0, min(1.0, float(level))) * n
    i0 = int(t)
    i1 = min(n, i0 + 1)
    f = t - i0
    r0, g0, b0 = _PHOSPHOR_RAMP[i0]
    r1, g1, b1 = _PHOSPHOR_RAMP[i1]
    soft = max(0.35, min(1.0, float(soft)))
    r = int((r0 + (r1 - r0) * f) * soft)
    g = int((g0 + (g1 - g0) * f) * soft)
    b = int((b0 + (b1 - b0) * f) * soft)
    r = max(0, min(255, r))
    g = max(0, min(255, g))
    b = max(0, min(255, b))
    a = max(0.0, min(1.0, float(alpha)))
    if a < 0.999:
        return f"rgba({r},{g},{b},{round(a, 3)})"
    return f"#{r:02x}{g:02x}{b:02x}"


def _layer_phosphor_role(layer: dict) -> str:
    """Classify OpenMapTiles layers for CRT phosphor (roads bright, land dark)."""
    sl = str(layer.get("source-layer") or "").lower()
    lid = str(layer.get("id") or "").lower()
    ltype = str(layer.get("type") or "")
    if ltype == "background":
        return _PHOS_ROLE_LAND
    if sl in ("building", "housenumber") or "building" in lid:
        return _PHOS_ROLE_MUTE
    if sl == "poi" or lid.startswith("poi") or "poi-" in lid:
        return _PHOS_ROLE_MUTE
    if sl in ("water",) or (ltype == "fill" and "water" in lid and "waterway" not in lid):
        return _PHOS_ROLE_WATER
    if sl == "waterway" or "waterway" in lid:
        return _PHOS_ROLE_WATER
    if ltype == "symbol" or sl in ("place", "transportation_name", "water_name"):
        return _PHOS_ROLE_LABEL
    if sl == "park":
        # OpenMapTiles "park" is usually a fill; symbol layers still hit the branch above.
        return _PHOS_ROLE_LAND
    if sl == "transportation" or "highway" in lid or "road" in lid or "tunnel" in lid or "bridge" in lid:
        major = (
            "motorway" in lid
            or "trunk" in lid
            or "primary" in lid
            or "motorway" in str(layer.get("filter") or "")
        )
        return _PHOS_ROLE_ROAD_MAJOR if major else _PHOS_ROLE_ROAD
    if sl == "boundary" or "boundary" in lid:
        return _PHOS_ROLE_BOUNDARY
    if sl in ("landcover", "landuse", "park") or ltype == "fill":
        return _PHOS_ROLE_LAND
    if ltype == "line":
        return _PHOS_ROLE_ROAD
    return _PHOS_ROLE_AUTO


def phosphor_css_color(
    color: str,
    *,
    dark: bool,
    role: str = _PHOS_ROLE_AUTO,
    land_kind: str = "",
) -> str:
    """Map CSS color onto the Meshhessen-Client CRT phosphor ramp.

    Lagebild always targets dark land + bright roads/labels (client MapToPhosphor
    inverts light raster tiles). Light/dark CRT share the same ramp (no soft dim).
    """
    parsed = _parse_rgb(color)
    if parsed is None:
        return color
    r, g, b, a = parsed
    _h, _s, l = _rgb_to_hsl(r, g, b)
    soft = 1.0
    # CRT polarity: invert lightness so pale land collapses and dark strokes glow.
    v = max(0.0, min(1.0, 1.0 - l))
    v = v**1.35  # client uses pow(v, 1.5) after invert
    role = role or _PHOS_ROLE_AUTO
    if role == _PHOS_ROLE_LAND:
        # Mottled land/forest (client midFrac ~32%); wood/park a bit brighter than bare land.
        kind = (land_kind or "").lower()
        if any(k in kind for k in ("wood", "forest", "scrub")):
            level = 0.20 + v * 0.28
            a = min(a if a < 0.999 else 0.72, 0.72)
        elif any(k in kind for k in ("park", "grass", "orchard", "farm")):
            level = 0.16 + v * 0.30
            a = min(a if a < 0.999 else 0.65, 0.68)
        else:
            level = 0.10 + v * 0.26
            a = min(a, 0.55) if a > 0.05 else a
    elif role == _PHOS_ROLE_WATER:
        # Rivers/lakes as mid phosphor (readable, not competing with highways).
        level = 0.22 + v * 0.28
        a = min(a if a < 0.999 else 0.78, 0.82)
    elif role == _PHOS_ROLE_ROAD_MAJOR:
        # Near ramp tip #4ae8a8.
        level = 0.90 + max(v, 0.6) * 0.10
        a = max(a, 0.96)
    elif role == _PHOS_ROLE_ROAD:
        level = 0.70 + max(v, 0.45) * 0.28
        a = max(a, 0.92)
    elif role == _PHOS_ROLE_LABEL:
        level = 0.82 + max(v, 0.55) * 0.18
        a = max(a, 0.95)
    elif role == _PHOS_ROLE_BOUNDARY:
        level = 0.32 + v * 0.32
        a = min(a if a < 0.999 else 0.65, 0.7)
    elif role == _PHOS_ROLE_MUTE:
        level = 0.05 + v * 0.12
        a = min(a, 0.25)
    else:
        level = 0.08 + v * 0.72
    _ = dark  # CRT ramp identical; theme only picks which phosphor-* style name.
    return _ramp_color(level, alpha=a, soft=soft)


def _phosphorize_value(
    val: Any, *, dark: bool, role: str, land_kind: str = ""
) -> Any:
    if isinstance(val, str) and (val.startswith("#") or val.startswith("rgb") or val.startswith("hsl")):
        return phosphor_css_color(val, dark=dark, role=role, land_kind=land_kind)
    if isinstance(val, list):
        return [_phosphorize_value(x, dark=dark, role=role, land_kind=land_kind) for x in val]
    if isinstance(val, dict):
        return {k: _phosphorize_value(v, dark=dark, role=role, land_kind=land_kind) for k, v in val.items()}
    return val


def _scale_width_value(val: Any, factor: float) -> Any:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return round(float(val) * factor, 3)
    if isinstance(val, list):
        if len(val) >= 2 and val[0] == "interpolate":
            out = list(val)
            # interpolate, [linear], ["zoom"], z, w, z, w, ...
            for i in range(3, len(out)):
                if (i - 3) % 2 == 1:
                    out[i] = _scale_width_value(out[i], factor)
            return out
        if len(val) >= 1 and isinstance(val[0], str) and val[0] in ("literal",):
            return val
        # Mapbox stop form {"base": n, "stops": [[z,w],...]} handled via dict branch.
        return [_scale_width_value(x, factor) for x in val]
    if isinstance(val, dict):
        if "stops" in val and isinstance(val["stops"], list):
            stops = []
            for stop in val["stops"]:
                if isinstance(stop, (list, tuple)) and len(stop) >= 2:
                    stops.append([stop[0], _scale_width_value(stop[1], factor)])
                else:
                    stops.append(stop)
            out = dict(val)
            out["stops"] = stops
            return out
        return {k: _scale_width_value(v, factor) for k, v in val.items()}
    return val


def _ensure_lagebild_road_width(val: Any, *, min_w: float) -> Any:
    """Guarantee visible stroke width around Lagebild view zoom (≈ z8–10)."""
    min_w = max(0.2, float(min_w))
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return max(float(val), min_w)
    if isinstance(val, dict) and isinstance(val.get("stops"), list):
        stops = []
        for stop in val["stops"]:
            if isinstance(stop, (list, tuple)) and len(stop) >= 2:
                z, w = stop[0], stop[1]
                if isinstance(w, (int, float)) and not isinstance(w, bool):
                    try:
                        zf = float(z)
                    except (TypeError, ValueError):
                        zf = 99.0
                    if zf <= 11:
                        w = max(float(w), min_w)
                    stops.append([z, w])
                else:
                    stops.append(list(stop))
            else:
                stops.append(stop)
        # Prepend low-zoom floor when OSM hides the class until z12+.
        first_z = None
        for stop in stops:
            if isinstance(stop, (list, tuple)) and len(stop) >= 1:
                try:
                    first_z = float(stop[0])
                    break
                except (TypeError, ValueError):
                    pass
        if first_z is None or first_z > 9.5:
            stops = [[8, min_w], [9.5, min_w]] + stops
        out = dict(val)
        out["stops"] = stops
        return out
    if isinstance(val, list) and len(val) >= 2 and val[0] == "interpolate":
        out = list(val)
        for i in range(3, len(out)):
            if (i - 3) % 2 == 1:
                out[i] = _ensure_lagebild_road_width(out[i], min_w=min_w)
        return out
    return val


def _lagebild_road_width(val: Any, *, major: bool) -> Any:
    fac = 1.85 if major else 1.5
    min_w = 1.55 if major else 0.8
    return _ensure_lagebild_road_width(_scale_width_value(val, fac), min_w=min_w)


def _label_density_muted(layer: dict) -> bool:
    """Hide dense place/road-name labels (client raster stays sparse)."""
    sl = str(layer.get("source-layer") or "").lower()
    lid = str(layer.get("id") or "").lower()
    if sl == "transportation_name" or "road-label" in lid or "highway-name" in lid:
        return True
    if sl == "place" or lid.startswith("place-"):
        if any(k in lid for k in ("city", "town", "state", "country", "village", "suburb", "hamlet")):
            return False
        flt = str(layer.get("filter") or "").lower()
        if any(k in flt for k in ("city", "town", "state", "country", "village", "suburb", "hamlet", "capital")):
            return False
        return True
    return False


def phosphorize_style(style: dict, *, dark: bool) -> dict:
    """CRT phosphor like Meshhessen-Client Lagebild: dark land, bright roads/labels."""
    layers = style.get("layers")
    if not isinstance(layers, list):
        return style
    bg = _ramp_color(0.0, soft=1.0)
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        role = _layer_phosphor_role(layer)
        lid = str(layer.get("id") or "")
        mute = role == _PHOS_ROLE_MUTE or (
            role == _PHOS_ROLE_LABEL and _label_density_muted(layer)
        )
        # Drop building/POI/dense labels; client raster has no building footprints.
        if mute:
            layout = layer.get("layout")
            if not isinstance(layout, dict):
                layout = {}
                layer["layout"] = layout
            layout["visibility"] = "none"
        paint = layer.get("paint")
        if not isinstance(paint, dict):
            paint = {}
            layer["paint"] = paint
        for key in list(paint.keys()):
            if key in _COLOR_PAINT_KEYS or str(key).endswith("-color"):
                paint[key] = _phosphorize_value(
                    paint[key], dark=dark, role=role, land_kind=lid
                )
            elif key in ("line-width", "line-gap-width") and role in (
                _PHOS_ROLE_ROAD,
                _PHOS_ROLE_ROAD_MAJOR,
            ):
                paint[key] = _lagebild_road_width(
                    paint[key], major=(role == _PHOS_ROLE_ROAD_MAJOR)
                )
            elif key in ("fill-opacity", "line-opacity") and role == _PHOS_ROLE_LAND:
                cap = 0.72 if any(k in lid.lower() for k in ("wood", "forest", "park", "grass")) else 0.55
                paint[key] = _phosphorize_opacity_cap(paint[key], cap)
            elif key in ("fill-opacity",) and role == _PHOS_ROLE_WATER:
                paint[key] = _phosphorize_opacity_cap(paint[key], 0.85)
            elif key == "line-opacity" and role in (_PHOS_ROLE_ROAD, _PHOS_ROLE_ROAD_MAJOR):
                # Keep roads opaque enough that alpha mutations stay testable/visible.
                if isinstance(paint[key], (int, float)) and not isinstance(paint[key], bool):
                    paint[key] = max(float(paint[key]), 0.92)
        if layer.get("type") == "background":
            paint["background-color"] = bg
        if layer.get("type") == "symbol" and not mute:
            # Client remaps shields into phosphor; hide colorful OSM shield icons.
            paint["icon-opacity"] = 0
            if "icon-color" in paint:
                paint["icon-color"] = _ramp_color(0.85, soft=1.0)
            if role == _PHOS_ROLE_LABEL:
                # Readable phosphor labels: bright text, dark halo (client glow analogue).
                paint["text-color"] = _ramp_color(0.94, soft=1.0)
                paint["text-halo-color"] = "rgba(1,5,3,0.92)"
                if "text-halo-width" not in paint:
                    paint["text-halo-width"] = 1.4
                else:
                    hw = paint["text-halo-width"]
                    if isinstance(hw, (int, float)):
                        paint["text-halo-width"] = max(1.2, float(hw))
                layout = layer.get("layout")
                if not isinstance(layout, dict):
                    layout = {}
                    layer["layout"] = layout
                layout.setdefault("text-optional", True)
    return style


def _phosphorize_opacity_cap(val: Any, cap: float) -> Any:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return min(float(val), cap)
    if isinstance(val, list):
        return [_phosphorize_opacity_cap(x, cap) for x in val]
    if isinstance(val, dict):
        if "stops" in val and isinstance(val["stops"], list):
            stops = []
            for stop in val["stops"]:
                if isinstance(stop, (list, tuple)) and len(stop) >= 2:
                    stops.append([stop[0], _phosphorize_opacity_cap(stop[1], cap)])
                else:
                    stops.append(stop)
            out = dict(val)
            out["stops"] = stops
            return out
        return {k: _phosphorize_opacity_cap(v, cap) for k, v in val.items()}
    return val


def _base_kind_for(name: str) -> str:
    # CRT phosphor always prefers the richer OSM style (review M2); dark falls back if needed.
    if name.startswith("phosphor"):
        return "osm"
    if name == "dark":
        return "dark"
    return "osm"


def _resolve_upstream_kind(settings: Any, wanted: str) -> str:
    wanted = "dark" if wanted == "dark" else "osm"
    if _http_url(vector_style_upstream(settings, wanted)):
        return wanted
    other = "osm" if wanted == "dark" else "dark"
    if _http_url(vector_style_upstream(settings, other)):
        return other
    return wanted


def rewrite_style_document(raw: dict, *, name: str, style_url: str) -> dict:
    """Testable: drop extras, same-origin URLs, optional phosphor colors."""
    style = json.loads(json.dumps(raw))
    if not isinstance(style, dict):
        return {}
    style = _keep_basemap_sources(style)
    # Phosphor CRT uses OSM base → osm sprites; plain dark keeps dark sprites.
    if name.startswith("phosphor"):
        variant = "osm"
    elif "dark" in name:
        variant = "dark"
    else:
        variant = "osm"
    style = _rewrite_to_proxy(style, variant=variant)
    if name.startswith("phosphor"):
        style = phosphorize_style(style, dark=("dark" in name))
    dumped = json.dumps(style)
    # Belt: no leftover absolute http(s) in tiles/glyphs/sprite.
    if "http://" in dumped or "https://" in dumped:
        style["sources"] = _rewrite_to_proxy(style, variant=variant).get("sources", style.get("sources"))
        style["glyphs"] = PROXY_GLYPHS
        style["sprite"] = PROXY_SPRITE.format(variant=variant)
    return style


def _load_upstream_style(settings: Any, kind: str) -> Optional[dict]:
    url = vector_style_upstream(settings, kind)
    if not _http_url(url):
        return None

    def _do() -> Optional[dict]:
        body = _fetch_url(
            url,
            settings=settings,
            cap=MAX_JSON_BYTES,
            accept="application/json,application/vnd.mapbox.style+json,*/*;q=0.5",
        )
        if not body:
            return None
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        meta = _extract_hosts_and_templates(data, url, settings=settings)
        with _meta_lock:
            _style_meta[kind] = meta
        _write_cached_style_json(kind, data, settings=settings)
        return data

    data = _singleflight(f"style:{kind}", _do)
    if data is not None:
        return data
    cached = _read_cached_style_json(kind, settings=settings)
    if cached is None:
        return None
    meta = _extract_hosts_and_templates(
        cached, vector_style_upstream(settings, kind), settings=settings
    )
    with _meta_lock:
        if kind not in _style_meta:
            _style_meta[kind] = meta
    return cached


def _read_cached_style_json(kind: str, *, settings: Any) -> Optional[dict]:
    root = cache_root(settings)
    if not root:
        return None
    try:
        ensure_cache_dir(root)
    except OSError:
        return None
    raw = _read_cache(f"style/upstream-{kind}.json", root=root)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _write_cached_style_json(kind: str, data: dict, *, settings: Any) -> None:
    root = cache_root(settings)
    if not root:
        return
    try:
        ensure_cache_dir(root)
        max_mb = clamp_cache_mb(getattr(settings, "lagebild_tile_cache_mb", DEFAULT_CACHE_MB))
        blob = json.dumps(data, separators=(",", ":")).encode("utf-8")
        _write_cache(f"style/upstream-{kind}.json", blob, root=root, max_mb=max_mb)
    except Exception:
        logger.debug("System: lagebild vector style cache write failed", exc_info=True)


def get_rewritten_style(name: str, *, settings: Any = None) -> Optional[bytes]:
    if name not in _ALLOWED_STYLE_NAMES:
        return None
    if settings is None:
        import modules.settings as st

        settings = st
    if not vector_configured(settings):
        return None

    def _do() -> Optional[bytes]:
        kind = _resolve_upstream_kind(settings, _base_kind_for(name))
        raw = _load_upstream_style(settings, kind)
        if not raw:
            return None
        url = vector_style_upstream(settings, kind)
        out = rewrite_style_document(raw, name=name, style_url=url)
        return json.dumps(out, separators=(",", ":")).encode("utf-8")

    fut = _executor.submit(_singleflight, f"style-doc:{name}", _do)
    try:
        return fut.result(timeout=FETCH_TIMEOUT_S + 8.0)
    except Exception:
        return None


def _tile_template(settings: Any) -> str:
    with _meta_lock:
        for kind in ("osm", "dark"):
            meta = _style_meta.get(kind) or {}
            tpls = meta.get("tile_templates") or []
            if tpls:
                return str(tpls[0])
    return ""


def get_vector_tile_bytes(
    z: Any,
    x: Any,
    y: Any,
    *,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_km: float = 100.0,
    settings: Any = None,
) -> Optional[bytes]:
    xyz = validate_vector_xyz(z, x, y)
    if xyz is None:
        return None
    zi, xi, yi = xyz
    if settings is None:
        import modules.settings as st

        settings = st
    if lat is not None and lon is not None:
        if not tile_in_bot_region(zi, xi, yi, lat=float(lat), lon=float(lon), radius_km=float(radius_km)):
            return None
    root = cache_root(settings)
    rel = f"tiles/{zi}/{xi}/{yi}.pbf"
    try:
        ensure_cache_dir(root)
    except OSError:
        root = ""
    if root:
        cached = _read_cache(rel, root=root)
        if cached is not None:
            return cached
    if not vector_configured(settings):
        return None

    def _do() -> Optional[bytes]:
        if root:
            hit = _read_cache(rel, root=root)
            if hit is not None:
                return hit
        if not _style_meta:
            _load_upstream_style(settings, _resolve_upstream_kind(settings, "osm"))
        tmpl = _tile_template(settings)
        if not tmpl or "{z}" not in tmpl:
            return None
        url = tmpl.replace("{z}", str(zi)).replace("{x}", str(xi)).replace("{y}", str(yi))
        body = _fetch_url(
            url,
            settings=settings,
            cap=MAX_VECTOR_BYTES,
            accept="application/x-protobuf,application/vnd.mapbox-vector-tile,application/octet-stream,*/*;q=0.5",
        )
        if body and root:
            try:
                max_mb = clamp_cache_mb(getattr(settings, "lagebild_tile_cache_mb", DEFAULT_CACHE_MB))
                _write_cache(rel, body, root=root, max_mb=max_mb)
            except Exception:
                logger.debug("System: lagebild vector cache write failed", exc_info=True)
        return body

    fut = _executor.submit(_singleflight, f"vtile:{zi}/{xi}/{yi}", _do)
    try:
        return fut.result(timeout=FETCH_TIMEOUT_S + 4.0)
    except Exception:
        return None


def get_vector_glyphs(fontstack: str, range_id: str, *, settings: Any = None) -> Optional[bytes]:
    stack = unquote(fontstack or "")
    if not _FONTSTACK_RE.match(stack) or not _glyph_range_ok(range_id or ""):
        return None
    if settings is None:
        import modules.settings as st

        settings = st
    # Nur Schriften des geladenen Styles: sonst wäre jeder erfundene Name ein
    # Abruf bei der Quelle (und eine Datei im Cache).
    if not _fontstack_allowed(stack, settings):
        return None
    root = cache_root(settings)
    safe = quote(stack, safe=" ")
    rel = f"glyphs/{safe}/{range_id}.pbf"
    if _glyph_recently_missing(rel):
        return None
    try:
        ensure_cache_dir(root)
    except OSError:
        root = ""
    if root:
        cached = _read_cache(rel, root=root)
        if cached is not None:
            return cached

    def _do() -> Optional[bytes]:
        if root:
            hit = _read_cache(rel, root=root)
            if hit is not None:
                return hit
        if not _style_meta:
            _load_upstream_style(settings, _resolve_upstream_kind(settings, "osm"))
        with _meta_lock:
            glyphs = ""
            for kind in ("osm", "dark"):
                glyphs = str((_style_meta.get(kind) or {}).get("glyphs") or "")
                if glyphs:
                    break
        if not glyphs:
            return None
        url = glyphs.replace("{fontstack}", quote(stack)).replace("{range}", range_id)
        in_backoff = time.time() < _backoff_until
        body = _fetch_url(
            url,
            settings=settings,
            cap=MAX_VECTOR_BYTES,
            accept="application/x-protobuf,application/octet-stream,*/*;q=0.5",
        )
        if not body and not in_backoff and time.time() >= _backoff_until:
            # Die Quelle hat geantwortet und hat den Block nicht (404 o. ä.).
            _remember_glyph_miss(rel)
        if body and root:
            try:
                max_mb = clamp_cache_mb(getattr(settings, "lagebild_tile_cache_mb", DEFAULT_CACHE_MB))
                _write_cache(rel, body, root=root, max_mb=max_mb)
            except Exception:
                logger.debug("System: lagebild vector glyph cache write failed", exc_info=True)
        return body

    fut = _executor.submit(_singleflight, f"glyph:{safe}:{range_id}", _do)
    try:
        return fut.result(timeout=FETCH_TIMEOUT_S + 4.0)
    except Exception:
        return None


def get_vector_sprite(variant: str, suffix: str, *, settings: Any = None) -> Optional[bytes]:
    if variant not in ("osm", "dark"):
        return None
    if not _VARIANT_RE.match(variant or "") or suffix not in (".png", ".json", "@2x.png", "@2x.json"):
        return None
    if settings is None:
        import modules.settings as st

        settings = st
    kind = "dark" if variant == "dark" else "osm"
    root = cache_root(settings)
    rel = f"sprite/{variant}{suffix}"
    try:
        ensure_cache_dir(root)
    except OSError:
        root = ""
    if root:
        cached = _read_cache(rel, root=root)
        if cached is not None:
            return cached

    def _do() -> Optional[bytes]:
        if root:
            hit = _read_cache(rel, root=root)
            if hit is not None:
                return hit
        resolved = _resolve_upstream_kind(settings, kind)
        if not _style_meta.get(resolved):
            _load_upstream_style(settings, resolved)
        with _meta_lock:
            sprite = str((_style_meta.get(resolved) or {}).get("sprite") or "")
            if not sprite:
                other = "osm" if resolved == "dark" else "dark"
                sprite = str((_style_meta.get(other) or {}).get("sprite") or "")
        if not sprite:
            return None
        url = sprite + suffix
        accept = "image/png" if suffix.endswith(".png") else "application/json"
        body = _fetch_url(url, settings=settings, cap=MAX_VECTOR_BYTES, accept=accept)
        if body and root:
            try:
                max_mb = clamp_cache_mb(getattr(settings, "lagebild_tile_cache_mb", DEFAULT_CACHE_MB))
                _write_cache(rel, body, root=root, max_mb=max_mb)
            except Exception:
                logger.debug("System: lagebild vector sprite cache write failed", exc_info=True)
        return body

    fut = _executor.submit(_singleflight, f"sprite:{variant}{suffix}", _do)
    try:
        return fut.result(timeout=FETCH_TIMEOUT_S + 4.0)
    except Exception:
        return None


def proxy_vector_style_url(name: str) -> str:
    return f"/api/public/lagebild/vector/style/{name}"


def reset_vector_state_for_tests() -> None:
    global _next_fetch_ts, _backoff_until, _warn_fail_last, _style_retry_ts
    with _fetch_gate:
        _next_fetch_ts = 0.0
        _backoff_until = 0.0
    with _inflight_lock:
        _inflight.clear()
    with _meta_lock:
        _style_meta.clear()
    with _glyph_miss_lock:
        _glyph_miss.clear()
    _style_retry_ts = 0.0
    _warn_fail_last = 0.0
