# Local bot channel / air utilization samples for the Statistik activity chart.
# Reads interface.nodes[myNode].deviceMetrics only — no mesh TX, not remote stations.
# Minute samples live in RAM and are mirrored to data/local_util.json (24h window).

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from modules.log import logger
from modules.paths import ensure_parent_dir, path_in_repo

SAMPLE_INTERVAL_SEC = 60
WINDOW_MINUTES = 24 * 60
_KEY_FMT = "%Y-%m-%d %H:%M:00"
LOCAL_UTIL_PATH = "data/local_util.json"

_lock = threading.Lock()
_last_minute_key: Optional[str] = None
_chutil: Dict[str, float] = {}
_airtx: Dict[str, float] = {}
_loaded: bool = False
_load_failed: bool = False
_dirty: bool = False


def _path() -> str:
    return path_in_repo(LOCAL_UTIL_PATH)


def reset_for_tests() -> None:
    global _last_minute_key, _loaded, _load_failed, _dirty
    with _lock:
        _chutil.clear()
        _airtx.clear()
        _last_minute_key = None
        _loaded = False
        _load_failed = False
        _dirty = False


def _node_key(node_num: int) -> str:
    return f"!{int(node_num):08x}"


def _iface_connected(iface: Any) -> bool:
    ev = getattr(iface, "isConnected", None)
    if ev is None:
        return True
    is_set = getattr(ev, "is_set", None)
    if callable(is_set):
        return bool(is_set())
    return bool(ev)


def _my_node_num(sm: Any, iface: Any, idx: int) -> Optional[int]:
    raw = getattr(sm, f"myNodeNum{idx}", None)
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    try:
        info = iface.getMyNodeInfo() or {}
        num = info.get("num") or (info.get("user") or {}).get("id")
        if isinstance(num, str) and num.startswith("!"):
            return int(num[1:], 16)
        if num is not None:
            return int(num)
    except Exception:
        pass
    try:
        my = getattr(getattr(iface, "myInfo", None), "my_node_num", None)
        if my is not None:
            return int(my)
    except Exception:
        pass
    return None


def _device_metrics(node: Dict[str, Any]) -> Dict[str, Any]:
    dm = node.get("deviceMetrics") or node.get("device_metrics") or {}
    return dm if isinstance(dm, dict) else {}


def _metric(dm: Dict[str, Any], *names: str) -> Optional[float]:
    for name in names:
        if name not in dm:
            continue
        try:
            return float(dm[name])
        except (TypeError, ValueError):
            continue
    return None


def read_bot_util(system_mod: Any = None) -> Optional[Tuple[float, float]]:
    """Bot-own ChUtil%/AirTx% from the first connected local interface node cache."""
    if system_mod is None:
        import modules.system as system_mod
    for i in range(1, 10):
        if not getattr(system_mod, f"interface{i}_enabled", False):
            continue
        iface = getattr(system_mod, f"interface{i}", None)
        if iface is None or not _iface_connected(iface):
            continue
        my = _my_node_num(system_mod, iface, i)
        if my is None:
            continue
        nodes = getattr(iface, "nodes", None) or {}
        node = nodes.get(_node_key(my)) or nodes.get(f"{int(my):08x}") or {}
        if not isinstance(node, dict):
            continue
        dm = _device_metrics(node)
        ch = _metric(dm, "channelUtilization", "channel_utilization")
        air = _metric(dm, "airUtilTx", "air_util_tx")
        if ch is None and air is None:
            continue
        return (
            round(float(ch if ch is not None else 0.0), 2),
            round(float(air if air is not None else 0.0), 2),
        )
    return None


def _prune(now_dt: datetime) -> None:
    oldest = (now_dt - timedelta(minutes=WINDOW_MINUTES - 1)).strftime(_KEY_FMT)
    for store in (_chutil, _airtx):
        for key in [k for k in store if k < oldest]:
            del store[key]


def _coerce_float_map(raw: Any) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for key, val in raw.items():
        if not isinstance(key, str):
            continue
        try:
            out[key] = float(val)
        except (TypeError, ValueError):
            continue
    return out


def _load_unlocked(now_dt: Optional[datetime] = None) -> None:
    """Load disk samples into RAM. Caller must hold _lock."""
    global _loaded, _load_failed, _last_minute_key, _dirty
    if _loaded:
        return
    _loaded = True
    path = _path()
    if not os.path.isfile(path):
        return
    try:
        # Empty file (e.g. set-permissions.sh `touch`) = no data yet, not corrupt.
        if os.path.getsize(path) == 0:
            logger.warning(
                "local_util: empty file at %s (treating as missing; often from set-permissions touch)",
                path,
            )
            _load_failed = False
            _dirty = False
            return
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        if not text.strip():
            _load_failed = False
            _dirty = False
            return
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("root must be object")
        ch = _coerce_float_map(raw.get("chutil"))
        air = _coerce_float_map(raw.get("airtx"))
        _chutil.clear()
        _airtx.clear()
        _chutil.update(ch)
        _airtx.update(air)
        if now_dt is None:
            now_dt = datetime.now()
        _prune(now_dt)
        if _chutil or _airtx:
            _last_minute_key = max(set(_chutil) | set(_airtx))
        _load_failed = False
        _dirty = False
    except Exception as exc:
        logger.error("local_util: load error at %s: %s", path, exc)
        _load_failed = True
        _chutil.clear()
        _airtx.clear()
        _last_minute_key = None


def _save_unlocked() -> bool:
    """Atomic JSON write. Caller must hold _lock."""
    global _dirty, _load_failed
    if not _dirty:
        return True
    if _load_failed and not _chutil and not _airtx:
        # Refuse to clobber a possibly recoverable on-disk file with {}.
        logger.error("local_util: skip save — previous load failed and stores are empty")
        return False
    path = _path()
    tmp_path = f"{path}.tmp"
    payload = {"chutil": dict(_chutil), "airtx": dict(_airtx)}
    try:
        ensure_parent_dir(path)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        _dirty = False
        _load_failed = False
        return True
    except Exception as exc:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        logger.error("local_util: save error at %s: %s", path, exc)
        return False


def ensure_loaded(now: Optional[float] = None) -> None:
    """Public hook: load persisted samples once (safe to call often)."""
    ts = time.time() if now is None else now
    dt = datetime.fromtimestamp(ts)
    with _lock:
        _load_unlocked(dt)


def save_local_util() -> bool:
    """Flush dirty samples to disk (atomic)."""
    with _lock:
        return _save_unlocked()


def sample_local_util(
    system_mod: Any = None, now: Optional[float] = None, *, force: bool = False
) -> bool:
    """Store one sample for the current wall-clock minute. Safe to call often; no mesh TX."""
    global _last_minute_key, _dirty
    ts = time.time() if now is None else now
    dt = datetime.fromtimestamp(ts)
    minute_key = dt.strftime(_KEY_FMT)
    with _lock:
        _load_unlocked(dt)
        if not force and _last_minute_key == minute_key:
            return False
    pair = read_bot_util(system_mod)
    if pair is None:
        return False
    ch, air = pair
    with _lock:
        _load_unlocked(dt)
        if not force and _last_minute_key == minute_key:
            return False
        _chutil[minute_key] = ch
        _airtx[minute_key] = air
        _last_minute_key = minute_key
        _prune(dt)
        _dirty = True
        _save_unlocked()
    return True


def record_sample_for_tests(
    minute_key: str, chutil: float, airtx: float
) -> None:
    """Inject a sample (unit tests). Does not touch disk."""
    global _last_minute_key, _loaded
    with _lock:
        _loaded = True
        _chutil[minute_key] = float(chutil)
        _airtx[minute_key] = float(airtx)
        _last_minute_key = minute_key


def util_series(
    *, minutes: int = WINDOW_MINUTES, now: Optional[float] = None
) -> Dict[str, Any]:
    """Dense minute series for the chart (None = no sample yet for that minute)."""
    minutes = max(1, min(int(minutes), WINDOW_MINUTES))
    ts = time.time() if now is None else now
    end = datetime.fromtimestamp(ts).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=minutes - 1)
    keys: List[str] = []
    ch_vals: List[Optional[float]] = []
    air_vals: List[Optional[float]] = []
    with _lock:
        _load_unlocked(end)
        ch_snap = dict(_chutil)
        air_snap = dict(_airtx)
    cursor = start
    while cursor <= end:
        key = cursor.strftime(_KEY_FMT)
        keys.append(key)
        ch_vals.append(ch_snap.get(key))
        air_vals.append(air_snap.get(key))
        cursor += timedelta(minutes=1)
    has_samples = any(v is not None for v in ch_vals) or any(
        v is not None for v in air_vals
    )
    return {
        "keys": keys,
        "chutil": ch_vals,
        "airtx": air_vals,
        "has_samples": has_samples,
    }
