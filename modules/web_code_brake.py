#!/usr/bin/env python3
"""Gemeinsame Bremse für das Einlösen der Web-Codes (/mein-blitzwatch, /antenne).

Ein Code wird nur über seinen Hash gefunden: ein falscher Versuch trifft keine
Zeile, ein Zähler je Code kann deshalb nie hochzählen. Gezählt wird darum über
beide Seiten und alle Adressen zusammen. Nach zu vielen falschen Codes ruht das
Einlösen kurz; ausgegebene Codes bleiben gültig und verfallen nur durch ihre
eigene Laufzeit.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Optional

MAX_FAILS = 30
FAIL_WINDOW_SEC = 15 * 60
PAUSE_SEC = 5 * 60

PAUSED_MESSAGE = (
    "Zu viele falsche Codes. Bitte in ein paar Minuten erneut versuchen — "
    "dein Code bleibt bis zu seinem Ablauf gültig."
)

_lock = threading.Lock()
_fails: Deque[float] = deque()
_paused_until = 0.0


def redemption_paused(now: Optional[float] = None) -> bool:
    """True, solange nach zu vielen Fehlversuchen keine Codes eingelöst werden."""
    ts = time.time() if now is None else float(now)
    with _lock:
        return ts < _paused_until


def record_failure(now: Optional[float] = None) -> bool:
    """Einen falschen (gut geformten) Code zählen. True, wenn das Einlösen jetzt ruht."""
    global _paused_until
    ts = time.time() if now is None else float(now)
    with _lock:
        _fails.append(ts)
        while _fails and _fails[0] <= ts - FAIL_WINDOW_SEC:
            _fails.popleft()
        if len(_fails) < MAX_FAILS:
            return False
        _paused_until = ts + PAUSE_SEC
        _fails.clear()
    try:
        from modules.log import logger

        logger.warning(
            "System: Web-Codes: %d falsche Codes in %d min, Einlösen ruht %d min",
            MAX_FAILS,
            FAIL_WINDOW_SEC // 60,
            PAUSE_SEC // 60,
        )
    except Exception:
        pass
    return True


def reset_for_tests() -> None:
    global _paused_until
    with _lock:
        _fails.clear()
        _paused_until = 0.0
