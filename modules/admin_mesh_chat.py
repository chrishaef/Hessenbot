#!/usr/bin/env python3
"""Live mesh message feed and send helpers for the web admin."""

from __future__ import annotations

import hashlib
import html
import os
import re
import threading
import glob
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from modules.web_dashboard import (
    _NodeDirectory,
    _parse_ts_from_log_line,
    _strip_ansi,
    _strip_realm_text_prefix,
    _tail_lines,
    split_rx_via_token,
)

_RING: deque = deque(maxlen=300)
_RING_LOCK = threading.Lock()
_SEND_LOCK = threading.Lock()

# Absender-Label für Web/Admin-Kanalaussungen (kurz halten).
_WEB_SENDER_SHORT = "Hessenbot"
# Ältere optimistic/Ring-Einträge und UI-Erkennung.
_WEB_SENDER_SHORT_LEGACY = frozenset(
    {
        "Web-Admin",
        "Hessenbot Web-Admin",
        "Hessenbot (Meshhessen Web-Admin)",
    }
)

_SEND_DM_TEXT_RE = re.compile(r"Sending DM:\s*(.+?)\s+To:")
_RECV_DM_TEXT_RE = re.compile(r"(?:Received|Ignoring) DM:\s*(.+?)\s+From:")
_RECV_DM_MISSING_BANG_RE = re.compile(r"Received DM \(missing !\):\s*(.+?)\s+From:")
_PEER_HEX_SUFFIX_RE = re.compile(r"\s*\[(![0-9a-fA-F]{1,16})\]\s*$")

MESHBOT_TAIL_IN = 12000
MESHBOT_TAIL_OUT_SCAN = 30000
MESHBOT_TAIL_DM_IN = 15000
MSGLOG_TAIL_DEFAULT = 2000
MSGLOG_TAIL_DM_SCAN = 6000
FEED_LIMIT_DEFAULT = 150
FEED_LIMIT_MAX = 250
# meshbot ReceivedChannel vs messages.log for the same packet can differ by seconds
_INCOMING_CHANNEL_DEDUP_SEC = 15


def _message_key(event: Dict[str, Any]) -> str:
    raw = "|".join(
        str(event.get(k, ""))
        for k in ("time", "dir", "kind", "channel", "id", "text", "device")
    )
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def record_optimistic(event: Dict[str, Any]) -> None:
    """Append a just-sent message so the UI updates before the log line appears."""
    event = dict(event)
    event.setdefault("mid", _message_key(event))
    event.setdefault("source", "web")
    with _RING_LOCK:
        _RING.append(event)


def _parse_ts(line: str) -> Optional[datetime]:
    return _parse_ts_from_log_line(line)


def _normalize_incoming_text(text: str) -> str:
    t = re.sub(r"\s+", " ", _strip_realm_text_prefix(text).lower())
    return t


def _normalize_dm_text(text: str) -> str:
    t = _normalize_incoming_text(text)
    if t.startswith("!"):
        t = t[1:].strip()
    return t


def _normalize_party_name(name: str) -> str:
    n = re.sub(r"\s+", " ", (name or "").strip().lower())
    n = re.sub(r"\*?meshhessen\.de\*?", "", n).strip()
    n = re.sub(r"[^\w\s]", "", n, flags=re.UNICODE)
    n = re.sub(r"\s+", " ", n).strip()
    if not n:
        return ""
    return n.split()[0]


def _dm_party_key(entry: Dict[str, Any]) -> str:
    pid = entry.get("id")
    if pid not in (None, ""):
        return f"id:{pid}"
    hex_id = (entry.get("hex") or "").strip().lower()
    if hex_id:
        return hex_id
    for field in ("short", "long"):
        token = _normalize_party_name(entry.get(field) or "")
        if token:
            return f"n:{token}"
    return ""


def _peer_name_key(entry: Dict[str, Any]) -> str:
    short = (entry.get("short") or "").strip().lower()
    if short:
        return short
    long_n = (entry.get("long") or "").strip().lower()
    if "|" in long_n:
        long_n = long_n.split("|", 1)[0].strip()
    return long_n


def _incoming_time_bucket(iso_time: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_time)
        return str(int(dt.timestamp()) // _INCOMING_CHANNEL_DEDUP_SEC)
    except (TypeError, ValueError):
        return (iso_time or "")[:19]


def _incoming_channel_fingerprint(ev: Dict[str, Any]) -> Optional[str]:
    if ev.get("kind") != "channel" or ev.get("dir") != "in":
        return None
    text = _normalize_incoming_text(ev.get("text", ""))
    if not text:
        return None
    return "|".join(
        (
            _incoming_time_bucket(ev.get("time", "")),
            str(ev.get("channel", "")),
            str(ev.get("device", "")),
            _peer_name_key(ev),
            text,
        )
    )


def _incoming_dm_fingerprint(ev: Dict[str, Any]) -> Optional[str]:
    if ev.get("kind") != "dm" or ev.get("dir") != "in":
        return None
    text = _normalize_dm_text(ev.get("text", ""))
    if not text:
        return None
    party = _dm_party_key(ev)
    if not party:
        return None
    return "|".join(
        (
            "dm-in",
            _incoming_time_bucket(ev.get("time", "")),
            str(ev.get("device", "")),
            party,
            text,
        )
    )


def _outgoing_dm_fingerprints(ev: Dict[str, Any]) -> List[str]:
    if ev.get("kind") != "dm" or ev.get("dir") != "out":
        return []
    text = _normalize_dm_text(ev.get("text", ""))
    if not text:
        return []
    bucket = _incoming_time_bucket(ev.get("time", ""))
    device = str(ev.get("device", ""))
    loose = "|".join(("dm-out", bucket, device, text[:160]))
    fps = [loose]
    party = _dm_party_key(ev)
    if party:
        fps.append(f"{loose}|{party}")
    return fps


def _outgoing_channel_fingerprints(ev: Dict[str, Any]) -> List[str]:
    if ev.get("kind") != "channel" or ev.get("dir") != "out":
        return []
    text = _normalize_incoming_text(ev.get("text", ""))
    if not text:
        return []
    ch = _channel_index(ev)
    if ch is None:
        return []
    bucket = _incoming_time_bucket(ev.get("time", ""))
    device = str(ev.get("device", ""))
    return ["|".join(("ch-out", bucket, device, str(ch), text[:160]))]


def _is_legacy_web_sender_label(value: Any) -> bool:
    s = str(value or "").strip()
    return bool(s) and s in _WEB_SENDER_SHORT_LEGACY


def _is_web_admin_send(ev: Dict[str, Any]) -> bool:
    if ev.get("source") == "web":
        return True
    # Legacy channel outs stored short="Web-Admin" without source=web.
    return ev.get("kind") != "dm" and _is_legacy_web_sender_label(ev.get("short"))


def _dest_peer_fields(dest_node: int, interface: int) -> Dict[str, str]:
    """Remote-party fields for an outgoing DM (never the Web-Admin sender label)."""
    from modules import admin_web_ops as ops

    dest_s = str(int(dest_node))
    fields = {"id": dest_s, "hex": "", "short": "", "long": f"#{dest_s}"}
    err, rows = ops.list_node_rows(interface)
    if err:
        return fields
    for r in rows:
        try:
            if int(r.get("num")) != int(dest_node):
                continue
        except (TypeError, ValueError):
            continue
        short = html.unescape(str(r.get("shortName") or "")).strip()
        long_n = html.unescape(str(r.get("longName") or "")).strip()
        node_id = html.unescape(str(r.get("node_id") or "")).strip()
        fields["hex"] = node_id
        fields["short"] = short
        fields["long"] = long_n or short or f"#{dest_s}"
        return fields
    return fields


def _semantic_fingerprints(ev: Dict[str, Any]) -> List[str]:
    fps: List[str] = []
    for fn in (_incoming_channel_fingerprint, _incoming_dm_fingerprint):
        fp = fn(ev)
        if fp and fp not in fps:
            fps.append(fp)
    for fp in _outgoing_dm_fingerprints(ev):
        if fp not in fps:
            fps.append(fp)
    for fp in _outgoing_channel_fingerprints(ev):
        if fp not in fps:
            fps.append(fp)
    return fps


def _message_sort_key(entry: Dict[str, Any]) -> Tuple[str, int, str]:
    """Chronological order; at equal time show incoming before bot replies."""
    dir_rank = 0 if entry.get("dir") == "in" else 1
    return (entry.get("time", ""), dir_rank, entry.get("mid", ""))


def _line_is_meshbot_dm(plain: str) -> bool:
    return (
        "Sending DM:" in plain
        or "Received DM" in plain
        or "Ignoring DM:" in plain
    )


def _line_is_meshbot_out(plain: str) -> bool:
    return (
        "Sending DM:" in plain
        or "SendingChannel:" in plain
        or "Sending Multi-Chunk Message:" in plain
        or "Sending Multi-Chunk DM:" in plain
    )


def _channel_index(entry: Dict[str, Any]) -> Optional[int]:
    ch = entry.get("channel")
    if ch is None:
        return None
    try:
        return int(ch)
    except (TypeError, ValueError):
        return None


def _matches_channel_filter(entry: Dict[str, Any], channel: int) -> bool:
    idx = _channel_index(entry)
    return idx is not None and idx == int(channel)


def dm_peer_id(entry: Dict[str, Any]) -> str:
    """Stable key for grouping a DM thread (numeric id, hex, or name fallback)."""
    pid = entry.get("id")
    if pid not in (None, ""):
        return str(pid)
    hex_id = (entry.get("hex") or "").strip()
    if hex_id:
        return hex_id.lower()
    long_n = (entry.get("long") or "").strip().lower()
    if long_n:
        return "n:" + long_n
    short = (entry.get("short") or "").strip().lower()
    if short:
        return "n:" + short
    return ""


def _peer_from_log_label(nodes: _NodeDirectory, label: str) -> Dict[str, str]:
    """Resolve From:/To: label; prefer trailing [!hex] for stable DM thread ids."""
    label = (label or "").strip()
    if not label:
        return {"id": "", "hex": "", "short": "", "long": ""}
    m = _PEER_HEX_SUFFIX_RE.search(label)
    if m:
        hex_id = m.group(1)
        name = label[: m.start()].strip()
        peer = dict(nodes.resolve(hex_id))
        if name:
            peer["long"] = peer.get("long") or name
            try:
                nodes.register(int(hex_id[1:], 16), long_name=name)
            except ValueError:
                pass
        return peer
    return nodes.resolve(label)


def _trim_feed(merged: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """Keep the newest ``limit`` rows but never drop bot replies in that window."""
    if limit <= 0 or len(merged) <= limit:
        return merged
    tail = merged[-limit:]
    floor_time = tail[0].get("time", "")
    seen = {m.get("mid") for m in tail if m.get("mid")}
    extra = [
        m
        for m in merged
        if m.get("dir") == "out"
        and m.get("source") == "bot"
        and m.get("time", "") >= floor_time
        and m.get("mid") not in seen
    ]
    if not extra:
        return tail
    combined = sorted(tail + extra, key=_message_sort_key)
    return combined


def _bot_event(extra: Dict[str, Any]) -> Dict[str, Any]:
    ev = dict(extra)
    ev.setdefault("source", "bot")
    return ev


def _parse_meshbot_line(
    plain: str, timestamp: datetime, nodes: _NodeDirectory
) -> Optional[Dict[str, Any]]:
    from modules.web_dashboard import _parse_channel_from_log

    plain, transport = split_rx_via_token(plain)
    dev_m = re.search(r"Device:(\d+)", plain)
    device = int(dev_m.group(1)) if dev_m else 1
    channel, channel_label = _parse_channel_from_log(plain, device)
    base: Dict[str, Any] = {
        "time": timestamp.isoformat(),
        "time_short": timestamp.strftime("%H:%M:%S"),
        "device": device,
        "channel": channel,
        "channel_label": channel_label,
        "text": "",
    }
    if transport:
        base["transport"] = transport

    ns = re.search(r"NodeID:(\d+)\s+ShortName:(\S+)", plain)
    if ns:
        nodes.register(int(ns.group(1)), short=ns.group(2))

    if "Sending DM:" in plain or "Sending Multi-Chunk DM:" in plain:
        to_m = re.search(r"\sTo:\s*(.+?)$", plain)
        to_label = to_m.group(1).strip() if to_m else ""
        peer = _peer_from_log_label(nodes, to_label) if to_label else {}
        text_m = _SEND_DM_TEXT_RE.search(plain)
        text = text_m.group(1).strip() if text_m else ""
        # BBS deliveries are already shown once via bbs_dm_record_ui_message
        # (full wire Mail/From/ACK text). Skip the duplicate mesh log line.
        if text.startswith("Mail:") and " From:" in text:
            return None
        return _bot_event({**base, "dir": "out", "kind": "dm", "text": text, **peer})

    if "SendingChannel:" in plain or "Sending Multi-Chunk Message:" in plain:
        text_m = re.search(
            r"Sending(?: Multi-Chunk)?(?: Message)?:\s*(.+?)(?:\s+Chunker|\s*$)",
            plain,
        )
        if not text_m:
            text_m = re.search(r"SendingChannel:\s*(.+)$", plain)
        text = text_m.group(1).strip() if text_m else ""
        return _bot_event({
            **base,
            "dir": "out",
            "kind": "channel",
            "text": text,
            "id": "",
            "hex": "",
            "short": "",
            "long": "",
        })

    if "Received DM (missing !):" in plain:
        from_m = re.search(r"From:\s*(.+?)$", plain)
        from_label = from_m.group(1).strip() if from_m else ""
        peer = _peer_from_log_label(nodes, from_label) if from_label else {}
        text_m = _RECV_DM_MISSING_BANG_RE.search(plain)
        text = text_m.group(1).strip() if text_m else ""
        return _bot_event({**base, "dir": "in", "kind": "dm", "text": text, **peer})

    if "Received DM:" in plain or "Ignoring DM:" in plain:
        from_m = re.search(r"From:\s*(.+?)$", plain)
        from_label = from_m.group(1).strip() if from_m else ""
        peer = _peer_from_log_label(nodes, from_label) if from_label else {}
        text_m = _RECV_DM_TEXT_RE.search(plain)
        text = text_m.group(1).strip() if text_m else ""
        return _bot_event({**base, "dir": "in", "kind": "dm", "text": text, **peer})

    if "ReceivedChannel:" in plain or "Ignoring Message:" in plain:
        from_m = re.search(r"From:\s*(.+?)$", plain)
        peer = nodes.resolve(from_m.group(1)) if from_m else {}
        if "ReceivedChannel:" in plain:
            text_m = re.search(r"ReceivedChannel:\s*(.+?)\s+From:", plain)
        else:
            text_m = re.search(r"Ignoring Message:\s*(.+?)\s+From:", plain)
        text = text_m.group(1).strip() if text_m else ""
        return _bot_event({**base, "dir": "in", "kind": "channel", "text": text, **peer})

    return None


def _merge_events(
    meshbot_events: List[Dict[str, Any]],
    msg_log_events: List[Dict[str, Any]],
    *,
    include_optimistic: bool = True,
) -> List[Dict[str, Any]]:
    """Prefer messages.log text for incoming when timestamps align."""
    by_key: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    semantic_seen: Dict[str, str] = {}

    def _enrich(existing: Dict[str, Any], ev: Dict[str, Any]) -> None:
        if not existing.get("text") and ev.get("text"):
            existing["text"] = ev["text"]
        elif (
            ev.get("text")
            and len(str(ev.get("text", ""))) > len(str(existing.get("text", "")))
        ):
            existing["text"] = ev["text"]
        for field in ("short", "long", "hex", "id", "channel_label"):
            ev_val = ev.get(field)
            if not ev_val:
                continue
            cur_val = existing.get(field)
            if not cur_val:
                existing[field] = ev_val
            elif (
                field in ("short", "long")
                and existing.get("kind") == "dm"
                and _is_legacy_web_sender_label(cur_val)
                and not _is_legacy_web_sender_label(ev_val)
                and str(ev_val).strip() != _WEB_SENDER_SHORT
            ):
                # Repair older optimistic rows that stored sender as peer
                existing[field] = ev_val
        if ev.get("transport") and not existing.get("transport"):
            existing["transport"] = ev["transport"]
        if _is_web_admin_send(ev):
            existing["source"] = "web"
            # DM short/long = remote peer; do not overwrite with sender label
            if existing.get("kind") != "dm" and ev.get("kind") != "dm":
                existing["short"] = _WEB_SENDER_SHORT
                if ev.get("long"):
                    existing["long"] = ev["long"]
                elif _is_legacy_web_sender_label(existing.get("long")):
                    existing["long"] = _WEB_SENDER_SHORT
        elif not _is_web_admin_send(existing) and existing.get("source") == "web" and ev.get("source") == "bot":
            existing["source"] = "bot"
        if (
            existing.get("dir") == "in"
            and existing.get("kind") in ("channel", "dm")
            and (existing.get("text") or ev.get("text"))
        ):
            clean = _strip_realm_text_prefix(str(existing.get("text") or ev.get("text") or ""))
            if clean:
                existing["text"] = clean

    def add(ev: Dict[str, Any]) -> None:
        for fp in _semantic_fingerprints(ev):
            if fp in semantic_seen:
                _enrich(by_key[semantic_seen[fp]], ev)
                return

        base_key = _message_key(ev)
        key = base_key
        suffix = 0
        while key in by_key:
            existing = by_key[key]
            if not existing.get("text") and ev.get("text"):
                _enrich(existing, ev)
                return
            suffix += 1
            key = f"{base_key}:{suffix}"
        ev = dict(ev)
        ev["mid"] = key
        by_key[key] = ev
        order.append(key)
        for fp in _semantic_fingerprints(ev):
            semantic_seen[fp] = key

    for ev in meshbot_events:
        add(ev)
    for ev in msg_log_events:
        add(ev)

    if include_optimistic:
        with _RING_LOCK:
            for ev in _RING:
                add(ev)

    return [by_key[k] for k in order]


def merge_log_message_events(
    meshbot_events: List[Dict[str, Any]],
    msg_log_events: List[Dict[str, Any]],
    *,
    include_optimistic: bool = False,
) -> List[Dict[str, Any]]:
    """Merge meshbot + messages.log rows with semantic deduplication."""
    return _merge_events(
        meshbot_events,
        msg_log_events,
        include_optimistic=include_optimistic,
    )


def build_merged_message_feed(
    log_dir: str,
    *,
    limit: int = 120,
    include_optimistic: bool = False,
) -> List[Dict[str, Any]]:
    """Chronological mesh message feed from meshbot.log + messages.log (with rotation)."""
    nodes = _NodeDirectory()
    meshbot_events = _parse_meshbot_tail(log_dir, nodes)
    msg_log_events = _parse_messages_logs_tail(log_dir, nodes)
    merged = merge_log_message_events(
        meshbot_events,
        msg_log_events,
        include_optimistic=include_optimistic,
    )
    merged.sort(key=_message_sort_key)
    return _trim_feed(merged, limit)


def load_public_channel_toplist(
    log_dir: str,
    channel: int,
    *,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Latest inbound channel messages for the public stats page (Kanal-Topliste)."""
    nodes = _NodeDirectory()
    meshbot_events = _parse_meshbot_tail(log_dir, nodes)
    msg_log_events = _parse_messages_logs_tail(log_dir, nodes, channel=int(channel))
    merged = merge_log_message_events(meshbot_events, msg_log_events)
    filtered = [
        m
        for m in merged
        if m.get("kind") == "channel"
        and m.get("dir") == "in"
        and _matches_channel_filter(m, channel)
    ]
    filtered.sort(key=_message_sort_key)
    return list(reversed(filtered[-limit:]))


# TimedRotatingFileHandler (when=midnight): live file is ``meshbot.log`` /
# ``messages.log``; after roll the previous day is ``meshbot.log.YYYY-MM-DD``.
# Optional ``.<pid>`` suffix comes from older update.sh aside copies.
_ROTATED_LOG_RE = re.compile(
    r"^(?P<stem>.+\.log)\.(?P<date>\d{4}-\d{2}-\d{2})(?:\.(?P<pid>\d+))?$"
)


def _resolve_rotated_log_paths(
    log_dir: str, basename: str, *, max_backups: int = 1
) -> List[str]:
    """Always pair the live log with yesterday's rotation when present.

    Live: ``{basename}`` (meshbot.log / messages.log / …).
    Vortag: ``{basename}.YYYY-MM-DD`` (TimedRotatingFileHandler midnight).
    Also scans ``logs/.local_backup/`` for aside copies left by older update.sh.

    Goal: enough material for a rolling ~24h window (heute + gestern).
    """
    base = os.path.realpath(log_dir)
    paths: List[str] = []
    primary = os.path.join(base, basename)
    if os.path.isfile(primary):
        paths.append(primary)

    # date -> (prefer_live_dir, mtime, path)
    by_date: Dict[str, Tuple[int, float, str]] = {}
    for pattern_dir in (base, os.path.join(base, ".local_backup")):
        in_live_dir = 1 if pattern_dir == base else 0
        for path in glob.glob(os.path.join(pattern_dir, f"{basename}.*")):
            if not os.path.isfile(path):
                continue
            m = _ROTATED_LOG_RE.match(os.path.basename(path))
            if not m or m.group("stem") != basename:
                continue
            date = m.group("date")
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            rank = (in_live_dir, mtime, path)
            prev = by_date.get(date)
            if prev is None or rank[:2] > prev[:2]:
                by_date[date] = rank

    if not by_date or max_backups <= 0:
        return paths

    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    chosen_dates: List[str] = []
    if yesterday in by_date:
        chosen_dates.append(yesterday)
    for date in sorted(by_date.keys(), reverse=True):
        if date in chosen_dates:
            continue
        chosen_dates.append(date)
        if len(chosen_dates) >= int(max_backups):
            break

    for date in chosen_dates[: int(max_backups)]:
        path = by_date[date][2]
        if path not in paths:
            paths.append(path)
    return paths


def _tail_merged_log_paths(paths: List[str], max_lines: int) -> List[str]:
    """Sample live + Vortag with a fair line budget, then keep the last ~24h.

    Each file gets ``max_lines // n`` lines so a huge DEBUG day-file cannot
    starve yesterday. Results are sorted by log timestamp; lines older than
    24h are dropped when a timestamp is parseable.
    """
    if not paths:
        return []
    max_lines = max(1, int(max_lines))
    if len(paths) == 1:
        return _tail_lines(paths[0], max_lines)

    per = max(max_lines // len(paths), 1)
    bucket: List[str] = []
    for path in paths:
        bucket.extend(_tail_lines(path, per))

    from modules.web_dashboard import STATS_WINDOW_HOURS

    cutoff = datetime.now() - timedelta(hours=STATS_WINDOW_HOURS)
    stamped: List[Tuple[datetime, str]] = []
    for line in bucket:
        ts = _parse_ts(line)
        if ts is not None and ts < cutoff:
            continue
        stamped.append((ts or datetime.min, line))
    stamped.sort(key=lambda item: item[0])
    lines = [ln for _, ln in stamped]
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    return lines


def _parse_meshbot_tail(
    log_dir: str,
    nodes: _NodeDirectory,
    *,
    in_scan_lines: int = MESHBOT_TAIL_IN,
    out_scan_lines: int = MESHBOT_TAIL_OUT_SCAN,
    dm_in_only: bool = False,
) -> List[Dict[str, Any]]:
    """Parse meshbot.log in chronological log order (not outbound-first)."""
    events: List[Dict[str, Any]] = []
    seen: set = set()
    paths = _resolve_rotated_log_paths(log_dir, "meshbot.log")
    scan_lines = max(in_scan_lines, out_scan_lines)
    deep = _tail_merged_log_paths(paths, scan_lines)

    for line in deep:
        plain = _strip_ansi(line)
        if dm_in_only and not _line_is_meshbot_dm(plain):
            continue
        ts = _parse_ts(line)
        if not ts:
            continue
        ev = _parse_meshbot_line(plain, ts, nodes)
        if not ev:
            continue
        key = _message_key(ev)
        if key in seen:
            continue
        seen.add(key)
        events.append(ev)

    return events


def _parse_messages_logs_tail(
    log_dir: str,
    nodes: _NodeDirectory,
    *,
    max_lines: int = MSGLOG_TAIL_DEFAULT,
    dm_only: bool = False,
    channel: Optional[int] = None,
) -> List[Dict[str, Any]]:
    from modules.web_dashboard import _parse_messages_log_lines

    paths = _resolve_rotated_log_paths(log_dir, "messages.log")
    if not paths:
        return []
    lines = _tail_merged_log_paths(paths, max_lines)
    if dm_only:
        lines = [ln for ln in lines if " DM |" in ln]
    elif channel is not None:
        ch = int(channel)
        pat = re.compile(rf"Channel:{ch}(?:\||\s)")
        lines = [ln for ln in lines if pat.search(ln)]
    return _parse_messages_log_lines(lines, nodes)


def collect_messages(
    log_dir: str,
    *,
    kind: Optional[str] = None,
    channel: Optional[int] = None,
    limit: int = 100,
    after_iso: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    Return recent mesh messages from meshbot.log (+ messages.log when enabled).
    kind: 'channel' | 'dm' | None (all)
    """
    meshbot_path = os.path.join(os.path.realpath(log_dir), "meshbot.log")

    nodes = _NodeDirectory()
    dm_mode = kind == "dm"
    channel_mode = kind == "channel"
    meshbot_events = _parse_meshbot_tail(
        log_dir,
        nodes,
        in_scan_lines=MESHBOT_TAIL_DM_IN if dm_mode else MESHBOT_TAIL_IN,
        out_scan_lines=MESHBOT_TAIL_OUT_SCAN,
        dm_in_only=dm_mode,
    )
    msg_log_events = _parse_messages_logs_tail(
        log_dir,
        nodes,
        max_lines=MSGLOG_TAIL_DM_SCAN if dm_mode else MSGLOG_TAIL_DEFAULT,
        dm_only=dm_mode,
        channel=channel if channel_mode else None,
    )

    merged = _merge_events(meshbot_events, msg_log_events)

    if after_iso:
        merged = [m for m in merged if m.get("time", "") > after_iso]

    if kind:
        merged = [m for m in merged if m.get("kind") == kind]

    if channel is not None and kind == "channel":
        merged = [m for m in merged if _matches_channel_filter(m, channel)]

    merged.sort(key=_message_sort_key)
    merged = _trim_feed(merged, limit)

    err = None
    if not os.path.isfile(meshbot_path):
        err = "meshbot.log nicht gefunden — SyslogToFile in config.ini aktivieren."

    return merged, err


def default_mesh_channel() -> int:
    import modules.settings as st

    return int(getattr(st, "messages_channel", 1))


def default_mesh_interface() -> int:
    from modules import admin_web_ops as ops

    ifaces = ops.iter_radio_interfaces()
    return ifaces[0] if ifaces else 1


def list_send_targets(iface_id: int) -> Tuple[Optional[str], List[Dict[str, str]]]:
    from modules import admin_web_ops as ops

    err, rows = ops.list_node_rows(iface_id)
    if err:
        return err, []
    out = []
    for r in rows:
        if r.get("is_self"):
            continue
        short = html.unescape(str(r.get("shortName") or "")).strip()
        long_n = html.unescape(str(r.get("longName") or "")).strip()
        node_id = html.unescape(str(r.get("node_id") or "")).strip()
        num = str(r["num"])
        label = f"{short or '?'} · {long_n or '?'}"
        search = " ".join(
            p.lower()
            for p in (short, long_n, num, node_id, label)
            if p
        )
        out.append(
            {
                "num": num,
                "node_id": node_id,
                "short": short,
                "long": long_n,
                "label": label,
                "search": search,
            }
        )
    out.sort(key=lambda x: x["label"].lower())
    return None, out


# Meshtastic-Rundrufadresse: eine „DM“ dorthin geht an alle auf dem Kanal.
BROADCAST_NODE_NUM = 0xFFFFFFFF


def own_node_numbers() -> set:
    """Node-Nummern der eigenen Funkgeräte (alle Interfaces).

    Liest nur ein bereits geladenes modules.system: im laufenden Bot ist es da,
    und ein Import nur für diese Prüfung würde die Funkverbindung aufbauen.
    """
    import sys

    sm = sys.modules.get("modules.system")
    if sm is None:
        return set()
    out = set()
    for i in range(1, 10):
        num = getattr(sm, f"myNodeNum{i}", None)
        # 777 = Platzhalter aus system.py für nicht initialisierte Interfaces
        if isinstance(num, int) and not isinstance(num, bool) and num not in (0, 777):
            out.add(num)
    return out


def dm_dest_error(node_num: Any) -> Optional[str]:
    """Fehlertext, wenn ``node_num`` kein Einzelempfänger ist, sonst None.

    Abgelehnt werden 0, die Rundrufadresse (``!ffffffff``), alles außerhalb von
    32 Bit und die eigenen Funkgeräte des Bots.
    """
    try:
        num = int(node_num)
    except (TypeError, ValueError):
        return "Ungültige Ziel-Node-ID."
    if num <= 0 or num >= BROADCAST_NODE_NUM:
        return "Rundruf-Adresse ist als Empfänger nicht erlaubt."
    if num in own_node_numbers():
        return "Der Bot selbst ist kein gültiger Empfänger."
    return None


def dm_route_error(interface: int, channel: int) -> Optional[str]:
    """Fehlertext, wenn Interface/Kanal für eine DM nicht eingerichtet sind, sonst None."""
    from modules import admin_web_ops as ops

    if interface not in ops.iter_radio_interfaces():
        return f"Interface {interface} ist nicht verbunden."
    try:
        known = {int(c["number"]) for c in ops.list_radio_channels(interface)}
    except Exception:
        known = set()
    if channel not in known:
        return f"Kanal {channel} ist auf Interface {interface} nicht eingerichtet."
    return None


def resolve_dest_node(raw: str, interface: int) -> Tuple[Optional[int], Optional[str]]:
    """Resolve UI peer id / node num / hex to decimal node id for send_message.

    Liefert nur Einzelempfänger: Rundrufadresse, 0 und der Bot selbst werden
    abgelehnt (siehe dm_dest_error).
    """
    raw = (raw or "").strip()
    if not raw:
        return None, "Bitte Empfänger wählen."

    if raw.isascii() and raw.isdigit():
        if len(raw) > 10:
            return None, "Ungültige Ziel-Node-ID."
        num = int(raw)
        err = dm_dest_error(num)
        return (None, err) if err else (num, None)

    if raw.startswith("!"):
        try:
            num = int(raw[1:], 16)
        except ValueError:
            return None, "Ungültige Hex-Adresse."
        err = dm_dest_error(num)
        return (None, err) if err else (num, None)

    target = raw[2:].strip().lower() if raw.startswith("n:") else raw.strip().lower()
    if not target:
        return None, "Bitte Empfänger wählen."
    target_norm = _normalize_party_name(target)

    from modules import admin_web_ops as ops

    err, rows = ops.list_node_rows(interface)
    if err:
        return None, err

    for r in rows:
        if r.get("is_self"):
            continue
        num = int(r["num"])
        short = html.unescape(str(r.get("shortName") or "")).strip()
        long_n = html.unescape(str(r.get("longName") or "")).strip()
        node_id = html.unescape(str(r.get("node_id") or "")).strip()
        candidates = {
            str(num).lower(),
            node_id.lower(),
            short.lower(),
            long_n.lower(),
            _normalize_party_name(short),
            _normalize_party_name(long_n),
        }
        candidates.discard("")
        if target in candidates or (target_norm and target_norm in candidates):
            err = dm_dest_error(num)
            return (None, err) if err else (num, None)

    return None, f"Empfänger nicht in NodeDB gefunden ({raw})."


def send_mesh_message(
    text: str,
    *,
    channel: int,
    interface: int,
    dest_node: int = 0,
    alert_bell: bool = False,
) -> Tuple[bool, str]:
    text = (text or "").strip()
    if not text:
        return False, "Nachricht ist leer."
    if len(text) > 500:
        return False, "Maximal 500 Zeichen."

    from modules import admin_web_ops as ops

    ifaces = ops.iter_radio_interfaces()
    if interface not in ifaces:
        return False, f"Interface {interface} ist nicht verbunden."

    from modules.mesh_alert import with_mesh_alert_bell
    import modules.system as sm

    text = with_mesh_alert_bell(text, alert_bell)

    if dest_node:
        try:
            dest_node = int(dest_node)
        except (TypeError, ValueError):
            return False, "Ungültige Ziel-Node-ID."

    with _SEND_LOCK:
        ok = sm.send_message(text, channel, dest_node, interface)

    if ok:
        kind = "dm" if dest_node else "channel"
        from modules.system import format_channel_label

        ch_label = format_channel_label(channel, interface) if not dest_node else "DM"
        optimistic: Dict[str, Any] = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "time_short": datetime.now().strftime("%H:%M:%S"),
            "dir": "out",
            "kind": kind,
            "channel": channel,
            "channel_label": ch_label,
            "device": interface,
            "text": text,
            "source": "web",
        }
        if dest_node:
            optimistic.update(_dest_peer_fields(dest_node, interface))
        else:
            optimistic.update(
                {
                    "id": "",
                    "short": _WEB_SENDER_SHORT,
                    "long": _WEB_SENDER_SHORT,
                }
            )
        record_optimistic(optimistic)
        return True, "Nachricht gesendet."
    return False, "Senden fehlgeschlagen — siehe meshbot.log."


def peer_label(entry: Dict[str, Any]) -> str:
    short = entry.get("short") or ""
    long_name = entry.get("long") or ""
    hex_id = entry.get("hex") or ""
    node_id = entry.get("id") or ""
    # Channel out from web: show sender. DM out: show remote peer (id/short/long).
    if (
        entry.get("dir") == "out"
        and entry.get("kind") != "dm"
        and (
            entry.get("source") == "web"
            or _is_legacy_web_sender_label(short)
            or short == _WEB_SENDER_SHORT
        )
    ):
        return _WEB_SENDER_SHORT
    if short and long_name and short != long_name:
        return f"{short} · {long_name}"
    if long_name:
        return long_name
    if short:
        return short
    if hex_id:
        return hex_id
    if node_id:
        return f"#{node_id}"
    if entry.get("kind") == "channel" and entry.get("dir") == "out":
        return entry.get("channel_label") or "Kanal"
    return "?"
