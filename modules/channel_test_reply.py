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


def build_test_reply(sender: str, place: str, grid: str, hop: str, snr=None, rssi=None) -> str:
    """Sender, bot place + Maidenhead, MQTT/Funk + hops, optional SNR/RSSI (Funk only)."""
    loc = f"{place} · {grid}" if grid else place
    hop_n, link = parse_hop_info(hop)
    if link == "MQTT":
        transport = "☁️ MQTT"
        hop_txt = hop_count_label(hop_n) if hop_n else ""
    else:
        transport = "📡 Funk"
        hop_txt = "direkt" if hop_n == 0 else (hop_count_label(hop_n) if hop_n else "")
    lines = [
        f"🎙 Test von {sender}",
        f"📍 {loc}",
        f"{transport} · {hop_txt}" if hop_txt else transport,
    ]
    if link != "MQTT":
        sig = fmt_signal_line(snr, rssi)
        if sig:
            lines.append(sig)
    return "\n".join(lines)
