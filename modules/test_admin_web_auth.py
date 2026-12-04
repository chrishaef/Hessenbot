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
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "users"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "settings"))
        self.assertTrue(awa.can_write_tab(awa.ROLE_MANAGER, "bbs"))
        self.assertFalse(awa.can_write_tab(awa.ROLE_MANAGER, "banlist"))

    def test_user_matrix(self):
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "dm"), awa.ACCESS_RW)
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "messages"), awa.ACCESS_RW)
        self.assertEqual(awa.tab_access_for(awa.ROLE_USER, "nodes"), awa.ACCESS_RO)
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "news"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "banlist"))
        self.assertFalse(awa.can_write_tab(awa.ROLE_USER, "nodes"))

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


if __name__ == "__main__":
    unittest.main()
