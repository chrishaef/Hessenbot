#!/usr/bin/env python3
"""ACP multi-user auth: SQLite store, roles, and tab capability checks."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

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
ACCESS_NONE = "none"  # override storage only; effective access uses None

DEFAULT_USERS_DB = "data/web_admin_users.db"

# Tab id → role → "rw" | "ro" | None (no access). Unlisted tabs = administrator only.
TAB_ACCESS: Dict[str, Dict[str, Optional[str]]] = {
    "home": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: ACCESS_RW,
    },
    # Host actions on Übersicht/System (default: administrator only).
    "host_update": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "host_reboot": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    "host_poweroff": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    # Übersicht System switches LoRa TX / MQTT (default: administrator only).
    "link_control": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    # Portal Lagebild (only enforced when [lagebild] access=users).
    "lagebild": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: None,
    },
    "dm": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: ACCESS_RW,
    },
    "group_dm": {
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
    "traceroute": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RW,
        ROLE_USER: ACCESS_RO,
    },
    "blitzwatch": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: None,
        ROLE_USER: None,
    },
    # Warnungsverwaltung: lesen = ansehen, schreiben = freigeben/bearbeiten.
    "warnings": {
        ROLE_ADMINISTRATOR: ACCESS_RW,
        ROLE_MANAGER: ACCESS_RO,
        ROLE_USER: None,
    },
    # Quellen, Tokens, Betriebsmodus und Sperre der Aussendung.
    "warnings_admin": {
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

# Areas editable per user in ACP (Benutzer tab itself is never delegable).
DELEGABLE_TABS: Tuple[str, ...] = tuple(t for t in TAB_ACCESS if t != "users")

TAB_LABELS_DE: Dict[str, str] = {
    "home": "Übersicht",
    "lagebild": "Lagebild (Portal)",
    "host_update": "Software Update",
    "host_reboot": "Neustarten",
    "host_poweroff": "Herunterfahren",
    "link_control": "LoRa TX / MQTT",
    "dm": "Mesh-DM",
    "group_dm": "Group-DM",
    "news": "News",
    "messages": "Kanal",
    "nodes": "NodeDB",
    "nodesettings": "Node Settings",
    "meshadmin": "Admin (Mesh)",
    "motd": "MOTD",
    "scheduler": "Scheduler",
    "channeltest": "Channel-Test",
    "traceroute": "Traceroute",
    "blitzwatch": "Blitzwatch",
    "warnings": "Warnungen",
    "warnings_admin": "Warnungen: Quellen & Sperre",
    "bbs": "BBS",
    "polls": "Umfragen",
    "settings": "Einstellungen",
    "api": "API",
    "banlist": "Banliste",
    "limits": "Limits",
    "logs": "Logs",
    "users": "Benutzer",
}

# Flask endpoint → (tab_id, force_write). force_write=True always needs write;
# force_write=False uses request method (POST/PUT/PATCH/DELETE → write).
ENDPOINT_TAB: Dict[str, Tuple[str, bool]] = {
    "choose": ("home", False),
    "api_admin_host_metrics": ("home", False),
    "api_admin_host_net_reset": ("home", True),
    "api_admin_link_status": ("home", False),
    "api_admin_link_control": ("link_control", True),
    "api_admin_host_poweroff": ("host_poweroff", True),
    "api_admin_host_reboot": ("host_reboot", True),
    "api_admin_host_update": ("host_update", True),
    "api_admin_host_update_status": ("host_update", False),
    "api_admin_host_update_log": ("host_update", False),
    "edit_dm": ("dm", False),
    # Alert-Text steht unter „Einstellungen“ und speist den Datei-Monitor (Aussendung).
    "edit_alert_text": ("settings", False),
    "edit": ("dm", False),
    # Die drei Mesh-Endpunkte bedienen Mesh-DM und Kanal-Chat; welches Recht gilt,
    # entscheidet enforce_endpoint_access je Anfrage (DM → dm, Kanal → messages).
    "api_mesh_messages": ("dm", False),
    "api_mesh_send": ("dm", True),
    "api_mesh_channels": ("dm", False),
    "group_dm_index": ("group_dm", False),
    "api_group_dm_list": ("group_dm", False),
    "api_group_dm_send": ("group_dm", True),
    "api_group_dm_presets": ("group_dm", False),
    "api_group_dm_preset_create": ("group_dm", True),
    "api_group_dm_preset_rename": ("group_dm", True),
    "api_group_dm_preset_nodes": ("group_dm", True),
    "api_group_dm_preset_delete": ("group_dm", True),
    "api_group_dm_cancel": ("group_dm", True),
    "api_group_dm_delete": ("group_dm", True),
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
    "traceroute_index": ("traceroute", False),
    "api_traceroute_status": ("traceroute", False),
    "api_traceroute_history": ("traceroute", False),
    "api_traceroute_start": ("traceroute", True),
    "blitzwatch_admin_index": ("blitzwatch", False),
    "warnings_admin_index": ("warnings", False),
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
    "bbs_group_dm_detail": ("bbs", False),
    "bbs_group_dm_node_detail": ("bbs", False),
    "bbs_group_dm_cancel": ("bbs", True),
    "bbs_group_dm_delete": ("bbs", True),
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
    "users_reset_permissions": ("users", True),
}

# Endpunkte ohne ACP-Recht: öffentliche Seiten, Login/Logout und Token-APIs.
# Jeder andere Endpunkt, der nicht in ENDPOINT_TAB steht, ist für angemeldete
# Nicht-Administratoren gesperrt. Eine neue Route gehört also in eine der beiden
# Listen (der Test test_every_route_is_classified prüft das).
PUBLIC_ENDPOINTS = frozenset(
    {
        "static",
        # Login / Logout
        "admin_login",
        "login_legacy_redirect",
        "logout",
        # Öffentliches Portal
        "index_dashboard",
        "public_bbs",
        "public_nodedb",
        "faq_help",
        "faq_pki_check",
        "commands_help",
        "impressum_page",
        "datenschutz_page",
        "blitzwatch_public",
        "antenna_public",
        "api_public_dashboard_live",
        # Lagebild: eigene Zugangsprüfung ([lagebild] access)
        "lagebild_page",
        "api_public_lagebild",
        "api_public_lagebild_tile",
        "api_public_lagebild_vector_glyphs",
        "api_public_lagebild_vector_sprite",
        "api_public_lagebild_vector_style",
        "api_public_lagebild_vector_tile",
        # Token-APIs (Service-Token bzw. Gateway-Token, keine Sitzung)
        "api_v1_dm",
        "api_v1_whoami",
        "warn_ingest",
        "warn_receiver_status",
        "warn_health",
        "warn_active",
    }
)

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ACCESS_LEVELS = frozenset({ACCESS_NONE, ACCESS_RO, ACCESS_RW})

_store_lock = threading.Lock()

_META_BOOTSTRAP_EPOCH = "bootstrap_session_epoch"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_role(role: str) -> Optional[str]:
    key = (role or "").strip().lower()
    return key if key in ROLES else None


def normalize_access_level(value: Any) -> Optional[str]:
    """Normalize stored/form access to none|ro|rw, or None if invalid."""
    if value is None:
        return None
    key = str(value).strip().lower()
    if key in ("", "null", "-"):
        return ACCESS_NONE
    return key if key in _ACCESS_LEVELS else None


def tab_access_for(role: str, tab_id: str) -> Optional[str]:
    """Return 'rw', 'ro', or None for the role preset (no per-user overrides)."""
    role_key = normalize_role(role) or ""
    mapping = TAB_ACCESS.get(tab_id)
    if mapping is None:
        return ACCESS_RW if role_key == ROLE_ADMINISTRATOR else None
    return mapping.get(role_key)


def role_preset_matrix(role: str) -> Dict[str, Optional[str]]:
    """Delegable-tab matrix for a role (preset defaults shown in the Benutzer UI)."""
    return {tab_id: tab_access_for(role, tab_id) for tab_id in DELEGABLE_TABS}


def parse_permissions_json(raw: Any) -> Dict[str, str]:
    """Parse overrides JSON → {tab_id: none|ro|rw}. Invalid/unknown keys dropped."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        data = raw
    else:
        text = str(raw).strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
    out: Dict[str, str] = {}
    for key, value in data.items():
        tab_id = str(key).strip()
        if tab_id not in DELEGABLE_TABS:
            continue
        level = normalize_access_level(value)
        if level is None:
            continue
        out[tab_id] = level
    return out


def serialize_permissions(overrides: Optional[Dict[str, str]]) -> Optional[str]:
    """Serialize overrides dict to JSON text, or None when empty (role default)."""
    clean = parse_permissions_json(overrides or {})
    if not clean:
        return None
    # Stable key order for nicer diffs / tests.
    ordered = {tab: clean[tab] for tab in DELEGABLE_TABS if tab in clean}
    return json.dumps(ordered, separators=(",", ":"), ensure_ascii=False)


def effective_matrix_for_display(
    role: str,
    overrides: Optional[Dict[str, str]] = None,
    *,
    is_bootstrap: bool = False,
) -> Dict[str, Optional[str]]:
    """Absolute access map for UI checkboxes (delegable tabs only)."""
    return {
        tab_id: effective_tab_access(
            role, tab_id, overrides, is_bootstrap=is_bootstrap
        )
        for tab_id in DELEGABLE_TABS
    }


def role_presets_json_for_ui() -> str:
    """Embed manager/user/admin presets for client-side role-change refill."""
    payload = {
        role: {
            tab: (level if level is not None else ACCESS_NONE)
            for tab, level in role_preset_matrix(role).items()
        }
        for role in ROLES
    }
    return json.dumps(payload, ensure_ascii=False)


def permissions_deltas_from_absolute(
    role: str, absolute: Dict[str, Optional[str]]
) -> Dict[str, str]:
    """Keep only tabs that differ from the role preset (absolute None → none)."""
    preset = role_preset_matrix(role)
    deltas: Dict[str, str] = {}
    for tab_id in DELEGABLE_TABS:
        if tab_id not in absolute:
            continue
        desired = absolute[tab_id]
        desired_level = ACCESS_NONE if desired is None else normalize_access_level(desired)
        if desired_level is None:
            continue
        preset_level = preset.get(tab_id)
        preset_stored = ACCESS_NONE if preset_level is None else preset_level
        if desired_level != preset_stored:
            deltas[tab_id] = desired_level
    return deltas


def parse_permissions_from_form(form: Any) -> Dict[str, Optional[str]]:
    """Read checkbox form fields into absolute access map (tab → rw|ro|None)."""
    absolute: Dict[str, Optional[str]] = {}
    for tab_id in DELEGABLE_TABS:
        access_on = False
        ro_on = False
        try:
            access_on = form.get(f"perm_access_{tab_id}") in ("1", "on", "true", "True")
            ro_on = form.get(f"perm_ro_{tab_id}") in ("1", "on", "true", "True")
        except Exception:
            access_on = False
            ro_on = False
        if not access_on:
            absolute[tab_id] = None
        elif ro_on:
            absolute[tab_id] = ACCESS_RO
        else:
            absolute[tab_id] = ACCESS_RW
    return absolute


def effective_tab_access(
    role: str,
    tab_id: str,
    overrides: Optional[Dict[str, str]] = None,
    *,
    is_bootstrap: bool = False,
) -> Optional[str]:
    """Resolve effective access: bootstrap/admin full; users never via override; else preset+overrides."""
    role_key = normalize_role(role) or ROLE_USER
    # Config bootstrap and role administrator always have full ACP access.
    if is_bootstrap or role_key == ROLE_ADMINISTRATOR:
        if tab_id == "users" or tab_id in TAB_ACCESS:
            return ACCESS_RW
        return ACCESS_RW  # unknown ACP tabs stay admin-only full access
    # Benutzer tab is administrator-only and not delegable.
    if tab_id == "users":
        return None
    ov = overrides or {}
    if tab_id in ov:
        level = normalize_access_level(ov[tab_id])
        if level is None or level == ACCESS_NONE:
            return None
        return level
    return tab_access_for(role_key, tab_id)


def can_access_tab(
    role: str,
    tab_id: str,
    overrides: Optional[Dict[str, str]] = None,
    *,
    is_bootstrap: bool = False,
) -> bool:
    return effective_tab_access(role, tab_id, overrides, is_bootstrap=is_bootstrap) is not None


def can_write_tab(
    role: str,
    tab_id: str,
    overrides: Optional[Dict[str, str]] = None,
    *,
    is_bootstrap: bool = False,
) -> bool:
    return (
        effective_tab_access(role, tab_id, overrides, is_bootstrap=is_bootstrap) == ACCESS_RW
    )


def tabs_for_role(
    role: str,
    tabs: Iterable[Tuple[str, str, str]],
    overrides: Optional[Dict[str, str]] = None,
    *,
    is_bootstrap: bool = False,
) -> List[Tuple[str, str, str]]:
    return [
        t
        for t in tabs
        if can_access_tab(role, t[0], overrides, is_bootstrap=is_bootstrap)
    ]


def tabs_for_user(
    user: "AdminUser", tabs: Iterable[Tuple[str, str, str]]
) -> List[Tuple[str, str, str]]:
    return [t for t in tabs if user.can_access(t[0])]


class AdminUser(UserMixin):
    """Flask-Login user with ACP role and optional per-tab permission overrides."""

    def __init__(
        self,
        *,
        uid: str,
        username: str,
        role: str,
        is_bootstrap: bool = False,
        enabled: bool = True,
        db_id: Optional[int] = None,
        permissions: Optional[Dict[str, str]] = None,
        session_epoch: int = 0,
    ) -> None:
        # Zähler aus der Benutzer-DB; steigt bei Logout und Passwortwechsel und
        # macht damit ältere Sitzungen ungültig (siehe session_stamp).
        self.session_epoch = int(session_epoch or 0)
        self.id = uid
        self.username = username
        self.role = normalize_role(role) or ROLE_USER
        self.is_bootstrap = bool(is_bootstrap)
        self.enabled = bool(enabled)
        self.db_id = db_id
        # Overrides only (empty → pure role preset). Ignored for bootstrap/admin.
        self.permissions: Dict[str, str] = parse_permissions_json(permissions or {})

    @property
    def role_label(self) -> str:
        return ROLE_LABELS_DE.get(self.role, self.role)

    def tab_access(self, tab_id: str) -> Optional[str]:
        return effective_tab_access(
            self.role,
            tab_id,
            self.permissions,
            is_bootstrap=self.is_bootstrap,
        )

    def can_access(self, tab_id: str) -> bool:
        return self.tab_access(tab_id) is not None

    def can_write(self, tab_id: str) -> bool:
        return self.tab_access(tab_id) == ACCESS_RW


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
                        permissions_json TEXT,
                        UNIQUE(username)
                    )
                    """
                )
                # Compatible migration for DBs created before permissions_json existed.
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(web_users)").fetchall()
                }
                if "permissions_json" not in cols:
                    conn.execute(
                        "ALTER TABLE web_users ADD COLUMN permissions_json TEXT"
                    )
                # Sitzungszähler je Benutzer (Logout / Passwortwechsel beenden Sitzungen).
                if "session_epoch" not in cols:
                    conn.execute(
                        "ALTER TABLE web_users ADD COLUMN session_epoch "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                # Kleine Schlüssel/Wert-Tabelle, u. a. für den Sitzungszähler des
                # Bootstrap-Admins (der keine Zeile in web_users hat).
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS web_meta ("
                    "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["permissions"] = parse_permissions_json(data.get("permissions_json"))
        return data

    def list_users(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, username, role, enabled, created_at, updated_at, permissions_json "
                "FROM web_users ORDER BY username COLLATE NOCASE"
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def get_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, username, password_hash, role, enabled, created_at, updated_at, "
                "permissions_json, session_epoch FROM web_users WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            return self._row_to_dict(row) if row else None
        finally:
            conn.close()

    def get_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        name = (username or "").strip()
        if not name:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, username, password_hash, role, enabled, created_at, updated_at, "
                "permissions_json, session_epoch FROM web_users WHERE username = ? COLLATE NOCASE",
                (name,),
            ).fetchone()
            return self._row_to_dict(row) if row else None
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
        permissions: Optional[Dict[str, str]] = None,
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
        # Administrators always use the full preset; no per-user overrides stored.
        if role_key == ROLE_ADMINISTRATOR:
            perms_json = None
        else:
            perms_json = serialize_permissions(permissions)
        now = utc_now_iso()
        pw_hash = generate_password_hash(password)
        with _store_lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO web_users (username, password_hash, role, enabled, "
                    "created_at, updated_at, permissions_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, pw_hash, role_key, 1 if enabled else 0, now, now, perms_json),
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
        permissions: Optional[Dict[str, str]] = None,
        clear_permissions: bool = False,
        update_permissions: bool = False,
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
        epoch_step = 0
        if password is not None and password != "":
            if len(password) < 8:
                return False, "Passwort muss mindestens 8 Zeichen haben."
            pw_hash = generate_password_hash(password)
            # Neues Passwort beendet alle bestehenden Sitzungen dieses Benutzers.
            epoch_step = 1
        # Permissions: administrator role always clears overrides; otherwise
        # update only when explicitly requested (form save / reset).
        if new_role == ROLE_ADMINISTRATOR or clear_permissions:
            perms_json: Optional[str] = None
        elif update_permissions:
            perms_json = serialize_permissions(permissions)
        else:
            perms_json = row.get("permissions_json")
            if isinstance(perms_json, str) and not perms_json.strip():
                perms_json = None
        now = utc_now_iso()
        with _store_lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE web_users SET role = ?, enabled = ?, password_hash = ?, "
                    "permissions_json = ?, updated_at = ?, "
                    "session_epoch = session_epoch + ? WHERE id = ?",
                    (new_role, new_enabled, pw_hash, perms_json, now, epoch_step, int(user_id)),
                )
                conn.commit()
                return True, "Benutzer gespeichert."
            finally:
                conn.close()

    def bump_session_epoch(self, user_id: int) -> None:
        """Alle Sitzungen eines DB-Benutzers beenden (Logout)."""
        with _store_lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE web_users SET session_epoch = session_epoch + 1 WHERE id = ?",
                    (int(user_id),),
                )
                conn.commit()
            finally:
                conn.close()

    def bootstrap_session_epoch(self) -> int:
        """Sitzungszähler des Bootstrap-Admins (steigt bei dessen Logout)."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM web_meta WHERE key = ?", (_META_BOOTSTRAP_EPOCH,)
            ).fetchone()
        finally:
            conn.close()
        try:
            return int(row["value"]) if row else 0
        except (TypeError, ValueError):
            return 0

    def bump_bootstrap_session_epoch(self) -> None:
        """Alle Sitzungen des Bootstrap-Admins beenden (Logout)."""
        with _store_lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT value FROM web_meta WHERE key = ?", (_META_BOOTSTRAP_EPOCH,)
                ).fetchone()
                try:
                    current = int(row["value"]) if row else 0
                except (TypeError, ValueError):
                    current = 0
                conn.execute(
                    "INSERT OR REPLACE INTO web_meta (key, value) VALUES (?, ?)",
                    (_META_BOOTSTRAP_EPOCH, str(current + 1)),
                )
                conn.commit()
            finally:
                conn.close()

    def reset_permissions(self, user_id: int) -> Tuple[bool, str]:
        """Clear per-user overrides so the role preset applies again."""
        return self.update_user(user_id, clear_permissions=True)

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
            # Gleicher Rechenaufwand wie bei einem vorhandenen Benutzer, damit die
            # Antwortzeit nicht verrät, ob es den Namen gibt.
            check_password_hash(_dummy_password_hash(), password or "")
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
            permissions=row.get("permissions") or {},
            session_epoch=int(row.get("session_epoch") or 0),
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
            permissions=row.get("permissions") or {},
            session_epoch=int(row.get("session_epoch") or 0),
        )


# Sitzungsschlüssel für den Stempel aus session_stamp()
SESSION_STAMP_KEY = "_hb_stamp"


def session_stamp(
    user: AdminUser,
    *,
    store: WebUserStore,
    bootstrap_password: str,
    secret_key: Any,
) -> str:
    """Stempel, der beim Login in die Sitzung kommt und bei jedem Request passen muss.

    DB-Benutzer: Zähler aus der Benutzer-DB (steigt bei Logout und Passwortwechsel).
    Bootstrap-Admin: HMAC über Benutzername, Passwort (wie konfiguriert) und den
    Logout-Zähler. Ein geändertes Bootstrap-Passwort beendet so alle alten
    Sitzungen. Das Sitzungs-Cookie ist nur signiert, nicht verschlüsselt; der
    HMAC mit dem Session-Secret gibt das Passwort nicht preis.
    """
    if getattr(user, "is_bootstrap", False):
        key = secret_key if isinstance(secret_key, bytes) else str(secret_key or "").encode("utf-8")
        msg = "\0".join(
            ("hb-session", str(user.username), str(bootstrap_password or ""),
             str(store.bootstrap_session_epoch()))
        ).encode("utf-8")
        return "cfg:" + hmac.new(key, msg, hashlib.sha256).hexdigest()[:32]
    return f"db:{int(getattr(user, 'session_epoch', 0) or 0)}"


def session_stamp_ok(stored: Any, expected: str) -> bool:
    """True, wenn der Stempel der Sitzung zum aktuellen Stand des Benutzers passt."""
    if not isinstance(stored, str) or not stored or not expected:
        return False
    return hmac.compare_digest(stored.encode("utf-8"), expected.encode("utf-8"))


_DUMMY_PASSWORD_HASH: Optional[str] = None


def _dummy_password_hash() -> str:
    """Hash eines Zufallswerts im selben Verfahren wie echte Benutzer-Passwörter."""
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(24))
    return _DUMMY_PASSWORD_HASH


_HASH_PREFIXES = ("pbkdf2:", "scrypt:", "argon2:")


def is_password_hash(value: str) -> bool:
    """True if value looks like a Werkzeug password hash (not plaintext)."""
    v = (value or "").strip()
    return bool(v) and v.startswith(_HASH_PREFIXES)


def timing_safe_str_eq(left: str, right: str) -> bool:
    """Constant-time string compare; different lengths still do a dummy digest."""
    a = (left or "").encode("utf-8")
    b = (right or "").encode("utf-8")
    if len(a) != len(b):
        hmac.compare_digest(a, a)
        return False
    return hmac.compare_digest(a, b)


def passwords_match(stored: str, provided: str) -> bool:
    """Match bootstrap/config password: Werkzeug-Hash oder Klartext (timing-safe).

    Bestehende Klartext-Passwörter in config.ini / Env bleiben gültig. Optional
    kann ``password`` ein ``pbkdf2:``/``scrypt:``/``argon2:``-Hash sein.
    """
    stored_s = stored or ""
    provided_s = provided or ""
    if not stored_s:
        return False
    if is_password_hash(stored_s):
        try:
            return bool(check_password_hash(stored_s, provided_s))
        except Exception:
            return False
    return timing_safe_str_eq(stored_s, provided_s)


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
    if u == boot_u and passwords_match(boot_p, p):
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
    """Return a Flask response if access is denied, else None.

    Uses the logged-in user's effective permission (role preset + overrides).
    Bootstrap / role administrator always resolve to full access.
    """
    if not current_user.is_authenticated:
        return None
    tab_fn = getattr(current_user, "tab_access", None)
    if callable(tab_fn):
        access = tab_fn(tab_id)
    else:
        role = getattr(current_user, "role", None) or ROLE_USER
        overrides = getattr(current_user, "permissions", None) or {}
        is_boot = bool(getattr(current_user, "is_bootstrap", False))
        access = effective_tab_access(role, tab_id, overrides, is_bootstrap=is_boot)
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


def _is_administrator(user: Any) -> bool:
    return bool(getattr(user, "is_bootstrap", False)) or (
        getattr(user, "role", "") == ROLE_ADMINISTRATOR
    )


def _truthy_form_flag(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _mesh_endpoint_denied(endpoint: str) -> Optional[Any]:
    """Recht für die gemeinsamen Mesh-Endpunkte: DM → ``dm``, Kanal → ``messages``."""
    if endpoint == "api_mesh_send":
        form = request.form
        # Gleiche Entscheidung wie in der Route: Empfänger oder BBS-DM = Direktnachricht.
        is_dm = (
            (form.get("kind") or "").strip().lower() == "dm"
            or bool((form.get("dest_node") or "").strip())
            or _truthy_form_flag(form.get("bbs_dm"))
        )
        return check_tab_access("dm" if is_dm else "messages", write=True)
    if endpoint == "api_mesh_messages":
        kind = (request.args.get("kind") or "").strip().lower()
        if kind == "dm":
            return check_tab_access("dm")
        if kind == "channel":
            return check_tab_access("messages")
        # Ohne Filter kommen DMs und Kanalnachrichten zurück: beide Rechte nötig.
        return check_tab_access("dm") or check_tab_access("messages")
    # api_mesh_channels: Kanalliste für beide Tabs
    if current_user.can_access("dm") or current_user.can_access("messages"):
        return None
    return check_tab_access("messages")


def enforce_endpoint_access(endpoint: Optional[str]) -> Optional[Any]:
    """before_request helper: Rechteprüfung für angemeldete Benutzer.

    ACP-Endpunkte stehen in ``ENDPOINT_TAB`` und brauchen das dort genannte
    Recht. Öffentliche Seiten, Login/Logout und Token-APIs stehen in
    ``PUBLIC_ENDPOINTS`` und bleiben für alle offen, auch für angemeldete
    Manager/User. Alles andere (eine Route, die in keiner der beiden Listen
    steht) ist nur für Administratoren erreichbar.
    """
    if not endpoint or endpoint in PUBLIC_ENDPOINTS:
        return None
    if not current_user.is_authenticated:
        return None
    # Shared node picker: Mesh-DM and Group-DM both need the list.
    if endpoint == "api_mesh_nodes":
        need_write = request.method in _WRITE_METHODS
        if current_user.can_access("dm") or current_user.can_access("group_dm"):
            if need_write and not (
                current_user.can_write("dm") or current_user.can_write("group_dm")
            ):
                return deny_access(write=True)
            return None
        return check_tab_access("dm", write=need_write)

    if endpoint in ("api_mesh_send", "api_mesh_messages", "api_mesh_channels"):
        return _mesh_endpoint_denied(endpoint)

    mapped = ENDPOINT_TAB.get(endpoint)
    if mapped is None:
        # Weder ACP-Recht noch öffentlich eingetragen: nur Administratoren.
        if _is_administrator(current_user):
            return None
        return deny_access(write=request.method in _WRITE_METHODS)
    tab_id, force_write = mapped
    need_write = True if force_write else (request.method in _WRITE_METHODS)
    return check_tab_access(tab_id, write=need_write)


def resolve_users_db_path(configured: Optional[str] = None) -> str:
    rel = (configured or "").strip() or DEFAULT_USERS_DB
    return path_in_repo(rel)


# Legacy Node-Settings session key — still accepted so open tabs after update keep working.
_LEGACY_NODE_CSRF_SESSION_KEY = "node_settings_csrf"

# Endpoints that must accept unauthenticated / non-session POSTs without CSRF.
CSRF_EXEMPT_ENDPOINTS = frozenset(
    {
        "admin_login",
        "faq_pki_check",
        "blitzwatch_public",
        "api_v1_dm",
        # Ingest der Warn-Gateways: Bearer-Token je Gateway, keine Sitzung
        "warn_ingest",
        "warn_receiver_status",
    }
)

CSRF_FAIL_MESSAGE = (
    "Sicherheits-Token fehlt oder ist abgelaufen — bitte die Seite neu laden und erneut versuchen."
)


def ensure_csrf_token(session: Any) -> str:
    token = session.get(CSRF_SESSION_KEY)
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def _csrf_expected_tokens(session: Any) -> List[str]:
    out: List[str] = []
    for key in (CSRF_SESSION_KEY, _LEGACY_NODE_CSRF_SESSION_KEY):
        token = session.get(key)
        if isinstance(token, str) and token:
            out.append(token)
    return out


def _csrf_sent_value(form: Any = None, req: Any = None) -> str:
    sent = ""
    if form is not None:
        try:
            sent = form.get(CSRF_FIELD) or ""
        except Exception:
            sent = ""
    if sent or req is None:
        return str(sent or "")
    try:
        sent = (req.form.get(CSRF_FIELD) if req.form is not None else "") or ""
    except Exception:
        sent = ""
    if not sent:
        try:
            sent = req.headers.get("X-CSRF-Token") or req.headers.get("X-CSRFToken") or ""
        except Exception:
            sent = ""
    if not sent:
        try:
            payload = req.get_json(silent=True) or {}
            if isinstance(payload, dict):
                sent = payload.get(CSRF_FIELD) or payload.get("csrfToken") or ""
        except Exception:
            sent = ""
    return str(sent or "")


def _csrf_matches(session: Any, sent: str) -> bool:
    if not sent:
        return False
    for expected in _csrf_expected_tokens(session):
        if len(expected) == len(sent) and hmac.compare_digest(expected, sent):
            return True
    return False


def csrf_ok(session: Any, form: Any) -> bool:
    return _csrf_matches(session, _csrf_sent_value(form=form))


def csrf_ok_request(session: Any, req: Any) -> bool:
    """Accept CSRF from form field, JSON body, or ``X-CSRF-Token`` header."""
    return _csrf_matches(session, _csrf_sent_value(req=req))


def _same_origin_path(referrer: Optional[str]) -> Optional[str]:
    """Pfad (mit Query) des Referers, wenn er auf dieses Portal zeigt, sonst None.

    Der Referer kommt vom Client; eine fremde Adresse darin darf nicht Ziel
    einer Umleitung werden.
    """
    if not referrer:
        return None
    try:
        parts = urlsplit(referrer)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    if parts.netloc.lower() != (request.host or "").lower():
        return None
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return None
    return path + (f"?{parts.query}" if parts.query else "")


def csrf_failure_response():
    """Clear reload hint (JSON for APIs, flash+redirect for HTML forms)."""
    if _wants_json():
        return jsonify({"ok": False, "error": CSRF_FAIL_MESSAGE, "csrf_required": True}), 400
    flash(CSRF_FAIL_MESSAGE, "error")
    back = _same_origin_path(request.referrer)
    if back:
        return redirect(back)
    if current_user.is_authenticated:
        return redirect(url_for("choose"))
    return redirect(url_for("admin_login"))


def enforce_mutating_csrf(session: Any, req: Any):
    """before_request helper: require CSRF on authenticated state-changing requests."""
    method = (req.method or "GET").upper()
    if method in ("GET", "HEAD", "OPTIONS"):
        return None
    endpoint = req.endpoint or ""
    if endpoint in CSRF_EXEMPT_ENDPOINTS:
        return None
    if not getattr(current_user, "is_authenticated", False):
        return None
    if csrf_ok_request(session, req):
        return None
    return csrf_failure_response()
