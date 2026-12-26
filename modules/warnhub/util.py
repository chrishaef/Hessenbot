"""Kleine gemeinsame Helfer: Zeit, kanonisches JSON, Hashes."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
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
    except (ValueError, OverflowError, OSError):
        return None


# Zeitangaben aus einem Gateway: vor diesem Jahr oder weiter in der Zukunft als erlaubt gilt als unsinnig
EARLIEST_YEAR = 2000
FUTURE_EVENT = timedelta(hours=24)          # Beobachtung, Herausgabe, Messung
FUTURE_VALIDITY = timedelta(days=3660)      # Beginn und Ende der Gültigkeit einer Warnung
VALIDITY_FIELDS = ("onset_at", "expires_at")


# Ein Gateway ohne gestellte Uhr (kein NTP, keine Echtzeituhr) zählt ab 1970. Meldet es
# seine Zeit selbst als unsicher, wird die Warnung angenommen und wartet auf Freigabe,
# statt verloren zu gehen.
EARLIEST_YEAR_UNSYNCED = 1970


def timestamp_problem(value: Any, now: Optional[datetime] = None, path: str = "",
                      earliest_year: Optional[int] = None) -> Optional[str]:
    """Erste unsinnige Zeitangabe in einem Ereignis oder Status (Felder, die auf _at enden), sonst None.

    Das Schema prüft nur die Schreibweise. Ein Datum wie 9999-12-31 oder 2026-13-45 besteht
    sie, lässt sich aber nicht in Ortszeit umrechnen oder verfälscht jeden Altersvergleich.
    """
    now = now or now_utc()
    earliest_year = EARLIEST_YEAR if earliest_year is None else earliest_year
    if isinstance(value, dict):
        for key, item in value.items():
            where = f"{path}.{key}" if path else str(key)
            if isinstance(item, (dict, list)):
                problem = timestamp_problem(item, now, where, earliest_year)
            elif isinstance(item, str) and str(key).endswith("_at"):
                problem = _one_timestamp(item, str(key), where, now, earliest_year)
            else:
                problem = None
            if problem:
                return problem
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, (dict, list)):
                problem = timestamp_problem(item, now, f"{path}[{index}]", earliest_year)
                if problem:
                    return problem
    return None


def _one_timestamp(text: str, key: str, where: str, now: datetime,
                   earliest_year: int = EARLIEST_YEAR) -> Optional[str]:
    moment = parse_iso(text)
    if moment is None:
        return f"{where}: not a valid date and time"
    if moment.year < earliest_year:
        return f"{where}: before the year {earliest_year}"
    if key in VALIDITY_FIELDS:
        if moment - now > FUTURE_VALIDITY:
            return f"{where}: more than ten years in the future"
    elif moment - now > FUTURE_EVENT:
        return f"{where}: more than 24 hours in the future"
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
    """Ortszeit HH:MM (mit Datum, wenn nicht heute) für Antworten an Nutzer.

    Scheitert nie: Ein Zeitpunkt, der sich nicht in Ortszeit umrechnen lässt (etwa das
    Jahr 9999 aus einem Gateway), ergibt "?" statt eines Fehlers in ACP oder !warning.
    """
    try:
        dt = parse_iso(text)
        if dt is None:
            return "?"
        local = dt.astimezone()
        if local.date() == datetime.now().astimezone().date():
            return local.strftime("%H:%M")
        return local.strftime("%d.%m. %H:%M")
    except Exception:
        return "?"
