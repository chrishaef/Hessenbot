#!/usr/bin/env python3
# Sicherheit (M7): [webAdmin] proxyMode bestimmt, welchem Header die Besucheradresse
# entnommen wird; IPv6 zählt für Limits und Sperrliste als /64.
# Run: python -m pytest modules/test_sec_web_public_proxy.py -q

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from werkzeug.datastructures import Headers

from modules import web_security as ws


class _Req:
    def __init__(self, *, remote_addr: str = "127.0.0.1", headers=None, is_secure: bool = False):
        self.remote_addr = remote_addr
        self.headers = headers or {}
        self.is_secure = is_secure


class _ModeCase(unittest.TestCase):
    def setUp(self):
        ws.set_proxy_mode(None)

    def tearDown(self):
        ws.set_proxy_mode(None)


class ProxyModeSettingTests(_ModeCase):
    def test_default_and_unknown_values_mean_cloudflare(self):
        self.assertEqual(ws.normalize_proxy_mode(""), "cloudflare")
        self.assertEqual(ws.normalize_proxy_mode(None), "cloudflare")
        self.assertEqual(ws.normalize_proxy_mode("nginx"), "cloudflare")
        self.assertEqual(ws.normalize_proxy_mode(" Forwarded "), "forwarded")
        self.assertEqual(ws.normalize_proxy_mode("NONE"), "none")

    def test_mode_is_read_from_the_webadmin_section(self):
        import modules.settings as st

        had = "proxyMode" in st.config["webAdmin"]
        old = st.config["webAdmin"].get("proxyMode", "")
        try:
            st.config.remove_option("webAdmin", "proxyMode")
            self.assertEqual(ws.proxy_mode(), "cloudflare")
            st.config["webAdmin"]["proxyMode"] = "forwarded"
            self.assertEqual(ws.proxy_mode(), "forwarded")
            st.config["webAdmin"]["proxyMode"] = "none"
            self.assertEqual(ws.proxy_mode(), "none")
            ws.set_proxy_mode("cloudflare")
            self.assertEqual(ws.proxy_mode(), "cloudflare")
        finally:
            if had:
                st.config["webAdmin"]["proxyMode"] = old
            else:
                st.config.remove_option("webAdmin", "proxyMode")

    def test_template_ships_the_default(self):
        import configparser

        here = os.path.dirname(os.path.abspath(__file__))
        cfg = configparser.ConfigParser()
        cfg.optionxform = str
        cfg.read(os.path.join(here, "..", "config.template"), encoding="utf-8")
        self.assertEqual(cfg["webAdmin"]["proxyMode"], "cloudflare")
        self.assertEqual(cfg["webAdmin"]["trustCloudflareHeaders"], "True")


class ClientIpTests(_ModeCase):
    def test_cloudflare_mode_is_the_previous_behaviour(self):
        ws.set_proxy_mode("cloudflare")
        req = _Req(headers={"CF-Connecting-IP": "203.0.113.50", "X-Forwarded-For": "198.51.100.1"})
        self.assertEqual(ws.client_ip(req, trust_cloudflare=True), "203.0.113.50")
        self.assertEqual(ws.client_ip(req, trust_cloudflare=False), "127.0.0.1")
        # X-Forwarded-For allein zählt in diesem Modus nicht.
        only_xff = _Req(headers={"X-Forwarded-For": "198.51.100.1"})
        self.assertEqual(ws.client_ip(only_xff), "127.0.0.1")
        lan = _Req(remote_addr="192.168.1.20", headers={"CF-Connecting-IP": "198.51.100.1"})
        self.assertEqual(ws.client_ip(lan), "192.168.1.20")

    def test_forwarded_mode_takes_the_rightmost_entry_and_ignores_cf_header(self):
        ws.set_proxy_mode("forwarded")
        req = _Req(
            headers={
                # links: vom Besucher frei gewählt; rechts: vom lokalen Proxy angehängt
                "X-Forwarded-For": "198.51.100.7, 10.0.0.1 , 203.0.113.9",
                "CF-Connecting-IP": "192.0.2.66",
            }
        )
        self.assertEqual(ws.client_ip(req), "203.0.113.9")
        # Gilt unabhängig vom Cloudflare-Schalter.
        self.assertEqual(ws.client_ip(req, trust_cloudflare=False), "203.0.113.9")
        spoof_only = _Req(headers={"CF-Connecting-IP": "192.0.2.66"})
        self.assertEqual(ws.client_ip(spoof_only), "127.0.0.1")

    def test_forwarded_mode_only_for_loopback_peers(self):
        ws.set_proxy_mode("forwarded")
        lan = _Req(remote_addr="192.168.1.20", headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(ws.client_ip(lan), "192.168.1.20")

    def test_forwarded_mode_entry_forms(self):
        ws.set_proxy_mode("forwarded")
        cases = {
            "203.0.113.9:4711": "203.0.113.9",
            "[2001:db8::1]:443": "2001:db8::1",
            "2001:db8::7": "2001:db8::7",
            "unknown": "127.0.0.1",
            "198.51.100.1, garbage": "127.0.0.1",
            "": "127.0.0.1",
        }
        for value, expected in cases.items():
            self.assertEqual(ws.client_ip(_Req(headers={"X-Forwarded-For": value})), expected, value)

    def test_forwarded_mode_uses_the_last_of_several_header_lines(self):
        ws.set_proxy_mode("forwarded")
        headers = Headers()
        headers.add("X-Forwarded-For", "198.51.100.7")
        headers.add("X-Forwarded-For", "203.0.113.9")
        self.assertEqual(ws.client_ip(_Req(headers=headers)), "203.0.113.9")

    def test_none_mode_always_uses_the_tcp_peer(self):
        ws.set_proxy_mode("none")
        req = _Req(headers={"CF-Connecting-IP": "203.0.113.50", "X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(ws.client_ip(req, trust_cloudflare=True), "127.0.0.1")


class HttpsDetectionTests(_ModeCase):
    def test_proto_headers_per_mode(self):
        proto = _Req(headers={"X-Forwarded-Proto": "https"})
        visitor = _Req(remote_addr="::1", headers={"CF-Visitor": '{"scheme":"https"}'})
        ws.set_proxy_mode("cloudflare")
        self.assertTrue(ws.request_is_https(proto, trust_cloudflare=True))
        self.assertTrue(ws.request_is_https(visitor, trust_cloudflare=True))
        self.assertFalse(ws.request_is_https(proto, trust_cloudflare=False))
        ws.set_proxy_mode("forwarded")
        self.assertTrue(ws.request_is_https(proto, trust_cloudflare=False))
        self.assertFalse(ws.request_is_https(visitor, trust_cloudflare=True))
        ws.set_proxy_mode("none")
        self.assertFalse(ws.request_is_https(proto, trust_cloudflare=True))
        self.assertFalse(ws.request_is_https(visitor, trust_cloudflare=True))
        self.assertTrue(ws.request_is_https(_Req(is_secure=True)))


class Ipv6BucketTests(_ModeCase):
    def test_ipv6_is_keyed_by_its_64_network(self):
        a = ws.rate_limit_key("2001:db8:1:2::1")
        b = ws.rate_limit_key("2001:db8:1:2:ffff:ffff:ffff:9")
        c = ws.rate_limit_key("2001:db8:1:3::1")
        self.assertEqual(a, "2001:db8:1:2::/64")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(ws.rate_limit_key("[2001:db8:1:2::5]"), a)
        self.assertEqual(ws.rate_limit_key("fe80::1%eth0"), "fe80::/64")

    def test_ipv4_loopback_and_mapped_addresses_stay_single(self):
        self.assertEqual(ws.rate_limit_key("203.0.113.7"), "203.0.113.7")
        self.assertNotEqual(ws.rate_limit_key("203.0.113.7"), ws.rate_limit_key("203.0.113.8"))
        self.assertEqual(ws.rate_limit_key("::ffff:203.0.113.7"), "203.0.113.7")
        self.assertEqual(ws.rate_limit_key("::1"), "::1")
        self.assertEqual(ws.rate_limit_key("kein-ip"), "kein-ip")
        self.assertEqual(ws.rate_limit_key(""), "0.0.0.0")

    def test_deny_list_blocks_the_whole_64(self):
        with tempfile.TemporaryDirectory() as td:
            path = ws.deny_list_path(td)
            ws.append_deny_ip("2001:db8:1:2::1", path=path)
            ws.append_deny_ip("203.0.113.1", path=path)
            self.assertTrue(ws.is_ip_denied("2001:db8:1:2::1", log_dir=td))
            self.assertTrue(ws.is_ip_denied("2001:db8:1:2:aaaa::77", log_dir=td))
            self.assertFalse(ws.is_ip_denied("2001:db8:1:3::1", log_dir=td))
            self.assertTrue(ws.is_ip_denied("203.0.113.1", log_dir=td))
            self.assertFalse(ws.is_ip_denied("203.0.113.2", log_dir=td))
            self.assertFalse(ws.is_ip_denied("", log_dir=td))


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
        admin_password="test-password-xyz",
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


class LimiterKeyTests(_ModeCase):
    """Limit von /api/public/dashboard-live: 30 je Minute und Schlüssel."""

    PATH = "/api/public/dashboard-live?view=bbs"

    def _codes(self, headers_for, n: int = 31):
        from modules import web_dashboard as wd

        with tempfile.TemporaryDirectory() as td:
            client = _make_app(td).test_client()
            with mock.patch.object(wd, "collect_live_payload", return_value={"ok": True}):
                return [client.get(self.PATH, headers=headers_for(i)).status_code for i in range(n)]

    def test_forwarded_mode_a_rotating_cf_header_buys_no_new_bucket(self):
        ws.set_proxy_mode("forwarded")
        codes = self._codes(
            lambda i: {
                "CF-Connecting-IP": f"198.51.100.{i}",
                "X-Forwarded-For": f"192.0.2.{i}, 203.0.113.9",
            }
        )
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30], 429)

    def test_none_mode_headers_buy_no_new_bucket(self):
        ws.set_proxy_mode("none")
        codes = self._codes(
            lambda i: {"CF-Connecting-IP": f"198.51.100.{i}", "X-Forwarded-For": f"192.0.2.{i}"}
        )
        self.assertEqual(codes[30], 429)

    def test_ipv6_addresses_of_one_64_share_a_bucket(self):
        ws.set_proxy_mode("cloudflare")
        codes = self._codes(lambda i: {"CF-Connecting-IP": f"2001:db8:1:2::{i + 1:x}"})
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30], 429)

    def test_cloudflare_mode_still_keys_by_the_cloudflare_header(self):
        ws.set_proxy_mode("cloudflare")
        codes = self._codes(lambda i: {"CF-Connecting-IP": f"198.51.100.{i}"})
        self.assertEqual(codes, [200] * 31)


if __name__ == "__main__":
    unittest.main()
