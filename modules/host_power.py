# Raspberry Pi / host poweroff via root helper (NoNewPrivileges-safe), like fullpower.

from __future__ import annotations

import json
import os
import secrets
import time
from typing import Optional, Tuple


def _request_dir() -> str:
    return os.environ.get("HB_HOSTPOWER_REQUEST_DIR", "/var/lib/hessenbot-hostpower")


def _result_path() -> str:
    return os.path.join(
        os.environ.get("HB_HOSTPOWER_RESULT_DIR", "/run/hessenbot-hostpower"), "result"
    )


def _path_unit() -> str:
    return os.path.join(
        os.environ.get("SYSTEMD_DIR", "/etc/systemd/system"), "hessenbot-hostpower.path"
    )


def helper_available() -> bool:
    request_dir = _request_dir()
    return (
        os.path.isfile(_path_unit())
        and os.path.isdir(request_dir)
        and os.access(request_dir, os.W_OK | os.X_OK)
    )


def _read_result() -> Optional[dict]:
    try:
        with open(_result_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def request_poweroff(timeout: float = 15.0, poll: float = 0.25) -> Tuple[bool, str]:
    """Ask the root helper to power off the host; waits briefly for ack before power dies."""
    if not helper_available():
        return (
            False,
            "Host-Power-Helper nicht installiert (Installer bzw. update.sh ausführen).",
        )
    nonce = secrets.token_hex(8)
    request_path = os.path.join(_request_dir(), "request")
    tmp_path = os.path.join(_request_dir(), f".request.{nonce}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(f"poweroff {nonce}\n")
        os.replace(tmp_path, request_path)
    except OSError as e:
        return False, f"Anfrage konnte nicht geschrieben werden: {e!s}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = _read_result()
        if result and result.get("nonce") == nonce:
            return bool(result.get("ok")), str(result.get("message") or "")
        time.sleep(poll)
    # Helper may have started poweroff before writing a result.
    return True, "Herunterfahren ausgelöst (keine weitere Bestätigung erwartet)."
