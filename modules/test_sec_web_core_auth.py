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


if __name__ == "__main__":
    unittest.main()
