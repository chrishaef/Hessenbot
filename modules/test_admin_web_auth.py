#!/usr/bin/env python3
# Unit tests: ACP roles, capability matrix, SQLite user store, login order.
# Run: python -m pytest modules/test_admin_web_auth.py -q

from __future__ import annotations

import os
import tempfile
import unittest

from modules import admin_web_auth as awa


class CapabilityMatrixTests(unittest.TestCase):
    def test_administrator_has_all_known_tabs_rw(self):
        for tab_id in awa.TAB_ACCESS:
            self.assertEqual(
                awa.tab_access_for(awa.ROLE_ADMINISTRATOR, tab_id),
                awa.ACCESS_RW,
                tab_id,
            )

    def test_manager_matrix(self):
        self.assertEqual(awa.tab_access_for(awa.ROLE_MANAGER, "news"), awa.ACCESS_RW)
        self.assertEqual(awa.tab_access_for(awa.ROLE_MANAGER, "banlist"), awa.ACCESS_RO)
        self.assertEqual(awa.tab_access_for(awa.ROLE_MANAGER, "limits"), awa.ACCESS_RO)
        self.assertEqual(awa.tab_access_for(awa.ROLE_MANAGER, "nodes"), awa.ACCESS_RO)
        self.assertEqual(awa.tab_access_for(awa.ROLE_MANAGER, "traceroute"), awa.ACCESS_RW)
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "users"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "settings"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "host_update"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "host_reboot"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "host_poweroff"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "link_control"))
        self.assertTrue(awa.can_write_tab(awa.ROLE_MANAGER, "bbs"))
        self.assertTrue(awa.can_write_tab(awa.ROLE_MANAGER, "traceroute"))
        self.assertFalse(awa.can_write_tab(awa.ROLE_MANAGER, "banlist"))

    def test_user_matrix(self):
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "dm"), awa.ACCESS_RW)
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "messages"), awa.ACCESS_RW)
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "nodes"), awa.ACCESS_RO)
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "traceroute"), awa.ACCESS_RO)
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "news"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "banlist"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "host_update"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "host_reboot"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "host_poweroff"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "link_control"))
        self.assertFalse(awa.can_write_tab(awa.ROLE_USER, "nodes"))
        self.assertFalse(awa.can_write_tab(awa.ROLE_USER, "traceroute"))

    def test_host_action_tabs_in_matrix(self):
        for tab_id, label in (
            ("host_update", "Software Update"),
            ("host_reboot", "Neustarten"),
            ("host_poweroff", "Herunterfahren"),
            ("link_control", "LoRa TX / MQTT"),
        ):
            self.assertIn(tab_id, awa.DELEGABLE_TABS)
            self.assertEqual(awa.TAB_LABELS_DE[tab_id], label)
            self.assertEqual(
                awa.tab_access_for(awa.ROLE_ADMINISTRATOR, tab_id), awa.ACCESS_RW
            )
            self.assertTrue(awa.can_write_tab(awa.ROLE_ADMINISTRATOR, tab_id))
            # Existing non-admins keep no host/link rights unless explicitly overridden.
            self.assertFalse(awa.can_write_tab(awa.ROLE_MANAGER, tab_id))
            self.assertFalse(awa.can_write_tab(awa.ROLE_USER, tab_id))
        self.assertEqual(
            awa.ENDPOINT_TAB["api_admin_host_update"], ("host_update", True)
        )
        self.assertEqual(
            awa.ENDPOINT_TAB["api_admin_host_reboot"], ("host_reboot", True)
        )
        self.assertEqual(
            awa.ENDPOINT_TAB["api_admin_host_poweroff"], ("host_poweroff", True)
        )
        self.assertEqual(
            awa.ENDPOINT_TAB["api_admin_host_update_status"], ("host_update", False)
        )
        self.assertEqual(
            awa.ENDPOINT_TAB["api_admin_host_update_log"], ("host_update", False)
        )
        self.assertEqual(
            awa.ENDPOINT_TAB["api_admin_link_control"], ("link_control", True)
        )

    def test_host_rights_can_be_delegated_via_override(self):
        ov = {"host_reboot": awa.ACCESS_RW, "link_control": awa.ACCESS_RW}
        self.assertTrue(awa.can_write_tab(awa.ROLE_MANAGER, "host_reboot", ov))
        self.assertTrue(awa.can_write_tab(awa.ROLE_MANAGER, "link_control", ov))
        self.assertFalse(awa.can_write_tab(awa.ROLE_MANAGER, "host_poweroff", ov))
        self.assertIsNone(awa.effective_tab_access(awa.ROLE_MANAGER, "host_update", ov))

    def test_unknown_tab_admin_only(self):
        self.assertEqual(
            awa.tab_access_for(awa.ROLE_ADMINISTRATOR, "future_tab"),
            awa.ACCESS_RW,
        )
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "future_tab"))

    def test_tabs_for_role_filters(self):
        tabs = [
            ("home", "Übersicht", "choose"),
            ("users", "Benutzer", "users_index"),
            ("dm", "Mesh-DM", "edit_dm"),
        ]
        user_tabs = [t[0] for t in awa.tabs_for_role(awa.ROLE_USER, tabs)]
        self.assertEqual(user_tabs, ["home", "dm"])


class WebUserStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "users.db")
        self.store = awa.WebUserStore(self.db)

    def test_create_hash_verify_and_login(self):
        ok, msg, uid = self.store.create_user(
            username="Manager1",
            password="secret123",
            role=awa.ROLE_MANAGER,
        )
        self.assertTrue(ok, msg)
        self.assertIsNotNone(uid)
        row = self.store.get_by_id(uid)
        self.assertIsNotNone(row)
        self.assertNotEqual(row["password_hash"], "secret123")
        self.assertNotIn("secret123", row["password_hash"])

        user = self.store.verify_login("manager1", "secret123")
        self.assertIsNotNone(user)
        self.assertEqual(user.role, awa.ROLE_MANAGER)
        self.assertEqual(user.username, "Manager1")
        self.assertFalse(user.is_bootstrap)
        self.assertTrue(user.id.startswith("db:"))

        self.assertIsNone(self.store.verify_login("manager1", "wrong"))

    def test_disabled_user_cannot_login_or_load(self):
        ok, _, uid = self.store.create_user(
            username="locked",
            password="secret123",
            role=awa.ROLE_USER,
            enabled=True,
        )
        self.assertTrue(ok)
        self.store.update_user(uid, enabled=False)
        self.assertIsNone(self.store.verify_login("locked", "secret123"))
        loaded = self.store.load_admin_user(awa.db_user_id(uid))
        self.assertIsNone(loaded)

    def test_reserved_bootstrap_username(self):
        ok, msg, uid = self.store.create_user(
            username="admin",
            password="secret123",
            role=awa.ROLE_USER,
            reserved_usernames=["admin"],
        )
        self.assertFalse(ok)
        self.assertIsNone(uid)
        self.assertIn("reserviert", msg.lower())

    def test_username_unique_case_insensitive(self):
        ok, _, _ = self.store.create_user(
            username="Alice", password="secret123", role=awa.ROLE_USER
        )
        self.assertTrue(ok)
        ok2, msg, _ = self.store.create_user(
            username="alice", password="secret123", role=awa.ROLE_USER
        )
        self.assertFalse(ok2)
        self.assertIn("vergeben", msg.lower())

    def test_update_password_optional(self):
        ok, _, uid = self.store.create_user(
            username="bob", password="secret123", role=awa.ROLE_USER
        )
        self.assertTrue(ok)
        self.store.update_user(uid, role=awa.ROLE_MANAGER, password=None)
        user = self.store.verify_login("bob", "secret123")
        self.assertIsNotNone(user)
        self.assertEqual(user.role, awa.ROLE_MANAGER)
        self.store.update_user(uid, password="newsecret9")
        self.assertIsNone(self.store.verify_login("bob", "secret123"))
        self.assertIsNotNone(self.store.verify_login("bob", "newsecret9"))


class AuthenticateOrderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = awa.WebUserStore(os.path.join(self.tmp.name, "u.db"))

    def test_bootstrap_wins_over_db_same_name(self):
        # Should not create colliding name; authenticate still prefers bootstrap.
        user = awa.authenticate(
            username="admin",
            password="boot-pass",
            bootstrap_username="admin",
            bootstrap_password="boot-pass",
            store=self.store,
        )
        self.assertIsNotNone(user)
        self.assertTrue(user.is_bootstrap)
        self.assertEqual(user.role, awa.ROLE_ADMINISTRATOR)
        self.assertTrue(user.id.startswith("cfg:"))

    def test_db_user_when_bootstrap_mismatch(self):
        self.store.create_user(
            username="ops", password="secret123", role=awa.ROLE_MANAGER
        )
        user = awa.authenticate(
            username="ops",
            password="secret123",
            bootstrap_username="admin",
            bootstrap_password="boot-pass",
            store=self.store,
        )
        self.assertIsNotNone(user)
        self.assertFalse(user.is_bootstrap)
        self.assertEqual(user.role, awa.ROLE_MANAGER)

    def test_wrong_credentials(self):
        self.assertIsNone(
            awa.authenticate(
                username="admin",
                password="nope",
                bootstrap_username="admin",
                bootstrap_password="boot-pass",
                store=self.store,
            )
        )

    def test_user_loader_legacy_admin_id(self):
        u = awa.resolve_user_loader(
            "admin", bootstrap_username="admin", store=self.store
        )
        self.assertIsNotNone(u)
        self.assertTrue(u.is_bootstrap)

    def test_user_loader_disabled_db(self):
        ok, _, uid = self.store.create_user(
            username="x", password="secret123", role=awa.ROLE_USER
        )
        self.assertTrue(ok)
        self.store.update_user(uid, enabled=False)
        self.assertIsNone(
            awa.resolve_user_loader(
                awa.db_user_id(uid),
                bootstrap_username="admin",
                store=self.store,
            )
        )


class PermissionOverrideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "users.db")
        self.store = awa.WebUserStore(self.db)

    def test_effective_override_grant_and_revoke(self):
        # User preset: no news; override grants RO news and revokes dm.
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "news"))
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "dm"), awa.ACCESS_RW)
        ov = {"news": awa.ACCESS_RO, "dm": awa.ACCESS_NONE}
        self.assertEqual(
            awa.effective_tab_access(awa.ROLE_USER, "news", ov), awa.ACCESS_RO
        )
        self.assertFalse(awa.can_write_tab(awa.ROLE_USER, "news", ov))
        self.assertIsNone(awa.effective_tab_access(awa.ROLE_USER, "dm", ov))
        self.assertEqual(
            awa.effective_tab_access(awa.ROLE_USER, "messages", ov), awa.ACCESS_RW
        )

    def test_users_tab_never_delegable(self):
        ov = {"users": awa.ACCESS_RW, "news": awa.ACCESS_RW}
        self.assertIsNone(awa.effective_tab_access(awa.ROLE_MANAGER, "users", ov))
        self.assertIsNone(awa.effective_tab_access(awa.ROLE_USER, "users", ov))
        self.assertEqual(
            awa.effective_tab_access(awa.ROLE_ADMINISTRATOR, "users", ov),
            awa.ACCESS_RW,
        )

    def test_administrator_and_bootstrap_ignore_overrides(self):
        ov = {"news": awa.ACCESS_NONE, "home": awa.ACCESS_RO}
        self.assertEqual(
            awa.effective_tab_access(awa.ROLE_ADMINISTRATOR, "news", ov),
            awa.ACCESS_RW,
        )
        self.assertEqual(
            awa.effective_tab_access(
                awa.ROLE_USER, "news", ov, is_bootstrap=True
            ),
            awa.ACCESS_RW,
        )
        boot = awa.make_bootstrap_user("admin")
        boot.permissions = ov
        self.assertTrue(boot.can_write("news"))
        self.assertTrue(boot.can_write("users"))

    def test_deltas_and_serialize_roundtrip(self):
        absolute = awa.role_preset_matrix(awa.ROLE_MANAGER)
        absolute["banlist"] = awa.ACCESS_RW  # upgrade from RO
        absolute["news"] = None  # revoke
        deltas = awa.permissions_deltas_from_absolute(awa.ROLE_MANAGER, absolute)
        self.assertEqual(deltas.get("banlist"), awa.ACCESS_RW)
        self.assertEqual(deltas.get("news"), awa.ACCESS_NONE)
        self.assertNotIn("nodes", deltas)  # still RO like preset
        raw = awa.serialize_permissions(deltas)
        self.assertIsNotNone(raw)
        parsed = awa.parse_permissions_json(raw)
        self.assertEqual(parsed["banlist"], awa.ACCESS_RW)
        self.assertEqual(parsed["news"], awa.ACCESS_NONE)

    def test_store_migration_and_permissions_persist(self):
        # Simulate pre-migration DB without permissions_json (separate file).
        import sqlite3

        legacy_db = os.path.join(self.tmp.name, "legacy_users.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
            CREATE TABLE web_users (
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
        conn.execute(
            "INSERT INTO web_users (username, password_hash, role, enabled, created_at, updated_at) "
            "VALUES ('legacy', 'x', 'user', 1, '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z')"
        )
        conn.commit()
        conn.close()

        store = awa.WebUserStore(legacy_db)
        row = store.get_by_username("legacy")
        self.assertIsNotNone(row)
        self.assertEqual(row["permissions"], {})

        ok, _, uid = store.create_user(
            username="ops",
            password="secret123",
            role=awa.ROLE_USER,
            permissions={"news": awa.ACCESS_RW, "dm": awa.ACCESS_NONE},
        )
        self.assertTrue(ok)
        loaded = store.load_admin_user(awa.db_user_id(uid))
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded.can_access("news"))
        self.assertTrue(loaded.can_write("news"))
        self.assertFalse(loaded.can_access("dm"))

        store.reset_permissions(uid)
        loaded2 = store.load_admin_user(awa.db_user_id(uid))
        self.assertFalse(loaded2.can_access("news"))
        self.assertTrue(loaded2.can_access("dm"))

    def test_admin_role_clears_stored_overrides(self):
        ok, _, uid = self.store.create_user(
            username="temp",
            password="secret123",
            role=awa.ROLE_USER,
            permissions={"news": awa.ACCESS_RW},
        )
        self.assertTrue(ok)
        self.store.update_user(
            uid, role=awa.ROLE_ADMINISTRATOR, update_permissions=True, permissions={"news": awa.ACCESS_NONE}
        )
        row = self.store.get_by_id(uid)
        self.assertEqual(row["permissions"], {})
        user = self.store.load_admin_user(awa.db_user_id(uid))
        self.assertTrue(user.can_write("news"))
        self.assertTrue(user.can_access("users"))


class EnforceEndpointAccessTests(unittest.TestCase):
    """Unit: unmapped (public) endpoints are not role-gated."""

    def test_unmapped_public_endpoint_allowed_for_non_admin(self):
        from flask import Flask
        from flask_login import LoginManager, login_user

        app = Flask(__name__)
        app.secret_key = "test"
        lm = LoginManager(app)
        lm.user_loader(lambda uid: None)
        user = awa.AdminUser(
            uid="db:1",
            username="u",
            role=awa.ROLE_USER,
            is_bootstrap=False,
        )
        with app.test_request_context("/befehle"):
            login_user(user)
            self.assertIsNone(awa.enforce_endpoint_access("commands_help"))
            self.assertIsNone(awa.enforce_endpoint_access("index_dashboard"))
            self.assertIsNone(awa.enforce_endpoint_access("faq_help"))
            self.assertIsNone(awa.enforce_endpoint_access("api_public_dashboard_live"))

    def test_mapped_acp_endpoint_still_denied(self):
        from flask import Flask
        from flask_login import LoginManager, login_user

        app = Flask(__name__)
        app.secret_key = "test"
        LoginManager(app).user_loader(lambda uid: None)

        @app.route("/choose")
        def choose():
            return "ok"

        @app.route("/admin")
        def admin_login():
            return "login"

        user = awa.AdminUser(
            uid="db:2",
            username="u",
            role=awa.ROLE_USER,
            is_bootstrap=False,
        )
        with app.test_request_context("/news"):
            login_user(user)
            denied = awa.enforce_endpoint_access("edit_news")
            self.assertIsNotNone(denied)
            self.assertEqual(denied.status_code, 302)

    def test_override_grants_mapped_endpoint(self):
        from flask import Flask
        from flask_login import LoginManager, login_user

        app = Flask(__name__)
        app.secret_key = "test"
        LoginManager(app).user_loader(lambda uid: None)

        @app.route("/news", methods=["GET", "POST"])
        def edit_news():
            return "ok"

        user = awa.AdminUser(
            uid="db:3",
            username="u",
            role=awa.ROLE_USER,
            permissions={"news": awa.ACCESS_RO},
        )
        with app.test_request_context("/news"):
            login_user(user)
            self.assertIsNone(awa.enforce_endpoint_access("edit_news"))
        with app.test_request_context("/news", method="POST"):
            login_user(user)
            denied = awa.enforce_endpoint_access("edit_news")
            self.assertIsNotNone(denied)
            # deny_access(write=True) returns (msg, 403) tuple outside jsonify path
            if isinstance(denied, tuple):
                self.assertEqual(denied[1], 403)
            else:
                self.assertEqual(denied.status_code, 403)


if __name__ == "__main__":
    unittest.main()
