#!/usr/bin/env python3
# Flask-Testclient: ACP login, role guards, RO POST → 403, users CRUD.
# Run: python -m pytest modules/test_admin_web_users.py -q

from __future__ import annotations

import os
import re
import tempfile
import unittest

from modules import admin_web_auth as awa
from modules.admin_web import create_app


def _make_app(tmp: str, *, users_db: str | None = None):
    db = users_db or os.path.join(tmp, "web_users.db")
    app = create_app(
        alert_path=os.path.join(tmp, "alert.txt"),
        news_path=os.path.join(tmp, "news.txt"),
        log_dir=tmp,
        admin_username="admin",
        admin_password="boot-secret",
        secret_key="test-secret-key",
        users_db_path=db,
    )
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, db


class AcpAuthzTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, self.db = _make_app(self.tmp.name)
        self.store: awa.WebUserStore = self.app.config["ACP_USER_STORE"]
        self.client = self.app.test_client()

    def _login(self, username: str, password: str):
        return self.client.post(
            "/admin",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

    def _csrf(self) -> str:
        with self.client.session_transaction() as sess:
            return awa.ensure_csrf_token(sess)

    def _login_as_db(self, username: str, password: str, role: str):
        ok, msg, _ = self.store.create_user(
            username=username, password=password, role=role
        )
        self.assertTrue(ok, msg)
        resp = self._login(username, password)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/choose", resp.headers.get("Location", ""))

    def test_bootstrap_login(self):
        resp = self._login("admin", "boot-secret")
        self.assertEqual(resp.status_code, 302)
        home = self.client.get("/choose")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Benutzer", home.get_data(as_text=True))

    def test_manager_cannot_open_users_or_settings(self):
        self._login_as_db("mgr", "secret123", awa.ROLE_MANAGER)
        users = self.client.get("/admin/users")
        self.assertEqual(users.status_code, 302)
        settings = self.client.get("/einstellungen")
        self.assertEqual(settings.status_code, 302)
        home = self.client.get("/choose")
        text = home.get_data(as_text=True)
        self.assertNotIn(">Benutzer</a>", text)
        self.assertIn("Banliste", text)

    def test_manager_banlist_post_403(self):
        self._login_as_db("mgr2", "secret123", awa.ROLE_MANAGER)
        # before_request must 403 before the view imports radio/ops deps.
        post = self.client.post(
            "/banlist",
            data={"action": "add", "node_id": "123"},
        )
        self.assertEqual(post.status_code, 403)

    def test_manager_limits_reset_403(self):
        self._login_as_db("mgr3", "secret123", awa.ROLE_MANAGER)
        post = self.client.post(
            "/api/admin/rate-limits/reset",
            data={"node_id": "*"},
            headers={"Accept": "application/json"},
        )
        self.assertEqual(post.status_code, 403)
        payload = post.get_json()
        self.assertFalse(payload.get("ok", True))

    def test_user_nodes_favorite_403(self):
        self._login_as_db("reader", "secret123", awa.ROLE_USER)
        post = self.client.post(
            "/nodes/favorite",
            data={"iface_id": "1", "node_num": "100", "favorite": "1"},
        )
        self.assertEqual(post.status_code, 403)

    def test_user_cannot_access_news(self):
        self._login_as_db("u1", "secret123", awa.ROLE_USER)
        resp = self.client.get("/news")
        self.assertEqual(resp.status_code, 302)

    def test_admin_users_crud(self):
        self._login("admin", "boot-secret")
        page = self.client.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Bootstrap", html)
        m = re.search(r'name="csrf_token" value="([^"]+)"', html)
        # List page has CSRF on delete forms only when DB users exist; open new form.
        new_page = self.client.get("/admin/users/new")
        self.assertEqual(new_page.status_code, 200)
        m = re.search(r'name="csrf_token" value="([^"]+)"', new_page.get_data(as_text=True))
        self.assertIsNotNone(m)
        token = m.group(1)
        create = self.client.post(
            "/admin/users/new",
            data={
                "csrf_token": token,
                "username": "ops",
                "password": "secret123",
                "password_confirm": "secret123",
                "role": awa.ROLE_MANAGER,
                "enabled": "1",
            },
            follow_redirects=False,
        )
        self.assertEqual(create.status_code, 302)
        row = self.store.get_by_username("ops")
        self.assertIsNotNone(row)
        self.assertEqual(row["role"], awa.ROLE_MANAGER)

        # Reserved bootstrap name blocked
        blocked = self.client.post(
            "/admin/users/new",
            data={
                "csrf_token": token,
                "username": "admin",
                "password": "secret123",
                "password_confirm": "secret123",
                "role": awa.ROLE_USER,
                "enabled": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(blocked.status_code, 200)
        self.assertIsNone(self.store.get_by_username("admin"))

        edit_page = self.client.get(f"/admin/users/{row['id']}/edit")
        m2 = re.search(r'name="csrf_token" value="([^"]+)"', edit_page.get_data(as_text=True))
        self.assertIsNotNone(m2)
        self.client.post(
            f"/admin/users/{row['id']}/edit",
            data={
                "csrf_token": m2.group(1),
                "role": awa.ROLE_USER,
                "enabled": "1",
                "password": "",
                "password_confirm": "",
            },
        )
        self.assertEqual(self.store.get_by_id(row["id"])["role"], awa.ROLE_USER)

        list_page = self.client.get("/admin/users")
        m3 = re.search(
            rf'action="/admin/users/{row["id"]}/delete"[^>]*>.*?name="csrf_token" value="([^"]+)"',
            list_page.get_data(as_text=True),
            re.S,
        )
        if m3 is None:
            m3 = re.search(r'name="csrf_token" value="([^"]+)"', list_page.get_data(as_text=True))
        self.assertIsNotNone(m3)
        deleted = self.client.post(
            f"/admin/users/{row['id']}/delete",
            data={"csrf_token": m3.group(1)},
        )
        self.assertEqual(deleted.status_code, 302)
        self.assertIsNone(self.store.get_by_id(row["id"]))

    def test_manager_cannot_create_users_via_post(self):
        self._login_as_db("mgr4", "secret123", awa.ROLE_MANAGER)
        resp = self.client.post(
            "/admin/users/new",
            data={
                "csrf_token": "x",
                "username": "evil",
                "password": "secret123",
                "password_confirm": "secret123",
                "role": awa.ROLE_ADMINISTRATOR,
                "enabled": "1",
            },
        )
        self.assertEqual(resp.status_code, 403)
        self.assertIsNone(self.store.get_by_username("evil"))

    def test_manager_mesh_dm_shows_bbs_checkbox(self):
        from unittest import mock

        self._login_as_db("mgr_bbs", "secret123", awa.ROLE_MANAGER)
        with mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1), mock.patch(
            "modules.admin_mesh_chat.default_mesh_channel", return_value=1
        ), mock.patch(
            "modules.admin_web_ops.iter_radio_interfaces", return_value=[1]
        ), mock.patch(
            "modules.admin_web_ops.list_radio_channels",
            return_value=[{"number": 1, "label": "MeshHessen"}],
        ):
            page = self.client.get("/dm")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('id="mesh-chat-bbs-dm"', html)
        self.assertIn("als BBS-DM (Zustellung sobald Node erreichbar)", html)
        self.assertNotIn("mesh-chat-iface", html)
        self.assertNotIn("als BBS-DM (<code>bbspost</code>)", html)
        self.assertIn("BBS-DM-Warteschlange", html)
        self.assertIn('"canBbsDm": true', html)

    def test_user_mesh_dm_hides_bbs_checkbox(self):
        from unittest import mock

        self._login_as_db("user_dm", "secret123", awa.ROLE_USER)
        with mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1), mock.patch(
            "modules.admin_mesh_chat.default_mesh_channel", return_value=1
        ), mock.patch(
            "modules.admin_web_ops.iter_radio_interfaces", return_value=[1]
        ), mock.patch(
            "modules.admin_web_ops.list_radio_channels",
            return_value=[{"number": 1, "label": "MeshHessen"}],
        ):
            page = self.client.get("/dm")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertNotIn('id="mesh-chat-bbs-dm"', html)
        self.assertIn('"canBbsDm": false', html)
        self.assertNotIn("mesh-chat-iface", html)

    def test_channel_compose_has_no_interface_select(self):
        from unittest import mock

        self._login("admin", "boot-secret")
        with mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1), mock.patch(
            "modules.admin_mesh_chat.default_mesh_channel", return_value=1
        ), mock.patch(
            "modules.admin_web_ops.list_radio_channels",
            return_value=[{"number": 1, "label": "MeshHessen"}],
        ):
            page = self.client.get("/live/messages")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('id="mesh-chat-channel"', html)
        self.assertNotIn("mesh-chat-iface", html)

    def test_user_bbs_dm_via_mesh_send_403(self):
        from unittest import mock

        self._login_as_db("user_bbs_block", "secret123", awa.ROLE_USER)
        token = self._csrf()
        with mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1), mock.patch(
            "modules.admin_mesh_chat.default_mesh_channel", return_value=1
        ), mock.patch(
            "modules.admin_mesh_chat.resolve_dest_node", return_value=(12345, None)
        ):
            resp = self.client.post(
                "/api/admin/mesh/send",
                data={
                    "text": "hallo",
                    "kind": "dm",
                    "dest_node": "12345",
                    "bbs_dm": "1",
                    "interface": "1",
                    "channel": "1",
                    "csrf_token": token,
                },
                headers={"Accept": "application/json", "X-CSRF-Token": token},
            )
        self.assertEqual(resp.status_code, 403)
        payload = resp.get_json()
        self.assertFalse(payload.get("ok", True))

    def test_manager_bbs_dm_via_mesh_send_queues(self):
        from unittest import mock

        self._login_as_db("mgr_send_bbs", "secret123", awa.ROLE_MANAGER)
        token = self._csrf()
        with mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1), mock.patch(
            "modules.admin_mesh_chat.default_mesh_channel", return_value=1
        ), mock.patch(
            "modules.admin_mesh_chat.resolve_dest_node", return_value=(12345, None)
        ), mock.patch(
            "modules.bbstools.bbs_post_dm",
            return_value="BBS-DM für Knoten 12345 gespeichert.",
        ) as post_dm:
            resp = self.client.post(
                "/api/admin/mesh/send",
                data={
                    "text": "hallo bbs",
                    "kind": "dm",
                    "dest_node": "12345",
                    "bbs_dm": "1",
                    "require_user_ack": "0",
                    "interface": "1",
                    "channel": "1",
                    "csrf_token": token,
                },
                headers={"Accept": "application/json", "X-CSRF-Token": token},
            )
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertTrue(payload.get("ok"))
        self.assertIn("gespeichert", payload.get("message", ""))
        post_dm.assert_called_once()
        args, kwargs = post_dm.call_args
        self.assertEqual(args[0], 12345)
        self.assertEqual(args[1], "hallo bbs")
        self.assertEqual(args[2], 0)
        self.assertFalse(kwargs.get("require_user_ack"))

    def test_manager_bbs_dm_ack_flag(self):
        from unittest import mock

        self._login_as_db("mgr_send_ack", "secret123", awa.ROLE_MANAGER)
        token = self._csrf()
        with mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1), mock.patch(
            "modules.admin_mesh_chat.default_mesh_channel", return_value=1
        ), mock.patch(
            "modules.admin_mesh_chat.resolve_dest_node", return_value=(99, None)
        ), mock.patch(
            "modules.bbstools.bbs_post_dm",
            return_value="BBS-DM (ACK) für Knoten 99 gespeichert. ID ab12",
        ) as post_dm:
            resp = self.client.post(
                "/api/admin/mesh/send",
                data={
                    "text": "wichtig",
                    "kind": "dm",
                    "dest_node": "99",
                    "bbs_dm": "1",
                    "require_user_ack": "1",
                    "interface": "1",
                    "channel": "1",
                    "csrf_token": token,
                },
                headers={"Accept": "application/json", "X-CSRF-Token": token},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json().get("ok"))
        self.assertTrue(post_dm.call_args.kwargs.get("require_user_ack"))

    def test_per_user_permission_override_and_reset(self):
        self._login("admin", "boot-secret")
        new_page = self.client.get("/admin/users/new")
        html = new_page.get_data(as_text=True)
        self.assertIn("Rechte pro Bereich", html)
        self.assertIn("nur lesen", html)
        m = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(m)
        token = m.group(1)
        # Create user with news RW override (user role normally has no news).
        data = {
            "csrf_token": token,
            "username": "permuser",
            "password": "secret123",
            "password_confirm": "secret123",
            "role": awa.ROLE_USER,
            "enabled": "1",
            "perm_access_home": "1",
            "perm_access_dm": "1",
            "perm_access_messages": "1",
            "perm_access_nodes": "1",
            "perm_ro_nodes": "1",
            "perm_access_news": "1",
            # no perm_ro_news → RW
        }
        create = self.client.post("/admin/users/new", data=data, follow_redirects=False)
        self.assertEqual(create.status_code, 302)
        row = self.store.get_by_username("permuser")
        self.assertIsNotNone(row)
        self.assertEqual(row["permissions"].get("news"), awa.ACCESS_RW)

        # Login as that user: news GET ok, news POST 403 if we set RO instead.
        self.client.get("/logout")
        self._login("permuser", "secret123")
        news = self.client.get("/news")
        self.assertEqual(news.status_code, 200)
        home = self.client.get("/choose")
        self.assertIn("News", home.get_data(as_text=True))
        self.assertNotIn(">Benutzer</a>", home.get_data(as_text=True))

        # Admin resets permissions → news gone again.
        self.client.get("/logout")
        self._login("admin", "boot-secret")
        edit = self.client.get(f"/admin/users/{row['id']}/edit")
        m2 = re.search(r'name="csrf_token" value="([^"]+)"', edit.get_data(as_text=True))
        self.assertIsNotNone(m2)
        self.assertIn("Auf Rollen-Standard zurücksetzen", edit.get_data(as_text=True))
        reset = self.client.post(
            f"/admin/users/{row['id']}/reset-permissions",
            data={"csrf_token": m2.group(1)},
            follow_redirects=False,
        )
        self.assertEqual(reset.status_code, 302)
        self.assertEqual(self.store.get_by_id(row["id"])["permissions"], {})

        self.client.get("/logout")
        self._login("permuser", "secret123")
        blocked = self.client.get("/news", follow_redirects=False)
        self.assertEqual(blocked.status_code, 302)

    def test_override_ro_blocks_write(self):
        ok, msg, uid = self.store.create_user(
            username="roboost",
            password="secret123",
            role=awa.ROLE_USER,
            permissions={"banlist": awa.ACCESS_RO},
        )
        self.assertTrue(ok, msg)
        self._login("roboost", "secret123")
        get_ok = self.client.get("/banlist")
        self.assertEqual(get_ok.status_code, 200)
        post = self.client.post(
            "/banlist",
            data={"action": "add", "node_id": "123"},
        )
        self.assertEqual(post.status_code, 403)


class PublicPortalAccessTests(unittest.TestCase):
    """Logged-in ACP roles must still reach public portal pages (not only ACP)."""

    PUBLIC_PATHS = (
        "/",
        "/befehle",
        "/faq",
        "/impressum",
        "/datenschutz",
        "/lagebild",
        "/api/public/dashboard-live",
        "/api/public/lagebild",
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, self.db = _make_app(self.tmp.name)
        self.store: awa.WebUserStore = self.app.config["ACP_USER_STORE"]
        self.client = self.app.test_client()

    def _assert_public_ok(self, *, expect_acp_link: bool):
        for path in self.PUBLIC_PATHS:
            resp = self.client.get(path, follow_redirects=False)
            self.assertEqual(
                resp.status_code,
                200,
                f"{path} → {resp.status_code} loc={resp.headers.get('Location')}",
            )
            if path.startswith("/api/"):
                continue
            html = resp.get_data(as_text=True)
            if expect_acp_link:
                self.assertIn('href="/choose"', html, path)
            else:
                self.assertIn('href="/admin"', html, path)

    def test_anonymous_public_pages(self):
        self._assert_public_ok(expect_acp_link=False)

    def test_administrator_public_pages(self):
        resp = self.client.post(
            "/admin",
            data={"username": "admin", "password": "boot-secret"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        self._assert_public_ok(expect_acp_link=True)

    def test_manager_public_pages(self):
        ok, msg, _ = self.store.create_user(
            username="mgr_pub", password="secret123", role=awa.ROLE_MANAGER
        )
        self.assertTrue(ok, msg)
        resp = self.client.post(
            "/admin",
            data={"username": "mgr_pub", "password": "secret123"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        self._assert_public_ok(expect_acp_link=True)
        # ACP still role-gated
        blocked = self.client.get("/admin/users", follow_redirects=False)
        self.assertEqual(blocked.status_code, 302)

    def test_user_public_pages(self):
        ok, msg, _ = self.store.create_user(
            username="user_pub", password="secret123", role=awa.ROLE_USER
        )
        self.assertTrue(ok, msg)
        resp = self.client.post(
            "/admin",
            data={"username": "user_pub", "password": "secret123"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        self._assert_public_ok(expect_acp_link=True)
        blocked = self.client.get("/news", follow_redirects=False)
        self.assertEqual(blocked.status_code, 302)


if __name__ == "__main__":
    unittest.main()
