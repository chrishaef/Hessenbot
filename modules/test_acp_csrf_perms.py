#!/usr/bin/env python3
# CSRF on remaining ACP POSTs + bootstrap password timing-safe / hash; permissions script.
# Run: python -m pytest modules/test_acp_csrf_perms.py -q

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from modules import admin_web_auth as awa


def _make_app(td: str, *, password: str = "test-password-xyz"):
    from modules import admin_web as aw

    alert = os.path.join(td, "alert.txt")
    news = os.path.join(td, "news.txt")
    open(alert, "w", encoding="utf-8").write("x")
    open(news, "w", encoding="utf-8").write("y")
    app = aw.create_app(
        alert_path=alert,
        news_path=news,
        log_dir=os.path.join(td, "logs"),
        admin_username="admin",
        admin_password=password,
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


def _login(client, password: str = "test-password-xyz"):
    return client.post(
        "/admin",
        data={"username": "admin", "password": password},
        follow_redirects=False,
    )


def _csrf(client) -> str:
    with client.session_transaction() as sess:
        return awa.ensure_csrf_token(sess)


class BootstrapPasswordTests(unittest.TestCase):
    def test_timing_safe_plaintext(self):
        self.assertTrue(awa.passwords_match("secret", "secret"))
        self.assertFalse(awa.passwords_match("secret", "Secret"))
        self.assertFalse(awa.passwords_match("secret", "secre"))
        self.assertFalse(awa.passwords_match("", "x"))

    def test_werkzeug_hash_still_works(self):
        hashed = generate_password_hash("secret")
        self.assertTrue(awa.passwords_match(hashed, "secret"))
        self.assertFalse(awa.passwords_match(hashed, "nope"))

    def test_login_accepts_plaintext_and_hash(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td, password="plain-keep")
            client = app.test_client()
            self.assertEqual(_login(client, "plain-keep").status_code, 302)

        hashed = generate_password_hash("hashed-keep")
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td, password=hashed)
            client = app.test_client()
            self.assertEqual(_login(client, "hashed-keep").status_code, 302)
            self.assertEqual(_login(client, "wrong").status_code, 200)


class AcpCsrfGateTests(unittest.TestCase):
    def test_link_control_requires_csrf(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            denied = client.post(
                "/api/admin/link-control",
                json={"control": "mqtt", "enabled": True},
            )
            self.assertEqual(denied.status_code, 400)
            self.assertTrue(denied.get_json().get("csrf_required"))

            token = _csrf(client)
            with patch(
                "modules.admin_link_controls.set_mqtt_enabled",
                return_value=(True, "MQTT an"),
            ):
                ok = client.post(
                    "/api/admin/link-control",
                    json={
                        "control": "mqtt",
                        "enabled": True,
                        "csrf_token": token,
                    },
                    headers={"X-CSRF-Token": token},
                )
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.get_json()["ok"])

    def test_mesh_send_requires_csrf(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            denied = client.post(
                "/api/admin/mesh/send",
                data={"text": "hi", "kind": "channel", "channel": "0"},
            )
            self.assertEqual(denied.status_code, 400)
            self.assertTrue((denied.get_json() or {}).get("csrf_required"))

            token = _csrf(client)
            with patch(
                "modules.admin_mesh_chat.send_mesh_message",
                return_value=(True, "Gesendet"),
            ):
                resp = client.post(
                    "/api/admin/mesh/send",
                    data={
                        "text": "hi",
                        "kind": "channel",
                        "channel": "0",
                        "csrf_token": token,
                    },
                    headers={"X-CSRF-Token": token},
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.get_json() or {}
            self.assertTrue(body.get("ok"))
            self.assertFalse(body.get("csrf_required"))

    def test_nodes_remove_requires_csrf(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            denied = client.post(
                "/nodes/remove",
                data={"iface_id": "1", "node_num": "99"},
                follow_redirects=True,
            )
            self.assertEqual(denied.status_code, 200)
            self.assertIn("Sicherheits-Token", denied.get_data(as_text=True))

            token = _csrf(client)
            with patch(
                "modules.admin_web_ops.remove_node_from_radio",
                return_value="Node entfernt.",
            ):
                ok = client.post(
                    "/nodes/remove",
                    data={
                        "iface_id": "1",
                        "node_num": "99",
                        "csrf_token": token,
                    },
                    follow_redirects=True,
                )
            self.assertEqual(ok.status_code, 200)
            self.assertIn("Node entfernt", ok.get_data(as_text=True))

    def test_admin_pages_emit_csrf_meta(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            with patch(
                "modules.web_dashboard.collect_dashboard",
                return_value={
                    "log": {"errors": [], "warnings": []},
                    "want_ack_on_dm": False,
                    "dm_delivery_24h": None,
                },
            ):
                with patch(
                    "modules.web_dashboard.render_admin_log_alerts_html",
                    return_value="",
                ):
                    with patch(
                        "modules.web_dashboard.render_host_metrics_html",
                        return_value="",
                    ):
                        with patch(
                            "modules.link_status.collect_link_status",
                            return_value={
                                "html": "",
                                "controls": {},
                                "can_control": False,
                            },
                        ):
                            with patch(
                                "modules.host_power.helper_available",
                                return_value=False,
                            ):
                                with patch(
                                    "modules.host_update.helper_available",
                                    return_value=False,
                                ):
                                    page = client.get("/choose")
            html = page.get_data(as_text=True)
            self.assertIn('name="csrf-token"', html)
            self.assertIn("/static/portal/csrf.js", html)

    def test_login_post_still_without_csrf(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            resp = client.post(
                "/admin",
                data={"username": "admin", "password": "test-password-xyz"},
            )
            self.assertEqual(resp.status_code, 302)

    def test_legacy_node_csrf_key_still_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            legacy = "legacy-node-csrf-token-value-32chars-min!!"
            with client.session_transaction() as sess:
                sess["node_settings_csrf"] = legacy
            with patch(
                "modules.admin_link_controls.set_lora_tx_enabled",
                return_value=(True, "ok"),
            ):
                resp = client.post(
                    "/api/admin/link-control",
                    json={"control": "lora_tx", "enabled": False},
                    headers={"X-CSRF-Token": legacy},
                )
            self.assertEqual(resp.status_code, 200)


class SetPermissionsSensitiveTests(unittest.TestCase):
    def test_config_and_users_db_become_600_without_recreate(self):
        script = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "etc", "set-permissions.sh")
        )
        if os.geteuid() != 0:
            self.skipTest("set-permissions.sh requires root")
        with tempfile.TemporaryDirectory() as td:
            cfg = os.path.join(td, "config.ini")
            open(cfg, "w", encoding="utf-8").write(
                "[webAdmin]\nusers_db = data/web_admin_users.db\n"
            )
            os.chmod(cfg, 0o664)
            data = os.path.join(td, "data")
            os.makedirs(data)
            users = os.path.join(data, "web_admin_users.db")
            open(users, "wb").write(b"sqlite-placeholder")
            os.chmod(users, 0o664)
            marker = os.path.getmtime(users)
            user = os.environ.get("USER") or "root"
            subprocess.check_call(
                ["bash", script, user, td],
                env={**os.environ, "MESHBOT_NONINTERACTIVE": "1"},
            )
            self.assertEqual(stat.S_IMODE(os.stat(cfg).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(users).st_mode), 0o600)
            self.assertEqual(os.path.getmtime(users), marker)
            self.assertTrue(os.path.isfile(cfg))


if __name__ == "__main__":
    unittest.main()
