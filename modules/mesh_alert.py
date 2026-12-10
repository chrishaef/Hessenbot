"""Meshtastic alert-bell helpers (ASCII BEL in message text).

Receivers with external_notification.alert_bell* ring when BEL is present.
Same pattern as checklist overdue alerts (``\\a`` / ``\\x07``).
"""

from __future__ import annotations

MESH_ALERT_BELL = "\a"  # \x07


def with_mesh_alert_bell(text: str, enabled: bool = False) -> str:
    """Return text with ASCII BEL prepended when ``enabled`` (idempotent)."""
    out = text if text is not None else ""
    if not enabled:
        return out
    if MESH_ALERT_BELL in out:
        return out
    return MESH_ALERT_BELL + out
