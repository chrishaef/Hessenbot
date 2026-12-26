#!/usr/bin/env python3
# Warnspeicher, Sicherheit: Ingest über das Webportal nur über HTTPS oder aus privaten Netzen (Audit M11).
# Run: python -m unittest modules.test_sec_warnhub_portal

from __future__ import annotations

import json
import unittest

from flask import Flask

from modules.test_warnhub import TEXT, HubCase, env
from modules.warnhub import hub as hub_module
from modules.warnhub.listener import (ACTIVE_PATH, HEALTH_PATH, INGEST_PATH, STATUS_PATH, create_app,
                                      is_private_peer, mount_on_portal)

PUBLIC = "203.0.113.9"


class PortalTransportTests(HubCase):
    def setUp(self):
        super().setUp()
        app = Flask("portal-test")
        mount_on_portal(app)                                                # wie admin_web: ohne eigene HTTPS-Erkennung
        self.client = app.test_client()
        hub_module.set_hub(self.hub)
        self.addCleanup(hub_module.set_hub, None)
        self.auth = {"Authorization": f"Bearer {self.tokens['gw-a']}"}

    def health(self, peer, headers=None, **kw):
        return self.client.get(HEALTH_PATH, headers={**self.auth, **(headers or {})},
                               environ_base={"REMOTE_ADDR": peer}, **kw)

    def test_private_and_public_addresses(self):
        for address in ("127.0.0.1", "127.8.9.1", "::1", "10.1.2.3", "172.16.0.1", "172.17.0.2", "172.31.255.254",
                        "192.168.178.20", "169.254.10.1", "100.64.0.1", "100.100.20.30", "fd12:3456::1",
                        "fe80::1", "fe80::1%eth0", "::ffff:192.168.1.5", "[::1]"):
            self.assertTrue(is_private_peer(address), address)
        for address in ("8.8.8.8", PUBLIC, "172.32.0.1", "172.15.255.255", "100.128.0.1", "100.63.255.255",
                        "192.169.0.1", "2001:db8::1", "::ffff:8.8.8.8", "0.0.0.0", "", None, "localhost", "unsinn"):
            self.assertFalse(is_private_peer(address), address)

    def test_plain_http_from_a_public_address_is_refused_on_every_path(self):
        body = json.dumps(env(text=TEXT)).encode("utf-8")
        public = {"REMOTE_ADDR": PUBLIC}
        with self.assertLogs("warnhub", level="WARNING") as logs:
            responses = [
                self.client.post(INGEST_PATH, data=body, headers=self.auth, environ_base=public),
                self.client.post(STATUS_PATH, data=b"{}", headers=self.auth, environ_base=public),
                self.client.get(HEALTH_PATH, headers=self.auth, environ_base=public),
                self.client.get(ACTIVE_PATH, headers=self.auth, environ_base=public),
                self.client.get(HEALTH_PATH, environ_base=public),                       # auch ohne Token
            ]
        for response in responses:
            self.assertEqual(response.status_code, 403)
            self.assertIn("plain HTTP is only accepted from this device or a private network",
                          response.get_json()["error"])
            self.assertIn("allowInsecureHttp", response.get_json()["error"])
        self.assertEqual(len(logs.output), 1)                               # nicht je Anfrage ein Logeintrag
        self.assertIn(PUBLIC, logs.output[0])
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 0)

    def test_the_usual_setups_keep_working_over_plain_http(self):
        body = json.dumps(env(text=TEXT)).encode("utf-8")
        for peer in ("127.0.0.1", "::1", "172.17.0.2", "192.168.1.20", "10.8.0.3", "100.100.20.30"):
            self.assertEqual(self.health(peer).status_code, 200, peer)
        response = self.client.post(INGEST_PATH, data=body, headers=self.auth,
                                    environ_base={"REMOTE_ADDR": "172.17.0.2"})        # Gateway im Docker-Container
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get(HEALTH_PATH, environ_base={"REMOTE_ADDR": "192.168.1.20"}).status_code, 401)

    def test_https_is_always_fine(self):
        self.assertEqual(self.health(PUBLIC, base_url="https://bot.example").status_code, 200)

    def test_behind_a_local_proxy_the_peer_is_loopback_but_the_sender_may_be_public(self):
        for headers in ({"X-Forwarded-For": "198.51.100.7"}, {"CF-Connecting-IP": "198.51.100.7"},
                        {"X-Real-IP": "198.51.100.7"}, {"X-Forwarded-Proto": "http"},
                        {"X-Forwarded-For": "192.168.1.5"}):                # auch das kann der Absender behaupten
            self.assertEqual(self.health("127.0.0.1", headers).status_code, 403, headers)
        # der Proxy meldet HTTPS: in Ordnung
        self.assertEqual(self.health("127.0.0.1", {"X-Forwarded-For": "198.51.100.7",
                                                   "X-Forwarded-Proto": "https"}).status_code, 200)
        self.assertEqual(self.health("127.0.0.1", {"CF-Connecting-IP": "198.51.100.7",
                                                   "CF-Visitor": '{"scheme":"https"}'}).status_code, 200)
        # Kopfzeilen einer öffentlichen Gegenstelle zählen nie
        self.assertEqual(self.health(PUBLIC, {"X-Forwarded-Proto": "https"}).status_code, 403)
        self.assertEqual(self.health(PUBLIC, {"X-Forwarded-For": "127.0.0.1"}).status_code, 403)

    def test_operator_can_allow_plain_http_explicitly(self):
        self.hub.config.allow_insecure_http = True
        self.assertEqual(self.health(PUBLIC).status_code, 200)
        self.assertEqual(self.health("127.0.0.1", {"X-Forwarded-For": "198.51.100.7"}).status_code, 200)

    def test_switched_off_still_answers_404_first(self):
        self.hub.config.via_portal = False
        self.assertEqual(self.health(PUBLIC).status_code, 404)

    def test_own_listener_is_not_affected(self):
        """Der eigene Listener hat seine eigene Regel (TLS oder Loopback) schon beim Start."""
        client = create_app(self.hub.ingest, self.hub.active_page).test_client()
        response = client.get(HEALTH_PATH, headers=self.auth, environ_base={"REMOTE_ADDR": PUBLIC})
        self.assertEqual(response.status_code, 200)

    def test_custom_https_check_is_used(self):
        app = Flask("portal-test-2")
        mount_on_portal(app, is_https=lambda request: request.headers.get("X-Test") == "tls")
        client = app.test_client()
        public = {"REMOTE_ADDR": PUBLIC}
        self.assertEqual(client.get(HEALTH_PATH, headers=self.auth, environ_base=public).status_code, 403)
        self.assertEqual(client.get(HEALTH_PATH, headers={**self.auth, "X-Test": "tls"},
                                    environ_base=public).status_code, 200)


if __name__ == "__main__":
    unittest.main()
