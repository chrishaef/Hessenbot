#!/usr/bin/env python3
"""ACP multi-user auth: SQLite store, roles, and tab capability checks."""

from __future__ import annotations

import hmac
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from flask import flash, jsonify, redirect, request, url_for
from flask_login import UserMixin, current_user
from werkzeug.security import check_password_hash, generate_password_hash

from modules.paths import ensure_parent_dir, path_in_repo

CSRF_SESSION_KEY = "acp_users_csrf"
CSRF_FIELD = "csrf_token"

ROLE_ADMINISTRATOR = "administrator"
ROLE_MANAGER = "manager"
ROLE_USER = "user"

ROLES: Tuple[str, ...] = (ROLE_ADMINISTRATOR, ROLE_MANAGER, ROLE_USER)

ROLE_LABELS_DE: Dict[str, str] = {
    ROLE_ADMINISTRATOR: "Administrator",
    ROLE_MANAGER: "Manager",
    ROLE_USER: "Benutzer",
}

ACCESS_RW = "rw"
ACCESS_RO = "ro"

DEFAULT_USERS_DB = "data/web_admin_users.db"

# Tab id → role → "rw" | "ro" | None (no access). Unlisted tabs = administrator only.
TAB_ACCESS: Dict[str, Dict[str, Optional[str]]] = {
    "home": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: ACCESS_RW,
    },
    "dm": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: ACCESS_RW,
    },
    "news": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: None,
    },
    "messages": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: ACCESS_RW,
    },
    "nodes": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RO,
        ROLE_USER: ACCESS_RO,
    },
    "nodesettings": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "meshadmin": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "motd": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: None,
    },
    "scheduler": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: None,
    },
    "channeltest": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "blitzwatch": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "bbs": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: None,
    },
    "polls": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: None,
    },
    "settings": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "api": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "banlist": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RO,
        ROLE_USER: None,
    },
    "limits": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RO,
        ROLE_USER: None,
    },
    "logs": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "users": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
}

# Flask endpoint → (tab_id, force_write). force_write=True always needs write;
# force_write=False uses request method (POST/PUT/PATCH/DELETE → write).
ENDPOINT_TAB: Dict[str, Tuple[str, bool]] = {
    "choose": ("home", False),
    "api_admin_host_metrics": ("home", False),
    "api_admin_link_status": ("home", False),
    "edit_dm": ("dm", False),
    "edit_alert_text": ("dm", False),
    "edit": ("dm", False),
    "api_mesh_messages": ("dm", False),
    "api_mesh_send": ("dm", True),
    "api_mesh_channels": ("dm", False),
    "api_mesh_nodes": ("dm", False),
    "edit_news": ("news", False),
    "live_messages": ("messages", False),
    "nodes_list": ("nodes", False),
    "nodes_favorite": ("nodes", True),
    "nodes_remove": ("nodes", True),
    "node_settings_index": ("nodesettings", False),
    "mesh_admin_index": ("meshadmin", False),
    "motd_edit": ("motd", False),
    "scheduler_edit": ("scheduler", False),
    "channel_test_index": ("channeltest", False),
    "blitzwatch_admin_index": ("blitzwatch", False),
    "bbs_index": ("bbs", False),
    "bbs_read": ("bbs", False),
    "bbs_new": ("bbs", False),
    "bbs_delete": ("bbs", True),
    "bbs_dm_index": ("bbs", False),
    "bbs_dm_read": ("bbs", False),
    "bbs_dm_new": ("bbs", False),
    "bbs_dm_delete": ("bbs", True),
    "bbs_dm_redeliver": ("bbs", True),
    "bbs_dm_done": ("bbs", True),
    "polls_index": ("polls", False),
    "polls_new": ("polls", False),
    "polls_view": ("polls", False),
    "polls_toggle": ("polls", True),
    "polls_reset": ("polls", True),
    "polls_delete": ("polls", True),
    "settings_index": ("settings", False),
    "service_api_admin": ("api", False),
    "banlist_index": ("banlist", False),
    "limits_index": ("limits", False),
    "api_admin_rate_limits": ("limits", False),
    "api_admin_rate_limits_reset": ("limits", True),
    "logs": ("logs", False),
    "view_log": ("logs", False),
    "users_index": ("users", False),
    "users_new": ("users", False),
    "users_edit": ("users", False),
    "users_delete": ("users", True),
}

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_store_lock = threading.Lock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_role(role: str) -> Optional[str]:
    key = (role or "").strip().lower()
    return key if key in ROLES else None


def tab_access_for(role: str, tab_id: str) -> Optional[str]:
    """Return 'rw', 'ro', or None for the given role/tab."""
    role_key = normalize_role(role) or ""
    mapping = TAB_ACCESS.get(tab_id)
    if mapping is None:
        return ACCESS_RW if role_key == ROLE_ADMINISTRATOR else None
    return mapping.get(role_key)


def can_access_tab(role: str, tab_id: str) -> bool:
    return tab_access_for(role, tab_id) is not None


def can_write_tab(role: str, tab_id: str) -> bool:
    return tab_access_for(role, tab_id) == ACCESS_RW


def tabs_for_role(role: str, tabs: Iterable[Tuple[str, str, str]]) -> List[Tuple[str, str, str]]:
    return [t for t in tabs if can_access_tab(role, t[0])]


class AdminUser(UserMixin):
    """Flask-Login user with ACP role."""

    def __init__(
        self,
        *,
        uid: str,
        username: str,
        role: str,
        is_bootstrap: bool = False,
        enabled: bool = True,
        db_id: Optional[int] = None,
    ) -> None:
        self.id = uid
        self.username = username
        self.role = normalize_role(role) or ROLE_USER
        self.is_bootstrap = bool(is_bootstrap)
        self.enabled = bool(enabled)
        self.db_id = db_id

    @property
    def role_label(self) -> str:
        return ROLE_LABELS_DE.get(self.role, self.role)

    def can_access(self, tab_id: str) -> bool:
        return can_access_tab(self.role, tab_id)

    def can_write(self, tab_id: str) -> bool:
        return can_write_tab(self.role, tab_id)


def bootstrap_user_id(username: str) -> str:
    return f"cfg:{(username or 'admin').strip() or 'admin'}"


def db_user_id(row_id: int) -> str:
    return f"db:{int(row_id)}"


def make_bootstrap_user(username: str) -> AdminUser:
    name = (username or "admin").strip() or "admin"
    return AdminUser(
        uid=bootstrap_user_id(name),
        username=name,
        role=ROLE_ADMINISTRATOR,
        is_bootstrap=True,
        enabled=True,
    )


class WebUserStore:
    """SQLite-backed ACP users (extra accounts beyond config bootstrap)."""

    def __init__(self, db_path: str) -> None:
        self.db_path = path_in_repo(db_path) if db_path else path_in_repo(DEFAULT_USERS_DB)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        ensure_parent_dir(self.db_path)
        conn = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _ensure_schema(self) -> None:
        with _store_lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS web_users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT NOT NULL COLLATE NOCASE,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(username)
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def list_users(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, username, role, enabled, created_at, updated_at "
                "FROM web_users ORDER BY username COLLATE NOCASE"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, username, password_hash, role, enabled, created_at, updated_at "
                "FROM web_users WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        name = (username or "").strip()
        if not name:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, username, password_hash, role, enabled, created_at, updated_at "
                "FROM web_users WHERE username = ? COLLATE NOCASE",
                (name,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def count_enabled_admins(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM web_users "
                "WHERE role = ? AND enabled = 1",
                (ROLE_ADMINISTRATOR,),
            ).fetchone()
            return int(row["n"] if row else 0)
        finally:
            conn.close()

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str,
        enabled: bool = True,
        reserved_usernames: Optional[Iterable[str]] = None,
    ) -> Tuple[bool, str, Optional[int]]:
        name = (username or "").strip()
        if not name or len(name) > 64:
            return False, "Benutzername ungültig (1–64 Zeichen).", None
        if any(ch.isspace() for ch in name):
            return False, "Benutzername darf keine Leerzeichen enthalten.", None
        role_key = normalize_role(role)
        if not role_key:
            return False, "Ungültige Rolle.", None
        if not password or len(password) < 8:
            return False, "Passwort muss mindestens 8 Zeichen haben.", None
        reserved = {(r or "").strip().lower() for r in (reserved_usernames or []) if (r or "").strip()}
        if name.lower() in reserved:
            return False, "Dieser Benutzername ist für den Config-Admin reserviert.", None
        if self.get_by_username(name):
            return False, "Benutzername bereits vergeben.", None
        now = utc_now_iso()
        pw_hash = generate_password_hash(password)
        with _store_lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO web_users (username, password_hash, role, enabled, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (name, pw_hash, role_key, 1 if enabled else 0, now, now),
                )
                conn.commit()
                return True, "Benutzer angelegt.", int(cur.lastrowid)
            except sqlite3.IntegrityError:
                return False, "Benutzername bereits vergeben.", None
            finally:
                conn.close()

    def update_user(
        self,
        user_id: int,
        *,
        role: Optional[str] = None,
        enabled: Optional[bool] = None,
        password: Optional[str] = None,
    ) -> Tuple[bool, str]:
        row = self.get_by_id(user_id)
        if not row:
            return False, "Benutzer nicht gefunden."
        new_role = row["role"]
        if role is not None:
            role_key = normalize_role(role)
            if not role_key:
                return False, "Ungültige Rolle."
            new_role = role_key
        new_enabled = int(row["enabled"])
        if enabled is not None:
            new_enabled = 1 if enabled else 0
        # Avoid locking out all DB admins when demoting/disabling the last one
        # (bootstrap admin remains; still warn via caller if desired).
        if (
            row["role"] == ROLE_ADMINISTRATOR
            and int(row["enabled"]) == 1
            and (new_role != ROLE_ADMINISTRATOR or new_enabled == 0)
            and self.count_enabled_admins() <= 1
        ):
            # Allowed: config bootstrap still works. Soft message only.
            pass
        pw_hash = row["password_hash"]
        if password is not None and password != "":
            if len(password) < 8:
                return False, "Passwort muss mindestens 8 Zeichen haben."
            pw_hash = generate_password_hash(password)
        now = utc_now_iso()
        with _store_lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE web_users SET role = ?, enabled = ?, password_hash = ?, updated_at = ? "
                    "WHERE id = ?",
                    (new_role, new_enabled, pw_hash, now, int(user_id)),
                )
                conn.commit()
                return True, "Benutzer gespeichert."
            finally:
                conn.close()

    def delete_user(self, user_id: int) -> Tuple[bool, str]:
        row = self.get_by_id(user_id)
        if not row:
            return False, "Benutzer nicht gefunden."
        with _store_lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM web_users WHERE id = ?", (int(user_id),))
                conn.commit()
                return True, "Benutzer gelöscht."
            finally:
                conn.close()

    def verify_login(self, username: str, password: str) -> Optional[AdminUser]:
        row = self.get_by_username(username)
        if not row or not int(row["enabled"]):
            return None
        if not check_password_hash(row["password_hash"], password or ""):
            return None
        return AdminUser(
            uid=db_user_id(int(row["id"])),
            username=str(row["username"]),
            role=str(row["role"]),
            is_bootstrap=False,
            enabled=True,
            db_id=int(row["id"]),
        )

    def load_admin_user(self, user_id: str) -> Optional[AdminUser]:
        if not user_id or not str(user_id).startswith("db:"):
            return None
        try:
            row_id = int(str(user_id).split(":", 1)[1])
        except (TypeError, ValueError):
            return None
        row = self.get_by_id(row_id)
        if not row or not int(row["enabled"]):
            return None
        return AdminUser(
            uid=db_user_id(int(row["id"])),
            username=str(row["username"]),
            role=str(row["role"]),
            is_bootstrap=False,
            enabled=True,
            db_id=int(row["id"]),
        )


def authenticate(
    *,
    username: str,
    password: str,
    bootstrap_username: str,
    bootstrap_password: str,
    store: WebUserStore,
) -> Optional[AdminUser]:
    """Login order: config/env bootstrap first, then SQLite users."""
    u = (username or "").strip()
    p = password or ""
    boot_u = (bootstrap_username or "admin").strip() or "admin"
    boot_p = bootstrap_password or ""
    if u == boot_u and boot_p and p == boot_p:
        return make_bootstrap_user(boot_u)
    return store.verify_login(u, p)


def resolve_user_loader(
    user_id: str,
    *,
    bootstrap_username: str,
    store: WebUserStore,
) -> Optional[AdminUser]:
    """Restore session user; disabled DB users yield None (session ends)."""
    uid = str(user_id or "")
    boot_name = (bootstrap_username or "admin").strip() or "admin"
    if uid == "admin" or uid == bootstrap_user_id(boot_name):
        return make_bootstrap_user(boot_name)
    if uid.startswith("cfg:"):
        # Only the configured bootstrap username is valid.
        name = uid.split(":", 1)[1]
        if name.lower() == boot_name.lower():
            return make_bootstrap_user(boot_name)
        return None
    return store.load_admin_user(uid)


def _wants_json() -> bool:
    if request.path.startswith("/api/"):
        return True
    accept = (request.accept_mimetypes.best or "") if request.accept_mimetypes else ""
    return "application/json" in accept and "text/html" not in (
        request.accept_mimetypes.best or ""
    )


def deny_access(*, write: bool = False):
    msg = (
        "Keine Schreibberechtigung für diesen Bereich."
        if write
        else "Kein Zugriff auf diesen Bereich."
    )
    if _wants_json():
        return jsonify({"ok": False, "error": msg}), 403
    flash(msg, "error")
    if write:
        # Explicit 403 so RO POSTs fail closed (not only UI-hidden).
        return msg, 403
    if current_user.is_authenticated and getattr(current_user, "can_access", lambda _t: False)("home"):
        return redirect(url_for("choose"))
    return redirect(url_for("admin_login"))


def check_tab_access(tab_id: str, *, write: bool = False) -> Optional[Any]:
    """Return a Flask response if access is denied, else None."""
    if not current_user.is_authenticated:
        return None
    role = getattr(current_user, "role", None) or ROLE_USER
    access = tab_access_for(role, tab_id)
    if access is None:
        # GET → redirect; mutating methods → hard 403.
        return deny_access(write=write)
    if write and access != ACCESS_RW:
        return deny_access(write=True)
    return None


def require_tab(tab_id: str, *, write: Optional[bool] = None) -> Callable:
    """Decorator: require tab capability. write=None → POST/PUT/PATCH/DELETE need write."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapped(*args: Any, **kwargs: Any):
            need_write = write if write is not None else (request.method in _WRITE_METHODS)
            denied = check_tab_access(tab_id, write=need_write)
            if denied is not None:
                return denied
            return fn(*args, **kwargs)

        return wrapped

    return decorator


def enforce_endpoint_access(endpoint: Optional[str]) -> Optional[Any]:
    """before_request helper: role-gate only ACP endpoints listed in ENDPOINT_TAB.

    Public portal routes (``/``, ``/befehle``, ``/faq``, …) and token APIs are
    intentionally unmapped and stay open for everyone — including logged-in
    Manager/User sessions. ACP views still use ``@login_required``; capability
    checks apply only when the endpoint is registered in ``ENDPOINT_TAB``.
    """
    if not endpoint or endpoint == "static":
        return None
    if endpoint in ("logout", "admin_login", "login_legacy_redirect"):
        return None
    if not current_user.is_authenticated:
        return None
    mapped = ENDPOINT_TAB.get(endpoint)
    if mapped is None:
        # Not an ACP capability route (public pages, service APIs, …).
        return None
    tab_id, force_write = mapped
    need_write = True if force_write else (request.method in _WRITE_METHODS)
    return check_tab_access(tab_id, write=need_write)


def resolve_users_db_path(configured: Optional[str] = None) -> str:
    rel = (configured or "").strip() or DEFAULT_USERS_DB
    return path_in_repo(rel)


def ensure_csrf_token(session: Any) -> str:
    token = session.get(CSRF_SESSION_KEY)
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def csrf_ok(session: Any, form: Any) -> bool:
    expected = session.get(CSRF_SESSION_KEY)
    sent = ""
    if form is not None:
        try:
            sent = form.get(CSRF_FIELD) or ""
        except Exception:
            sent = ""
    return isinstance(expected, str) and bool(sent) and hmac.compare_digest(expected, sent)
