# Admin CP: trigger update.sh via root helper (NoNewPrivileges-safe).

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time
from typing import Any, Optional, Tuple

from modules.paths import repo_root

_CACHE: dict[str, Any] = {"checked_at": None, "available": False}
_DEFAULT_CACHE_TTL = 3600.0
_FETCH_TIMEOUT = 8.0
_LOG_MAX = 64_000


def _request_dir() -> str:
    return os.environ.get("HB_HOSTUPDATE_REQUEST_DIR", "/var/lib/hessenbot-hostupdate")


def _result_dir() -> str:
    return os.environ.get("HB_HOSTUPDATE_RESULT_DIR", "/run/hessenbot-hostupdate")


def _status_path() -> str:
    return os.path.join(_result_dir(), "status")


def _log_path() -> str:
    return os.path.join(_result_dir(), "log")


def _path_unit() -> str:
    return os.path.join(
        os.environ.get("SYSTEMD_DIR", "/etc/systemd/system"),
        "hessenbot-hostupdate.path",
    )


def helper_available() -> bool:
    """True when the systemd path helper is installed and the request dir is writable."""
    request_dir = _request_dir()
    return (
        os.path.isfile(_path_unit())
        and os.path.isdir(request_dir)
        and os.access(request_dir, os.W_OK | os.X_OK)
    )


def read_status() -> Optional[dict]:
    try:
        with open(_status_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def read_log(*, offset: int = 0, max_bytes: int = _LOG_MAX) -> dict[str, Any]:
    """Return a redacted log slice for the UI (no config dumps)."""
    path = _log_path()
    out: dict[str, Any] = {
        "text": "",
        "offset": max(0, int(offset or 0)),
        "next_offset": max(0, int(offset or 0)),
        "eof": True,
    }
    try:
        size = os.path.getsize(path)
    except OSError:
        return out
    start = max(0, min(int(offset or 0), size))
    limit = max(1, min(int(max_bytes or _LOG_MAX), _LOG_MAX))
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            raw = fh.read(limit)
    except OSError:
        return out
    text = raw.decode("utf-8", errors="replace")
    text = _redact_log(text)
    next_off = start + len(raw)
    out["text"] = text
    out["offset"] = start
    out["next_offset"] = next_off
    out["eof"] = next_off >= size
    return out


def _redact_log(text: str) -> str:
    """Drop lines that look like secret material; never ship config.ini contents."""
    blocked = (
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "token",
        "psk",
        "private_key",
        "web_password",
    )
    lines = []
    for line in text.splitlines(keepends=True):
        low = line.lower()
        if any(b in low for b in blocked):
            lines.append("[redacted]\n" if line.endswith("\n") else "[redacted]")
            continue
        lines.append(line)
    return "".join(lines)


def request_update(timeout: float = 15.0, poll: float = 0.25) -> Tuple[bool, str, Optional[str]]:
    """Queue an update; wait briefly until the helper marks state=running (or finishes)."""
    if not helper_available():
        return False, "Update-Helper nicht verfügbar.", None
    nonce = secrets.token_hex(8)
    request_path = os.path.join(_request_dir(), "request")
    tmp_path = os.path.join(_request_dir(), f".request.{nonce}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(f"update {nonce}\n")
        os.replace(tmp_path, request_path)
    except OSError as e:
        return False, f"Anfrage konnte nicht geschrieben werden: {e!s}", None

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = read_status()
        if result and result.get("nonce") == nonce:
            state = str(result.get("state") or "")
            ok = bool(result.get("ok"))
            msg = str(result.get("message") or "")
            if state in ("running", "ok", "fail"):
                if state == "fail" and not ok:
                    return False, msg or "Update fehlgeschlagen.", nonce
                return True, msg or "Update gestartet.", nonce
        time.sleep(poll)
    return True, "Update ausgelöst (Status folgt).", nonce


def update_running() -> bool:
    """True when the helper status file says an update is in progress."""
    st = read_status() or {}
    return str(st.get("state") or "") == "running"


def update_available(*, cache_ttl: float = _DEFAULT_CACHE_TTL) -> bool:
    """True when origin/main is ahead of HEAD. Cached; failures are silent."""
    now = time.monotonic()
    ttl = max(60.0, float(cache_ttl or _DEFAULT_CACHE_TTL))
    checked = _CACHE.get("checked_at")
    if checked is not None and (now - float(checked)) < ttl:
        return bool(_CACHE.get("available"))
    available = False
    try:
        available = _check_origin_main_ahead()
    except Exception:
        available = False
    _CACHE["checked_at"] = now
    _CACHE["available"] = available
    return available


def maybe_invalidate_available_cache(status: Optional[dict]) -> None:
    """Drop cache after a finished helper run so the button re-checks git."""
    if not status:
        return
    if str(status.get("state") or "") in ("ok", "fail"):
        reset_update_available_cache()


def _check_origin_main_ahead() -> bool:
    root = repo_root()
    if not os.path.isdir(os.path.join(root, ".git")):
        return False
    # Refresh remote tip lightly; ignore network/auth failures.
    try:
        subprocess.run(
            ["git", "-C", root, "fetch", "--quiet", "origin", "main"],
            check=False,
            timeout=_FETCH_TIMEOUT,
            capture_output=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    tip = _git_out(root, ["rev-parse", "--verify", "origin/main"])
    head = _git_out(root, ["rev-parse", "--verify", "HEAD"])
    if not tip or not head or tip == head:
        return False
    count = _git_out(root, ["rev-list", "--count", "HEAD..origin/main"])
    try:
        return int(count or "0") > 0
    except ValueError:
        return False


def _git_out(root: str, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", root, *args],
            check=False,
            timeout=5.0,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def reset_update_available_cache() -> None:
    """Clear cached origin/main ahead result (tests + after update finishes)."""
    _CACHE["checked_at"] = None
    _CACHE["available"] = False
