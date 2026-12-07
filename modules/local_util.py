# Local bot channel / air utilization samples for the Statistik activity chart.
# Reads interface.nodes[myNode].deviceMetrics only — no mesh TX, not remote stations.

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

SAMPLE_INTERVAL_SEC = 60
WINDOW_MINUTES = 24 * 60
_KEY_FMT = "%Y-%m-%d %H:%M:00"

_lock = threading.Lock()
_last_minute_key: Optional[str] = None
_chutil: Dict[str, float] = {}
_airtx: Dict[str, float] = {}


def reset_for_tests() -> None:
    global _last_minute_key
    with _lock:
        _chutil.clear()
        _airtx.clear()
        _last_minute_key = None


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


def sample_local_util(
    system_mod: Any = None, now: Optional[float] = None, *, force: bool = False
) -> bool:
    """Store one sample for the current wall-clock minute. Safe to call often; no mesh TX."""
    global _last_minute_key
    ts = time.time() if now is None else now
    dt = datetime.fromtimestamp(ts)
    minute_key = dt.strftime(_KEY_FMT)
    with _lock:
        if not force and _last_minute_key == minute_key:
            return False
    pair = read_bot_util(system_mod)
    if pair is None:
        return False
    ch, air = pair
    with _lock:
        if not force and _last_minute_key == minute_key:
            return False
        _chutil[minute_key] = ch
        _airtx[minute_key] = air
        _last_minute_key = minute_key
        _prune(dt)
    return True


def record_sample_for_tests(
    minute_key: str, chutil: float, airtx: float
) -> None:
    """Inject a sample (unit tests)."""
    global _last_minute_key
    with _lock:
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
