#!/usr/bin/env python3
"""Web admin security helpers: client IP behind cloudflared, HTTPS detection, headers, auth log."""

from __future__ import annotations

import ipaddress
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from flask.sessions import SecureCookieSessionInterface

# fail2ban filter must match this exact prefix + "ip=<HOST>"
AUTH_FAIL_LOG_PREFIX = "WebAdmin login failed"
_AUTH_LOG_LOCK = threading.Lock()
_DENY_LOCK = threading.Lock()

_IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)$"
)


def _normalize_ip(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    # Strip zone id / surrounding brackets for IPv6 literals.
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    if "%" in text:
        text = text.split("%", 1)[0]
    return text.strip()


def is_valid_ip(raw: str) -> bool:
    text = _normalize_ip(raw)
    if not text:
        return False
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def peer_is_loopback(addr: Optional[str]) -> bool:
    """True when TCP peer is localhost (typical cloudflared → Flask hop)."""
    text = _normalize_ip(addr or "")
    if not text:
        return False
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return text.lower() in ("localhost",)


def client_ip(request: Any, *, trust_cloudflare: bool = True) -> str:
    """Return best-effort client IP.

    ``CF-Connecting-IP`` is trusted only when ``request.remote_addr`` is loopback
    (cloudflared on the same host). Spoofed CF headers from LAN/Tailscale peers
    are ignored.
    """
    peer = _normalize_ip(getattr(request, "remote_addr", None) or "")
    if trust_cloudflare and peer_is_loopback(peer):
        cf = _normalize_ip(request.headers.get("CF-Connecting-IP") or "")
        if is_valid_ip(cf):
            return cf
    return peer or "0.0.0.0"


def request_is_https(request: Any, *, trust_cloudflare: bool = True) -> bool:
    """True for TLS requests; behind cloudflared also trust proto headers from loopback."""
    try:
        if getattr(request, "is_secure", False):
            return True
    except Exception:
        pass
    peer = _normalize_ip(getattr(request, "remote_addr", None) or "")
    if trust_cloudflare and peer_is_loopback(peer):
        proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto == "https":
            return True
        visitor = (request.headers.get("CF-Visitor") or "").replace(" ", "")
        if '"scheme":"https"' in visitor.lower():
            return True
    return False


def limiter_key_func(trust_cloudflare: bool = True):
    """Flask-Limiter key: real client IP when peer is cloudflared loopback."""

    def _key() -> str:
        from flask import request

        return client_ip(request, trust_cloudflare=trust_cloudflare)

    return _key


class HessenbotSessionInterface(SecureCookieSessionInterface):
    """Set Secure on the session cookie only when the current request is HTTPS."""

    def __init__(self, *, trust_cloudflare: bool = True) -> None:
        super().__init__()
        self._trust_cloudflare = bool(trust_cloudflare)

    def get_cookie_secure(self, app) -> bool:  # type: ignore[override]
        try:
            from flask import has_request_context, request

            if has_request_context() and request_is_https(
                request, trust_cloudflare=self._trust_cloudflare
            ):
                return True
        except Exception:
            pass
        return bool(app.config.get("SESSION_COOKIE_SECURE"))


def security_headers_for_request(
    request: Any,
    *,
    enabled: bool = True,
    trust_cloudflare: bool = True,
) -> dict[str, str]:
    """Response security headers. CSP allows current portal CDNs + inline theme scripts."""
    if not enabled:
        return {}
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
        # Inline scripts: theme toggle / particles / admin pages. Bootstrap Icons/CSS on jsDelivr.
        "Content-Security-Policy": (
            "default-src 'self'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'; "
            "img-src 'self' data:; "
            "font-src 'self' https://cdn.jsdelivr.net data:; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "worker-src 'self' blob:; "
            "connect-src 'self'"
        ),
    }
    if request_is_https(request, trust_cloudflare=trust_cloudflare):
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return headers


def auth_fail_log_path(log_dir: str) -> str:
    base = (log_dir or "").strip() or "logs"
    return os.path.join(base, "web_auth.log")


def deny_list_path(log_dir: str) -> str:
    base = (log_dir or "").strip() or "logs"
    return os.path.join(base, "web_auth_deny.list")


# fail2ban's ban action runs as root, so its list lives in a root-owned directory that the bot can only read
# (script/install/fail2ban-webadmin.sh). The list in logs/ is still read: installs that have not re-run the
# installer yet, and entries made by hand.
SYSTEM_DENY_LIST = "/var/lib/hessenbot-fail2ban/web_auth_deny.list"


def sanitize_username_for_log(username: str) -> str:
    raw = (username or "").strip()
    if not raw:
        return "-"
    # Keep fail2ban line simple; drop control chars / spaces.
    cleaned = re.sub(r"[^\w.@+-]", "_", raw)[:64]
    return cleaned or "-"


def log_login_failure(
    *,
    log_dir: str,
    ip: str,
    username: str,
    enabled: bool = True,
) -> None:
    """Append one fail2ban-readable line (no password/secret material)."""
    if not enabled:
        return
    path = auth_fail_log_path(log_dir)
    ip_s = _normalize_ip(ip) if is_valid_ip(ip) else "0.0.0.0"
    user_s = sanitize_username_for_log(username)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{ts} {AUTH_FAIL_LOG_PREFIX} ip={ip_s} user={user_s}\n"
    with _AUTH_LOG_LOCK:
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass


def _read_deny_ips(path: str) -> set[str]:
    out: set[str] = set()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                ip = _normalize_ip(line.split()[0])
                if is_valid_ip(ip):
                    out.add(ip)
    except OSError:
        return set()
    return out


def is_ip_denied(ip: str, *, log_dir: str) -> bool:
    """True when fail2ban (or admin) listed the IP in web_auth_deny.list."""
    path = deny_list_path(log_dir)
    with _DENY_LOCK:
        banned = _read_deny_ips(path) | _read_deny_ips(SYSTEM_DENY_LIST)
    cand = _normalize_ip(ip)
    return bool(cand) and cand in banned


def append_deny_ip(ip: str, *, path: str) -> None:
    """Used by fail2ban action / tests — idempotent append."""
    if not is_valid_ip(ip):
        return
    ip_s = _normalize_ip(ip)
    with _DENY_LOCK:
        existing = _read_deny_ips(path)
        if ip_s in existing:
            return
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{ip_s}\n")


def remove_deny_ip(ip: str, *, path: str) -> None:
    if not is_valid_ip(ip):
        return
    ip_s = _normalize_ip(ip)
    with _DENY_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
        except OSError:
            return
        kept = []
        for line in lines:
            token = _normalize_ip((line.strip().split() or [""])[0])
            if token == ip_s:
                continue
            kept.append(line if line.endswith("\n") else line + "\n")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.writelines(kept)
        except OSError:
            pass
