#!/usr/bin/env python3
# Public bot statistics page (Flask); parses meshbot/messages logs for the portal.

from __future__ import annotations

import json
import os
import pickle
import platform
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from html import escape as html_escape
from typing import Any, Dict, List, Optional, Tuple
import threading

from modules.paths import path_in_repo, repo_root

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Rolling window for Statistik KPIs, Top-Befehle, Aktivität (über Mitternacht via Live+Vortag).
STATS_WINDOW_HOURS = 24

# Host CPU metrics history (admin overview sparklines)
_HOST_HIST_MAX = 60
_HOST_SAMPLE_SEC = 5
_host_history: deque = deque(maxlen=_HOST_HIST_MAX)
_host_hist_lock = threading.Lock()
_cpu_prev_times: Optional[tuple[int, int]] = None
_host_sampler_started = False


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


_LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:,(\d+))?")


def _parse_log_timestamp(date_s: str, frac_s: Optional[str] = None) -> Optional[datetime]:
    try:
        dt = datetime.strptime(date_s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    if frac_s:
        dt = dt.replace(microsecond=int(frac_s.ljust(6, "0")[:6]))
    return dt


def _parse_ts_from_log_line(line: str) -> Optional[datetime]:
    m = _LOG_TS_RE.match(line)
    if not m:
        return None
    return _parse_log_timestamp(m.group(1), m.group(2))


_REALM_TEXT_PREFIX_RE = re.compile(r"^[\w.*-]+\s*\|\s*", re.IGNORECASE)
# Persisted RX path on meshbot/messages.log lines (see link_status.rx_via_log_token).
# Last-hop badge; optional ``+MQTT`` when ViaMQTT was set on a Funk RX.
_RX_VIA_TOKEN_RE = re.compile(r"\s+Via:(MQTT|Funk(?:\+MQTT)?)\b", re.IGNORECASE)


def _strip_realm_text_prefix(text: str) -> str:
    """Remove leading ``meshhessen.de |`` style prefixes from message bodies."""
    out = (text or "").strip()
    while True:
        stripped = _REALM_TEXT_PREFIX_RE.sub("", out, count=1).strip()
        if stripped == out:
            return out
        out = stripped


def split_rx_via_token(text: str) -> Tuple[str, Optional[str]]:
    """Strip ``Via:MQTT`` / ``Via:Funk`` / ``Via:Funk+MQTT`` from a log line.

    Returns (cleaned, ``mqtt``|``radio``|``radio+mqtt``|None).
    """
    if not text:
        return text, None
    m = _RX_VIA_TOKEN_RE.search(text)
    if not m:
        return text, None
    token = m.group(1).upper()
    if token == "MQTT":
        via: Optional[str] = "mqtt"
    elif "MQTT" in token:
        via = "radio+mqtt"
    else:
        via = "radio"
    cleaned = (text[: m.start()] + text[m.end() :]).rstrip()
    return cleaned, via


# Cache-bust for inline LoRa/MQTT message badges (same PNGs as KPI tiles).
_TRANSPORT_LOGO_VER = "2"


def _transport_logo_img(kind: str) -> str:
    """Inline LoRa/MQTT logo pair (light + dark), same assets as KPI tiles."""
    if kind not in ("lora", "mqtt"):
        return ""
    base = f"/static/portal/{kind}-logo"
    ver = _TRANSPORT_LOGO_VER
    return (
        f'<img class="mesh-via-logo-img mesh-via-logo-img--light" '
        f'src="{base}.png?v={ver}" alt="" decoding="async">'
        f'<img class="mesh-via-logo-img mesh-via-logo-img--dark" '
        f'src="{base}-dark.png?v={ver}" alt="" decoding="async">'
    )


def _transport_logo_badge(kind: str, title: str) -> str:
    """Single transport logo badge (LoRa or MQTT)."""
    imgs = _transport_logo_img(kind)
    if not imgs:
        return ""
    return (
        f'<span class="mesh-via-logo mesh-via-logo--{html_escape(kind)}" '
        f'title="{html_escape(title)}">{imgs}</span>'
    )


def format_message_transport_badge(transport: Optional[str]) -> str:
    """LoRa/MQTT logo badge(s) for a message; empty when unknown (legacy logs).

    ``radio+mqtt`` (Funk last hop, ViaMQTT on path) shows both logos.
    """
    if transport == "mqtt":
        return _transport_logo_badge("mqtt", "Empfangen über MQTT")
    if transport == "radio":
        return _transport_logo_badge("lora", "Empfangen über Funk (LoRa)")
    if transport == "radio+mqtt":
        return (
            '<span class="mesh-via-logos" '
            'title="Letzter Hop Funk; ViaMQTT auf dem Pfad">'
            f'{_transport_logo_badge("lora", "Funk (LoRa)")}'
            f'{_transport_logo_badge("mqtt", "MQTT auf dem Pfad")}'
            "</span>"
        )
    return ""


class _NodeDirectory:
    """Maps Meshtastic node IDs / names while scanning meshbot.log."""

    def __init__(self) -> None:
        self._by_id: Dict[int, Dict[str, str]] = {}
        self._long_to_id: Dict[str, int] = {}

    def register(self, node_id: int, *, short: str = "", long_name: str = "") -> None:
        entry = self._by_id.setdefault(
            node_id,
            {"short": "", "long": "", "hex": f"!{node_id:08x}", "id": str(node_id)},
        )
        entry["hex"] = f"!{node_id:08x}"
        entry["id"] = str(node_id)
        if short:
            entry["short"] = short
        if long_name:
            entry["long"] = long_name
            self._long_to_id[long_name] = node_id

    def resolve(self, label: str) -> Dict[str, str]:
        label = (label or "").strip()
        if not label:
            return {"id": "", "hex": "", "short": "", "long": ""}

        if label.startswith("!"):
            try:
                node_id = int(label[1:], 16)
            except ValueError:
                return {"id": "", "hex": label, "short": "", "long": ""}
            entry = self._by_id.get(node_id, {})
            return {
                "id": str(node_id),
                "hex": label,
                "short": entry.get("short", ""),
                "long": entry.get("long", ""),
            }

        if label.isdigit():
            node_id = int(label)
            entry = self._by_id.get(node_id, {})
            return {
                "id": str(node_id),
                "hex": entry.get("hex", f"!{node_id:08x}"),
                "short": entry.get("short", ""),
                "long": entry.get("long", ""),
            }

        if label in self._long_to_id:
            node_id = self._long_to_id[label]
            entry = self._by_id[node_id]
            return {
                "id": str(node_id),
                "hex": entry["hex"],
                "short": entry.get("short", ""),
                "long": label,
            }

        for node_id, entry in self._by_id.items():
            if entry.get("long") == label:
                return {
                    "id": str(node_id),
                    "hex": entry["hex"],
                    "short": entry.get("short", ""),
                    "long": label,
                }
            if entry.get("short") == label:
                return {
                    "id": str(node_id),
                    "hex": entry["hex"],
                    "short": label,
                    "long": entry.get("long", ""),
                }

        return {"id": "", "hex": "", "short": "", "long": label}


def _parse_channel_from_log(plain: str, device: Optional[int]) -> tuple[Optional[int], str]:
    """Channel index + display label from meshbot.log (legacy and Channel:N|name)."""
    rx = device if device is not None else 1
    m = re.search(r"Channel:(\d+)(?:\|([^|\s]+))?", plain)
    if m:
        ch = int(m.group(1))
        label = (m.group(2) or "").strip()
        if label:
            return ch, label
        try:
            from modules.system import format_channel_label

            return ch, format_channel_label(ch, rx)
        except Exception:
            return ch, f"Kanal {ch}"
    m2 = re.search(r"Channel:?\s*(\d+)", plain)
    if m2:
        ch = int(m2.group(1))
        try:
            from modules.system import format_channel_label

            return ch, format_channel_label(ch, rx)
        except Exception:
            return ch, f"Kanal {ch}"
    return None, "?"


def _extract_message_event(
    plain: str, timestamp: datetime, nodes: _NodeDirectory
) -> Optional[Dict[str, Any]]:
    """Parse one meshbot.log line into a structured message event."""
    if not timestamp:
        return None

    plain, transport = split_rx_via_token(plain)
    dev_m = re.search(r"Device:(\d+)", plain)
    device = int(dev_m.group(1)) if dev_m else None
    channel, channel_label = _parse_channel_from_log(plain, device)
    base: Dict[str, Any] = {
        "time": timestamp.isoformat(),
        "time_short": timestamp.strftime("%H:%M:%S"),
        "device": device,
        "channel": channel,
        "channel_label": channel_label,
    }
    if transport:
        base["transport"] = transport

    if "Sending DM:" in plain or "Sending Multi-Chunk DM:" in plain:
        to_m = re.search(r"\sTo:\s*(.+?)$", plain)
        peer = nodes.resolve(to_m.group(1)) if to_m else {}
        return {**base, "dir": "out", "kind": "dm", **peer}

    if "SendingChannel:" in plain or "Sending Multi-Chunk Message:" in plain:
        return {**base, "dir": "out", "kind": "channel", "id": "", "hex": "", "short": "", "long": ""}

    if any(
        marker in plain
        for marker in ("Received DM:", "Ignoring DM:", "Ignoring Message:", "ReceivedChannel:")
    ):
        from_m = re.search(r"From:\s*(.+?)$", plain)
        peer = nodes.resolve(from_m.group(1)) if from_m else {}
        if "Received DM:" in plain or "Ignoring DM:" in plain:
            kind = "dm"
        else:
            kind = "channel"
        text = ""
        if kind == "channel":
            if "ReceivedChannel:" in plain:
                msg_m = re.search(r"ReceivedChannel:\s*(.+?)\s+From:\s*", plain)
            else:
                msg_m = re.search(r"Ignoring Message:\s*(.+?)\s+From:\s*", plain)
            if msg_m:
                text = msg_m.group(1).strip()
        return {**base, "dir": "in", "kind": kind, "text": text, **peer}

    return None


def _format_message_peer(entry: Dict[str, Any]) -> str:
    short, long_name = _peer_display_names(entry)
    if long_name and long_name != short:
        return f"{short} | {long_name}"
    return short or long_name or "?"


def _format_message_line(entry: Dict[str, Any]) -> str:
    t = _hhmm_from_event(entry) or (entry.get("time_short") or "")[:5]
    direction = "An" if entry.get("dir") == "out" else "Von"
    peer = _format_message_peer(entry)

    if entry.get("kind") == "channel" and entry.get("dir") == "out":
        label = entry.get("channel_label") or (
            f"Kanal {entry['channel']}" if entry.get("channel") is not None else "?"
        )
        return f"{t} · {label} (gesendet)"

    suffix = ""
    if entry.get("kind") == "dm":
        suffix = " · DM"
    elif entry.get("kind") == "channel" and entry.get("channel") is not None:
        label = entry.get("channel_label") or f"Kanal {entry['channel']}"
        suffix = f" · {label}"

    return f"{t} · {direction}: {peer}{suffix}"


def _format_message_line_html(entry: Dict[str, Any]) -> str:
    """Like ``_format_message_line`` but with optional LoRa/MQTT logo badge(s)."""
    line = html_escape(_format_message_line(entry))
    badge = format_message_transport_badge(entry.get("transport"))
    if not badge:
        return line
    return f'{line} <span class="ms-1">{badge}</span>'


def _short_timestamp(ts_iso: str) -> str:
    """DD.MM HH:MM for dashboard lists."""
    try:
        return datetime.fromisoformat(ts_iso).strftime("%d.%m %H:%M")
    except ValueError:
        return ts_iso[-8:] if len(ts_iso) >= 8 else ts_iso


def _parse_command_from_suffix(text: str) -> tuple[str, bool]:
    """Strip isDM:/playing: debug tail from mesh_bot command log lines."""
    text = (text or "").strip()
    is_dm = False
    dm_m = re.search(r"\bisDM:(True|False)\b", text)
    if dm_m:
        is_dm = dm_m.group(1) == "True"
        text = re.sub(r"\s*isDM:(True|False)\b", "", text)
    text = re.sub(r"\s*playing:(?:False|None|True|\w+)\b", "", text)
    text = re.sub(r"\s+is\s+playing\s+\w+", "", text, flags=re.IGNORECASE)
    return text.strip(), is_dm


def _format_command_label(cmd: str, who_raw: str = "") -> str:
    who, is_dm = _parse_command_from_suffix(who_raw)
    parts = [cmd]
    if who and who != "?":
        parts.append(who)
    label = " · ".join(parts)
    if is_dm:
        label += " · DM"
    return label


def _format_command_line(ts_iso: str, label: str) -> str:
    return f"{_short_timestamp(ts_iso)} · {label}"


def _command_entry_is_dm(entry: tuple) -> bool:
    """``command_timestamps`` rows are ``(ts, label, is_dm)``; older 2-tuples carry no flag."""
    return bool(entry[2]) if len(entry) > 2 else False


def _command_list_items(
    entries: List[tuple], empty: str = "Keine Befehle", *, include_dm: bool = False
) -> str:
    """Newest 12 commands. Commands sent as DM are listed only with ``include_dm``."""
    if not include_dm:
        entries = [e for e in entries if not _command_entry_is_dm(e)]
    if not entries:
        return f'<li class="text-muted">{html_escape(empty)}</li>'
    lines = [_format_command_line(e[0], e[1]) for e in reversed(entries[-12:])]
    return "".join(f"<li>{html_escape(line)}</li>" for line in lines)


def _tail_lines(log_path: str, max_lines: int, *, encoding: str = "utf-8") -> List[str]:
    """Read ~the last ``max_lines`` lines without loading the whole file.

    Seeks from the end in 64 KiB blocks until enough newlines are collected, so a
    multi-MB log doesn't get fully read into memory on every dashboard request.
    """
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            block = 65536
            data = b""
            while pos > 0 and data.count(b"\n") <= max_lines:
                read_size = min(block, pos)
                pos -= read_size
                f.seek(pos)
                data = f.read(read_size) + data
    except OSError:
        return []
    lines = data.decode(encoding, errors="replace").splitlines(keepends=True)
    return lines[-max_lines:]


def _parse_messages_log_lines(
    lines: List[str], nodes: _NodeDirectory
) -> List[Dict[str, Any]]:
    """Parse messages.log lines (pipe format)."""
    events: List[Dict[str, Any]] = []
    for line in lines:
        raw = line.strip()
        raw, transport = split_rx_via_token(raw)
        m = re.match(
            r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+) \| "
            r"Device:(\d+) (Channel:\d+(?:\|[^|]+)?) \| ([^|]+) \|(?: DM \|)?\s*(.*)$",
            raw,
        )
        if not m:
            m = re.match(
                r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+) \| "
                r"Device:(\d+) Channel:(\d+) \| ([^|]+) \|(?: DM \|)?\s*(.*)$",
                raw,
            )
        if not m:
            continue
        ts_s, frac_s, dev_s, ch_field, name, _text = m.groups()
        ts = _parse_log_timestamp(ts_s, frac_s)
        if not ts:
            continue
        device = int(dev_s)
        if ch_field.startswith("Channel:"):
            channel, channel_label = _parse_channel_from_log(ch_field, device)
        else:
            channel, channel_label = int(ch_field), f"Kanal {ch_field}"
        peer = nodes.resolve(name.strip())
        is_dm = " DM |" in raw
        body = _strip_realm_text_prefix(_text.strip().replace("\n", " "))
        body, body_via = split_rx_via_token(body)
        if body_via and not transport:
            transport = body_via
        event: Dict[str, Any] = {
            "time": ts.isoformat(),
            "time_short": ts.strftime("%H:%M:%S"),
            "dir": "in",
            "kind": "dm" if is_dm else "channel",
            "channel": channel,
            "channel_label": channel_label,
            "device": device,
            "text": body,
            **peer,
        }
        if transport:
            event["transport"] = transport
        events.append(event)
    return events


def _parse_messages_log_tail(
    log_path: str, nodes: _NodeDirectory, *, max_lines: int = 800
) -> List[Dict[str, Any]]:
    """Supplement recent messages from logs/messages.log (pipe format, with rotation)."""
    from modules.admin_mesh_chat import _parse_messages_logs_tail

    log_dir = os.path.dirname(os.path.realpath(log_path))
    return _parse_messages_logs_tail(log_dir, nodes, max_lines=max_lines)


def _empty_log_stats() -> Dict[str, Any]:
    return {
        "command_counts": Counter(),
        "message_types": Counter(),
        "unique_users": [],
        "warnings": [],
        "errors": [],
        "hourly_activity": {},
        "hourly_msg_in": {},
        "hourly_msg_out": {},
        "bbs_messages": 0,
        "messages_waiting": 0,
        "total_messages": 0,
        "command_timestamps": [],
        "message_timestamps": [],
        "recent_messages": [],
        "bbs_dm_delivered": [],
        "bbs_dm_queued": [],
        "firmware1_version": "—",
        "firmware2_version": "—",
        "node1_name": "—",
        "node2_name": "—",
        "node1_ID": "—",
        "node2_ID": "—",
        "nodeCount1": "—",
        "nodeCountOnline1": "—",
        "log_lines": 0,
        "log_error": None,
        "node_rx_counts_by_id": {},
        "node_rx_counts_24h_by_id": {},
    }


_LEADERBOARD_24H_SEC = 86400

# Cache parsed log stats so repeated dashboard requests (and the 5s auto-refresh
# admin views) don't re-read and re-parse a multi-MB log every time. Keyed by log
# path; served for up to _LOG_PARSE_TTL seconds and invalidated when meshbot.log or
# messages.log change (size/mtime, including the newest rotated backup).
_LOG_PARSE_TTL = 30.0
# Auf einem aktiven Mesh ändert sich das Log ständig. Ein neuer Stand wird deshalb
# frühestens nach dieser Zeit ausgewertet, sonst kostet jeder Seitenaufruf ohne
# Anmeldung einen vollen Parse-Lauf im Bot-Prozess.
_LOG_PARSE_MIN_INTERVAL = 5.0
_log_parse_cache: Dict[str, Dict[str, Any]] = {}
_log_parse_lock = threading.Lock()


def _log_sources_fingerprint(log_path: str) -> tuple:
    """Cheap change detector for meshbot.log + messages.log (+ latest rotation)."""
    import glob

    log_dir = os.path.dirname(os.path.realpath(log_path))
    parts: List[tuple] = []
    for basename in ("meshbot.log", "messages.log"):
        primary = os.path.join(log_dir, basename)
        try:
            parts.append(
                (basename, os.path.getsize(primary), int(os.path.getmtime(primary)))
            )
        except OSError:
            parts.append((basename, -1, -1))
        backups = sorted(
            glob.glob(os.path.join(log_dir, f"{basename}.*")),
            key=os.path.getmtime,
            reverse=True,
        )
        if backups:
            try:
                parts.append(
                    (
                        f"{basename}.rot",
                        os.path.getsize(backups[0]),
                        int(os.path.getmtime(backups[0])),
                    )
                )
            except OSError:
                parts.append((f"{basename}.rot", -1, -1))
    return tuple(parts)


def parse_meshbot_log(log_path: str, max_lines: int = 25000) -> Dict[str, Any]:
    """Parse meshbot.log with a short-TTL cache (see _log_parse_cache).

    One parse at a time; a changed log is re-read at most every
    ``_LOG_PARSE_MIN_INTERVAL`` seconds.
    """
    with _log_parse_lock:
        now = time.time()
        cached = _log_parse_cache.get(log_path)
        usable = cached is not None and not cached["stats"].get("log_error")
        if usable and (now - cached["ts"]) < _LOG_PARSE_MIN_INTERVAL:
            return cached["stats"]
        fp = _log_sources_fingerprint(log_path)
        if usable and (now - cached["ts"]) < _LOG_PARSE_TTL and cached.get("fp") == fp:
            return cached["stats"]

        stats = _parse_meshbot_log_uncached(log_path, max_lines)
        _log_parse_cache[log_path] = {"ts": now, "fp": fp, "stats": stats}
        return stats


_missing_logfile_warned = 0.0


def _log_missing_logfile(log_path: str) -> None:
    """Warn about a missing meshbot.log at most every five minutes."""
    global _missing_logfile_warned
    now = time.time()
    if now - _missing_logfile_warned < 300.0:
        return
    _missing_logfile_warned = now
    try:
        from modules.log import logger

        logger.warning("System: Dashboard: Logdatei nicht gefunden: %s", log_path)
    except Exception:
        pass


def _bbs_dm_log_is_public(plain: str) -> bool:
    """Parse ``public=`` from BBS-DM log lines; missing → private (not shown publicly)."""
    m = re.search(r"\bpublic=(True|False|1|0|yes|no)\b", plain or "", re.IGNORECASE)
    if not m:
        return False
    return m.group(1).lower() in ("true", "1", "yes")


def _flag_is_public(entry: Any) -> bool:
    """True only for a dict row that carries an explicit, set ``public`` flag."""
    return isinstance(entry, dict) and "public" in entry and bool(entry.get("public"))


def _parse_meshbot_log_uncached(log_path: str, max_lines: int = 25000) -> Dict[str, Any]:
    """Parse meshbot.log (+ newest midnight rotation) like the message feed."""
    stats = _empty_log_stats()
    log_dir = os.path.dirname(os.path.realpath(log_path))
    basename = os.path.basename(log_path) or "meshbot.log"
    from modules.admin_mesh_chat import _resolve_rotated_log_paths, _tail_merged_log_paths

    # TimedRotatingFileHandler rolls at midnight — without the previous file,
    # Top-Befehle / Aktivität look empty until the new day accumulates lines.
    paths = _resolve_rotated_log_paths(log_dir, basename, max_backups=1)
    if not paths:
        # Der Pfad steht nur im Log; die öffentliche Seite zeigt einen neutralen Hinweis.
        stats["log_error"] = f"Logdatei nicht gefunden: {log_path}"
        _log_missing_logfile(log_path)
        return stats

    lines = _tail_merged_log_paths(paths, max_lines)
    stats["log_lines"] = len(lines)

    cutoff_24h = datetime.now() - timedelta(hours=STATS_WINDOW_HOURS)
    hourly_in: Dict[str, int] = defaultdict(int)
    hourly_out: Dict[str, int] = defaultdict(int)
    unique_users: set = set()
    command_counts: Counter = Counter()
    message_types: Counter = Counter()
    command_timestamps: List[tuple] = []
    message_timestamps: List[tuple] = []
    nodes = _NodeDirectory()
    warnings: List[str] = []
    errors: List[str] = []
    bbs_dm_delivered: List[Dict[str, Any]] = []
    bbs_dm_queued: List[Dict[str, Any]] = []
    timestamp = None

    for line in lines:
        plain = _strip_ansi(line)
        # Accept "YYYY-MM-DD HH:MM:SS" with or without ",mmm" fractional seconds.
        # Older/manual lines without ms must still count for BBS-DM 24h retention.
        ts = _parse_ts_from_log_line(plain) or _parse_ts_from_log_line(line)
        if ts is not None:
            timestamp = ts
        in_window = timestamp is not None and timestamp >= cutoff_24h

        if in_window and ("Bot detected Commands" in line or "LLM Query:" in line):
            command = re.search(r"'cmd': '(\w+)'", line)
            user = re.search(r"From: (.+)$", line)
            if "LLM Query:" in line and timestamp:
                command_counts["LLM Query"] += 1
                command_timestamps.append((timestamp.isoformat(), "LLM Query", False))
            if command and timestamp:
                cmd = command.group(1)
                command_counts[cmd] += 1
                who_raw = user.group(1) if user else ""
                command_timestamps.append(
                    (
                        timestamp.isoformat(),
                        _format_command_label(cmd, who_raw),
                        _parse_command_from_suffix(who_raw)[1],
                    )
                )

        ns_match = re.search(r"NodeID:(\d+)\s+ShortName:(\S+)", plain)
        if ns_match:
            nodes.register(int(ns_match.group(1)), short=ns_match.group(2))

        evt = (
            _extract_message_event(plain, timestamp, nodes)
            if in_window and timestamp
            else None
        )
        if evt:
            is_chunk = bool(re.search(r"\bChunker\d+", plain))
            if evt.get("dir") == "out":
                message_types["Ausgehend"] += 1
                # Multi-Chunk fragments log per chunk; count the logical send once.
                if timestamp and not is_chunk:
                    hourly_out[timestamp.strftime("%Y-%m-%d %H:00:00")] += 1
            else:
                message_types["Eingehend"] += 1
            if not is_chunk:
                stats["total_messages"] += 1
            if timestamp:
                peer = _format_message_peer(evt)
                direction = "An" if evt.get("dir") == "out" else "Von"
                message_timestamps.append(
                    (timestamp.isoformat(), f"{direction}: {peer}")
                )

        if in_window:
            user_match = re.search(r"From: '([^']+)'(?: To:|$)", plain) or re.search(
                r"From: (.+)$", plain
            )
            if user_match:
                unique_users.add(user_match.group(1).strip()[:80])

        if in_window and "WARNING |" in line:
            # Eigenes Echo über MQTT/Kanal — kein Betriebsfehler, nicht in Warnlisten
            if "loop or traffic replay detected" not in plain:
                warnings.append(line.strip()[:200])
        if in_window and ("ERROR |" in line or "CRITICAL |" in line):
            errors.append(line.strip()[:200])

        bbs_match = re.search(
            r"ðŸ“¡BBSdb has (\d+) messages.*?Messages waiting: (\d+)", line
        )
        if bbs_match:
            stats["bbs_messages"] = int(bbs_match.group(1))
            stats["messages_waiting"] = int(bbs_match.group(2))

        if in_window and "BBS DM Queued:" in plain and timestamp:
            qm = re.search(r"from=(\d+)\s+to=(\d+)", plain)
            if qm and _bbs_dm_log_is_public(plain):
                bbs_dm_queued.append(
                    {
                        "time": timestamp.isoformat(),
                        "from_id": qm.group(1),
                        "to_id": qm.group(2),
                    }
                )

        if in_window and "BBS DM Delivery:" in plain and timestamp:
            if not _bbs_dm_log_is_public(plain):
                pass
            else:
                dm_new = re.search(r"from=(\d+)\s+to=(\d+)", plain)
                if dm_new:
                    bbs_dm_delivered.append(
                        {
                            "time": timestamp.isoformat(),
                            "from_id": dm_new.group(1),
                            "to_id": dm_new.group(2),
                        }
                    )
                else:
                    dm_del = re.search(r"BBS DM Delivery:\s*(.+?)\s+For:\s*(.+)$", plain)
                    if dm_del:
                        to_label = dm_del.group(2).strip()[:80]
                        to_resolved = nodes.resolve(to_label)
                        bbs_dm_delivered.append(
                            {
                                "time": timestamp.isoformat(),
                                "text": dm_del.group(1).strip(),
                                "to": to_label,
                                "to_id": to_resolved.get("id") or "",
                                "from_id": "",
                            }
                        )

        if "Telemetry:" in plain or re.search(r"\bInt:\d+", plain):
            telemetry_match = re.search(
                r"(?:Telemetry|Int):(\d+) numPacketsRx:(\d+).*?totalNodes:(\d+) Online:(\d+).*?"
                r"Uptime:(\S+) Volt:([\d.]+).*?Firmware:([\d.\w]+)",
                plain,
            )
            if telemetry_match:
                iface, _rx, total, online, uptime, volt, fw = telemetry_match.groups()
                summary = f"Nodes {online}/{total}, {uptime}, {volt}V"
                if iface == "1":
                    stats["firmware1_version"] = fw
                    stats["nodeCount1"] = total
                    stats["nodeCountOnline1"] = online
                    stats["node1_uptime"] = summary
                elif iface == "2":
                    stats["firmware2_version"] = fw
                    stats["node2_uptime"] = summary

        if "Autoresponder Started for Device" in plain:
            device_match = re.search(
                r"Autoresponder Started for Device(\d+)\s+([^\s,]+).*?NodeID: (\d+)",
                plain,
            )
            if device_match:
                dev_id, name, node_id = device_match.groups()
                nodes.register(int(node_id), short=name)
                if dev_id == "1":
                    stats["node1_name"] = name
                    stats["node1_ID"] = node_id
                elif dev_id == "2":
                    stats["node2_name"] = name
                    stats["node2_ID"] = node_id

    log_dir = os.path.dirname(os.path.realpath(log_path))
    # Canonical inbound traffic (all channels + DM) lives in messages.log — not meshbot noise.
    for ev in _parse_messages_log_tail(log_path, nodes, max_lines=8000):
        ts_raw = ev.get("time")
        if not ts_raw:
            continue
        try:
            ts = datetime.fromisoformat(str(ts_raw))
        except ValueError:
            continue
        if ts < cutoff_24h:
            continue
        hourly_in[ts.strftime("%Y-%m-%d %H:00:00")] += 1

    from modules.admin_mesh_chat import build_merged_message_feed

    recent_messages = build_merged_message_feed(log_dir, limit=120)

    node_rx_counts: defaultdict[int, int] = defaultdict(int)
    node_rx_counts_24h: defaultdict[int, int] = defaultdict(int)
    for e in recent_messages:
        if e.get("dir") != "in":
            continue
        eid = e.get("id")
        if not eid:
            continue
        try:
            nid = int(eid)
        except (TypeError, ValueError):
            continue
        node_rx_counts[nid] += 1
        evt_time = e.get("time")
        if evt_time:
            try:
                if datetime.fromisoformat(evt_time) >= cutoff_24h:
                    node_rx_counts_24h[nid] += 1
            except ValueError:
                pass

    stats["command_counts"] = command_counts
    stats["message_types"] = message_types
    stats["hourly_msg_in"] = dict(hourly_in)
    stats["hourly_msg_out"] = dict(hourly_out)
    stats["hourly_activity"] = {
        key: int(hourly_in.get(key, 0)) + int(hourly_out.get(key, 0))
        for key in set(hourly_in) | set(hourly_out)
    }
    stats["unique_users"] = list(unique_users)[-30:]
    stats["warnings"] = warnings[-15:][::-1]
    stats["errors"] = errors[-15:][::-1]
    stats["command_timestamps"] = command_timestamps[-40:]
    stats["message_timestamps"] = message_timestamps[-40:]
    stats["recent_messages"] = recent_messages
    stats["bbs_dm_delivered"] = bbs_dm_delivered[-25:]
    stats["bbs_dm_queued"] = bbs_dm_queued[-50:]
    stats["node_rx_counts_by_id"] = dict(node_rx_counts)
    stats["node_rx_counts_24h_by_id"] = dict(node_rx_counts_24h)
    return stats


def _load_bbs_public_messages() -> List[List[Any]]:
    """Public BBS posts from live bot state or data/bbsdb.pkl."""
    messages: List[List[Any]] = []
    try:
        import modules.bbstools as bbs

        raw = getattr(bbs, "bbs_messages", None)
        if raw:
            messages = list(raw)
    except Exception:
        pass
    if not messages:
        pkl = path_in_repo("data/bbsdb.pkl")
        if os.path.isfile(pkl):
            try:
                with open(pkl, "rb") as f:
                    loaded = pickle.load(f)
                if isinstance(loaded, list):
                    messages = loaded
            except Exception:
                pass
    return messages


def _format_bbs_public_timestamp(when_raw: str) -> str:
    try:
        from modules.bbstools import format_bbs_timestamp_display

        return format_bbs_timestamp_display(when_raw)
    except Exception:
        if not when_raw:
            return "—"
        try:
            return datetime.strptime(str(when_raw)[:19], "%Y-%m-%d %H:%M:%S").strftime(
                "%d.%m.%Y %H:%M"
            )
        except ValueError:
            raw = str(when_raw)
            return raw[:16] if len(raw) >= 16 else raw


def _render_bbs_public_item_html(entry: List[Any]) -> str:
    try:
        from modules.bbstools import normalize_bbs_public_entry

        row = normalize_bbs_public_entry(entry)
    except Exception:
        row = list(entry) if isinstance(entry, (list, tuple)) else []
    mid = row[0] if row else "?"
    subject = str(row[1]).strip() if len(row) > 1 else "—"
    body = str(row[2]).strip() if len(row) > 2 else ""
    from_id = row[3] if len(row) > 3 else 0
    when_raw = str(row[4]) if len(row) > 4 else ""

    sender = html_escape(_bbs_dm_party_label(from_id))
    when_disp = html_escape(_format_bbs_public_timestamp(when_raw))
    subj_esc = html_escape(subject)
    body_esc = html_escape(body)
    mid_esc = html_escape(str(mid))

    body_block = (
        f'<p class="dash-bbs-body">{body_esc}</p>'
        if body_esc
        else '<p class="dash-bbs-body text-muted">—</p>'
    )

    return (
        '<li class="dash-bbs-item">'
        '<motion class="dash-bbs-meta">'
        '<motion class="dash-bbs-from">'
        '<span class="dash-bbs-from-k">Absender</span>'
        f'<span class="dash-bbs-from-v">{sender}</span>'
        "</motion>"
        '<motion class="dash-bbs-time">'
        '<span class="dash-bbs-time-k">Eingereicht</span>'
        f'<span class="dash-bbs-time-v">{when_disp}</span>'
        "</motion>"
        "</motion>"
        f'<h3 class="dash-bbs-subject"><span class="dash-bbs-id">#{mid_esc}</span> {subj_esc}</h3>'
        f"{body_block}"
        "</li>"
    ).replace("<motion", "<div").replace("</motion>", "</div>")

def _render_bbs_public_html(messages: List[List[Any]], *, enabled: bool) -> str:
    if not enabled:
        return '<p class="text-muted small mb-0">Mesh-BBS ist deaktiviert.</p>'
    if not messages:
        return '<p class="text-muted small mb-0">Keine öffentlichen Nachrichten.</p>'
    items = [_render_bbs_public_item_html(m) for m in reversed(messages[-25:])]
    return (
        '<ul class="dash-list dash-list--bbs dash-scroll mb-0">'
        + "".join(items)
        + "</ul>"
    )


def _load_bbs_dm_queue() -> List[Any]:
    """Pending BBS DMs (without internal placeholder row 0).

    Entries are dicts after Issue #9 migrate; legacy list triples still load.
    """
    rows: List[Any] = []
    try:
        import modules.bbstools as bbs

        raw = list(getattr(bbs, "bbs_dm", None) or [])
        if raw:
            rows = raw
    except Exception:
        pass
    if len(rows) <= 1:
        pkl = path_in_repo("data/bbsdm.pkl")
        if os.path.isfile(pkl):
            try:
                with open(pkl, "rb") as f:
                    loaded = pickle.load(f)
                if isinstance(loaded, list) and loaded:
                    rows = loaded
            except Exception:
                pass
    if not rows:
        return []
    try:
        from modules.bbstools import is_placeholder_dm

        out: List[Any] = []
        for idx, row in enumerate(rows):
            if idx == 0 or is_placeholder_dm(row, idx):
                continue
            # Public portal only — Admin-CP reads bbs_dm directly. A row without
            # an explicit public flag counts as private.
            if not _flag_is_public(row):
                continue
            out.append(row)
        return out
    except Exception:
        # Lieber nichts zeigen als ungefiltert alles.
        return []


def _format_dm_timestamp(iso_time: str) -> str:
    if not iso_time:
        return "—"
    try:
        from modules.bbstools import format_bbs_timestamp_display

        # Accept ISO with T or space; format like public BBS (DD.MM.YYYY HH:MM).
        raw = str(iso_time).replace("T", " ")
        return format_bbs_timestamp_display(raw)
    except Exception:
        try:
            return datetime.fromisoformat(iso_time).strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return iso_time[:16] if len(iso_time) >= 16 else iso_time


def _epoch_to_iso_berlin(epoch: Any) -> str:
    """Unix epoch → ISO local wall clock in Europe/Berlin (for BBS-DM queue rows)."""
    try:
        ts = float(epoch)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    try:
        from zoneinfo import ZoneInfo

        return datetime.fromtimestamp(ts, ZoneInfo("Europe/Berlin")).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except Exception:
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return ""


def _bbs_dm_party_label(node_id: Any) -> str:
    from modules.bbstools import bbs_party_display_label

    return bbs_party_display_label(node_id, 1)


def _lookup_dm_sent_time(
    queued_log: List[Dict[str, Any]],
    from_id: Any,
    to_id: Any,
    *,
    before: str = "",
) -> str:
    fi, ti = str(from_id or ""), str(to_id or "")
    if not fi or not ti:
        return ""
    best = ""
    for entry in queued_log:
        if entry.get("from_id") != fi or entry.get("to_id") != ti:
            continue
        t = str(entry.get("time") or "")
        if before and t and t > before:
            continue
        if t >= best:
            best = t
    return best


def _bbs_dm_row_times(
    row: Any,
    queued_log: List[Dict[str, Any]],
) -> tuple[str, str]:
    """(Eingereicht, Weitergeleitet) ISO strings for a live queue row.

    Prefer ``created_at`` / delivery-or-ACK epochs on Issue #9 dicts so
    web-admin posts show times without depending on meshbot.log parse matches.
    """
    from_id, to_id = _bbs_dm_row_ids(row)
    sent = ""
    received = ""
    if isinstance(row, dict):
        sent = _epoch_to_iso_berlin(row.get("created_at"))
        attempts = int(row.get("attempt_count") or 0)
        state = str(row.get("state") or "")
        # Prefer confirmation / delivery timestamp for the second column.
        for key in ("user_acked_at", "delivered_at", "status_changed_at", "last_attempt_at"):
            if key == "status_changed_at" and state in ("queued",):
                continue
            if key == "last_attempt_at" and attempts <= 0 and state not in (
                "awaiting_user_ack",
                "delivering",
                "delivered",
                "acked",
                "expired",
                "failed",
            ):
                continue
            received = _epoch_to_iso_berlin(row.get(key))
            if received:
                break
    if not sent:
        sent = _lookup_dm_sent_time(queued_log, from_id, to_id)
    return sent, received


def _bbs_dm_status_badge(status: str) -> str:
    if status == "acked":
        return '<span class="badge text-bg-success dash-dm-badge">bestätigt</span>'
    if status == "delivered":
        return '<span class="badge text-bg-success dash-dm-badge">zugestellt</span>'
    if status == "awaiting_user_ack":
        return (
            '<span class="badge text-bg-info dash-dm-badge">warte auf ACK</span>'
        )
    if status in ("expired", "failed"):
        return (
            f'<span class="badge text-bg-secondary dash-dm-badge">'
            f'{html_escape(status)}</span>'
        )
    return '<span class="badge text-bg-warning text-dark dash-dm-badge">wartend</span>'


def _bbs_dm_row_ids(row: Any) -> tuple[Any, Any]:
    """Extract (from_id, to_id) from dict or legacy [to, body, from] list."""
    from modules.bbstools import dm_from, dm_to

    return dm_from(row), dm_to(row)


def _bbs_dm_row_status(row: Any) -> str:
    if isinstance(row, dict):
        st = str(row.get("state") or "queued")
        if st in ("acked", "delivered"):
            return st
        if st in ("awaiting_user_ack", "expired", "failed", "delivering"):
            return st
        return "waiting"
    return "waiting"


def _render_bbs_dm_item_html(
    *,
    from_id: Any,
    to_id: Any,
    sent: str,
    received: str,
    status: str,
) -> str:
    von = html_escape(_bbs_dm_party_label(from_id))
    an = html_escape(_bbs_dm_party_label(to_id))
    sent_disp = html_escape(_format_dm_timestamp(sent))
    recv_disp = html_escape(_format_dm_timestamp(received))
    state_cls = (
        "delivered" if status in ("delivered", "acked") else "waiting"
    )
    return (
        f'<li class="dash-dm-item dash-dm-item--{state_cls}">'
        '<TAG class="dash-dm-body">'
        f'<TAG class="dash-dm-row"><span class="dash-dm-k">Von</span><span class="dash-dm-v">{von}</span></TAG>'
        f'<TAG class="dash-dm-row"><span class="dash-dm-k">An</span><span class="dash-dm-v">{an}</span></TAG>'
        "</TAG>"
        '<TAG class="dash-dm-aside">'
        '<TAG class="dash-dm-times">'
        f'<TAG class="dash-dm-time"><span class="dash-dm-time-k">Eingereicht</span>'
        f'<span class="dash-dm-time-v">{sent_disp}</span></TAG>'
        f'<TAG class="dash-dm-time"><span class="dash-dm-time-k">Weitergeleitet</span>'
        f'<span class="dash-dm-time-v">{recv_disp}</span></TAG>'
        "</TAG>"
        f"{_bbs_dm_status_badge(status)}"
        "</TAG>"
        "</li>"
    ).replace("<TAG", "<div").replace("</TAG>", "</div>")


def _render_bbs_dm_queue_html(
    queue: List[Any],
    delivered: List[Dict[str, Any]],
    queued_log: List[Dict[str, Any]],
    *,
    enabled: bool,
) -> str:
    """Render BBS DMs from ``bbsdm.pkl`` only (same source as Admin).

    ``delivered`` / log rows are ignored so Admin delete and 24h retention stay
    in sync with the public portal. Parameter kept for call-site compatibility.
    """
    del delivered  # log-based ghosts diverged from Admin; pickle is canonical
    if not enabled:
        return '<p class="text-muted small mb-0">Mesh-BBS ist deaktiviert.</p>'
    items: List[str] = []
    try:
        from modules.bbstools import is_placeholder_dm
    except Exception:
        is_placeholder_dm = lambda _row, _idx=-1: False  # noqa: E731
    for row in reversed(queue[-25:]):
        try:
            # Defensive: queue from _load_bbs_dm_queue is already filtered, but
            # callers may pass a raw bbs_dm list including the sentinel.
            # Pass index=-1 so only explicit placeholders are skipped (index 0
            # alone would treat every first reversed row as a sentinel).
            if is_placeholder_dm(row, -1):
                continue
            from_id, to_id = _bbs_dm_row_ids(row)
            sent, received = _bbs_dm_row_times(row, queued_log)
            items.append(
                _render_bbs_dm_item_html(
                    from_id=from_id,
                    to_id=to_id,
                    sent=sent,
                    received=received,
                    status=_bbs_dm_row_status(row),
                )
            )
        except Exception:
            # Never let one bad queue row blank the whole public dashboard.
            continue
    if not items:
        return '<p class="text-muted small mb-0">Keine BBS-DMs.</p>'
    return (
        '<ul class="dash-list dash-list--dm dash-scroll dash-scroll--dm mb-0">'
        + "".join(items)
        + "</ul>"
    )


def _resolve_node_names(node_id: Any) -> tuple[str, str]:
    """Return (shortName, longName) for a leaderboard node id."""
    if node_id is None:
        return "?", "—"
    try:
        nid = int(node_id)
    except (TypeError, ValueError):
        return "?", str(node_id)
    short = ""
    long_name = ""
    try:
        from modules.system import get_name_from_number

        resolved_short = get_name_from_number(nid, "short", 1)
        if (
            resolved_short
            and str(resolved_short).strip()
            and not str(resolved_short).startswith("!")
            and str(resolved_short) != str(nid)
        ):
            short = str(resolved_short).strip()
        resolved_long = get_name_from_number(nid, "long", 1)
        if (
            resolved_long
            and str(resolved_long).strip()
            and not str(resolved_long).startswith("!")
        ):
            long_name = _clean_peer_long_name(str(resolved_long).strip())
    except Exception:
        pass
    if not short:
        try:
            from modules import nodedb as ndb

            ndb._ensure_nodedb_loaded()
            cached_short = ndb.get_node_short_name(nid)
            if cached_short and str(cached_short).strip():
                short = str(cached_short).strip()
            if not long_name:
                cached_long = ndb.get_node_long_name(nid)
                if cached_long and str(cached_long).strip():
                    long_name = _clean_peer_long_name(str(cached_long).strip())
        except Exception:
            pass
    if not short:
        short = f"!{nid:08x}"
    if not long_name:
        long_name = "—"
    return short, long_name


def _resolve_node_label(node_id: Any) -> str:
    short, long_name = _resolve_node_names(node_id)
    if long_name and long_name != "—":
        return f"{short} · {long_name}"
    return short


# Throttle the expensive leaderboard load (pickle read + full NodeDB sync inside
# loadLeaderboard()) so it runs at most once per TTL instead of on every request.
_MESH_LB_TTL = 30.0
_mesh_lb_cache: Dict[str, Any] = {"ts": 0.0, "data": None}


def _load_mesh_leaderboard() -> Dict[str, Any]:
    now = time.time()
    if _mesh_lb_cache["data"] is not None and (now - _mesh_lb_cache["ts"]) < _MESH_LB_TTL:
        return _mesh_lb_cache["data"]
    data = _load_mesh_leaderboard_uncached()
    _mesh_lb_cache["data"] = data
    _mesh_lb_cache["ts"] = now
    return data


def _load_mesh_leaderboard_uncached() -> Dict[str, Any]:
    """Load mesh leaderboard for the dashboard.

    Uses the bot's loadLeaderboard() when available. Only falls back to reading
    repo-root ``data/leaderboard.pkl`` when the in-memory message-count aggregates
    are missing (e.g. web process had wrong CWD before system.loadLeaderboard used
    path_in_repo) — avoiding a redundant second pickle read in the common case.
    """
    lb: Dict[str, Any] = {}
    try:
        from modules.system import loadLeaderboard, meshLeaderboard

        loadLeaderboard()
        if meshLeaderboard:
            lb = dict(meshLeaderboard)
    except Exception:
        pass

    local_mc = lb.get("nodeMessageCounts") if isinstance(lb.get("nodeMessageCounts"), dict) else {}
    local_tmc = lb.get("nodeTMessageCounts") if isinstance(lb.get("nodeTMessageCounts"), dict) else {}
    # In-memory counts present → no need to touch the pickle again.
    if lb and local_mc and local_tmc:
        return lb

    pkl = path_in_repo("data/leaderboard.pkl")
    if not os.path.isfile(pkl):
        return lb

    try:
        if os.path.getsize(pkl) == 0:
            return lb
        with open(pkl, "rb") as f:
            disk = pickle.load(f)
        if not isinstance(disk, dict):
            return lb

        disk_mc = disk.get("nodeMessageCounts") if isinstance(disk.get("nodeMessageCounts"), dict) else {}
        if disk_mc and not local_mc:
            lb["nodeMessageCounts"] = disk_mc

        disk_tmc = disk.get("nodeTMessageCounts") if isinstance(disk.get("nodeTMessageCounts"), dict) else {}
        if disk_tmc and not local_tmc:
            lb["nodeTMessageCounts"] = disk_tmc

        if not lb:
            lb = disk
    except (EOFError, pickle.UnpicklingError, OSError):
        pass
    except Exception:
        pass
    return lb


def _leaderboard_24h_cutoff() -> float:
    return time.time() - _LEADERBOARD_24H_SEC


def _leaderboard_record_in_window(rec: Any, cutoff_ts: float) -> bool:
    if not isinstance(rec, dict) or rec.get("nodeID") is None:
        return False
    ts = rec.get("timestamp") or 0
    try:
        return float(ts) >= cutoff_ts
    except (TypeError, ValueError):
        return False


def _leaderboard_24h_message_leader(log: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Meiste empfangene Kanal/DM-Nachrichten in den letzten 24h (aus Log).

    Fällt auf alle geparsten RX-Zähler zurück, falls die strikte 24h-Teilmenge
    leer ist (z. B. wenn einzelne Zeitstempel nicht geparst werden konnten) —
    besser als der veraltete All-Time-Wert aus leaderboard.pkl.
    """
    if not log:
        return None
    counts = log.get("node_rx_counts_24h_by_id")
    if not isinstance(counts, dict) or not counts:
        counts = log.get("node_rx_counts_by_id")
    if not isinstance(counts, dict) or not counts:
        return None
    best_id = None
    best_n = 0
    for raw_id, raw_n in counts.items():
        try:
            n = int(raw_n)
            nid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if n > best_n:
            best_n = n
            best_id = nid
    if best_id is None or best_n <= 0:
        return None
    return {"nodeID": best_id, "value": best_n, "timestamp": time.time()}


def _format_uptime(value: Any) -> str:
    """Sekunden als kompakte Tage/Stunden/Minuten-Angabe (z. B. '3d 4h')."""
    try:
        secs = int(float(value))
    except (TypeError, ValueError):
        return "?"
    if secs < 0:
        return "?"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m"
    return f"{secs}s"


# Throttle the live NodeDB scan used for the 24h leaderboard.
_NODEDB_LEADERS_TTL = 30.0
_nodedb_leaders_cache: Dict[str, Any] = {"ts": 0.0, "data": None}


def _cached_nodedb_leaders(cutoff_ts: float) -> Dict[str, Any]:
    now = time.time()
    if (
        _nodedb_leaders_cache["data"] is not None
        and (now - _nodedb_leaders_cache["ts"]) < _NODEDB_LEADERS_TTL
    ):
        return _nodedb_leaders_cache["data"]
    try:
        from modules.system import compute_24h_nodedb_leaders

        data = compute_24h_nodedb_leaders(cutoff_ts) or {}
    except Exception:
        data = {}
    _nodedb_leaders_cache["data"] = data
    _nodedb_leaders_cache["ts"] = now
    return data


def _leaderboard_web_rows(
    lb: Dict[str, Any], *, log: Optional[Dict[str, Any]] = None
) -> List[Dict[str, str]]:
    """Structured mesh leaderboard rows for the last 24h (category / node / value)."""
    cutoff = _leaderboard_24h_cutoff()
    msg_24h = _leaderboard_24h_message_leader(log)
    nodedb_leaders = _cached_nodedb_leaders(cutoff)
    specs = [
        ("mostMessages", "Meiste Nachrichten", lambda r: str(int(r["value"]))),
        ("mostTMessages", "Meiste Telemetrie", lambda r: str(int(r["value"]))),
        ("lowestBattery", "Niedrigster Akku", lambda r: f"{round(float(r['value']), 1)} %"),
        ("longestUptime", "Längste Laufzeit", lambda r: _format_uptime(r["value"])),
        ("highestDBm", "Bestes SNR", lambda r: f"{r['value']} dB"),
        ("weakestDBm", "Schwächstes SNR", lambda r: f"{r['value']} dB"),
        ("fastestSpeed", "Höchstgeschwindigkeit", lambda r: f"{round(float(r['value']), 1)} km/h"),
        ("highestAltitude", "Höchste Höhe", lambda r: f"{int(round(float(r['value'])))} m"),
        ("coldestTemp", "Kälteste Temperatur", lambda r: f"{round(float(r['value']), 1)} °C"),
        ("hottestTemp", "Heißeste Temperatur", lambda r: f"{round(float(r['value']), 1)} °C"),
    ]
    rows: List[Dict[str, str]] = []
    for key, title, fmt in specs:
        if key == "mostMessages" and msg_24h:
            rec = msg_24h
        elif key in nodedb_leaders:
            rec = nodedb_leaders[key]
        else:
            rec = lb.get(key)
        if not _leaderboard_record_in_window(rec, cutoff):
            continue
        if key == "lowestBattery" and float(rec.get("value", 101)) >= 101:
            continue
        if key == "coldestTemp" and float(rec.get("value", 999)) >= 999:
            continue
        if key == "hottestTemp" and float(rec.get("value", -999)) <= -999:
            continue
        short, long_name = _resolve_node_names(rec["nodeID"])
        node = f"{short} · {long_name}" if long_name != "—" else short
        rows.append({"category": title, "node": node, "value": fmt(rec)})
    return rows


def _render_mesh_leaderboard_html(
    lb: Dict[str, Any], *, log: Optional[Dict[str, Any]] = None
) -> str:
    rows = _leaderboard_web_rows(lb, log=log)
    if not rows:
        return (
            '<div class="dash-card-body">'
            '<p class="text-muted small mb-0">In den letzten 24 Stunden noch keine Rekorde.</p></div>'
        )
    items = []
    for row in rows:
        items.append(
            '<li class="dash-leaderboard-row">'
            '<div class="dash-leaderboard-main">'
            f'<div class="dash-leaderboard-cat">{html_escape(row["category"])}</div>'
            f'<div class="dash-leaderboard-node">{html_escape(row["node"])}</div>'
            "</div>"
            f'<div class="dash-leaderboard-val">{html_escape(row["value"])}</div>'
            "</li>"
        )
    return (
        '<div class="dash-card-body">'
        '<ul class="dash-leaderboard dash-list dash-scroll dash-equal-scroll mb-0">'
        + "".join(items)
        + "</ul></div>"
    )


def _mesh_node_counts_for_dash(lb: Dict[str, Any], log: Dict[str, Any]) -> Dict[Any, Any]:
    """Prefer leaderboard nodeMessageCounts (TEXT_MESSAGE tallies); else use log-derived rx."""
    mc = lb.get("nodeMessageCounts") if isinstance(lb.get("nodeMessageCounts"), dict) else {}

    def _pos_total(d: Any) -> int:
        if not isinstance(d, dict):
            return 0
        t = 0
        for v in d.values():
            try:
                iv = int(v)  # type: ignore[arg-type]
                if iv > 0:
                    t += iv
            except (TypeError, ValueError):
                continue
        return t

    if _pos_total(mc) > 0:
        return mc
    rx = log.get("node_rx_counts_by_id") if isinstance(log.get("node_rx_counts_by_id"), dict) else {}
    if _pos_total(rx) > 0:
        return rx
    return mc


def _peer_short_name(entry: Dict[str, Any]) -> str:
    return _peer_display_names(entry)[0]


def _peer_long_name(entry: Dict[str, Any]) -> str:
    return _peer_display_names(entry)[1]


_REALM_LONG_SUFFIX_RE = re.compile(r"\s*\|\s*\*?meshhessen\.de\*?\s*$", re.IGNORECASE)


def _clean_peer_long_name(long_name: str) -> str:
    long_name = (long_name or "").strip()
    long_name = _REALM_LONG_SUFFIX_RE.sub("", long_name).strip()
    if "|" in long_name:
        left, right = [p.strip() for p in long_name.split("|", 1)]
        if "meshhessen" in right.lower().replace("*", ""):
            return left
    return long_name


def _resolve_peer_node_id(entry: Dict[str, Any]) -> Optional[int]:
    """Node id from log fields or persistent NodeDB (never guessed from longName)."""
    raw_id = entry.get("id")
    if raw_id not in (None, ""):
        try:
            return int(raw_id)
        except (TypeError, ValueError):
            pass

    hex_id = (entry.get("hex") or "").strip()
    if hex_id.startswith("!"):
        try:
            return int(hex_id[1:], 16)
        except ValueError:
            pass

    try:
        from modules import nodedb as ndb

        raw_long = (entry.get("long") or "").strip()
        clean_long = _clean_peer_long_name(raw_long)
        for candidate in (raw_long, clean_long):
            if candidate:
                nid = ndb.find_node_id_by_long_name(candidate)
                if nid:
                    return nid
        entry_short = (entry.get("short") or "").strip()
        if entry_short:
            nid = ndb.find_node_id_by_short_name(entry_short)
            if nid:
                return nid
    except Exception:
        pass
    return None


def _peer_display_names(entry: Dict[str, Any]) -> tuple[str, str]:
    """Return (shortName, longName) from NodeDB / NodeInfo — not derived from longName."""
    device = int(entry.get("device") or 1)
    node_id = _resolve_peer_node_id(entry)
    short = ""
    long_name = _clean_peer_long_name(entry.get("long") or "")

    if node_id is not None:
        try:
            from modules.system import get_name_from_number

            resolved_short = get_name_from_number(node_id, "short", device)
            if (
                resolved_short
                and str(resolved_short).strip()
                and not str(resolved_short).startswith("!")
            ):
                short = str(resolved_short).strip()
            resolved_long = get_name_from_number(node_id, "long", device)
            if (
                resolved_long
                and str(resolved_long).strip()
                and not str(resolved_long).startswith("!")
            ):
                long_name = _clean_peer_long_name(str(resolved_long).strip())
        except Exception:
            pass

        if not short or short == "?":
            try:
                from modules import nodedb as ndb

                ndb._ensure_nodedb_loaded()
                cached_short = ndb.get_node_short_name(node_id)
                if cached_short and str(cached_short).strip():
                    short = str(cached_short).strip()
                if not long_name:
                    cached_long = ndb.get_node_long_name(node_id)
                    if cached_long and str(cached_long).strip():
                        long_name = _clean_peer_long_name(str(cached_long).strip())
            except Exception:
                pass

    if not long_name:
        long_name = _clean_peer_long_name(entry.get("long") or "")
    if not short:
        short = "?"
    if not long_name:
        long_name = "—"
    return short, long_name


def _hhmm_from_event(entry: Dict[str, Any]) -> str:
    ts = entry.get("time") or ""
    try:
        return datetime.fromisoformat(ts).strftime("%H:%M")
    except ValueError:
        raw = (entry.get("time_short") or "")[:5]
        return raw if raw else "—"


def _channel_recent_messages(
    log: Dict[str, Any], *, channel: int = 1, limit: int = 10
) -> List[Dict[str, Any]]:
    events = log.get("recent_messages") or []
    filtered = [
        e
        for e in events
        if e.get("kind") == "channel"
        and e.get("dir") == "in"
        and e.get("channel") == channel
    ]
    filtered.sort(key=lambda e: e.get("time") or "")
    return list(reversed(filtered[-limit:]))


def _render_toplist_message_item(entry: Dict[str, Any]) -> str:
    """HH:MM Shortname | Longname, then message body on the next line."""
    short, long_name = _peer_display_names(entry)
    badge = format_message_transport_badge(entry.get("transport"))
    badge_html = f' <span class="dash-toplist-msg__via">{badge}</span>' if badge else ""
    meta = (
        f"{html_escape(_hhmm_from_event(entry))} "
        f"{html_escape(short)} | {html_escape(long_name)}{badge_html}"
    )
    text = (entry.get("text") or "").strip().replace("\r\n", "\n").replace("\r", "\n")
    if text:
        body = html_escape(text)
        return (
            f'<li class="dash-toplist-msg">'
            f'<div class="dash-toplist-msg__meta">{meta}</div>'
            f'<div class="dash-toplist-msg__text">{body}</div>'
            f"</li>"
        )
    return f'<li class="dash-toplist-msg"><div class="dash-toplist-msg__meta">{meta}</div></li>'


def _dashboard_messages_channel() -> int:
    """Kanalindex für die Messages-Topliste (gleicher Kanal wie !messages)."""
    try:
        import modules.settings as st

        return int(getattr(st, "messages_channel", 1))
    except Exception:
        pass
    return 1


def _public_channel_allowlist() -> List[int]:
    """Kanäle, die das öffentliche Dashboard zeigen darf (``[webAdmin] publicChannels``).

    Leer oder fehlend: nur der Messages-Kanal. Sonst würde das Portal auch private
    Kanäle mit eigenem Schlüssel veröffentlichen, in denen der Bot Mitglied ist.
    """
    raw = ""
    try:
        import modules.settings as st

        raw = str(st.config["webAdmin"].get("publicChannels", "") or "")
    except Exception:
        raw = ""
    allowed: List[int] = []
    for token in re.split(r"[,;\s]+", raw.strip()):
        if not token.isdigit():
            continue
        ch = int(token)
        if 0 <= ch <= 7 and ch not in allowed:
            allowed.append(ch)
    if not allowed:
        allowed = [_dashboard_messages_channel()]
    return allowed


def _public_default_channel(allowed: Optional[List[int]] = None) -> int:
    """Messages-Kanal, falls freigegeben; sonst der erste freigegebene Kanal."""
    if allowed is None:
        allowed = _public_channel_allowlist()
    default = _dashboard_messages_channel()
    if default in allowed or not allowed:
        return default
    return allowed[0]


def _parse_dashboard_channel(raw: Any, *, default: Optional[int] = None) -> int:
    """Validate a public dashboard channel query value; fall back to default / config.

    Only indices on the public allow-list are accepted (see ``_public_channel_allowlist``).
    """
    allowed = _public_channel_allowlist()
    fallback = _public_default_channel(allowed)
    if default is not None and int(default) in allowed:
        fallback = int(default)
    try:
        ch = int(raw)
    except (TypeError, ValueError):
        return fallback
    if ch not in allowed:
        return fallback
    return ch


def _dashboard_channel_title(channel: int, rx_node: int = 1) -> str:
    try:
        from modules.system import format_channel_label

        return format_channel_label(channel, rx_node)
    except Exception:
        return f"Kanal {channel}"


def _dashboard_channel_choices(selected: int) -> List[Dict[str, Any]]:
    """Publicly allowed radio channels for the Messages dropdown.

    Built from the allow-list only, so names of other (private) channels never
    reach the page. Every allowed index is listed, also one the radio does not name.
    """
    allowed = _public_channel_allowlist()
    channels: List[Dict[str, Any]] = []
    try:
        from modules.admin_web_ops import list_radio_channels

        channels = list(list_radio_channels() or [])
    except Exception:
        channels = []
    by_num: Dict[int, Dict[str, Any]] = {}
    for entry in channels:
        try:
            num = int(entry.get("number"))
        except (TypeError, ValueError, AttributeError):
            continue
        if num not in allowed:
            continue
        label = str(entry.get("label") or f"Kanal {num}").strip() or f"Kanal {num}"
        by_num[num] = {"number": num, "label": label}
    for num in allowed:
        if num not in by_num:
            by_num[num] = {"number": num, "label": _dashboard_channel_title(num)}
    return [by_num[n] for n in sorted(by_num)]


def _render_messages_channel_select(selected: int, channels: List[Dict[str, Any]]) -> str:
    opts = []
    for entry in channels:
        num = int(entry["number"])
        label = str(entry.get("label") or f"Kanal {num}")
        sel = " selected" if num == selected else ""
        opts.append(
            f'<option value="{num}"{sel}>{html_escape(label)} (#{num})</option>'
        )
    return (
        '<label class="visually-hidden" for="dash-messages-channel">Kanal</label>'
        '<select id="dash-messages-channel" class="form-select form-select-sm dash-messages-channel" '
        'data-dash-messages-channel aria-label="Kanal">'
        + "".join(opts)
        + "</select>"
    )


_TOPLIST_TTL_SEC = 5.0
_toplist_cache: Dict[Any, Dict[str, Any]] = {}
_toplist_lock = threading.Lock()


def _cached_public_channel_toplist(
    log_dir: str, channel: int, *, limit: int = 10
) -> List[Dict[str, Any]]:
    """``load_public_channel_toplist`` (reads up to 30,000 log lines) from a short cache."""
    from modules.admin_mesh_chat import load_public_channel_toplist

    key = (log_dir, int(channel), int(limit))
    with _toplist_lock:
        now = time.time()
        hit = _toplist_cache.get(key)
        if hit is not None and (now - hit["ts"]) < _TOPLIST_TTL_SEC:
            return hit["entries"]
        entries = load_public_channel_toplist(log_dir, channel, limit=limit)
        _toplist_cache[key] = {"ts": now, "entries": entries}
        return entries


def _render_toplist_html(
    log: Dict[str, Any],
    *,
    channel: Optional[int] = None,
    log_dir: Optional[str] = None,
) -> str:
    if channel is None:
        channel = _public_default_channel()
    if log_dir:
        entries = _cached_public_channel_toplist(log_dir, channel, limit=10)
    else:
        entries = _channel_recent_messages(log, channel=channel, limit=10)
    ch_title = _dashboard_channel_title(channel)
    if entries:
        items = "".join(_render_toplist_message_item(e) for e in entries)
    else:
        items = (
            f'<li class="text-muted">Noch keine Nachrichten auf {html_escape(ch_title)} im Log.</li>'
        )
    return f"""
<div class="dash-card-body">
  <ul class="dash-list dash-scroll dash-equal-scroll mb-0">{items}</ul>
</div>"""


def _activity_series(
    hourly_in: Dict[str, int],
    hourly_out: Optional[Dict[str, int]] = None,
    *,
    hours: int = STATS_WINDOW_HOURS,
    end: Optional[datetime] = None,
) -> tuple[List[str], List[int], List[int]]:
    labels, recv, sent, _ch, _air = _activity_chart_series(
        hourly_in, hourly_out or {}, hours=hours, end=end
    )
    return labels, recv, sent


def _activity_chart_series(
    hourly_in: Dict[str, Any],
    hourly_out: Optional[Dict[str, Any]] = None,
    *,
    hours: int = STATS_WINDOW_HOURS,
    end: Optional[datetime] = None,
) -> tuple[
    List[str],
    List[int],
    List[int],
    List[Optional[float]],
    List[Optional[float]],
]:
    """Continuous last-N-hour Empfangen/Gesendet; util series attached when live samples exist."""
    incoming = hourly_in or {}
    outgoing = hourly_out or {}
    hours = max(1, int(hours))
    if end is None and not incoming and not outgoing:
        return [], [], [], [], []
    end_dt = end or datetime.now()
    end_hour = end_dt.replace(minute=0, second=0, microsecond=0)
    keys = [
        (end_hour - timedelta(hours=i)).strftime("%Y-%m-%d %H:00:00")
        for i in range(hours - 1, -1, -1)
    ]
    labels: List[str] = []
    recv: List[int] = []
    sent: List[int] = []
    for key in keys:
        try:
            dt = datetime.strptime(key, "%Y-%m-%d %H:00:00")
            labels.append(dt.strftime("%d.%m %H:%M"))
        except ValueError:
            labels.append(key[-11:] if len(key) > 11 else key)
        recv.append(int(incoming.get(key, 0) or 0))
        sent.append(int(outgoing.get(key, 0) or 0))
    empty: List[Optional[float]] = [None] * len(labels)
    return labels, recv, sent, empty, empty


# Chart display only: minute samples in local_util (RAM + data/local_util.json); Kanalauslastung is
# averaged into N-minute buckets so the activity line is not a noisy scribble.
_ACTIVITY_UTIL_BUCKET_MIN = 5


def _bucket_avg_series(
    values: List[Optional[float]], *, bucket: int = _ACTIVITY_UTIL_BUCKET_MIN
) -> List[Optional[float]]:
    """Average non-None values per bucket; place avg on the last index of each bucket."""
    bucket = max(1, int(bucket))
    out: List[Optional[float]] = [None] * len(values)
    i = 0
    while i < len(values):
        chunk = values[i : i + bucket]
        nums = [float(v) for v in chunk if v is not None]
        if nums:
            out[i + len(chunk) - 1] = round(sum(nums) / len(nums), 2)
        i += bucket
    return out


def _activity_chart_with_util(
    hourly_in: Dict[str, Any],
    hourly_out: Dict[str, Any],
    minute_keys: List[str],
    chutil: List[Optional[float]],
    airtx: List[Optional[float]],
) -> tuple[
    List[str],
    List[Optional[int]],
    List[Optional[int]],
    List[Optional[float]],
    List[Optional[float]],
]:
    """Minute timeline: util chart-smoothed; message counts on the hour (spanGaps)."""
    labels: List[str] = []
    recv: List[Optional[int]] = []
    sent: List[Optional[int]] = []
    for key in minute_keys:
        try:
            dt = datetime.strptime(key, "%Y-%m-%d %H:%M:00")
            labels.append(dt.strftime("%d.%m %H:%M"))
            hour_key = dt.strftime("%Y-%m-%d %H:00:00")
            if dt.minute == 0:
                recv.append(int((hourly_in or {}).get(hour_key, 0) or 0))
                sent.append(int((hourly_out or {}).get(hour_key, 0) or 0))
            else:
                recv.append(None)
                sent.append(None)
        except ValueError:
            labels.append(key[-11:] if len(key) > 11 else key)
            recv.append(None)
            sent.append(None)
    # Only Kanalauslastung is downsampled; Sendezeit stays denser and is drawn on top.
    ch_smooth = _bucket_avg_series(list(chutil), bucket=_ACTIVITY_UTIL_BUCKET_MIN)
    return labels, recv, sent, ch_smooth, list(airtx)


def render_admin_log_alerts_html(log: Dict[str, Any]) -> str:
    """Recent warnings/errors from meshbot.log for the admin overview."""
    def _keep_alert(line: str) -> bool:
        return "loop or traffic replay detected" not in line

    warnings = [
        _strip_ansi(str(w))
        for w in (log.get("warnings") or [])
        if _keep_alert(str(w))
    ][:8]
    errors = [_strip_ansi(str(e)) for e in (log.get("errors") or [])[:8]]
    if not warnings and not errors:
        return (
            '<p class="text-muted small mb-0">'
            "Keine Warnungen oder Fehler im aktuellen Log-Ausschnitt."
            "</p>"
        )
    parts: List[str] = []
    if errors:
        parts.append('<h3 class="h6 text-danger mb-2">Fehler</h3>')
        parts.append('<ul class="dash-list dash-scroll mb-3">')
        parts.extend(f'<li class="text-danger">{html_escape(line)}</li>' for line in errors)
        parts.append("</ul>")
    if warnings:
        parts.append('<h3 class="h6 text-warning mb-2">Warnungen</h3>')
        parts.append('<ul class="dash-list dash-scroll mb-0">')
        parts.extend(f"<li>{html_escape(line)}</li>" for line in warnings)
        parts.append("</ul>")
    return "".join(parts)


def _linux_cpu_times() -> Optional[tuple[int, int]]:
    """Return (idle, total) jiffies from /proc/stat."""
    try:
        with open("/proc/stat", encoding="utf-8") as fh:
            parts = fh.readline().split()
        if not parts or parts[0] != "cpu":
            return None
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return idle, sum(vals)
    except Exception:
        return None


def _sample_cpu_percent() -> Optional[float]:
    """CPU utilization % (Linux /proc/stat delta)."""
    global _cpu_prev_times
    if platform.system() != "Linux":
        return None
    cur = _linux_cpu_times()
    if cur is None:
        return None
    if _cpu_prev_times is None:
        _cpu_prev_times = cur
        time.sleep(0.12)
        cur2 = _linux_cpu_times()
        if cur2 is None:
            return None
        idle0, total0 = _cpu_prev_times
        idle1, total1 = cur2
        _cpu_prev_times = cur2
    else:
        idle0, total0 = _cpu_prev_times
        idle1, total1 = cur
        _cpu_prev_times = cur
    dt = total1 - total0
    if dt <= 0:
        return None
    di = idle1 - idle0
    pct = 100.0 * (1.0 - (di / dt))
    return max(0.0, min(100.0, round(pct, 1)))


def _sample_cpu_temp_c() -> Optional[float]:
    """CPU/SoC temperature °C (vcgencmd or thermal zones), same idea as script/sysEnv.sh."""
    if platform.system() != "Linux":
        return None
    # Raspberry Pi
    try:
        out = (
            subprocess.check_output(
                ["vcgencmd", "measure_temp"], stderr=subprocess.DEVNULL, timeout=2
            )
            .decode("utf-8", errors="replace")
            .strip()
        )
        # temp=48.2'C
        m = re.search(r"temp=([0-9.]+)", out)
        if m:
            return round(float(m.group(1)), 1)
    except Exception:
        pass
    # thermal zones
    base = "/sys/class/thermal"
    try:
        zones = sorted(
            d for d in os.listdir(base) if d.startswith("thermal_zone")
        )
    except Exception:
        return None
    preferred: List[float] = []
    others: List[float] = []
    for z in zones:
        zpath = os.path.join(base, z)
        try:
            with open(os.path.join(zpath, "type"), encoding="utf-8") as fh:
                ztype = fh.read().strip().lower()
            with open(os.path.join(zpath, "temp"), encoding="utf-8") as fh:
                millideg = float(fh.read().strip())
            temp_c = millideg / 1000.0
            if temp_c <= -50 or temp_c > 150:
                continue
            if any(
                k in ztype
                for k in ("cpu", "x86_pkg", "soc", "pkg", "core", "k10temp", "zen")
            ):
                preferred.append(temp_c)
            else:
                others.append(temp_c)
        except Exception:
            continue
    pool = preferred or others
    if not pool:
        return None
    return round(sum(pool) / len(pool), 1)


def _host_info() -> Dict[str, str]:
    """Legacy string metrics for uptime/RAM/disk."""
    snap = collect_host_snapshot(include_cpu=False)
    return {
        "uptime": snap.get("uptime") or "—",
        "memory": snap.get("memory") or "—",
        "disk": snap.get("disk") or "—",
    }


def collect_host_snapshot(*, include_cpu: bool = True) -> Dict[str, Any]:
    """Current host metrics (strings + optional numeric CPU/RAM/disk fields)."""
    from modules import host_telemetry as ht

    out: Dict[str, Any] = {
        "uptime": "—",
        "uptime_compact": "—",
        "memory": "—",
        "disk": "—",
        "memory_used_mb": None,
        "memory_total_mb": None,
        "memory_pct": None,
        "disk_used_bytes": None,
        "disk_total_bytes": None,
        "disk_pct": None,
        "cpu_pct": None,
        "cpu_temp_c": None,
        "throttle": {"raw": None, "active": [], "occurred": []},
        "net": {
            "online": None,
            "month_up": "—",
            "month_down": "—",
            "total_up": "—",
            "total_down": "—",
            "month_label": "",
            "total_label": "",
        },
        "ts": time.time(),
    }
    if platform.system() == "Linux":
        try:

            def run(cmd: str) -> str:
                return (
                    subprocess.check_output(cmd, shell=True, timeout=3)
                    .decode("utf-8", errors="replace")
                    .strip()
                )

            out["uptime"] = run("uptime -p") or "—"
            out["uptime_compact"] = ht.format_uptime_compact(out["uptime"])
            mem_used = run("free -m | awk '/Mem:/ {print $3}'")
            mem_total = run("free -m | awk '/Mem:/ {print $2}'")
            mem_free = run("free -m | awk '/Mem:/ {print $7}'")
            out["memory"] = f"{mem_free} / {mem_total} MB frei"
            try:
                used_mb = int(mem_used)
                total_mb = int(mem_total)
                out["memory_used_mb"] = used_mb
                out["memory_total_mb"] = total_mb
                if total_mb > 0:
                    out["memory_pct"] = round(100.0 * used_mb / total_mb, 1)
            except (TypeError, ValueError):
                pass
            disk_free = run("df -h / | awk 'NR==2 {print $4}'")
            disk_total = run("df -h / | awk 'NR==2 {print $2}'")
            out["disk"] = f"{disk_free} frei von {disk_total}"
            disk_nums = run("df -B1 / | awk 'NR==2 {print $3 \" \" $2}'").split()
            if len(disk_nums) == 2:
                try:
                    used_b = int(disk_nums[0])
                    total_b = int(disk_nums[1])
                    out["disk_used_bytes"] = used_b
                    out["disk_total_bytes"] = total_b
                    if total_b > 0:
                        out["disk_pct"] = round(100.0 * used_b / total_b, 1)
                except (TypeError, ValueError):
                    pass
        except Exception:
            pass
        try:
            out["throttle"] = ht.collect_throttle_status()
        except Exception:
            pass
        try:
            net = ht.sample_net_counters()
            online = ht.check_internet_online(ht.net_check_target_from_settings())
            out["net"] = {
                "online": online,
                "month_up": net.get("month_up") or "—",
                "month_down": net.get("month_down") or "—",
                "total_up": net.get("total_up") or "—",
                "total_down": net.get("total_down") or "—",
                "month_label": net.get("month_label") or "",
                "total_label": net.get("total_label") or "",
            }
        except Exception:
            pass
    else:
        out["uptime_compact"] = ht.format_uptime_compact(out.get("uptime"))
    if include_cpu:
        out["cpu_pct"] = _sample_cpu_percent()
        out["cpu_temp_c"] = _sample_cpu_temp_c()
    return out


def _append_host_history(snap: Dict[str, Any]) -> None:
    with _host_hist_lock:
        _host_history.append(
            {
                "ts": float(snap.get("ts") or time.time()),
                "cpu_pct": snap.get("cpu_pct"),
                "cpu_temp_c": snap.get("cpu_temp_c"),
            }
        )


def ensure_host_metrics_sampler() -> None:
    """Start background host CPU sampler (once per process)."""
    global _host_sampler_started
    with _host_hist_lock:
        if _host_sampler_started:
            return
        _host_sampler_started = True

    def _loop() -> None:
        while True:
            try:
                snap = collect_host_snapshot(include_cpu=True)
                _append_host_history(snap)
            except Exception:
                pass
            time.sleep(_HOST_SAMPLE_SEC)

    threading.Thread(target=_loop, name="host-metrics", daemon=True).start()


def get_host_metrics_payload() -> Dict[str, Any]:
    """Current metrics + history for admin overview / API."""
    ensure_host_metrics_sampler()
    snap = collect_host_snapshot(include_cpu=True)
    now = float(snap.get("ts") or time.time())
    with _host_hist_lock:
        last_ts = _host_history[-1]["ts"] if _host_history else 0.0
        if (now - last_ts) >= (_HOST_SAMPLE_SEC - 0.5):
            _host_history.append(
                {
                    "ts": now,
                    "cpu_pct": snap.get("cpu_pct"),
                    "cpu_temp_c": snap.get("cpu_temp_c"),
                }
            )
        hist = list(_host_history)
    return {
        "uptime": snap["uptime"],
        "uptime_compact": snap.get("uptime_compact") or snap["uptime"],
        "memory": snap["memory"],
        "disk": snap["disk"],
        "memory_used_mb": snap.get("memory_used_mb"),
        "memory_total_mb": snap.get("memory_total_mb"),
        "memory_pct": snap.get("memory_pct"),
        "disk_used_bytes": snap.get("disk_used_bytes"),
        "disk_total_bytes": snap.get("disk_total_bytes"),
        "disk_pct": snap.get("disk_pct"),
        "cpu_pct": snap["cpu_pct"],
        "cpu_temp_c": snap["cpu_temp_c"],
        "throttle": snap.get("throttle") or {"raw": None, "active": [], "occurred": []},
        "net": snap.get("net")
        or {
            "online": None,
            "month_up": "—",
            "month_down": "—",
            "total_up": "—",
            "total_down": "—",
            "month_label": "",
            "total_label": "",
        },
        "history": hist,
        "sample_sec": _HOST_SAMPLE_SEC,
    }


def _host_gauge_bar(pct: Any) -> str:
    try:
        value = max(0.0, min(100.0, float(pct)))
    except (TypeError, ValueError):
        value = 0.0
        pct_attr = ""
    else:
        pct_attr = f"{value:.1f}"
    width = f"{value:.1f}"
    return (
        f'<div class="host-gauge" role="meter" aria-valuemin="0" aria-valuemax="100"'
        f' aria-valuenow="{html_escape(pct_attr or "0")}" data-host-gauge>'
        f'<div class="host-gauge-fill" data-host-gauge-fill style="width:{width}%"></div>'
        f"</div>"
    )


def _host_throttle_badges_html(throttle: Any) -> str:
    """Red badges inside CPU tile; empty when not Pi / no flags."""
    if not isinstance(throttle, dict):
        return ""
    active = [str(x) for x in (throttle.get("active") or [])]
    occurred = [str(x) for x in (throttle.get("occurred") or [])]
    chips: List[str] = []
    for label in active:
        chips.append(
            f'<span class="host-throttle-badge host-throttle-badge--now">'
            f"{html_escape(label)}</span>"
        )
    for label in occurred:
        if label in active:
            continue
        chips.append(
            f'<span class="host-throttle-badge host-throttle-badge--boot">'
            f"{html_escape(label)} · seit Boot</span>"
        )
    if not chips:
        return ""
    return '<div class="host-throttle-row" data-host="throttle">' + "".join(chips) + "</div>"


def _host_net_online_html(online: Any) -> str:
    if online is True:
        cls, text = "status-up", "Online"
    elif online is False:
        cls, text = "status-down", "Offline"
    else:
        cls, text = "", "—"
    return (
        f'<span class="host-net-online" data-host="net_online">'
        f'<span class="status-dot {cls}"></span>'
        f'<span data-host="net_online_text">{html_escape(text)}</span></span>'
    )


def render_host_metrics_html(
    *,
    csrf_token: str = "",
    can_reset_net: bool = False,
) -> str:
    """Host uptime/RAM/disk/CPU/net for admin UI (with sparkline hooks)."""
    ensure_host_metrics_sampler()
    data = get_host_metrics_payload()
    data["can_reset_net"] = bool(can_reset_net)
    data["csrf_token"] = csrf_token or ""
    cpu = data.get("cpu_pct")
    temp = data.get("cpu_temp_c")
    cpu_s = "—" if cpu is None else f"{cpu:.1f} %"
    temp_s = "—" if temp is None else f"{temp:.1f} °C"
    mem_pct = data.get("memory_pct")
    disk_pct = data.get("disk_pct")
    mem_pct_s = "—" if mem_pct is None else f"{mem_pct:.0f} %"
    disk_pct_s = "—" if disk_pct is None else f"{disk_pct:.0f} %"
    uptime_s = str(data.get("uptime_compact") or data.get("uptime") or "—")
    net = data.get("net") if isinstance(data.get("net"), dict) else {}
    net_month = html_escape(str(net.get("month_label") or ""))
    net_total = html_escape(str(net.get("total_label") or ""))
    throttle_html = _host_throttle_badges_html(data.get("throttle"))
    online_html = _host_net_online_html(net.get("online"))
    reset_attr = "1" if can_reset_net else "0"
    csrf_attr = html_escape(csrf_token or "", quote=True)
    total_cls = "host-net-total"
    if can_reset_net:
        total_cls += " host-net-total--resettable"
    payload = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    return f"""
<div id="host-metrics" data-api="/api/admin/host-metrics"
     data-net-reset-api="/api/admin/host-net-reset"
     data-can-reset-net="{reset_attr}" data-csrf="{csrf_attr}">
  <script type="application/json" id="host-metrics-bootstrap">{payload}</script>
  <div class="row g-2 mb-2 host-metrics-top">
    <div class="col-6 col-md-3">
      <div class="metric-card host-metric-tile">
        <div class="metric-label">Uptime</div>
        <div class="metric-value host-metric-value" data-host="uptime">{html_escape(uptime_s)}</div>
      </div>
    </div>
    <div class="col-6 col-md-3">
      <div class="metric-card host-metric-tile">
        <div class="d-flex justify-content-between align-items-baseline gap-2">
          <div class="metric-label mb-0">RAM</div>
          <div class="host-metric-pct" data-host="memory_pct">{html_escape(mem_pct_s)}</div>
        </div>
        {_host_gauge_bar(mem_pct)}
        <div class="metric-value host-metric-value" data-host="memory">{html_escape(str(data["memory"]))}</div>
      </div>
    </div>
    <div class="col-6 col-md-3">
      <div class="metric-card host-metric-tile">
        <div class="d-flex justify-content-between align-items-baseline gap-2">
          <div class="metric-label mb-0">Disk</div>
          <div class="host-metric-pct" data-host="disk_pct">{html_escape(disk_pct_s)}</div>
        </div>
        {_host_gauge_bar(disk_pct)}
        <div class="metric-value host-metric-value" data-host="disk">{html_escape(str(data["disk"]))}</div>
      </div>
    </div>
    <div class="col-6 col-md-3">
      <div class="metric-card host-metric-tile host-metric-net">
        <div class="d-flex justify-content-between align-items-baseline gap-2">
          <div class="metric-label mb-0">Netz</div>
          {online_html}
        </div>
        <div class="host-net-line"><span class="host-net-k">Monat</span> <span data-host="net_month">{net_month}</span></div>
        <div class="{total_cls}" data-host="net_total" {"role=\"button\" tabindex=\"0\"" if can_reset_net else ""}><span class="host-net-k">Gesamt</span> <span data-host="net_total_rates">{net_total}</span></div>
        <div class="host-net-reset" data-host-net-reset hidden>
          <button type="button" class="btn btn-sm btn-outline-danger" data-net-reset-confirm>Zurücksetzen</button>
          <button type="button" class="btn btn-sm btn-link" data-net-reset-cancel>Abbrechen</button>
        </div>
      </div>
    </div>
  </div>
  <div class="row g-2 mb-0">
    <div class="col-md-6">
      <div class="metric-card host-metric-spark" data-host-cpu-spark>
        <div class="d-flex justify-content-between align-items-baseline gap-2">
          <div class="metric-label mb-0">CPU-Auslastung</div>
          <div class="metric-value host-metric-value mb-0" data-host="cpu_pct">{html_escape(cpu_s)}</div>
        </div>
        {throttle_html}
        <canvas class="host-sparkline" data-spark="cpu_pct" width="320" height="48" aria-hidden="true"></canvas>
      </div>
    </div>
    <div class="col-md-6">
      <div class="metric-card host-metric-spark">
        <div class="d-flex justify-content-between align-items-baseline gap-2">
          <div class="metric-label mb-0">CPU-Temperatur</div>
          <div class="metric-value host-metric-value mb-0" data-host="cpu_temp_c">{html_escape(temp_s)}</div>
        </div>
        <canvas class="host-sparkline" data-spark="cpu_temp_c" width="320" height="48" aria-hidden="true"></canvas>
      </div>
    </div>
  </div>
</div>
<script src="/static/portal/host-metrics.js?v=5"></script>
"""


def _safe_link_status() -> Optional[Dict[str, Any]]:
    """Link tiles must never break the portal: only read an already-loaded radio runtime, never raise."""
    try:
        system_mod = sys.modules.get("modules.system")
        if system_mod is None:
            return None
        from modules.link_status import collect_link_status

        snap = collect_link_status(system_mod)
        hw = snap.get("hardware")
        mqtt = snap.get("mqtt")
        rates = snap.get("rates")
        return {
            "hardware": hw if isinstance(hw, list) else [],
            "mqtt": mqtt if isinstance(mqtt, dict) else None,
            "rates": rates if isinstance(rates, dict) else {},
        }
    except Exception:
        return None


LIVE_VIEWS = ("stats", "bbs", "nodedb")


def collect_runtime_stats(
    *, view: str = "stats", viewer_authenticated: bool = False
) -> Dict[str, Any]:
    """Runtime fragments for one public dashboard view (stats | bbs | nodedb).

    Only the active view loads its heavy lists (BBS messages / NodeDB rows).
    Without ``viewer_authenticated`` NodeDB coordinates are rounded for the public.
    """
    import modules.settings as st

    if view not in LIVE_VIEWS:
        view = "stats"

    out: Dict[str, Any] = {
        "motd": getattr(st, "MOTD", "—"),
        "bbs_enabled": getattr(st, "bbs_enabled", False),
        "bbs_public_count": 0,
        "bbs_public_messages": [],
        "bbs_dm_count": 0,
        "bbs_dm_queue": [],
        "bbs_group_dm": [],
        "bbs_group_dm_count": 0,
        "mesh_leaderboard": {},
        "node_summary": [],
        "node_tables": [],
        "mesh_nodes_total": 0,
        "interfaces_active": 0,
        "link_status": None,
    }
    out["link_status"] = _safe_link_status()

    if view in ("stats", "bbs"):
        try:
            public = _load_bbs_public_messages()
            out["bbs_public_count"] = len(public)
            if view == "bbs":
                out["bbs_public_messages"] = public
            dm_queue = _load_bbs_dm_queue()
            out["bbs_dm_count"] = len(dm_queue)
            if view == "bbs":
                out["bbs_dm_queue"] = dm_queue
            try:
                from modules import bbs_group_dm as gdm

                groups = [g for g in gdm.list_public_group_dms() if _flag_is_public(g)]
                out["bbs_group_dm_count"] = len(groups)
                if view == "bbs":
                    out["bbs_group_dm"] = groups
            except Exception:
                pass
        except Exception:
            public = _load_bbs_public_messages()
            out["bbs_public_count"] = len(public)
            if view == "bbs":
                out["bbs_public_messages"] = public
            dm_queue = _load_bbs_dm_queue()
            out["bbs_dm_count"] = len(dm_queue)
            if view == "bbs":
                out["bbs_dm_queue"] = dm_queue

    if view == "stats":
        out["mesh_leaderboard"] = _load_mesh_leaderboard()

    if view in ("stats", "nodedb"):
        try:
            from modules import admin_web_ops as ops

            ifaces = ops.iter_radio_interfaces()
            out["interfaces_active"] = len(ifaces)
            total = 0
            for i in ifaces:
                err, rows = ops.list_node_rows(i)
                if view == "nodedb":
                    rows = ops.public_node_rows(
                        rows or [], viewer_authenticated=viewer_authenticated
                    )
                    out["node_tables"].append({"iface": i, "error": err, "rows": rows})
                if err:
                    if view == "nodedb":
                        out["node_summary"].append(f"IF{i}: {err}")
                    continue
                total += len(rows)
                if view == "nodedb":
                    local = next((r for r in rows if r.get("is_self")), None)
                    if local:
                        out["node_summary"].append(
                            f"IF{i}: {local['shortName']} ({local['node_id']}) — {len(rows)} Knoten"
                        )
                    else:
                        out["node_summary"].append(f"IF{i}: {len(rows)} Knoten in NodeDB")
            out["mesh_nodes_total"] = total
        except Exception as e:
            if view == "nodedb":
                out["node_summary"].append(f"NodeDB: {e!s}")

    return out


def _want_ack_on_dm_enabled() -> bool:
    try:
        from modules import settings as st

        return bool(getattr(st, "wantAckOnDm", True))
    except Exception:
        return True


def _empty_dashboard_log() -> Dict[str, Any]:
    return {
        "total_messages": 0,
        "command_counts": {},
        "unique_users": [],
        "command_timestamps": [],
        "recent_messages": [],
        "hourly_activity": {},
        "bbs_dm_delivered": [],
        "bbs_dm_queued": [],
        "node_rx_counts_by_id": {},
        "node_rx_counts_24h_by_id": {},
    }


def collect_dashboard(
    log_dir: str, view: str = "stats", *, viewer_authenticated: bool = False
) -> Dict[str, Any]:
    """Collect data for one public dashboard view (default: Statistik)."""
    if view not in LIVE_VIEWS:
        view = "stats"
    try:
        # Use the cached channel list; forcing a rebuild here would do live radio
        # I/O on every page load and compete with the packet handler. Channel
        # config changes already force a refresh (admin save / reconnect).
        from modules.system import build_channel_cache

        build_channel_cache()
    except Exception:
        pass
    base = log_dir if os.path.isabs(log_dir) else path_in_repo(log_dir)
    log_path = os.path.join(base, "meshbot.log")
    if not os.path.isfile(log_path):
        log_path = path_in_repo("logs/meshbot.log")

    want_ack_dm = False
    dm_delivery_24h = None
    if view == "stats":
        want_ack_dm = _want_ack_on_dm_enabled()
        if want_ack_dm:
            try:
                from modules.dm_delivery_stats import parse_dm_delivery_stats_24h

                dm_delivery_24h = parse_dm_delivery_stats_24h(log_dir)
            except Exception:
                dm_delivery_24h = {
                    "confirmed": 0,
                    "failed_pki": 0,
                    "failed_other": 0,
                    "hours": 24,
                    "lines_scanned": 0,
                    "top_problem_nodes": [],
                }

    if view == "nodedb":
        log_data: Dict[str, Any] = _empty_dashboard_log()
    else:
        log_data = parse_meshbot_log(log_path)

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "repo": repo_root(),
        "log_path": log_path,
        "log_dir": os.path.dirname(os.path.realpath(log_path)),
        "log": log_data,
        "runtime": collect_runtime_stats(
            view=view, viewer_authenticated=viewer_authenticated
        ),
        "want_ack_on_dm": want_ack_dm,
        "dm_delivery_24h": dm_delivery_24h,
        "view": view,
    }


def _metric_card(title: str, value: str, sub: str = "", accent: str = "", *, key: str = "") -> str:
    val_cls = f" metric-value {accent}" if accent else "metric-value"
    sub_text = html_escape(sub) if sub else "&nbsp;"
    key_attr = f' data-kpi="{html_escape(key)}"' if key else ""
    logo = _kpi_logo_html(key)
    logo_cls = " metric-card--logo" if logo else ""
    return f"""
    <div class="metric-card{logo_cls} h-100"{key_attr}>
      {logo}
      <div class="metric-label">{html_escape(title)}</div>
      <div class="{val_cls.strip()}">{html_escape(value)}</div>
      <div class="metric-label metric-sub">{sub_text}</div>
    </div>"""


_LINK_DOT_CLASS = {
    "ok": "status-up status-dot--pulse",
    "warn": "status-maintenance",
    "down": "status-down status-dot--pulse",
}


_KPI_LOGOS: Dict[str, Tuple[str, str]] = {
    "hardware": ("lora", "2"),
    "mqtt": ("mqtt", "1"),
    "users": ("users", "1"),
    "nodes": ("mesh", "1"),
    "bbs_dm": ("crypted", "1"),
    "messages": ("messages", "1"),
    "commands": ("commands", "1"),
    "bbs_public": ("bbs-public", "1"),
}


def _kpi_logo_html(kind: str) -> str:
    """Decorative tile icon (light + dark variant, switched via CSS) for KPI tiles."""
    entry = _KPI_LOGOS.get(kind)
    if not entry:
        return ""
    name, ver = entry
    base = f"/static/portal/{name}-logo"
    return (
        f'<span class="metric-logo metric-logo--{name}" aria-hidden="true">'
        f'<img class="metric-logo-img metric-logo-img--light" src="{base}.png?v={ver}" alt="" decoding="async">'
        f'<img class="metric-logo-img metric-logo-img--dark" src="{base}-dark.png?v={ver}" alt="" decoding="async">'
        "</span>"
    )


def _fmt_int_de(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def _sparkline_path(points: List[Tuple[float, float]]) -> str:
    """Smooth (Catmull-Rom -> cubic Bezier) SVG path through the points."""
    d = f"M{points[0][0]:.2f},{points[0][1]:.2f}"
    last = len(points) - 1
    for i in range(last):
        p0 = points[i - 1] if i > 0 else points[i]
        p1, p2 = points[i], points[i + 1]
        p3 = points[i + 2] if i + 2 <= last else p2
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d += f" C{c1[0]:.2f},{c1[1]:.2f} {c2[0]:.2f},{c2[1]:.2f} {p2[0]:.2f},{p2[1]:.2f}"
    return d


def _series_points(series: Any, *, width: float, height: float, peak: int) -> List[Tuple[float, float]]:
    vals = [max(0, int(v)) for v in series] if isinstance(series, (list, tuple)) else []
    if len(vals) < 2:
        return []
    step = width / (len(vals) - 1)
    return [(i * step, height - 2 - (v / peak) * (height - 8)) for i, v in enumerate(vals)]


def _sparkline_bg_svg(rate: Any, kind: str) -> str:
    """Soft background sparklines (absolutely positioned; text stays on top).

    LoRa: In + Out. MQTT: In only (Out hidden — bot has no broker TX counter).
    """
    if not isinstance(rate, dict):
        return ""
    show_out = kind != "mqtt"
    in_block = rate.get("in") if isinstance(rate.get("in"), dict) else {}
    out_block = rate.get("out") if isinstance(rate.get("out"), dict) else {}
    series_in = in_block.get("series")
    series_out = out_block.get("series") if show_out else None
    vals_in = [max(0, int(v)) for v in series_in] if isinstance(series_in, (list, tuple)) else []
    vals_out = [max(0, int(v)) for v in series_out] if isinstance(series_out, (list, tuple)) else []
    if len(vals_in) < 2 and len(vals_out) < 2:
        return ""
    n = max(len(vals_in), len(vals_out), 2)
    if len(vals_in) < n:
        vals_in = (vals_in + [0] * n)[:n]
    if show_out and len(vals_out) < n:
        vals_out = (vals_out + [0] * n)[:n]
    width, height = 120, 40
    peak_vals = vals_in + (vals_out if show_out else []) + [1]
    peak = max(peak_vals)
    pts_in = _series_points(vals_in, width=width, height=height, peak=peak)
    pts_out = (
        _series_points(vals_out, width=width, height=height, peak=peak) if show_out else []
    )
    if len(pts_in) < 2 and len(pts_out) < 2:
        return ""
    grad = f"spark-grad-{html_escape(kind)}"
    label = "In Pakete" if not show_out else "In/Out Pakete"
    parts = [
        f'<svg class="metric-spark-bg" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
        f'role="img" aria-label="{label}"><title>{label}</title>',
        f'<defs><linearGradient id="{grad}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="currentColor" stop-opacity="0.34"/>'
        '<stop offset="1" stop-color="currentColor" stop-opacity="0.05"/></linearGradient></defs>',
    ]
    if len(pts_in) >= 2:
        line_in = _sparkline_path(pts_in)
        parts.append(
            f'<path class="spark-area spark-area--in" d="{line_in} L{width},{height} L0,{height} Z" '
            f'fill="url(#{grad})"/>'
        )
        parts.append(f'<path class="spark-line spark-line--in" d="{line_in}"/>')
    if show_out and len(pts_out) >= 2:
        line_out = _sparkline_path(pts_out)
        parts.append(f'<path class="spark-line spark-line--out" d="{line_out}"/>')
    parts.append("</svg>")
    return "".join(parts)


def _rate_line_html(rate: Any, *, kind: str = "") -> str:
    """Subtitle: Pakete/h (— while rate['building']). MQTT shows In only."""
    if rate.get("building"):
        return '<span class="metric-rate-text"><strong>—</strong> Pakete/h · Verlauf wird aufgebaut …</span>'
    in_block = rate.get("in") if isinstance(rate.get("in"), dict) else {}
    in_ph = _fmt_int_de(in_block.get("per_hour") or 0)
    if kind == "mqtt":
        return (
            f'<span class="metric-rate-text">'
            f'In ≈ <strong>{in_ph}</strong> Pakete/h'
            f"</span>"
        )
    out_block = rate.get("out") if isinstance(rate.get("out"), dict) else {}
    out_ph = _fmt_int_de(out_block.get("per_hour") or 0)
    return (
        f'<span class="metric-rate-text">'
        f'In ≈ <strong>{in_ph}</strong> · Out ≈ <strong>{out_ph}</strong> Pakete/h'
        f"</span>"
    )


def _status_card(
    title: str,
    value: str,
    sub: Any = "",
    state: str = "unknown",
    *,
    kind: str = "",
    rate: Optional[Dict[str, Any]] = None,
) -> str:
    """KPI tile with a status dot (state: ok | warn | down | unknown); ``sub`` may hold several lines.

    ``rate`` (link_status.packet_rate_series entry) appends an In/Out "Pakete/h" subtitle and draws
    dual sparklines as tile background; the tile keeps its size (no extra row).
    """
    dot_cls = _LINK_DOT_CLASS.get(state, "")
    sub_lines = [sub] if isinstance(sub, str) else list(sub)
    lines = [html_escape(x) for x in sub_lines if x]
    spark = ""
    if isinstance(rate, dict):
        try:
            rate_html = _rate_line_html(rate, kind=kind or "")
            if not rate.get("building"):
                spark = _sparkline_bg_svg(rate, kind or "tile")
            lines.append(rate_html)
        except Exception:
            spark = ""
    sub_text = "<br>".join(lines) or "&nbsp;"
    kind_attr = f' data-status-kind="{html_escape(kind)}" data-kpi="{html_escape(kind)}"' if kind else ""
    logo = _kpi_logo_html(kind)
    logo_cls = " metric-card--logo" if logo else ""
    spark_cls = " metric-card--spark" if spark else ""
    return f"""
    <div class="metric-card metric-card--status{logo_cls}{spark_cls} h-100" data-link-state="{html_escape(state)}"{kind_attr}>
      {spark}{logo}
      <div class="metric-label">{html_escape(title)}</div>
      <div class="metric-value metric-value--status">
        <span class="status-dot {dot_cls}" aria-hidden="true"></span>
        <span class="metric-status-text">{html_escape(value)}</span>
      </div>
      <div class="metric-label metric-sub">{sub_text}</div>
    </div>"""


def _link_rate(link: Optional[Dict[str, Any]], kind: str) -> Optional[Dict[str, Any]]:
    rates = (link or {}).get("rates")
    rate = rates.get(kind) if isinstance(rates, dict) else None
    return rate if isinstance(rate, dict) else None


def _hardware_status_card(link: Optional[Dict[str, Any]]) -> str:
    """LoRa Transceiver tile from link_status.collect_link_status()['hardware'].

    No connection type in the subtitle; connected tiles show the LoRa packet rate instead.
    """
    title = "LoRa Transceiver"
    hw = (link or {}).get("hardware")
    if not isinstance(hw, list) or not hw:
        return _status_card(title, "—", "", "unknown", kind="hardware")
    if any(h.get("connected") for h in hw):
        tx_off = any(h.get("connected") and h.get("tx_enabled") is False for h in hw)
        if tx_off:
            value = "TX aus"
        else:
            mqtt = (link or {}).get("mqtt")
            hf_only = isinstance(mqtt, dict) and mqtt.get("node_enabled") is False
            if not hf_only:
                hf_only = any(h.get("connected") and h.get("mqtt_enabled") is False for h in hw)
            value = "Verbunden HF-Only" if hf_only else "Verbunden"
        return _status_card(title, value, "", "ok", kind="hardware", rate=_link_rate(link, "lora"))
    first = hw[0]
    state = "warn" if first.get("state") == "warn" else "down"
    return _status_card(title, "Getrennt", str(first.get("detail") or ""), state, kind="hardware")


def _mqtt_status_card(link: Optional[Dict[str, Any]]) -> str:
    """MQTT tile from link_status.collect_link_status()['mqtt']: status plus packets/h only."""
    title = "MQTT-Status"
    mqtt = (link or {}).get("mqtt")
    if not isinstance(mqtt, dict):
        return _status_card(title, "—", "", "unknown", kind="mqtt")
    if mqtt.get("node_enabled") is False:
        return _status_card(title, "Deaktiviert", "", "unknown", kind="mqtt")
    state = str(mqtt.get("state") or "unknown")
    text = str(mqtt.get("text") or "")
    if state == "ok":
        return _status_card(title, "Verbunden", "", state, kind="mqtt", rate=_link_rate(link, "mqtt"))
    if state == "warn":
        return _status_card(title, "Keine Daten", text, state, kind="mqtt", rate=_link_rate(link, "mqtt"))
    value = "Getrennt" if state == "down" else "Unbekannt"
    return _status_card(title, value, text, state, kind="mqtt")


def _safe_status_card(builder: Any, link: Any, title: str, kind: str) -> str:
    try:
        return builder(link if isinstance(link, dict) else None)
    except Exception:
        return _status_card(title, "—", "", "unknown", kind=kind)


def _list_items(items: List[str], empty: str = "Keine Einträge") -> str:
    if not items:
        return f'<li class="text-muted">{html_escape(empty)}</li>'
    return "".join(f"<li>{html_escape(str(x))}</li>" for x in items)


def _render_public_nodedb(node_tables: List[Dict[str, Any]], *, with_script: bool = True) -> str:
    if not node_tables:
        return '<p class="text-muted mb-0">Keine Meshtastic-Schnittstelle verbunden.</p>'

    from modules.admin_web_ops import (
        nodedb_row_attrs,
        nodedb_search_toolbar_html,
        nodedb_sortable_th,
    )

    parts: List[str] = []
    for block in node_tables:
        iface = block.get("iface", "?")
        err = block.get("error")
        if err:
            parts.append(
                f'<p class="alert alert-info py-2 mb-3">'
                f"Interface {iface}: {html_escape(err)}</p>"
            )
            continue
        rows = block.get("rows") or []
        if not rows:
            parts.append(
                f'<p class="text-muted mb-3">Interface {iface}: Keine Knoten in der NodeDB.</p>'
            )
            continue

        trs = []
        for r in rows:
            local = (
                ' <span class="badge bg-success ms-1">lokal</span>'
                if r.get("is_self")
                else ""
            )
            trs.append(
                f"<tr{nodedb_row_attrs(r)}>"
                f'<td class="cell-node-id" data-label="Node ID">'
                f'<span class="cell-value"><code>{r["node_id"]}</code></span></td>'
                f'<td class="cell-short" data-label="Kurzname">'
                f'<span class="cell-value">{r["shortName"]}{local}</span></td>'
                f'<td class="cell-name" data-label="Name">'
                f'<span class="cell-value">{r["longName"]}</span></td>'
                f'<td class="cell-location" data-label="Standort">'
                f'<span class="cell-value">{r.get("location_html", "—")}</span></td>'
                f'<td class="cell-bw" data-label="Blitzwatch">'
                f'<span class="cell-value">{r.get("blitzwatch_html", "—")}</span></td>'
                f'<td class="cell-heard text-nowrap" data-label="Zuletzt gehört">'
                f'<span class="cell-value">{html_escape(str(r.get("lastHeard", "—")))}</span></td>'
                "</tr>"
            )
        trs.append(
            '<tr class="nodedb-search-empty" hidden>'
            '<td colspan="6" class="text-muted small">Keine Treffer für die Suche.</td></tr>'
        )
        head = (
            "<tr>"
            + nodedb_sortable_th("Node ID", "id", sort_type="text")
            + nodedb_sortable_th("Kurzname", "short", sort_type="text")
            + nodedb_sortable_th("Name", "long", sort_type="text")
            + nodedb_sortable_th("Standort", "loc", sort_type="text")
            + nodedb_sortable_th("Blitzwatch", "bw", sort_type="num")
            + nodedb_sortable_th("Zuletzt gehört", "heard", sort_type="num")
            + "</tr>"
        )
        parts.append(
            f"""
<h3 class="h6 section-title mb-2">
  <i class="bi bi-reception-4 text-success me-1"></i>Interface {iface}
  <span class="text-muted fw-normal nodedb-iface-count">({len(rows)} Knoten)</span>
</h3>
<div class="table-scroll dash-nodedb-scroll mb-3">
  <table class="nodes-table table table-sm table-hover mb-0" data-nodedb-table="public-{html_escape(str(iface))}">
    <thead>{head}</thead>
    <tbody>{"".join(trs)}</tbody>
  </table>
</div>"""
        )
    scripts = ""
    if with_script:
        scripts = (
            '<script src="/static/portal/nodedb-search.js"></script>'
            '<script src="/static/portal/nodedb-sort.js"></script>'
        )
    return (
        '<div class="nodedb-search-block">'
        + nodedb_search_toolbar_html()
        + '<div class="nodedb-search-scope">'
        + "".join(parts)
        + "</div></div>"
        + scripts
    )


def _public_message_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows a visitor without login may see: no DMs, only publicly allowed channels."""
    allowed = set(_public_channel_allowlist())
    return [
        e
        for e in entries
        if e.get("kind") == "channel" and e.get("channel") in allowed
    ]


def _message_list_items(
    entries: List[Dict[str, Any]],
    empty: str = "Keine Nachrichten",
    *,
    include_dm: bool = False,
) -> str:
    """Newest 12 messages. DM rows (who wrote to the bot, and when) only with ``include_dm``."""
    if not include_dm:
        entries = _public_message_entries(entries)
    if not entries:
        return f'<li class="text-muted">{html_escape(empty)}</li>'
    ordered = sorted(entries, key=lambda e: e.get("time") or "")
    return "".join(
        f"<li>{_format_message_line_html(e)}</li>" for e in reversed(ordered[-12:])
    )


def _kpi_cards(log: Dict[str, Any], rt: Dict[str, Any], cmd: Any) -> List[Any]:
    """KPI tiles as (key, html); shared by the page render and the live-refresh endpoint."""
    link = rt.get("link_status")
    return [
        ("messages", _metric_card("Nachrichten", str(log["total_messages"]), "letzte 24h", key="messages")),
        (
            "commands",
            _metric_card(
                "Befehle",
                str(len(cmd)),
                f"{sum(cmd.values())} Aufrufe (24h)",
                "text-success",
                key="commands",
            ),
        ),
        ("users", _metric_card("Nutzer", str(len(log["unique_users"])), "letzte 24h", "text-info", key="users")),
        (
            "bbs_public",
            _metric_card(
                "BBS öffentlich",
                str(rt["bbs_public_count"]),
                "live" if rt["bbs_enabled"] else "deaktiviert",
                key="bbs_public",
            ),
        ),
        ("bbs_dm", _metric_card("BBS DMs", str(rt["bbs_dm_count"]), key="bbs_dm")),
        (
            "nodes",
            _metric_card(
                "Mesh-Knoten",
                str(rt["mesh_nodes_total"]),
                "",
                "text-success",
                key="nodes",
            ),
        ),
        ("hardware", _safe_status_card(_hardware_status_card, link, "LoRa Transceiver", "hardware")),
        ("mqtt", _safe_status_card(_mqtt_status_card, link, "MQTT-Status", "mqtt")),
    ]


def _section_html(icon: str, title: str, body: str, *, intro: str = "", badge: Optional[int] = None) -> str:
    badge_html = (
        f'<span class="badge text-bg-secondary ms-2 fw-normal">{badge}</span>' if badge is not None else ""
    )
    return (
        f'<h2 class="section-title h5"><i class="bi bi-{icon} me-2 text-success"></i>{title}{badge_html}</h2>'
        f"{intro}{body}"
    )


def _chart_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    log = data["log"]
    raw_cmd = log.get("command_counts") or {}
    cmd: Counter = raw_cmd if isinstance(raw_cmd, Counter) else Counter(raw_cmd)
    top_cmds = cmd.most_common(12)
    hourly_in = log.get("hourly_msg_in") or {}
    hourly_out = log.get("hourly_msg_out") or {}
    if not hourly_in and not hourly_out:
        # Legacy fallback: combined hourly_activity treated as Empfangen.
        hourly_in = log.get("hourly_activity") or {}
    try:
        from modules.local_util import sample_local_util, util_series

        sample_local_util()
        util = util_series()
    except Exception:
        util = {"has_samples": False}
    try:
        from modules.link_status import sample_lora_tx_from_system

        sample_lora_tx_from_system()
    except Exception:
        pass
    if util.get("has_samples"):
        (
            activity_labels,
            activity_in,
            activity_out,
            activity_chutil,
            activity_airtx,
        ) = _activity_chart_with_util(
            hourly_in,
            hourly_out,
            util.get("keys") or [],
            util.get("chutil") or [],
            util.get("airtx") or [],
        )
    else:
        (
            activity_labels,
            activity_in,
            activity_out,
            activity_chutil,
            activity_airtx,
        ) = _activity_chart_series(hourly_in, hourly_out)
    dm_stats_chart = data.get("dm_delivery_24h") or {}
    dm_delivery_values = [
        int(dm_stats_chart.get("confirmed", 0) or 0),
        int(dm_stats_chart.get("failed_pki", 0) or 0),
        int(dm_stats_chart.get("failed_other", 0) or 0),
    ]
    return {
        "cmdLabels": [c[0] for c in top_cmds],
        "cmdValues": [c[1] for c in top_cmds],
        "activityLabels": activity_labels,
        "activityInValues": activity_in,
        "activityOutValues": activity_out,
        "activityChUtilValues": activity_chutil,
        "activityAirTxValues": activity_airtx,
        "dmDeliveryLabels": ["Bestätigt", "PKI-Fehler", "Sonst. Fehler"],
        "dmDeliveryValues": dm_delivery_values if data.get("want_ack_on_dm") else [],
    }


def _stats_sections(
    data: Dict[str, Any],
    *,
    messages_channel: Optional[int] = None,
    viewer_authenticated: bool = False,
) -> Dict[str, str]:
    """Inner HTML of every live-refreshed card on the Statistik view.

    Rows about DMs to the bot are part of the lists only for a logged-in viewer.
    """
    log = data["log"]
    rt = data["runtime"]
    charts = _chart_payload(data)
    activity_labels = charts["activityLabels"]
    activity_chart_body = (
        '<div class="chart-canvas-wrap chart-canvas-wrap--wide"><canvas id="activityChart"></canvas></div>'
        if activity_labels
        else '<p class="text-muted small mb-0">Noch keine Nachrichten im Log.</p>'
    )
    cmd_chart_body = (
        '<div class="chart-canvas-wrap"><canvas id="cmdChart"></canvas></div>'
        if charts["cmdLabels"]
        else '<p class="text-muted small mb-0">Noch keine Befehle im Log.</p>'
    )
    if messages_channel is not None:
        msg_ch = _parse_dashboard_channel(messages_channel)
    else:
        msg_ch = _public_default_channel()
    channel_choices = _dashboard_channel_choices(msg_ch)
    channel_select = _render_messages_channel_select(msg_ch, channel_choices)
    toplist_html = _render_toplist_html(log, channel=msg_ch, log_dir=data.get("log_dir"))
    leaderboard_html = _render_mesh_leaderboard_html(rt.get("mesh_leaderboard") or {}, log=log)
    want_ack_dm = bool(data.get("want_ack_on_dm"))
    dm_stats = data.get("dm_delivery_24h")
    from modules.dm_delivery_stats import render_dm_delivery_stats_html

    if want_ack_dm and dm_stats is not None:
        dm_delivery_body = render_dm_delivery_stats_html(dm_stats, compact=True)
    elif want_ack_dm:
        dm_delivery_body = (
            '<p class="text-muted small mb-0">Keine DM-Zustell-Daten im Log-Ausschnitt.</p>'
        )
    else:
        dm_delivery_body = (
            '<p class="text-muted small mb-0">'
            "DM-Zustellüberwachung ist aus "
            "(<code>wantAckOnDm = False</code> in der Config)."
            "</p>"
        )
    motd_text = html_escape(str(rt.get("motd", "—"))[:500])
    messages_title = (
        '<span class="dash-messages-title">'
        '<i class="bi bi-chat-left-text me-2 text-success"></i>Messages'
        f"</span>{channel_select}"
    )
    return {
        "motd": _section_html("chat-quote", "Message of the Day", f'<p class="motd-box mb-0">{motd_text}</p>'),
        "activity": _section_html(
            "activity",
            "Aktivität über die Zeit (24h)",
            activity_chart_body,
        ),
        "cmd_chart": _section_html(
            "bar-chart",
            "Top-Befehle (24h)",
            f'<div class="dash-card-body">{cmd_chart_body}</div>',
        ),
        "dm_delivery": _section_html(
            "envelope-check",
            "DM-Zustellung (24h)",
            f'<div class="dash-card-body">{dm_delivery_body}</div>',
        ),
        "messages": (
            f'<h2 class="section-title h5 dash-messages-heading">{messages_title}</h2>'
            f"{toplist_html}"
        ),
        "leaderboard": _section_html("award", "Leaderboard (24h)", leaderboard_html),
        "recent_cmds": _section_html(
            "clock-history",
            "Letzte Befehle",
            f'<ul class="dash-list dash-list--mono dash-scroll mb-0">'
            f'{_command_list_items(log["command_timestamps"], include_dm=viewer_authenticated)}</ul>',
        ),
        "recent_msgs": _section_html(
            "chat-dots",
            "Letzte Nachrichten",
            '<ul class="dash-list dash-scroll mb-0">'
            + _message_list_items(
                log.get("recent_messages") or [], include_dm=viewer_authenticated
            )
            + "</ul>",
        ),
    }


def _bbs_dm_public_badge_count(
    queue: List[Any], delivered: List[Dict[str, Any]]
) -> int:
    """Count visible public BBS-DM rows from the pickle queue (Admin parity)."""
    del delivered
    try:
        from modules.bbstools import is_placeholder_dm
    except Exception:
        is_placeholder_dm = lambda _row, _idx=-1: False  # noqa: E731
    n = 0
    for row in queue:
        try:
            if is_placeholder_dm(row, -1):
                continue
            n += 1
        except Exception:
            continue
    return n


def _render_bbs_group_dm_public_html(groups: List[Any], *, enabled: bool) -> str:
    if not enabled:
        return '<p class="text-muted small mb-0">Mesh-BBS ist deaktiviert.</p>'
    if not groups:
        return '<p class="text-muted small mb-0">Keine öffentlichen Group-DMs.</p>'
    try:
        from modules import bbs_group_dm as gdm
        from modules.bbstools import bbs_party_display_label
    except Exception:
        return '<p class="text-muted small mb-0">Group-DMs nicht verfügbar.</p>'
    items: List[str] = []
    for g in groups[:25]:
        if not isinstance(g, dict):
            continue
        body = html_escape(str(g.get("body") or "")[:160])
        agg = html_escape(gdm.parent_aggregate_label(g))
        created = html_escape(gdm.format_status_changed_display(g.get("created_at")))
        rec_bits = []
        for r in g.get("recipients") or []:
            name = html_escape(bbs_party_display_label(r.get("to")))
            st = html_escape(
                gdm.recipient_status_label(str(r.get("state") or ""), r if isinstance(r, dict) else None)
            )
            rec_bits.append(f"<li><span class=\"dash-dm-v\">{name}</span> · {st}</li>")
        rec_html = (
            f'<ul class="dash-list dash-list--compact mb-0">{"".join(rec_bits)}</ul>'
            if rec_bits
            else ""
        )
        items.append(
            f'<li class="dash-dm-item dash-dm-item--waiting">'
            f'<div class="dash-dm-body">'
            f'<div class="dash-dm-row"><span class="dash-dm-k">Text</span>'
            f'<span class="dash-dm-v">{body}</span></div>'
            f'<div class="dash-dm-row"><span class="dash-dm-k">Status</span>'
            f'<span class="dash-dm-v">{agg}</span></div>'
            f"{rec_html}"
            f"</div>"
            f'<div class="dash-dm-aside">'
            f'<div class="dash-dm-time"><span class="dash-dm-time-k">Eingereicht</span>'
            f'<span class="dash-dm-time-v">{created}</span></div>'
            f"</div></li>"
        )
    return (
        '<ul class="dash-list dash-list--dm dash-scroll dash-scroll--dm mb-0">'
        + "".join(items)
        + "</ul>"
    )


def _log_render_failure(what: str) -> None:
    """Detail of a failed public dashboard block goes to the log, not to the page."""
    try:
        from modules.log import logger

        logger.exception("System: Public dashboard block failed (%s)", what)
    except Exception:
        pass


def _bbs_sections(data: Dict[str, Any]) -> Dict[str, str]:
    log = data["log"]
    rt = data["runtime"]
    bbs_public = rt.get("bbs_public_messages") or []
    bbs_dm_queue = rt.get("bbs_dm_queue") or []
    bbs_dm_delivered = log.get("bbs_dm_delivered") or []
    bbs_group = rt.get("bbs_group_dm") or []
    try:
        bbs_dm_html = _render_bbs_dm_queue_html(
            bbs_dm_queue,
            bbs_dm_delivered,
            log.get("bbs_dm_queued") or [],
            enabled=bool(rt.get("bbs_enabled")),
        )
    except Exception:
        # Isolate BBS-DM render failures (e.g. unexpected queue shape) so the
        # rest of the public dashboard (NodeDB / Blitzwatch / charts) still loads.
        _log_render_failure("BBS-DM")
        bbs_dm_html = (
            '<p class="alert alert-warning mb-0">BBS-DMs konnten nicht geladen werden.</p>'
        )
    try:
        bbs_group_html = _render_bbs_group_dm_public_html(
            bbs_group, enabled=bool(rt.get("bbs_enabled"))
        )
    except Exception:
        _log_render_failure("Group-DM")
        bbs_group_html = (
            '<p class="alert alert-warning mb-0">Group-DMs konnten nicht geladen werden.</p>'
        )
    dm_badge = _bbs_dm_public_badge_count(bbs_dm_queue, bbs_dm_delivered)
    return {
        "bbs_public": _section_html(
            "inboxes",
            "BBS öffentlich",
            _render_bbs_public_html(bbs_public, enabled=bool(rt.get("bbs_enabled"))),
            intro='<p class="small text-muted mb-2">Absender, Zeit, Betreff und Text · neueste zuerst</p>',
            badge=len(bbs_public),
        ),
        "bbs_dm": _section_html(
            "envelope-paper", "BBS-DM Warteschlange", bbs_dm_html, badge=dm_badge
        ),
        "bbs_group_dm": _section_html(
            "people",
            "Group-DM",
            bbs_group_html,
            badge=len(bbs_group),
        ),
    }


def _nodedb_sections(data: Dict[str, Any]) -> Dict[str, str]:
    return {
        "nodedb": _section_html(
            "diagram-3",
            "NodeDB",
            _render_public_nodedb(data["runtime"].get("node_tables") or [], with_script=False),
        )
    }


def _live_sections(
    data: Dict[str, Any],
    view: str,
    *,
    messages_channel: Optional[int] = None,
    viewer_authenticated: bool = False,
) -> Dict[str, str]:
    if view == "stats":
        return _stats_sections(
            data,
            messages_channel=messages_channel,
            viewer_authenticated=viewer_authenticated,
        )
    builder = {"bbs": _bbs_sections, "nodedb": _nodedb_sections}[view]
    return builder(data)


_LIVE_TTL_SEC = 5.0
_live_cache: Dict[Any, Dict[str, Any]] = {}
_live_cache_lock = threading.Lock()
# Seiten und Live-Daten werden nacheinander aufgebaut: gleichzeitige Aufrufe nach
# Ablauf des Caches warten auf das eine Ergebnis, statt alle selbst zu rechnen.
_build_lock = threading.RLock()
_page_cache: Dict[Any, Dict[str, Any]] = {}


def reset_caches_for_tests() -> None:
    with _live_cache_lock:
        _live_cache.clear()
        _page_cache.clear()
    with _toplist_lock:
        _toplist_cache.clear()
    with _log_parse_lock:
        _log_parse_cache.clear()
    try:
        from modules.dm_delivery_stats import reset_cache_for_tests

        reset_cache_for_tests()
    except Exception:
        pass


def render_public_dashboard(
    log_dir: str, view: str = "stats", *, viewer_authenticated: bool = False
) -> str:
    """Body of ``/``, ``/bbs`` or ``/nodedb`` from the same short cache as the live data.

    The pages need no login, so every request would otherwise collect and render anew.
    """
    if view not in LIVE_VIEWS:
        view = "stats"
    viewer_authenticated = bool(viewer_authenticated)
    key = (log_dir, view, viewer_authenticated)

    def _hit() -> Optional[str]:
        with _live_cache_lock:
            hit = _page_cache.get(key)
            if hit is not None and (time.time() - hit["ts"]) < _LIVE_TTL_SEC:
                return hit["html"]
        return None

    cached = _hit()
    if cached is not None:
        return cached
    with _build_lock:
        cached = _hit()
        if cached is not None:
            return cached
        data = collect_dashboard(log_dir, view=view, viewer_authenticated=viewer_authenticated)
        html = render_dashboard_page(data, view=view, viewer_authenticated=viewer_authenticated)
        with _live_cache_lock:
            _page_cache[key] = {"ts": time.time(), "html": html}
        return html


def collect_live_payload(
    log_dir: str,
    view: str = "stats",
    *,
    messages_channel: Optional[int] = None,
    viewer_authenticated: bool = False,
) -> Dict[str, Any]:
    """Public JSON for live dashboard refresh of one view (rendered fragments only, no secrets).

    Results are cached for a few seconds so many open browsers do not multiply the parsing work.
    """
    if view not in LIVE_VIEWS:
        view = "stats"
    channel = None
    if view == "stats":
        channel = (
            _parse_dashboard_channel(messages_channel)
            if messages_channel is not None
            else _public_default_channel()
        )
    viewer_authenticated = bool(viewer_authenticated)
    key = (log_dir, view, channel, viewer_authenticated)

    def _hit() -> Optional[Dict[str, Any]]:
        with _live_cache_lock:
            hit = _live_cache.get(key)
            if hit is not None and (time.time() - hit["ts"]) < _LIVE_TTL_SEC:
                return hit["payload"]
        return None

    cached = _hit()
    if cached is not None:
        return cached
    with _build_lock:
        cached = _hit()
        if cached is not None:
            return cached
        now = time.time()
        data = collect_dashboard(log_dir, view=view, viewer_authenticated=viewer_authenticated)
        payload: Dict[str, Any] = {
            "ts": now,
            "view": view,
            "sections": _live_sections(
                data,
                view,
                messages_channel=channel,
                viewer_authenticated=viewer_authenticated,
            ),
        }
        if view == "stats":
            payload["tiles"] = {k: h.strip() for k, h in _kpi_cards(data["log"], data["runtime"], _command_counter(data["log"]))}
            payload["charts"] = _chart_payload(data)
            payload["messages_channel"] = channel
        with _live_cache_lock:
            _live_cache[key] = {"ts": now, "payload": payload}
        return payload


def _command_counter(log: Dict[str, Any]) -> Counter:
    raw_cmd = log.get("command_counts") or {}
    return raw_cmd if isinstance(raw_cmd, Counter) else Counter(raw_cmd)


def render_dashboard_page(
    data: Dict[str, Any], view: str = "stats", *, viewer_authenticated: bool = False
) -> str:
    """Render one public dashboard page (stats | bbs | nodedb) — no multi-panel payload.

    Default is the view for visitors without login (no rows about DMs to the bot).
    """
    if view not in LIVE_VIEWS:
        view = str(data.get("view") or "stats")
    if view not in LIVE_VIEWS:
        view = "stats"

    log = data["log"]
    log_note = ""
    if log.get("log_error"):
        # Ursache (mit Pfad) steht im Bot-Log, nicht auf der öffentlichen Seite.
        log_note = (
            '<p class="alert alert-info mb-3"><i class="bi bi-info-circle me-2"></i>'
            "Es liegen noch keine Protokolldaten vor.</p>"
        )

    hero = """
<div class="hero-section mb-4">
  <div class="row align-items-center g-3">
    <div class="col-lg-8">
      <h1 class="display-6 fw-bold mb-0">
        <i class="bi bi-broadcast text-success me-2"></i>Hessenbot
      </h1>
    </div>
  </div>
</div>
"""

    if view == "bbs":
        bbs = _bbs_sections(data)
        panel = f"""
<div class="section-card mb-4" data-live-section="bbs_public">{bbs["bbs_public"]}</div>
<div class="section-card mb-4" data-live-section="bbs_dm">{bbs["bbs_dm"]}</div>
<div class="section-card mb-4" data-live-section="bbs_group_dm">{bbs["bbs_group_dm"]}</div>
"""
        scripts = '<script src="/static/portal/dashboard-live.js?v=7"></script>'
    elif view == "nodedb":
        nodedb = _nodedb_sections(data)["nodedb"]
        panel = f'<div class="section-card mb-4" data-live-section="nodedb">{nodedb}</div>'
        scripts = """
<script src="/static/portal/nodedb-search.js"></script>
<script src="/static/portal/nodedb-sort.js"></script>
<script src="/static/portal/dashboard-live.js?v=7"></script>
"""
    else:
        rt = data["runtime"]
        chart_data_json = json.dumps(_chart_payload(data), ensure_ascii=False)
        cards = [html for _key, html in _kpi_cards(log, rt, _command_counter(log))]
        st = _stats_sections(data, viewer_authenticated=viewer_authenticated)
        panel = f"""
<div class="stat-grid" id="dash-kpi-grid">{"".join(cards)}</div>
<div class="section-card mb-4" data-live-section="motd">{st["motd"]}</div>
<div class="section-card mb-4" data-live-section="activity">{st["activity"]}</div>
<div class="row g-3 mb-4 dash-equal-cards dash-charts-pair">
  <div class="col-lg-6">
    <div class="section-card h-100" data-live-section="cmd_chart">{st["cmd_chart"]}</div>
  </div>
  <div class="col-lg-6">
    <div class="section-card h-100" data-live-section="dm_delivery">{st["dm_delivery"]}</div>
  </div>
</div>
<div class="row g-3 mb-4 dash-equal-cards">
  <div class="col-lg-6 d-flex">
    <div class="section-card flex-fill d-flex flex-column w-100" data-live-section="messages">{st["messages"]}</div>
  </div>
  <div class="col-lg-6 d-flex">
    <div class="section-card flex-fill d-flex flex-column w-100" data-live-section="leaderboard">{st["leaderboard"]}</div>
  </div>
</div>
<div class="row g-3 mb-4">
  <div class="col-lg-6">
    <div class="section-card" data-live-section="recent_cmds">{st["recent_cmds"]}</div>
  </div>
  <div class="col-lg-6">
    <div class="section-card" data-live-section="recent_msgs">{st["recent_msgs"]}</div>
  </div>
</div>
"""
        scripts = f"""
<script type="application/json" id="dash-chart-data">{chart_data_json}</script>
<script src="/static/portal/chart.umd.min.js"></script>
<script src="/static/portal/dashboard-charts.js?v=6"></script>
<script src="/static/portal/dashboard-live.js?v=7"></script>
"""

    return f"""
{hero}
{log_note}
<div class="dash-panels" id="dash-live-root" data-api="/api/public/dashboard-live" data-dash-view="{html_escape(view)}">
{panel}
</div>
{scripts}
"""

