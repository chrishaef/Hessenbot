#!/usr/bin/env python3
# Tests: client IP behind cloudflared, HTTPS detection, auth fail log, security headers.
# Run: python -m pytest modules/test_web_security.py -q

from __future__ import annotations

import os
import tempfile
import unittest

from modules import web_security as ws


class _Req:
    def __init__(
        self,
        *,
        remote_addr: str = "127.0.0.1",
        headers: dict | None = None,
        is_secure: bool = False,
    ):
        self.remote_addr = remote_addr
        self.headers = headers or {}
        self.is_secure = is_secure


class ClientIpTests(unittest.TestCase):
    def test_loopback_trusts_cf_connecting_ip(self):
        req = _Req(
            remote_addr="127.0.0.1",
            headers={"CF-Connecting-IP": "203.0.113.50"},
        )
        self.assertEqual(ws.client_ip(req, trust_cloudflare=True), "203.0.113.50")

    def test_loopback_ignores_invalid_cf_ip(self):
        req = _Req(
            remote_addr="127.0.0.1",
            headers={"CF-Connecting-IP": "not-an-ip"},
        )
        self.assertEqual(ws.client_ip(req, trust_cloudflare=True), "127.0.0.1")

    def test_lan_peer_ignores_spoofed_cf_header(self):
        req = _Req(
            remote_addr="192.168.1.20",
            headers={"CF-Connecting-IP": "198.51.100.1"},
        )
        self.assertEqual(ws.client_ip(req, trust_cloudflare=True), "192.168.1.20")

    def test_tailscale_peer_ignores_spoofed_cf_header(self):
        req = _Req(
            remote_addr="100.64.1.2",
            headers={"CF-Connecting-IP": "198.51.100.9"},
        )
        self.assertEqual(ws.client_ip(req, trust_cloudflare=True), "100.64.1.2")

    def test_trust_disabled_uses_remote_addr(self):
        req = _Req(
            remote_addr="127.0.0.1",
            headers={"CF-Connecting-IP": "203.0.113.50"},
        )
        self.assertEqual(ws.client_ip(req, trust_cloudflare=False), "127.0.0.1")


class HttpsDetectionTests(unittest.TestCase):
    def test_is_secure_true(self):
        self.assertTrue(ws.request_is_https(_Req(is_secure=True)))

    def test_forwarded_proto_only_from_loopback(self):
        ok = _Req(
            remote_addr="127.0.0.1",
            headers={"X-Forwarded-Proto": "https"},
        )
        bad = _Req(
            remote_addr="192.168.0.5",
            headers={"X-Forwarded-Proto": "https"},
        )
        self.assertTrue(ws.request_is_https(ok, trust_cloudflare=True))
        self.assertFalse(ws.request_is_https(bad, trust_cloudflare=True))

    def test_cf_visitor_from_loopback(self):
        req = _Req(
            remote_addr="::1",
            headers={"CF-Visitor": '{"scheme":"https"}'},
        )
        self.assertTrue(ws.request_is_https(req, trust_cloudflare=True))


class AuthLogAndDenyTests(unittest.TestCase):
    def test_log_login_failure_format(self):
        with tempfile.TemporaryDirectory() as td:
            ws.log_login_failure(
                log_dir=td, ip="203.0.113.7", username="admin", enabled=True
            )
            path = ws.auth_fail_log_path(td)
            text = open(path, encoding="utf-8").read().strip()
            self.assertIn(ws.AUTH_FAIL_LOG_PREFIX, text)
            self.assertIn("ip=203.0.113.7", text)
            self.assertIn("user=admin", text)
            self.assertNotIn("password", text.lower())

    def test_log_disabled_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            ws.log_login_failure(
                log_dir=td, ip="203.0.113.7", username="admin", enabled=False
            )
            self.assertFalse(os.path.isfile(ws.auth_fail_log_path(td)))

    def test_deny_list_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = ws.deny_list_path(td)
            self.assertFalse(ws.is_ip_denied("203.0.113.1", log_dir=td))
            ws.append_deny_ip("203.0.113.1", path=path)
            ws.append_deny_ip("203.0.113.1", path=path)  # idempotent
            self.assertTrue(ws.is_ip_denied("203.0.113.1", log_dir=td))
            ws.remove_deny_ip("203.0.113.1", path=path)
            self.assertFalse(ws.is_ip_denied("203.0.113.1", log_dir=td))


class SecurityHeaderTests(unittest.TestCase):
    def test_headers_include_csp_and_frame(self):
        req = _Req(remote_addr="127.0.0.1", headers={"X-Forwarded-Proto": "https"})
        h = ws.security_headers_for_request(req, enabled=True, trust_cloudflare=True)
        self.assertEqual(h.get("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", h.get("Content-Security-Policy", ""))
        self.assertIn("worker-src 'self' blob:", h.get("Content-Security-Policy", ""))
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("Strict-Transport-Security", h)

    def test_no_hsts_on_plain_http_lan(self):
        req = _Req(remote_addr="192.168.1.10", is_secure=False)
        h = ws.security_headers_for_request(req, enabled=True, trust_cloudflare=True)
        self.assertNotIn("Strict-Transport-Security", h)

    def test_disabled(self):
        self.assertEqual(
            ws.security_headers_for_request(_Req(), enabled=False),
            {},
        )


class FlaskAppSecurityTests(unittest.TestCase):
    def test_failed_login_logs_and_headers(self):
        from modules import admin_web as aw

        with tempfile.TemporaryDirectory() as td:
            app = aw.create_app(
                alert_path=os.path.join(td, "alert.txt"),
                news_path=os.path.join(td, "news.txt"),
                log_dir=td,
                admin_username="admin",
                admin_password="test-password-xyz",
                secret_key="unit-test-secret-key-32bytes!!",
                users_db_path=os.path.join(td, "users.db"),
                trust_cloudflare_headers=True,
                security_headers=True,
                auth_fail_log=True,
            )
            open(os.path.join(td, "alert.txt"), "w", encoding="utf-8").write("x")
            open(os.path.join(td, "news.txt"), "w", encoding="utf-8").write("y")
            client = app.test_client()
            # Simulate cloudflared: peer loopback + CF-Connecting-IP
            environ_base = {
                "REMOTE_ADDR": "127.0.0.1",
                "HTTP_CF_CONNECTING_IP": "198.51.100.33",
                "HTTP_X_FORWARDED_PROTO": "https",
            }
            resp = client.post(
                "/admin",
                data={"username": "admin", "password": "wrong"},
                environ_base=environ_base,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
            self.assertIn("Strict-Transport-Security", resp.headers)
            log_text = open(ws.auth_fail_log_path(td), encoding="utf-8").read()
            self.assertIn("ip=198.51.100.33", log_text)
            self.assertIn(ws.AUTH_FAIL_LOG_PREFIX, log_text)

    def test_denied_ip_cannot_login(self):
        from modules import admin_web as aw

        with tempfile.TemporaryDirectory() as td:
            app = aw.create_app(
                alert_path=os.path.join(td, "alert.txt"),
                news_path=os.path.join(td, "news.txt"),
                log_dir=td,
                admin_username="admin",
                admin_password="test-password-xyz",
                secret_key="unit-test-secret-key-32bytes!!",
                users_db_path=os.path.join(td, "users.db"),
            )
            open(os.path.join(td, "alert.txt"), "w", encoding="utf-8").write("x")
            open(os.path.join(td, "news.txt"), "w", encoding="utf-8").write("y")
            ws.append_deny_ip("198.51.100.44", path=ws.deny_list_path(td))
            client = app.test_client()
            resp = client.post(
                "/admin",
                data={"username": "admin", "password": "test-password-xyz"},
                environ_base={
                    "REMOTE_ADDR": "127.0.0.1",
                    "HTTP_CF_CONNECTING_IP": "198.51.100.44",
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertNotIn("/choose", resp.headers.get("Location", ""))

    def test_successful_login_no_fail_log(self):
        from modules import admin_web as aw

        with tempfile.TemporaryDirectory() as td:
            app = aw.create_app(
                alert_path=os.path.join(td, "alert.txt"),
                news_path=os.path.join(td, "news.txt"),
                log_dir=td,
                admin_username="admin",
                admin_password="test-password-xyz",
                secret_key="unit-test-secret-key-32bytes!!",
                users_db_path=os.path.join(td, "users.db"),
            )
            open(os.path.join(td, "alert.txt"), "w", encoding="utf-8").write("x")
            open(os.path.join(td, "news.txt"), "w", encoding="utf-8").write("y")
            client = app.test_client()
            resp = client.post(
                "/admin",
                data={"username": "admin", "password": "test-password-xyz"},
                environ_base={"REMOTE_ADDR": "192.168.1.50"},
                follow_redirects=False,
            )
            self.assertIn(resp.status_code, (302, 303))
            self.assertFalse(os.path.isfile(ws.auth_fail_log_path(td)))


class Fail2banInstallScriptTests(unittest.TestCase):
    def test_install_without_fail2ban_prepares_logs(self):
        import subprocess
        from pathlib import Path

        repo = Path(__file__).resolve().parents[1]
        script = repo / "script" / "install" / "fail2ban-webadmin.sh"
        with tempfile.TemporaryDirectory() as td:
            # Point "repo" at temp by copying nothing — script only needs logs dir under --repo
            env = os.environ.copy()
            env["FAIL2BAN_DIR"] = os.path.join(td, "no-fail2ban-dir")
            # Make command -v fail2ban-client fail by empty PATH except bash core
            r = subprocess.run(
                ["bash", str(script), "install", "--repo", td],
                capture_output=True,
                text=True,
                check=False,
                env={**env, "PATH": "/usr/bin:/bin"},
            )
            # fail2ban-client may exist on PATH — either way script should exit 0
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.isfile(os.path.join(td, "logs", "web_auth.log")))
            self.assertTrue(
                os.path.isfile(os.path.join(td, "logs", "web_auth_deny.list"))
            )


if __name__ == "__main__":
    unittest.main()
