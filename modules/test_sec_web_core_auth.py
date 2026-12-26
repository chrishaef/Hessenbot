#!/usr/bin/env python3
# Sicherheit: Login-Limit, Sitzungen, Rechte und Antwort-Header des Webportals.
# Run: python -m unittest modules.test_sec_web_core_auth

from __future__ import annotations

import os
import tempfile
import unittest

from modules import admin_web_auth as awa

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


if __name__ == "__main__":
    unittest.main()
