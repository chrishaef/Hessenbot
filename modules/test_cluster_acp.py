#!/usr/bin/env python3
# Cluster-Seiten im ACP: nur Administrator, POSTs mit CSRF-Token.
# Run: python -m pytest modules/test_cluster_acp.py -q

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from modules import admin_web_auth as awa

_PASSWORD = "test-password-xyz"
_CLUSTER_ENDPOINTS = (
    ("cluster_dashboard", False),
    ("cluster_authorize", True),
    ("cluster_deauthorize", True),
    ("cluster_transfer_key", True),
)


def _make_app(td: str):
    from modules import admin_web as aw

    alert = os.path.join(td, "alert.txt")
    news = os.path.join(td, "news.txt")
    for path in (alert, news):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x")
    app = aw.create_app(
        alert_path=alert,
        news_path=news,
        log_dir=os.path.join(td, "logs"),
        admin_username="admin",
        admin_password=_PASSWORD,
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


def _login(client, username: str = "admin", password: str = _PASSWORD):
    return client.post(
        "/admin",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


def _csrf(client) -> str:
    with client.session_transaction() as sess:
        return awa.ensure_csrf_token(sess)


class ClusterAccessMapTests(unittest.TestCase):
    def test_cluster_endpoints_are_mapped_admin_only(self):
        for endpoint, write in _CLUSTER_ENDPOINTS:
            self.assertEqual(awa.ENDPOINT_TAB[endpoint], ("cluster", write))
        # Nicht in TAB_ACCESS → Voreinstellung „nur Administrator“.
        self.assertNotIn("cluster", awa.TAB_ACCESS)
        self.assertEqual(
            awa.tab_access_for(awa.ROLE_ADMINISTRATOR, "cluster"), awa.ACCESS_RW
        )
        for role in (awa.ROLE_MANAGER, awa.ROLE_USER):
            self.assertIsNone(awa.tab_access_for(role, "cluster"))

    def test_cluster_access_cannot_be_delegated(self):
        self.assertNotIn("cluster", awa.DELEGABLE_TABS)
        self.assertEqual(awa.parse_permissions_json('{"cluster": "rw"}'), {})

    def test_slave_push_is_csrf_exempt(self):
        # Slaves melden sich per Token, nicht per Browser-Session.
        self.assertIn("cluster_sync_push", awa.CSRF_EXEMPT_ENDPOINTS)


class ClusterAcpRouteTests(unittest.TestCase):
    def test_authorize_requires_csrf(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            self.assertEqual(_login(client).status_code, 302)
            with patch("modules.cluster.authorize_slave") as authorize:
                denied = client.post(
                    "/cluster/authorize", data={"node_id": "!aabbccdd"}
                )
                # HTML-Formular: Hinweis + Umleitung, die Aktion läuft nicht.
                self.assertEqual(denied.status_code, 302)
                self.assertFalse(denied.headers["Location"].endswith("/cluster"))
                authorize.assert_not_called()

                api_style = client.post(
                    "/cluster/authorize",
                    data={"node_id": "!aabbccdd"},
                    headers={"Accept": "application/json"},
                )
                self.assertEqual(api_style.status_code, 400)
                self.assertTrue(api_style.get_json().get("csrf_required"))
                authorize.assert_not_called()

                ok = client.post(
                    "/cluster/authorize",
                    data={
                        "node_id": "!aabbccdd",
                        "name": "Slave FFM",
                        "csrf_token": _csrf(client),
                    },
                )
                self.assertEqual(ok.status_code, 302)
                self.assertTrue(ok.headers["Location"].endswith("/cluster"))
                authorize.assert_called_once_with("!aabbccdd", "Slave FFM")

    def test_non_admin_cannot_use_cluster_pages(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            store = awa.WebUserStore(os.path.join(td, "users.db"))
            ok, msg, _uid = store.create_user(
                username="manager1",
                password="manager-password-1",
                role=awa.ROLE_MANAGER,
            )
            self.assertTrue(ok, msg)
            client = app.test_client()
            self.assertEqual(
                _login(client, "manager1", "manager-password-1").status_code, 302
            )

            page = client.get("/cluster")
            self.assertNotEqual(page.status_code, 200)
            self.assertNotIn(b"Cluster-Dashboard", page.data)

            token = _csrf(client)
            with patch("modules.cluster.authorize_slave") as authorize, patch(
                "modules.cluster.deauthorize_slave"
            ) as deauthorize, patch(
                "modules.cluster_store.store_master_key_for_slave"
            ) as store_key:
                for path in (
                    "/cluster/authorize",
                    "/cluster/deauthorize",
                    "/cluster/transfer-key",
                ):
                    resp = client.post(
                        path, data={"node_id": "!aabbccdd", "csrf_token": token}
                    )
                    self.assertEqual(resp.status_code, 403, path)
                authorize.assert_not_called()
                deauthorize.assert_not_called()
                store_key.assert_not_called()

    def test_blocking_a_slave_stops_its_replication(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            with patch("modules.cluster.deauthorize_slave") as deauthorize, patch(
                "modules.cluster_store.remove_slave_replication", return_value=11
            ) as remove:
                resp = client.post(
                    "/cluster/deauthorize",
                    data={"node_id": "AABBCCDD", "csrf_token": _csrf(client)},
                )
            self.assertEqual(resp.status_code, 302)
            deauthorize.assert_called_once_with("!aabbccdd")
            remove.assert_called_once_with("!aabbccdd")

    def test_key_transfer_uses_the_masters_own_key(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            data = {"node_id": "aabbccdd", "csrf_token": _csrf(client)}
            with patch("modules.cluster.own_private_key_b64", return_value="") as own, patch(
                "modules.cluster_store.store_master_key_for_slave", return_value=True
            ) as store, patch("modules.cluster.authorize_slave") as authorize, patch(
                "modules.cluster.local_node_num", return_value=0x0A0B0C0D
            ):
                client.post("/cluster/transfer-key", data=data)
                store.assert_not_called()                     # kein Key verfügbar
                own.return_value = "QUJD"
                self.assertEqual(client.post("/cluster/transfer-key", data=data).status_code, 302)
                store.assert_called_once_with("!aabbccdd", "QUJD", 0x0A0B0C0D)
                authorize.assert_called_once_with("!aabbccdd", "", transfer_master_key=True)

    def test_slave_page_shows_whether_it_can_take_over_master_dms(self):
        import modules.settings as st

        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            with patch.object(st, "cluster_role", "slave"), patch(
                "modules.service_health.all_status", return_value={}
            ), patch(
                "modules.cluster.interception_status",
                return_value=(False, ["Master-Key fehlt"]),
            ) as status:
                body = client.get("/cluster").get_data(as_text=True)
                self.assertIn("Master-Key fehlt", body)
                status.return_value = (True, [])
                self.assertIn("bereit", client.get("/cluster").get_data(as_text=True))

    def test_dashboard_shows_when_a_slave_was_last_seen(self):
        import time

        import modules.settings as st

        now = time.time()
        registry = {
            "!aabbccdd": {"name": "Slave FFM", "authorized": True, "last_seen": now - 12,
                          "mode": "normal"},
            "!11223344": {"name": "Slave KS", "authorized": True, "last_seen": now - 900,
                          "mode": "normal"},
            "!55667788": {"name": "Slave DA", "authorized": False, "last_seen": None},
        }
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            with patch.object(st, "cluster_role", "master"), patch.object(
                st, "cluster_heartbeat_interval", 30
            ), patch(
                "modules.cluster.get_slave_registry", return_value=registry
            ), patch("modules.service_health.all_status", return_value={}):
                body = client.get("/cluster").get_data(as_text=True)
        self.assertRegex(body, r"vor 1[2-5] s")
        self.assertIn("vor 15 min", body)
        self.assertIn("keine Meldung", body)   # 15 min ohne Heartbeat
        self.assertIn("noch nie", body)

    def test_dashboard_forms_carry_csrf_token(self):
        import modules.settings as st

        registry = {
            "!aabbccdd": {"name": "Slave FFM", "authorized": True},
            "!11223344": {"name": "Slave KS", "authorized": False},
        }
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            with patch.object(st, "cluster_role", "master"), patch(
                "modules.cluster.get_slave_registry", return_value=registry
            ), patch("modules.service_health.all_status", return_value={}):
                page = client.get("/cluster")
            self.assertEqual(page.status_code, 200)
            body = page.get_data(as_text=True)
            forms = body.count("<form ")
            # Sperren + Key senden (autorisiert), Autorisieren (offen), Hinzufügen
            self.assertEqual(forms, 4)
            self.assertEqual(body.count('name="csrf_token"'), forms)
            self.assertIn(_csrf(client), body)


if __name__ == "__main__":
    unittest.main()
