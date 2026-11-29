# Pure formatting helpers for the `test` reply (no radio / settings imports).
from __future__ import annotations

import re


def hop_count_label(hop_n: int | None) -> str:
    if hop_n is None:
        return "? Hops"
    if hop_n == 1:
        return "1 Hop"
    return f"{hop_n} Hops"


def parse_hop_info(hop: str) -> tuple[int | None, str]:
    """Hop-Anzahl und Verbindungstyp (LoRa / MQTT) aus der Paket-Hop-Zeichenkette."""
    hop_s = (hop or "").strip()
    m = re.search(r"(\d+)\s*Hop", hop_s, re.I)
    hop_n = int(m.group(1)) if m else None
    upper = hop_s.upper()
    if "MQTT" in upper:
        return (hop_n if hop_n is not None else 0), "MQTT"
    if "GATEWAY" in upper or hop_s.startswith("Gateway"):
        return (hop_n if hop_n is not None else 0), "MQTT"
    if hop_s == "Direct" or hop_s.startswith("Direct"):
        return 0, "LoRa"
    if hop_n is not None:
        return hop_n, "LoRa"
    return None, "LoRa"


def fmt_signal_line(snr, rssi) -> str:
    """``📶 SNR x dB · RSSI y dBm`` or empty when neither value is usable."""
    parts: list[str] = []
    try:
        sv = float(snr)
        if sv not in (0.0, -128.0):
            parts.append(f"SNR {sv:.1f}".rstrip("0").rstrip(".") + " dB")
    except (TypeError, ValueError):
        pass
    try:
        rv = float(rssi)
        if rv != 0.0:
            parts.append(f"RSSI {int(round(rv))} dBm")
    except (TypeError, ValueError):
        pass
    return f"📶 {' · '.join(parts)}" if parts else ""


MAX_REPLY_BYTES = 150
_MIN_SENDER_CHARS = 1


def _truncate_sender(sender: str, room_bytes: int) -> str:
    """Shorten ``sender`` (with ``…``) so it fits ``room_bytes`` UTF-8 bytes."""
    if len(sender.encode("utf-8")) <= room_bytes:
        return sender
    text = sender
    while len(text) > _MIN_SENDER_CHARS and len((text + "…").encode("utf-8")) > room_bytes:
        text = text[:-1]
    return text.rstrip() + "…"


def build_test_reply(
    sender: str,
    place: str,
    grid: str,
    hop: str,
    snr=None,
    rssi=None,
    max_bytes: int = MAX_REPLY_BYTES,
) -> str:
    """Sender, bot place + Maidenhead, MQTT/Funk + hops, optional SNR/RSSI (Funk only).

    The sender name is shortened so the reply stays within ``max_bytes`` (one packet,
    below MESSAGE_CHUNK_SIZE, with headroom for the optional ``" @NODE"`` suffix).
    """
    loc = f"{place} · {grid}" if grid else place
    hop_n, link = parse_hop_info(hop)
    if link == "MQTT":
        transport = "☁️ MQTT"
        hop_txt = hop_count_label(hop_n) if hop_n else ""
    else:
        transport = "📡 Funk"
        hop_txt = "direkt" if hop_n == 0 else (hop_count_label(hop_n) if hop_n else "")
    tail = [
        f"📍 {loc}",
        f"{transport} · {hop_txt}" if hop_txt else transport,
    ]
    if link != "MQTT":
        sig = fmt_signal_line(snr, rssi)
        if sig:
            tail.append(sig)
    tail_text = "\n" + "\n".join(tail)
    head_prefix = "🎙 Test von "
    room = max_bytes - len((head_prefix + tail_text).encode("utf-8"))
    name = _truncate_sender(sender, max(room, 0))
    return head_prefix + name + tail_text
