"""Kleine gemeinsame Helfer: Zeit, kanonisches JSON, Hashes."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Optional


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """UTC-Zeit mit Sekundenauflösung, wie im Vertrag."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return iso(now_utc())


def parse_iso(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def age_seconds(text: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    dt = parse_iso(text)
    if dt is None:
        return None
    return ((now or now_utc()) - dt).total_seconds()


def canonical_json(obj: Any) -> str:
    """Stabile, kompakte Fassung: Schlüssel sortiert, ohne Leerraum, UTF-8.

    Dieselbe Form sendet das Gateway. Der Hash darüber erkennt eine identische
    Wiederholung unabhängig von der Schreibweise des Requests.
    """
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def utf8_len(text: str) -> int:
    """Länge in Byte. Das Budget einer Funknachricht zählt Byte, nicht Zeichen."""
    return len(text.encode("utf-8"))


def local_hm(text: Optional[str]) -> str:
    """Ortszeit HH:MM (mit Datum, wenn nicht heute) für Antworten an Nutzer."""
    dt = parse_iso(text)
    if dt is None:
        return "?"
    local = dt.astimezone()
    if local.date() == datetime.now().astimezone().date():
        return local.strftime("%H:%M")
    return local.strftime("%d.%m. %H:%M")
