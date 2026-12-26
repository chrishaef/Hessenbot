#!/usr/bin/env python3
# Sicherheit: Login-Limit, Sitzungen, Rechte und Antwort-Header des Webportals.
# Run: python -m unittest modules.test_sec_web_core_auth

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import modules as modules_pkg
from modules import admin_web_auth as awa

# modules/web_dashboard.py (und damit admin_mesh_chat) braucht Python 3.12.
_NEEDS_312 = unittest.skipIf(
    sys.version_info < (3, 12), "modules/web_dashboard.py braucht Python 3.12 (Container-Lauf)"
)

PASSWORD = "test-password-xyz"


def make_app(td: str, *, password: str = PASSWORD, secret_key: str = "unit-test-secret-key-0123456789abcdef"):
    from modules import admin_web as aw

    os.makedirs(os.path.join(td, "data"), exist_ok=True)
    alert = os.path.join(td, "data", "alert.txt")
    news = os.path.join(td, "data", "news.txt")
    for path in (alert, news):
        with open(path, "w", encoding="utf-8") as f:
            f.write("x")
    app = aw.create_app(
        alert_path=alert,
        news_path=news,
        log_dir=os.path.join(td, "logs"),
        admin_username="admin",
        admin_password=password,
        secret_key=secret_key,
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


def login(client, username: str = "admin", password: str = PASSWORD):
    return client.post("/admin", data={"username": username, "password": password})


def csrf(client) -> str:
    with client.session_transaction() as sess:
        return awa.ensure_csrf_token(sess)


class LoginRateLimitTests(unittest.TestCase):
    """H3: das Limit am Login greift wirklich (Decorator-Reihenfolge)."""

    def test_sixth_login_attempt_within_a_minute_gets_429(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            codes = [login(client, password="wrong").status_code for _ in range(7)]
            self.assertEqual(codes[:5], [200] * 5)
            self.assertEqual(codes[5:], [429, 429])
            # Auch das richtige Passwort kommt jetzt nicht mehr durch
            self.assertEqual(login(client).status_code, 429)

    def test_page_views_are_not_counted(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            for _ in range(12):
                self.assertEqual(client.get("/admin").status_code, 200)
            self.assertEqual(login(client).status_code, 302)


def _session_cookie(client) -> str:
    cookie = client.get_cookie("session")
    assert cookie is not None
    return cookie.value


def _client_with_cookie(app, value: str):
    client = app.test_client()
    client.set_cookie("session", value)
    return client


def _logged_in(client) -> bool:
    """/admin/users: 200 für einen angemeldeten Administrator, sonst Umleitung zum Login."""
    return client.get("/admin/users").status_code == 200


class SessionRevocationTests(unittest.TestCase):
    """M8: Logout und Passwortwechsel beenden bestehende Sitzungen."""

    def test_copied_cookie_is_dead_after_logout(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(td)
            client = app.test_client()
            self.assertEqual(login(client).status_code, 302)
            stolen = _session_cookie(client)
            self.assertTrue(_logged_in(_client_with_cookie(app, stolen)))

            r = client.post("/logout", data={"csrf_token": csrf(client)})
            self.assertEqual(r.status_code, 302)
            self.assertFalse(_logged_in(client))
            self.assertFalse(_logged_in(_client_with_cookie(app, stolen)))
            # Neu anmelden geht weiter
            self.assertEqual(login(client).status_code, 302)
            self.assertTrue(_logged_in(client))

    def test_logout_needs_post_and_csrf(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            login(client)
            self.assertEqual(client.get("/logout").status_code, 302)
            self.assertTrue(_logged_in(client), "GET /logout darf nicht abmelden")
            r = client.post("/logout")
            self.assertNotEqual(r.headers.get("Location"), "/")
            self.assertTrue(_logged_in(client), "POST ohne CSRF-Token darf nicht abmelden")

    def test_logout_button_is_a_post_form(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            login(client)
            page = client.get("/admin/users").get_data(as_text=True)
            self.assertIn('<form method="post" action="/logout"', page)
            self.assertNotIn('href="/logout"', page)

    def test_db_user_password_change_ends_sessions_role_change_does_not(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(td)
            store = app.config["ACP_USER_STORE"]
            ok, _msg, uid = store.create_user(
                username="eva", password="erstes-passwort", role=awa.ROLE_ADMINISTRATOR
            )
            self.assertTrue(ok)
            client = app.test_client()
            self.assertEqual(login(client, "eva", "erstes-passwort").status_code, 302)
            self.assertTrue(_logged_in(client))

            store.update_user(uid, role=awa.ROLE_ADMINISTRATOR, enabled=True)
            self.assertTrue(_logged_in(client), "Speichern ohne neues Passwort lässt die Sitzung bestehen")

            store.update_user(uid, password="zweites-passwort")
            self.assertFalse(_logged_in(client))
            self.assertEqual(login(client, "eva", "zweites-passwort").status_code, 302)
            self.assertTrue(_logged_in(client))

    def test_db_user_logout_ends_all_sessions_of_that_user_only(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(td)
            store = app.config["ACP_USER_STORE"]
            for name in ("eva", "tom"):
                store.create_user(username=name, password="ein-passwort-123", role=awa.ROLE_ADMINISTRATOR)
            eva1, eva2, tom = app.test_client(), app.test_client(), app.test_client()
            login(eva1, "eva", "ein-passwort-123")
            login(eva2, "eva", "ein-passwort-123")
            login(tom, "tom", "ein-passwort-123")
            eva1.post("/logout", data={"csrf_token": csrf(eva1)})
            self.assertFalse(_logged_in(eva1))
            self.assertFalse(_logged_in(eva2))
            self.assertTrue(_logged_in(tom))

    def test_changed_bootstrap_password_ends_old_sessions(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(td, password="altes-passwort-1")
            client = app.test_client()
            self.assertEqual(login(client, password="altes-passwort-1").status_code, 302)
            cookie = _session_cookie(client)

            # Neustart mit gleichem Secret und gleichem Passwort: Sitzung bleibt
            same = make_app(td, password="altes-passwort-1")
            self.assertTrue(_logged_in(_client_with_cookie(same, cookie)))
            # Neustart mit neuem Bootstrap-Passwort: alte Sitzung ist beendet
            changed = make_app(td, password="neues-passwort-2")
            self.assertFalse(_logged_in(_client_with_cookie(changed, cookie)))

    def test_session_without_stamp_is_not_accepted(self):
        """Cookies von vor dem Update (nur _user_id) gelten nicht mehr."""
        with tempfile.TemporaryDirectory() as td:
            app = make_app(td)
            client = app.test_client()
            for uid in ("cfg:admin", "admin"):
                with client.session_transaction() as sess:
                    sess.clear()
                    sess["_user_id"] = uid
                    sess["_fresh"] = True
                self.assertFalse(_logged_in(client), uid)

    def test_old_users_db_gets_session_epoch_column(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "users.db")
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE web_users (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "username TEXT NOT NULL COLLATE NOCASE, password_hash TEXT NOT NULL, "
                "role TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, permissions_json TEXT, "
                "UNIQUE(username))"
            )
            from werkzeug.security import generate_password_hash

            conn.execute(
                "INSERT INTO web_users (username, password_hash, role, enabled, created_at, updated_at) "
                "VALUES ('alt', ?, 'administrator', 1, 'x', 'x')",
                (generate_password_hash("altes-konto-pw"),),
            )
            conn.commit()
            conn.close()
            app = make_app(td)
            client = app.test_client()
            self.assertEqual(login(client, "alt", "altes-konto-pw").status_code, 302)
            self.assertTrue(_logged_in(client))
            client.post("/logout", data={"csrf_token": csrf(client)})
            self.assertFalse(_logged_in(client))

    def test_session_lifetime(self):
        import datetime

        from modules import admin_web as aw

        with tempfile.TemporaryDirectory() as td:
            app = make_app(td)
            self.assertEqual(app.permanent_session_lifetime, datetime.timedelta(hours=12))
            client = app.test_client()
            r = login(client)
            self.assertIn("Expires=", r.headers.get("Set-Cookie", ""))

        class _Settings:
            config = {"webAdmin": {"sessionHours": "2"}}

        self.assertEqual(aw._configured_session_hours(_Settings), 2.0)
        _Settings.config = {"webAdmin": {"sessionHours": "kaputt"}}
        self.assertEqual(aw._configured_session_hours(_Settings), 12.0)
        _Settings.config = {"webAdmin": {}}
        self.assertEqual(aw._configured_session_hours(_Settings), 12.0)


class _RolesCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.app = make_app(self._td.name)
        self.store = self.app.config["ACP_USER_STORE"]

    def client_as(self, name: str, role: str = awa.ROLE_USER, permissions=None):
        ok, msg, _uid = self.store.create_user(
            username=name, password="ein-passwort-123", role=role, permissions=permissions
        )
        self.assertTrue(ok, msg)
        client = self.app.test_client()
        self.assertEqual(login(client, name, "ein-passwort-123").status_code, 302)
        return client

    def admin(self):
        client = self.app.test_client()
        self.assertEqual(login(client).status_code, 302)
        return client

    def use_chat_stub(self):
        """admin_mesh_chat ersetzen: das echte Modul braucht Python 3.12 und ein Funkgerät."""
        stub = types.SimpleNamespace()
        stub.default_mesh_interface = lambda: 1
        stub.default_mesh_channel = lambda: 0
        stub.FEED_LIMIT_DEFAULT = 50
        stub.FEED_LIMIT_MAX = 200
        stub.collect_messages = mock.Mock(return_value=([], None))
        stub.resolve_dest_node = mock.Mock(return_value=(0x11223344, None))
        stub.send_mesh_message = mock.Mock(return_value=(True, "Nachricht gesendet."))
        missing = object()
        old_mod = sys.modules.get("modules.admin_mesh_chat", missing)
        old_attr = getattr(modules_pkg, "admin_mesh_chat", missing)
        sys.modules["modules.admin_mesh_chat"] = stub
        modules_pkg.admin_mesh_chat = stub

        def restore():
            if old_mod is missing:
                sys.modules.pop("modules.admin_mesh_chat", None)
            else:
                sys.modules["modules.admin_mesh_chat"] = old_mod
            if old_attr is missing:
                if hasattr(modules_pkg, "admin_mesh_chat"):
                    delattr(modules_pkg, "admin_mesh_chat")
            else:
                modules_pkg.admin_mesh_chat = old_attr

        self.addCleanup(restore)
        return stub


class RouteClassificationTests(_RolesCase):
    """L5: jede Route hat ein ACP-Recht oder steht ausdrücklich als öffentlich in der Liste."""

    def test_every_route_is_classified(self):
        endpoints = {rule.endpoint for rule in self.app.url_map.iter_rules()}
        unclassified = sorted(
            e for e in endpoints if e not in awa.ENDPOINT_TAB and e not in awa.PUBLIC_ENDPOINTS
        )
        self.assertEqual(
            unclassified, [],
            "Neue Route: in admin_web_auth.ENDPOINT_TAB (ACP-Recht) oder PUBLIC_ENDPOINTS eintragen",
        )
        self.assertEqual(sorted(set(awa.ENDPOINT_TAB) & awa.PUBLIC_ENDPOINTS), [])
        self.assertEqual(sorted(e for e in awa.ENDPOINT_TAB if e not in endpoints), [])

    def test_unclassified_route_is_admin_only(self):
        self.app.add_url_rule("/noch-nicht-eingetragen", "brand_new_route", lambda: "ok")
        self.assertEqual(self.admin().get("/noch-nicht-eingetragen").status_code, 200)
        db_admin = self.client_as("chef", awa.ROLE_ADMINISTRATOR)
        self.assertEqual(db_admin.get("/noch-nicht-eingetragen").status_code, 200)
        for name, role in (("mia", awa.ROLE_MANAGER), ("uwe", awa.ROLE_USER)):
            r = self.client_as(name, role).get("/noch-nicht-eingetragen")
            self.assertEqual(r.status_code, 302, name)
            self.assertNotEqual(r.get_data(as_text=True), "ok")

    def test_unclassified_write_is_403_for_non_admins(self):
        self.app.add_url_rule(
            "/noch-nicht-eingetragen", "brand_new_route", lambda: "ok", methods=["POST"]
        )
        client = self.client_as("uwe")
        r = client.post("/noch-nicht-eingetragen", data={"csrf_token": csrf(client)})
        self.assertEqual(r.status_code, 403)


class CapabilityMappingTests(_RolesCase):
    """L5: Alert-Text gehört zu „Einstellungen“, Kanal-Senden/-Lesen zu „Kanal“."""

    def test_alert_text_needs_settings(self):
        user = self.client_as("uwe")          # Rolle user: dm rw, settings kein Zugriff
        self.assertEqual(user.get("/alert-text").status_code, 302)
        r = user.post("/alert-text", data={"text": "an alle", "csrf_token": csrf(user)})
        self.assertEqual(r.status_code, 403)
        with open(os.path.join(self._td.name, "data", "alert.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "x")
        self.assertEqual(self.admin().get("/alert-text").status_code, 200)
        delegated = self.client_as("sam", permissions={"settings": "rw"})
        self.assertEqual(delegated.get("/alert-text").status_code, 200)

    def _send(self, client, **fields):
        data = {"text": "hi", "csrf_token": csrf(client)}
        data.update(fields)
        return client.post("/api/admin/mesh/send", data=data)

    def test_channel_send_and_read_need_messages(self):
        chat = self.use_chat_stub()
        client = self.client_as("uwe", permissions={"messages": "none"})
        self.assertEqual(self._send(client, kind="channel", channel="0").status_code, 403)
        self.assertEqual(self._send(client, channel="0").status_code, 403)
        self.assertEqual(client.get("/api/admin/mesh/messages?kind=channel").status_code, 403)
        self.assertEqual(client.get("/api/admin/mesh/messages").status_code, 403)
        chat.send_mesh_message.assert_not_called()
        chat.collect_messages.assert_not_called()
        # DM-Recht bleibt: DM senden und lesen geht
        self.assertEqual(self._send(client, kind="dm", dest_node="!11223344").status_code, 200)
        self.assertEqual(client.get("/api/admin/mesh/messages?kind=dm").status_code, 200)

    def test_read_only_messages_cannot_send_to_channel(self):
        chat = self.use_chat_stub()
        client = self.client_as("uwe", permissions={"messages": "ro"})
        self.assertEqual(self._send(client, kind="channel", channel="0").status_code, 403)
        chat.send_mesh_message.assert_not_called()
        self.assertEqual(client.get("/api/admin/mesh/messages?kind=channel").status_code, 200)

    def test_dm_send_and_read_need_dm(self):
        chat = self.use_chat_stub()
        client = self.client_as("uwe", permissions={"dm": "none"})
        self.assertEqual(self._send(client, kind="dm", dest_node="!11223344").status_code, 403)
        # Empfänger oder BBS-DM machen aus jeder Anfrage eine Direktnachricht
        self.assertEqual(self._send(client, kind="channel", dest_node="!11223344").status_code, 403)
        self.assertEqual(self._send(client, bbs_dm="1").status_code, 403)
        self.assertEqual(client.get("/api/admin/mesh/messages?kind=dm").status_code, 403)
        self.assertEqual(client.get("/api/admin/mesh/messages").status_code, 403)
        chat.send_mesh_message.assert_not_called()
        # Kanal-Recht allein reicht jetzt für den Kanal-Chat (vorher 403)
        self.assertEqual(self._send(client, kind="channel", channel="0").status_code, 200)
        self.assertEqual(client.get("/api/admin/mesh/messages?kind=channel").status_code, 200)
        chat.send_mesh_message.assert_called_once()
        self.assertEqual(chat.send_mesh_message.call_args.kwargs["dest_node"], 0)

    def test_channel_list_needs_dm_or_messages(self):
        from modules import admin_web_ops as ops

        self.use_chat_stub()
        with mock.patch.object(ops, "list_radio_channels", return_value=[]):
            one = self.client_as("uwe", permissions={"dm": "none"})
            self.assertEqual(one.get("/api/admin/mesh/channels").status_code, 200)
            none = self.client_as("tom", permissions={"dm": "none", "messages": "none"})
            self.assertEqual(none.get("/api/admin/mesh/channels").status_code, 403)


@_NEEDS_312
class OverviewLogAlertsTests(_RolesCase):
    """L5: Logzeilen auf der Übersicht nur mit dem Recht „Logs“."""

    def test_log_alerts_only_with_logs_capability(self):
        import datetime

        os.makedirs(os.path.join(self._td.name, "logs"), exist_ok=True)
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(os.path.join(self._td.name, "logs", "meshbot.log"), "w", encoding="utf-8") as f:
            f.write(f"{now},000 |  WARNING | Ignoring DM: privater text\n")
        page = self.admin().get("/choose").get_data(as_text=True)
        self.assertIn("Log-Warnungen", page)
        self.assertIn("privater text", page)
        for name, role in (("mia", awa.ROLE_MANAGER), ("uwe", awa.ROLE_USER)):
            r = self.client_as(name, role).get("/choose")
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("Log-Warnungen", r.get_data(as_text=True))
            self.assertNotIn("privater text", r.get_data(as_text=True))
        delegated = self.client_as("lea", permissions={"logs": "ro"}).get("/choose")
        self.assertIn("privater text", delegated.get_data(as_text=True))


class LoginTimingTests(unittest.TestCase):
    """L7: unbekannte und gesperrte Benutzer kosten denselben Hash-Vergleich."""

    def test_dummy_hash_check_for_unknown_and_disabled_users(self):
        with tempfile.TemporaryDirectory() as td:
            store = awa.WebUserStore(os.path.join(td, "users.db"))
            ok, _msg, uid = store.create_user(
                username="eva", password="ein-passwort-123", role=awa.ROLE_USER
            )
            self.assertTrue(ok)
            with mock.patch.object(
                awa, "check_password_hash", wraps=awa.check_password_hash
            ) as check:
                self.assertIsNone(store.verify_login("gibtsnicht", "irgendwas"))
                self.assertEqual(check.call_count, 1)
                self.assertIsNone(store.verify_login("eva", "falsch"))
                self.assertEqual(check.call_count, 2)
                store.update_user(uid, enabled=False)
                self.assertIsNone(store.verify_login("eva", "ein-passwort-123"))
                self.assertEqual(check.call_count, 3)
                # Der Ersatz-Hash nutzt dasselbe Verfahren wie echte Passwörter
                self.assertEqual(
                    awa._dummy_password_hash().split("$")[0],
                    store.get_by_username("eva")["password_hash"].split("$")[0],
                )


class ResponseHardeningTests(unittest.TestCase):
    """L9, L10, F16: Cache-Header, Body-Limit, Hinweis auf kurzen Schlüssel, Umleitung."""

    def test_acp_responses_are_not_cached(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            self.assertNotEqual(client.get("/admin").headers.get("Cache-Control"), "no-store")
            login(client)
            self.assertEqual(client.get("/admin/users").headers.get("Cache-Control"), "no-store")
            self.assertEqual(client.get("/admin/api").headers.get("Cache-Control"), "no-store")
            # Statische Dateien bleiben auch für Angemeldete cachebar
            static = client.get("/static/portal/style.css")
            self.assertEqual(static.status_code, 200)
            self.assertNotEqual(static.headers.get("Cache-Control"), "no-store")
            static.close()

    def test_request_body_limit(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(td)
            self.assertEqual(app.config["MAX_CONTENT_LENGTH"], 1024 * 1024)
            client = app.test_client()
            big = {"username": "admin", "password": "x" * (1024 * 1024 + 10)}
            self.assertEqual(client.post("/admin", data=big).status_code, 413)
            self.assertEqual(login(client).status_code, 302)

    def test_weak_secret_flag(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(make_app(td, secret_key="kurz").config["HB_WEAK_SECRET"])
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(make_app(td, secret_key="x" * 32).config["HB_WEAK_SECRET"])
        # Ein kurzer Schlüssel sperrt niemanden aus
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td, secret_key="kurz").test_client()
            self.assertEqual(login(client).status_code, 302)
            self.assertTrue(_logged_in(client))

    def test_csrf_failure_redirects_only_to_this_portal(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            login(client)
            r = client.post(
                "/motd", data={"motd": "x"}, headers={"Referer": "https://evil.example/x"}
            )
            self.assertEqual(r.status_code, 302)
            self.assertEqual(r.headers["Location"], "/choose")
            for bad in ("//evil.example/x", "javascript:alert(1)", "http://localhost.evil.example/"):
                r = client.post("/motd", data={"motd": "x"}, headers={"Referer": bad})
                self.assertEqual(r.headers["Location"], "/choose", bad)
            r = client.post(
                "/motd", data={"motd": "x"}, headers={"Referer": "http://localhost/motd?x=1"}
            )
            self.assertEqual(r.headers["Location"], "/motd?x=1")

    @_NEEDS_312
    def test_public_dashboard_error_is_generic(self):
        import modules.web_dashboard as wd

        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            with mock.patch.object(
                wd, "collect_dashboard", side_effect=RuntimeError("interner pfad /opt/geheim")
            ):
                r = client.get("/")
            page = r.get_data(as_text=True)
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("geheim", page)
            self.assertNotIn("RuntimeError", page)
            self.assertIn("nicht verfügbar", page)


class ServiceTokenDisplayTests(unittest.TestCase):
    """L6: der neue Service-Key steht nur in der Antwort, nie im Sitzungs-Cookie."""

    def test_new_token_is_shown_once_and_not_parked_in_the_session(self):
        from modules import service_api as sapi

        with tempfile.TemporaryDirectory() as td:
            sapi.configure(enabled=False, token_hash="", env_token="", log_dir=os.path.join(td, "logs"))
            self.addCleanup(
                sapi.configure, enabled=False, token_hash="", env_token="",
                log_dir=os.path.join(td, "logs"),
            )
            client = make_app(td).test_client()
            login(client)
            with mock.patch.object(sapi, "_persist_config"):
                r = client.post("/admin/api", data={"action": "generate", "csrf_token": csrf(client)})
            self.assertEqual(r.status_code, 200)          # keine Umleitung
            self.assertEqual(r.headers.get("Cache-Control"), "no-store")
            page = r.get_data(as_text=True)
            import re

            m = re.search(r'id="api-token-once" readonly value="([^"]+)"', page)
            self.assertIsNotNone(m)
            token = m.group(1)
            self.assertTrue(sapi.verify_token(token))
            # weder im Set-Cookie dieser Antwort noch in der Sitzung
            for cookie in r.headers.getlist("Set-Cookie"):
                self.assertNotIn(token, cookie)
            with client.session_transaction() as sess:
                self.assertNotIn("api_token_once", sess)
                self.assertNotIn(token, repr(dict(sess)))
            self.assertNotIn(token, client.get("/admin/api").get_data(as_text=True))

    def test_leftover_token_from_older_version_is_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            client = make_app(td).test_client()
            login(client)
            with client.session_transaction() as sess:
                sess["api_token_once"] = "alter-rest-token"
            page = client.get("/admin/api").get_data(as_text=True)
            self.assertNotIn("alter-rest-token", page)
            with client.session_transaction() as sess:
                self.assertNotIn("api_token_once", sess)


if __name__ == "__main__":
    unittest.main()
