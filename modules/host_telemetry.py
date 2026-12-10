# Host telemetry helpers for Admin Übersicht (throttle, net counters, online check).

from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from modules.paths import path_in_repo

NET_STATS_REL = "data/host_net_stats.json"
ONLINE_CACHE_SEC = 60.0
ONLINE_TIMEOUT_SEC = 1.0

_THROTTLE_LABELS = (
    (0, "Unterspannung"),
    (1, "Freq. begrenzt"),
    (2, "Gedrosselt"),
    (3, "Soft-Temp"),
)

_lock = threading.RLock()
_online_cache: Dict[str, Any] = {"ts": 0.0, "target": "", "online": None}
_net_state: Optional[Dict[str, Any]] = None


def format_uptime_compact(raw: Any = None, *, seconds: Optional[float] = None) -> str:
    """Compact uptime ``6d 4h 30m`` from seconds or ``uptime -p`` text."""
    secs: Optional[float] = None
    if seconds is not None:
        try:
            secs = max(0.0, float(seconds))
        except (TypeError, ValueError):
            secs = None
    if secs is None:
        try:
            with open("/proc/uptime", encoding="utf-8") as fh:
                secs = float(fh.read().split()[0])
        except Exception:
            secs = None
    if secs is None:
        text = str(raw or "").strip()
        if not text or text == "—":
            return "—"
        days = hours = minutes = 0
        m = re.search(r"(\d+)\s*day", text, re.I)
        if m:
            days = int(m.group(1))
        m = re.search(r"(\d+)\s*hour", text, re.I)
        if m:
            hours = int(m.group(1))
        m = re.search(r"(\d+)\s*minute", text, re.I)
        if m:
            minutes = int(m.group(1))
        if not (days or hours or minutes):
            return text.replace("up ", "").replace(",", "")
        secs = days * 86400 + hours * 3600 + minutes * 60
    total = int(secs)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts: List[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def format_bytes(n: Any) -> str:
    try:
        value = float(n)
    except (TypeError, ValueError):
        return "—"
    if value < 0:
        value = 0.0
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(value)} {units[idx]}"
    return f"{value:.1f} {units[idx]}"


def _read_throttled_raw() -> Optional[int]:
    if os.name != "posix":
        return None
    try:
        import subprocess

        out = (
            subprocess.check_output(
                ["vcgencmd", "get_throttled"],
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            .decode("utf-8", errors="replace")
            .strip()
        )
    except Exception:
        return None
    m = re.search(r"throttled=(0x[0-9a-fA-F]+|\d+)", out)
    if not m:
        return None
    try:
        return int(m.group(1), 0)
    except ValueError:
        return None


def collect_throttle_status() -> Dict[str, Any]:
    """Decode Pi ``get_throttled``; empty lists when unavailable / all clear."""
    raw = _read_throttled_raw()
    if raw is None:
        return {"raw": None, "active": [], "occurred": []}
    active: List[str] = []
    occurred: List[str] = []
    for bit, label in _THROTTLE_LABELS:
        if raw & (1 << bit):
            active.append(label)
        elif raw & (1 << (bit + 16)):
            occurred.append(label)
    return {"raw": raw, "active": active, "occurred": occurred}


def parse_host_port(target: str, *, default_port: int = 443) -> Optional[Tuple[str, int]]:
    text = (target or "").strip()
    if not text:
        return None
    if text.startswith("["):
        # [ipv6]:port
        m = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?", text)
        if not m:
            return None
        host = m.group(1)
        port = int(m.group(2) or default_port)
    elif text.count(":") == 1:
        host, _, port_s = text.partition(":")
        try:
            port = int(port_s)
        except ValueError:
            return None
    else:
        host, port = text, default_port
    host = host.strip()
    if not host or not (1 <= port <= 65535):
        return None
    return host, port


def check_internet_online(target: str = "1.1.1.1:443") -> Optional[bool]:
    """Cached TCP connect; ``None`` if target invalid."""
    parsed = parse_host_port(target)
    if parsed is None:
        return None
    host, port = parsed
    now = time.time()
    with _lock:
        if (
            _online_cache.get("target") == f"{host}:{port}"
            and now - float(_online_cache.get("ts") or 0) < ONLINE_CACHE_SEC
            and _online_cache.get("online") is not None
        ):
            return bool(_online_cache["online"])
    online = False
    try:
        with socket.create_connection((host, port), timeout=ONLINE_TIMEOUT_SEC):
            online = True
    except OSError:
        online = False
    with _lock:
        _online_cache["ts"] = now
        _online_cache["target"] = f"{host}:{port}"
        _online_cache["online"] = online
    return online


def _net_stats_path() -> str:
    return path_in_repo(NET_STATS_REL)


def _default_net_state() -> Dict[str, Any]:
    return {
        "ifaces": {},
        "month_key": datetime.now().strftime("%Y-%m"),
        "month_rx": 0,
        "month_tx": 0,
        "total_rx": 0,
        "total_tx": 0,
    }


def _load_net_state() -> Dict[str, Any]:
    global _net_state
    with _lock:
        if _net_state is not None:
            return _net_state
        path = _net_stats_path()
        state = _default_net_state()
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                state["ifaces"] = dict(raw.get("ifaces") or {})
                state["month_key"] = str(raw.get("month_key") or state["month_key"])
                for key in ("month_rx", "month_tx", "total_rx", "total_tx"):
                    try:
                        state[key] = max(0, int(raw.get(key) or 0))
                    except (TypeError, ValueError):
                        state[key] = 0
        except FileNotFoundError:
            pass
        except Exception:
            pass
        _net_state = state
        return state


def _save_net_state(state: Dict[str, Any]) -> None:
    path = _net_stats_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, path)


def read_iface_counters() -> Dict[str, Dict[str, int]]:
    """Per-iface rx/tx bytes from sysfs (skip loopback)."""
    base = "/sys/class/net"
    out: Dict[str, Dict[str, int]] = {}
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for name in names:
        if name == "lo" or name.startswith("lo."):
            continue
        try:
            with open(os.path.join(base, name, "statistics", "rx_bytes"), encoding="utf-8") as fh:
                rx = int(fh.read().strip())
            with open(os.path.join(base, name, "statistics", "tx_bytes"), encoding="utf-8") as fh:
                tx = int(fh.read().strip())
        except Exception:
            continue
        out[name] = {"rx": max(0, rx), "tx": max(0, tx)}
    return out


def _delta(prev: int, cur: int) -> int:
    """Bytes transferred since last sample; handles reboot / counter reset."""
    if cur >= prev:
        return cur - prev
    # Counter went backwards (reboot / overflow wrap treated as reset).
    return cur


def sample_net_counters() -> Dict[str, Any]:
    """Update persistent month/total from interface counters; return display fields."""
    state = _load_net_state()
    current = read_iface_counters()
    month_key = datetime.now().strftime("%Y-%m")
    with _lock:
        if state["month_key"] != month_key:
            state["month_key"] = month_key
            state["month_rx"] = 0
            state["month_tx"] = 0
        prev_ifaces = state.get("ifaces") if isinstance(state.get("ifaces"), dict) else {}
        d_rx = d_tx = 0
        for name, vals in current.items():
            old = prev_ifaces.get(name) if isinstance(prev_ifaces.get(name), dict) else None
            if old is None:
                # First sighting: establish baseline without counting boot traffic as new.
                continue
            try:
                prev_rx = int(old.get("rx") or 0)
                prev_tx = int(old.get("tx") or 0)
            except (TypeError, ValueError):
                continue
            d_rx += _delta(prev_rx, int(vals["rx"]))
            d_tx += _delta(prev_tx, int(vals["tx"]))
        if d_rx or d_tx:
            state["month_rx"] = int(state.get("month_rx") or 0) + d_rx
            state["month_tx"] = int(state.get("month_tx") or 0) + d_tx
            state["total_rx"] = int(state.get("total_rx") or 0) + d_rx
            state["total_tx"] = int(state.get("total_tx") or 0) + d_tx
        state["ifaces"] = current
        try:
            _save_net_state(state)
        except Exception:
            pass
        month_rx = int(state.get("month_rx") or 0)
        month_tx = int(state.get("month_tx") or 0)
        total_rx = int(state.get("total_rx") or 0)
        total_tx = int(state.get("total_tx") or 0)
    return {
        "month_rx": month_rx,
        "month_tx": month_tx,
        "total_rx": total_rx,
        "total_tx": total_tx,
        "month_up": format_bytes(month_tx),
        "month_down": format_bytes(month_rx),
        "total_up": format_bytes(total_tx),
        "total_down": format_bytes(total_rx),
        # Compact single-line rates (label sits separately in the tile).
        "month_label": f"↑ {format_bytes(month_tx)} · ↓ {format_bytes(month_rx)}",
        "total_label": f"↑ {format_bytes(total_tx)} · ↓ {format_bytes(total_rx)}",
    }


def reset_net_total() -> Dict[str, Any]:
    """Zero only the lifetime totals; keep month and iface baselines."""
    state = _load_net_state()
    with _lock:
        state["total_rx"] = 0
        state["total_tx"] = 0
        try:
            _save_net_state(state)
        except Exception as exc:
            raise RuntimeError(f"Persistenz fehlgeschlagen: {exc}") from exc
        return {
            "month_rx": int(state.get("month_rx") or 0),
            "month_tx": int(state.get("month_tx") or 0),
            "total_rx": 0,
            "total_tx": 0,
            "month_up": format_bytes(state.get("month_tx") or 0),
            "month_down": format_bytes(state.get("month_rx") or 0),
            "total_up": format_bytes(0),
            "total_down": format_bytes(0),
            "month_label": (
                f"↑ {format_bytes(state.get('month_tx') or 0)} · "
                f"↓ {format_bytes(state.get('month_rx') or 0)}"
            ),
            "total_label": f"↑ {format_bytes(0)} · ↓ {format_bytes(0)}",
        }


def reset_for_tests() -> None:
    global _net_state
    with _lock:
        _net_state = None
        _online_cache["ts"] = 0.0
        _online_cache["target"] = ""
        _online_cache["online"] = None


def net_check_target_from_settings() -> str:
    try:
        import modules.settings as st

        return str(getattr(st, "web_admin_host_net_check_target", "") or "1.1.1.1:443").strip()
    except Exception:
        return "1.1.1.1:443"
