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


MAX_REPLY_BYTES = 150
TEST_REPLY_PREFIX = "QSL CFM - "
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
    place: str = "",
    grid: str = "",
    hop: str = "",
    snr=None,
    rssi=None,
    max_bytes: int = MAX_REPLY_BYTES,
) -> str:
    """Long ``test`` reply: exactly ``QSL CFM - {sender}``, no emoji.

    Place, grid, hop and signal are ignored (kept so existing callers stay valid).
    The sender name is shortened only when the line would exceed ``max_bytes``.
    """
    del place, grid, hop, snr, rssi
    room = max_bytes - len(TEST_REPLY_PREFIX.encode("utf-8"))
    name = _truncate_sender(sender, max(room, 0))
    return TEST_REPLY_PREFIX + name
