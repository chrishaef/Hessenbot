#!/usr/bin/env python3
# Public portal Open Graph / Twitter preview tags and social image.
# Run: python -m pytest modules/test_portal_social_preview.py -q

from __future__ import annotations

import os
import struct
import tempfile
import unittest

from modules.admin_web_theme import (
    SOCIAL_PREVIEW_PATH,
    SOCIAL_PREVIEW_SITE,
    portal_shell_start,
    portal_social_meta,
)


PASSWORD = "test-password-xyz"


def _make_app(td: str):
    from modules import admin_web as aw

    alert = os.path.join(td, "alert.txt")
    news = os.path.join(td, "news.txt")
    open(alert, "w", encoding="utf-8").write("x")
    open(news, "w", encoding="utf-8").write("y")
    os.makedirs(os.path.join(td, "logs"), exist_ok=True)
    app = aw.create_app(
        alert_path=alert,
        news_path=news,
        log_dir=os.path.join(td, "logs"),
        admin_username="admin",
        admin_password=PASSWORD,
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


def _png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("not a PNG")
    length = struct.unpack(">I", data[8:12])[0]
    if data[12:16] != b"IHDR":
        raise AssertionError("missing IHDR")
    width, height = struct.unpack(">II", data[16:24])
    if length < 8:
        raise AssertionError("short IHDR")
    return width, height


class PortalSocialPreviewTests(unittest.TestCase):
    def test_shell_without_request_omits_social_tags(self):
        html = portal_shell_start(
            title="Statistik – Hessenbot",
            show_lagebild=False,
        )
        self.assertNotIn('property="og:image"', html)
        self.assertNotIn('name="twitter:card"', html)

    def test_public_page_emits_absolute_preview_tags(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            resp = client.get("/", headers={"Host": "bot.meshhessen.de"})
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            image = "http://bot.meshhessen.de" + SOCIAL_PREVIEW_PATH
            self.assertIn('property="og:title" content="Der Hessenbot"', html)
            self.assertIn('name="twitter:title" content="Der Hessenbot"', html)
            self.assertNotIn('property="og:title" content="Statistik – Hessenbot"', html)
            self.assertIn(
                'property="og:description" content="Meshtastic-Bot für Mesh Hessen"',
                html,
            )
            self.assertIn(
                'name="twitter:description" content="Meshtastic-Bot für Mesh Hessen"',
                html,
            )
            self.assertNotIn(
                'property="og:description" content="Meshtastic-Bot für Mesh Hessen · '
                + SOCIAL_PREVIEW_SITE
                + '"',
                html,
            )
            self.assertIn(f'property="og:image" content="{image}"', html)
            self.assertIn('property="og:image:width" content="1200"', html)
            self.assertIn('property="og:image:height" content="1200"', html)
            self.assertIn('name="twitter:card" content="summary"', html)
            self.assertNotIn('name="twitter:card" content="summary_large_image"', html)
            self.assertNotIn("/static/portal/social-preview.png", html)
            self.assertIn(f'name="twitter:image" content="{image}"', html)
            self.assertIn(SOCIAL_PREVIEW_SITE, html)

    def test_https_forwarded_proto_uses_https_image_url(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            resp = client.get(
                "/befehle",
                headers={
                    "Host": "bot.meshhessen.de",
                    "X-Forwarded-Proto": "https",
                },
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn(
                'property="og:url" content="https://bot.meshhessen.de/befehle"',
                html,
            )
            self.assertIn(
                'property="og:image" content="https://bot.meshhessen.de/static/portal/social-preview-square.png"',
                html,
            )
            self.assertIn('property="og:title" content="Befehle – Hessenbot"', html)

    def test_cf_visitor_https_uses_https_urls(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            resp = client.get(
                "/",
                headers={
                    "Host": "bot.meshhessen.de",
                    "CF-Visitor": '{"scheme":"https"}',
                },
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn(
                'property="og:url" content="https://bot.meshhessen.de/"',
                html,
            )
            self.assertIn(
                'property="og:image" content="https://bot.meshhessen.de/static/portal/social-preview-square.png"',
                html,
            )

    def test_lan_http_and_spoofed_proto_stay_http(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            lan = client.get(
                "/",
                headers={"Host": "192.168.1.10:5000"},
                environ_base={"REMOTE_ADDR": "192.168.1.20"},
            )
            self.assertEqual(lan.status_code, 200)
            lan_html = lan.get_data(as_text=True)
            self.assertIn(
                'property="og:url" content="http://192.168.1.10:5000/"',
                lan_html,
            )
            self.assertIn(
                'property="og:image" content="http://192.168.1.10:5000/static/portal/social-preview-square.png"',
                lan_html,
            )
            spoof = client.get(
                "/",
                headers={
                    "Host": "bot.meshhessen.de",
                    "X-Forwarded-Proto": "https",
                },
                environ_base={"REMOTE_ADDR": "192.168.1.20"},
            )
            self.assertEqual(spoof.status_code, 200)
            spoof_html = spoof.get_data(as_text=True)
            self.assertIn(
                'property="og:image" content="http://bot.meshhessen.de/static/portal/social-preview-square.png"',
                spoof_html,
            )

    def test_preview_image_url_returns_png(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            resp = client.get(SOCIAL_PREVIEW_PATH)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("image/png", resp.headers.get("Content-Type", ""))
            self.assertLess(len(resp.data), 300 * 1024)
            width, height = _png_size(resp.data)
            self.assertEqual((width, height), (1200, 1200))
            stale = client.get("/static/portal/social-preview.png")
            self.assertEqual(stale.status_code, 404)

    def test_admin_preview_text_stays_generic(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            login = client.get("/admin", headers={"Host": "bot.meshhessen.de"})
            self.assertEqual(login.status_code, 200)
            login_html = login.get_data(as_text=True)
            self.assertIn('property="og:title" content="Der Hessenbot"', login_html)
            self.assertIn('name="twitter:title" content="Der Hessenbot"', login_html)
            self.assertNotIn('property="og:title" content="Admin – Hessenbot"', login_html)
            self.assertNotIn('name="twitter:title" content="Admin – Hessenbot"', login_html)

            client.post(
                "/admin",
                data={"username": "admin", "password": PASSWORD},
                headers={"Host": "bot.meshhessen.de"},
            )
            logs = client.get("/logs", headers={"Host": "bot.meshhessen.de"})
            self.assertEqual(logs.status_code, 200)
            head = logs.get_data(as_text=True).split("<body", 1)[0]
            self.assertIn('property="og:title" content="Der Hessenbot"', head)
            self.assertIn('name="twitter:title" content="Der Hessenbot"', head)
            self.assertNotIn('property="og:title" content="Logdateien – Hessenbot"', head)
            self.assertNotIn(PASSWORD, head)
            self.assertNotIn("unit-test-secret-key", head)

            secret_name = "meshbot-secret.log"
            open(os.path.join(td, "logs", secret_name), "w", encoding="utf-8").write(
                "psk=not-for-preview"
            )
            view = client.get(
                f"/view/{secret_name}", headers={"Host": "bot.meshhessen.de"}
            )
            self.assertEqual(view.status_code, 200)
            view_html = view.get_data(as_text=True)
            preview = "\n".join(
                line for line in view_html.splitlines()
                if 'property="og:' in line
                or 'name="twitter:' in line
                or 'name="description"' in line
            )
            self.assertIn('property="og:title" content="Der Hessenbot"', preview)
            self.assertIn('name="twitter:title" content="Der Hessenbot"', preview)
            self.assertNotIn(secret_name, preview)
            self.assertNotIn("psk=not-for-preview", preview)
            self.assertNotIn("Log:", preview)

    def test_unsafe_host_omits_social_tags(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            with app.test_request_context("/", headers={"Host": "evil.example/\"onload=alert(1)"}):
                self.assertEqual(portal_social_meta(title="Hessenbot", public=True), "")


if __name__ == "__main__":
    unittest.main()
