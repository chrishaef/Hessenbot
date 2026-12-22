#!/usr/bin/env python3
# Warnspeicher: HTTP-Listener für Gateways, ACP-Seite, Einstellungen, Anbindung an den Bot.
# Run: python -m pytest modules/test_warnhub_web.py -q

from __future__ import annotations

import configparser
import json
import os
import ssl
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

from modules import admin_web_auth as awa
from modules.test_warnhub import HESSEN, PARIS, TEXT, HubCase, env, ts
from modules.warnhub import admin as warn_admin
from modules.warnhub import hub as hub_module
from modules.warnhub.config import HubConfig, from_settings
from modules.warnhub.hub import WarnHub
from modules.warnhub.listener import IngestListener, create_app, is_loopback

INGEST = "/api/v1/warnings/ingest"
STATUS = "/api/v1/warnings/receivers/status"
HEALTH = "/api/v1/warnings/health"
ACTIVE = "/api/v1/warnings/active"


class ListenerHttpTests(HubCase):
    """Die vier Pfade der API v1 über HTTP (Flask-Testclient)."""

    def setUp(self):
        super().setUp()
        self.client = create_app(self.hub.ingest, self.hub.active_page).test_client()
        self.auth = {"Authorization": f"Bearer {self.tokens['gw-a']}"}

    def test_health_needs_a_token_and_reveals_nothing(self):
        self.assertEqual(self.client.get(HEALTH).status_code, 401)
        self.assertEqual(self.client.get(HEALTH, headers={"Authorization": "Bearer falsch"}).status_code, 401)
        self.assertEqual(self.client.get(HEALTH, headers={"Authorization": "Basic abc"}).status_code, 401)
        response = self.client.get(HEALTH, headers=self.auth)
        self.assertEqual((response.status_code, response.get_json()), (200, {"status": "ok", "api": "v1"}))
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_ingest_status_codes(self):
        envelope = env(text=TEXT)
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        self.assertEqual(self.client.post(INGEST, data=body).status_code, 401)
        response = self.client.post(INGEST, data=body, headers=self.auth)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["event_id"], envelope["event_id"])
        self.assertEqual(self.client.post(INGEST, data=body, headers=self.auth).status_code, 200)
        self.assertEqual(self.client.post(INGEST, data=b"{nicht json", headers=self.auth).status_code, 400)
        too_big = b"x" * (self.hub.config.max_request_bytes + 1)
        self.assertEqual(self.client.post(INGEST, data=too_big, headers=self.auth).status_code, 413)
        self.assertEqual(self.client.get(INGEST, headers=self.auth).status_code, 405)
        self.assertEqual(self.client.get("/admin").status_code, 404)        # keine Oberfläche auf diesem Port
        self.assertEqual(self.client.get("/").status_code, 404)

    def test_temporary_failure_is_a_5xx_never_a_4xx(self):
        """Bei einem internen Fehler muss das Gateway wiederholen dürfen (kein Dead Letter)."""
        with mock.patch.object(self.hub.ingest, "ingest", side_effect=RuntimeError("Datenträger voll")), \
                self.assertLogs("warnhub", level="ERROR"):
            response = self.client.post(INGEST, data=b"{}", headers=self.auth)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "5")

    def test_receiver_status_and_active_list(self):
        self.feed(env(text=TEXT))
        report = {
            "schema_version": "1.0", "gateway_id": "gw-a", "mode": "live", "observed_at": ts(),
            "time_quality": "synced", "sequence": 1, "boot_id": "11111111-1111-4111-8111-111111111111",
            "receiver_state": "receiving", "asa_state": "monitoring", "software_version": "0.1.0",
        }
        self.assertEqual(self.client.post(STATUS, json=report, headers=self.auth).status_code, 200)
        self.assertEqual(self.client.post(STATUS, json=report).status_code, 401)
        self.assertEqual(self.client.get(ACTIVE).status_code, 401)
        page = self.client.get(ACTIVE, headers=self.auth).get_json()
        self.assertEqual((len(page["items"]), page["page"], page["pages"]), (1, 1, 1))
        self.assertEqual(page["items"][0]["text"], TEXT)


class ListenerSocketTests(unittest.TestCase):
    def _hub(self, **kw):
        hub = WarnHub(HubConfig(enabled=True, db_path=":memory:", port=0, **kw))
        self.addCleanup(hub.store.close)
        return hub

    def test_plain_http_only_on_loopback_unless_explicitly_allowed(self):
        self.assertTrue(is_loopback("127.0.0.1"))
        self.assertTrue(is_loopback("::1"))
        self.assertFalse(is_loopback("0.0.0.0"))
        self.assertFalse(is_loopback("172.17.0.1"))
        hub = self._hub(host="0.0.0.0")
        with self.assertLogs("warnhub", level="ERROR"):
            self.assertFalse(hub.listener.start())
        self.assertIn("TLS", hub.listener.error)
        hub = self._hub(host="0.0.0.0", allow_insecure_http=True)
        self.assertTrue(hub.listener.start())
        hub.listener.stop()

    def test_broken_certificate_does_not_start_an_unencrypted_listener(self):
        hub = self._hub(tls_cert="/nicht/da.pem", tls_key="/nicht/da.key")
        with self.assertLogs("warnhub", level="ERROR"):
            self.assertFalse(hub.listener.start())
        self.assertIn("Zertifikat", hub.listener.error)

    def test_real_socket_roundtrip(self):
        hub = self._hub()
        token = hub.ingest.add_gateway("gw-a")
        self.assertTrue(hub.listener.start())
        self.addCleanup(hub.listener.stop)
        base = f"http://127.0.0.1:{hub.listener.port}"

        def call(method, path, body=None, auth=True):
            request = urllib.request.Request(base + path, data=body, method=method)
            if auth:
                request.add_header("Authorization", f"Bearer {token}")
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as error:
                return error.code, None

        self.assertEqual(call("GET", HEALTH), (200, {"status": "ok", "api": "v1"}))
        self.assertEqual(call("GET", HEALTH, auth=False)[0], 401)
        envelope = env(text=TEXT)
        status, ack = call("POST", INGEST, json.dumps(envelope).encode())
        self.assertEqual((status, ack["stored"]), (201, True))
        big = b"x" * (hub.config.max_request_bytes + 2048)
        self.assertEqual(call("POST", INGEST, big)[0], 413)

    def test_tls_listener_with_local_ca(self):
        """HTTPS mit selbst ausgestelltem Zertifikat: ohne die CA wird die Verbindung abgelehnt."""
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.x509.oid import NameOID
        except ImportError:
            self.skipTest("cryptography nicht installiert")
        import datetime
        import ipaddress

        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hessenbot-test")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256())
        )
        with tempfile.TemporaryDirectory() as td:
            cert_path, key_path = os.path.join(td, "cert.pem"), os.path.join(td, "key.pem")
            with open(cert_path, "wb") as fh:
                fh.write(cert.public_bytes(serialization.Encoding.PEM))
            with open(key_path, "wb") as fh:
                fh.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
            hub = self._hub(tls_cert=cert_path, tls_key=key_path)
            token = hub.ingest.add_gateway("gw-a")
            self.assertTrue(hub.listener.start())
            self.addCleanup(hub.listener.stop)
            self.assertTrue(hub.listener.url.startswith("https://"))
            url = f"https://127.0.0.1:{hub.listener.port}{HEALTH}"
            request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
            trusted = ssl.create_default_context(cafile=cert_path)
            with urllib.request.urlopen(request, timeout=10, context=trusted) as response:
                self.assertEqual(response.status, 200)
            with self.assertRaises(urllib.error.URLError):
                urllib.request.urlopen(request, timeout=10, context=ssl.create_default_context())


# --------------------------------------------------------------------------- ACP


def _make_app(td: str):
    from modules import admin_web as aw

    alert, news = os.path.join(td, "alert.txt"), os.path.join(td, "news.txt")
    for path in (alert, news):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x")
    app = aw.create_app(
        alert_path=alert, news_path=news, log_dir=os.path.join(td, "logs"), admin_username="admin",
        admin_password="test-password-xyz", secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


class AcpTests(HubCase):
    MODE = "manual"

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.app = _make_app(self._td.name)
        self.client = self.app.test_client()
        hub_module.set_hub(self.hub)
        self.addCleanup(hub_module.set_hub, None)
        self.client.post("/admin", data={"username": "admin", "password": "test-password-xyz"})

    def csrf(self):
        with self.client.session_transaction() as session:
            return awa.ensure_csrf_token(session)

    def post(self, envelope, expect=201):  # HubCase.post → Ingest
        return super().post(envelope, expect)

    def form(self, **data):
        return self.client.post("/warnungen", data={"csrf_token": self.csrf(), **data}, follow_redirects=True)

    def test_page_needs_a_login_and_shows_how_to_enable(self):
        anonymous = self.app.test_client().get("/warnungen")
        self.assertIn(anonymous.status_code, (301, 302))
        hub_module.set_hub(None)
        html = self.client.get("/warnungen").get_data(as_text=True)
        self.assertIn("[warnings] enabled = True", html)

    def test_all_views_render(self):
        envelope = env(text=TEXT)
        signal = env(iid=4)
        self.feed(envelope, env(cells=(PARIS,), iid=15, notes=("asa_function_test",)), signal)
        short_id = self.incident(envelope)["short_id"]
        for query in ("", "?view=list", "?view=list&scope=tests", "?view=list&scope=outside", "?view=list&scope=all",
                      "?view=queue", "?view=logs", f"?id={short_id}", "?id=A2B3"):
            response = self.client.get("/warnungen" + query)
            self.assertEqual(response.status_code, 200, query)
        html = self.client.get(f"/warnungen?id={short_id}").get_data(as_text=True)
        self.assertIn("Großbrand in Frankfurt-Höchst", html)
        self.assertIn("<svg", html)                                      # Karte aus lokalen Daten
        self.assertNotIn("http://", html.split("<svg", 1)[1].split("</svg>", 1)[0])
        self.assertIn("Freigeben für Kanal 2", html)
        html = self.client.get(f"/warnungen?id={self.incident(signal)['short_id']}").get_data(as_text=True)
        self.assertIn("Kein Text empfangen", html)

    def test_b18_text_from_a_gateway_is_escaped(self):
        nasty = '<script>alert("x")</script> Bitte Fenster schließen. <img src=x onerror=alert(1)>'
        envelope = env(text=nasty)
        envelope["source"]["ensemble_label"] = "<b>hr</b>"
        self.feed(envelope)
        short_id = self.incident(envelope)["short_id"]
        for query in (f"?id={short_id}", "?view=list", "?view=queue", "?view=logs"):
            html = self.client.get("/warnungen" + query).get_data(as_text=True)
            self.assertNotIn("<script>alert", html, query)
            self.assertNotIn("<img src=x", html, query)
        self.assertIn("&lt;script&gt;alert", self.client.get(f"/warnungen?id={short_id}").get_data(as_text=True))

    def test_gateway_token_is_shown_exactly_once(self):
        response = self.form(action="add_gateway", gateway_id="gw-neu", label="Dachboden")
        html = response.get_data(as_text=True)
        self.assertIn("nur dieses eine Mal", html)
        token = html.split('<code style="user-select:all">', 1)[1].split("</code>", 1)[0]
        self.assertEqual(self.hub.ingest.health(token)[0], 200)
        self.assertNotIn(token, self.client.get("/warnungen").get_data(as_text=True))
        self.assertIn("gibt es schon", self.form(action="add_gateway", gateway_id="gw-neu").get_data(as_text=True))
        html = self.form(action="rotate_token", gateway_id="gw-neu").get_data(as_text=True)
        new_token = html.split('<code style="user-select:all">', 1)[1].split("</code>", 1)[0]
        self.assertEqual((self.hub.ingest.health(token)[0], self.hub.ingest.health(new_token)[0]), (401, 200))
        self.form(action="disable_gateway", gateway_id="gw-neu")
        self.assertEqual(self.hub.ingest.health(new_token)[0], 401)
        self.form(action="remove_gateway", gateway_id="gw-neu")
        self.assertIsNone(self.hub.store.one("SELECT 1 FROM gateways WHERE gateway_id = 'gw-neu'"))

    def test_release_revoke_block_and_mode(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        candidate = self.candidates()[0]
        short_id = self.incident(envelope)["short_id"]
        # Freigabe mit einem anderen als dem angezeigten Text wird abgelehnt
        html = self.form(action="approve", candidate_id=candidate["id"], id=short_id,
                         text_sha256="0" * 64).get_data(as_text=True)
        self.assertIn("Nicht freigegeben", html)
        self.form(action="block")
        self.assertTrue(self.hub.dispatcher.blocked())
        self.form(action="approve", candidate_id=candidate["id"], id=short_id, text_sha256=candidate["text_sha256"])
        self.hub.tick()
        self.assertEqual(self.sent, [])                                  # gesperrt
        self.assertIn("Aussendung gesperrt", self.client.get("/warnungen").get_data(as_text=True))
        self.form(action="revoke", candidate_id=candidate["id"], id=short_id)
        self.form(action="unblock")
        self.hub.tick()
        self.assertEqual(self.sent, [])
        self.form(action="approve", candidate_id=candidate["id"], id=short_id, text_sha256=candidate["text_sha256"])
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        audit = self.hub.store.one("SELECT * FROM audit WHERE action = 'candidate_approved' ORDER BY id DESC")
        self.assertEqual(audit["actor"], "admin")
        self.form(action="set_mode", mode="shadow")
        self.assertEqual((self.hub.config.mode, self.hub.store.get_meta("mode_override")), ("shadow", "shadow"))
        self.assertIn("Unbekannter", self.form(action="set_mode", mode="volle-kraft").get_data(as_text=True))

    def test_edit_and_signal_info_via_forms(self):
        signal = env()
        self.feed(signal)
        short_id = self.incident(signal)["short_id"]
        self.form(action="signal_info", sw_id=self.sw(signal)["id"], id=short_id)
        candidate = self.candidates()[0]
        self.assertEqual(candidate["origin"], "signal_info")
        html = self.form(action="edit", candidate_id=candidate["id"], id=short_id,
                         text="ohne Quelle").get_data(as_text=True)
        self.assertIn("Nicht gespeichert", html)
        self.form(action="edit", candidate_id=candidate["id"], id=short_id,
                  text=f"DAB/ASA {short_id}: Warnsignal ohne Text. Radio einschalten.")
        self.assertEqual([c["state"] for c in self.candidates()], ["superseded", "held"])
        self.form(action="cancel", candidate_id=self.candidates()[1]["id"], id=short_id)
        self.assertEqual(self.candidates()[1]["state"], "cancelled")

    def test_post_without_csrf_token_changes_nothing(self):
        response = self.client.post("/warnungen", data={"action": "block"})
        self.assertIn(response.status_code, (302, 400, 403))
        self.assertFalse(self.hub.dispatcher.blocked())

    def test_roles_view_release_and_source_administration_are_separate(self):
        self.assertEqual(awa.tab_access_for(awa.ROLE_MANAGER, "warnings"), awa.ACCESS_RO)
        self.assertIsNone(awa.tab_access_for(awa.ROLE_USER, "warnings"))
        self.assertIsNone(awa.tab_access_for(awa.ROLE_MANAGER, "warnings_admin"))
        self.assertEqual(awa.ENDPOINT_TAB["warnings_admin_index"], ("warnings", False))
        self.assertIn("warnings", awa.DELEGABLE_TABS)
        # Wer freigeben darf, darf deshalb noch keine Quellen verwalten oder die Sperre aufheben
        for action in warn_admin.ADMIN_ACTIONS:
            ok, text, _, _ = warn_admin.apply(self.hub, {"action": action, "gateway_id": "gw-a", "mode": "automatic"},
                                              "manager", can_admin=False)
            self.assertFalse(ok, action)
            self.assertIn("Berechtigung", text)
        self.assertEqual(self.hub.config.mode, "manual")
        self.assertIsNotNone(self.hub.store.one("SELECT 1 FROM gateways WHERE gateway_id = 'gw-a'"))
        # Ohne Schreibrecht zeigt die Seite keine Aktionen an
        self.feed(env(text=TEXT))
        html = warn_admin.render(self.hub, {"view": "queue"}, csrf="t", url="/warnungen", can_write=False,
                                 can_admin=False)
        self.assertNotIn("<form", html)
        html = warn_admin.render(self.hub, {}, csrf="t", url="/warnungen", can_write=True, can_admin=False)
        self.assertNotIn("add_gateway", html)

    def test_correlation_decision(self):
        self.hub.processor.record_online([{"id": "mow.1", "provider": "MoWaS",
                                           "title": "Großbrand in Frankfurt-Höchst",
                                           "description": "Fenster und Türen geschlossen halten. Meiden Sie den Bereich.",
                                           "area": "Frankfurt"}])
        envelope = env(text=TEXT)
        self.feed(envelope)
        short_id = self.incident(envelope)["short_id"]
        html = self.client.get(f"/warnungen?id={short_id}").get_data(as_text=True)
        self.assertIn("Mögliche Dubletten", html)
        row = self.hub.store.one("SELECT * FROM correlations")
        self.form(action="reject_correlation", correlation_id=row["id"], id=short_id)
        row = self.hub.store.one("SELECT * FROM correlations")
        self.assertEqual((row["state"], row["decided_by"]), ("rejected", "admin"))


# --------------------------------------------------------------------------- Einstellungen und Bot


class SettingsTests(unittest.TestCase):
    def test_template_defaults_are_safe(self):
        """Auslieferungszustand: aus, Schattenbetrieb, nur lokal erreichbar, kein Kanal."""
        from modules.settings import read_warning_settings

        parser = configparser.ConfigParser(interpolation=None)
        parser.read(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.template"),
                    encoding="utf-8")
        self.assertTrue(parser.has_section("warnings"))
        self.assertTrue(parser.has_section("warnIngest"))
        values = read_warning_settings(parser)

        class Settings:
            pass

        settings = Settings()
        for key, value in values.items():
            setattr(settings, key, value)
        config = from_settings(settings)
        self.assertFalse(config.enabled)
        self.assertEqual((config.mode, config.channels, config.test_channel), ("shadow", [], None))
        self.assertEqual((config.host, config.port, config.allow_insecure_http, config.tls), ("127.0.0.1", 8443, False, False))
        self.assertEqual((config.max_bytes, config.duplicate_policy), (200, "hold"))
        self.assertEqual((config.auto_partial, config.auto_ensemble_scope, config.allowed_aux_methods), (False, False, []))
        self.assertEqual(config.retain_function_test_days, 2)

    def test_values_are_read_and_clamped_and_missing_sections_are_fine(self):
        from modules.settings import read_warning_settings

        parser = configparser.ConfigParser(interpolation=None)
        self.assertFalse(read_warning_settings(parser)["warn_enabled"])     # alte config.ini ohne die Abschnitte
        parser.read_string(
            "[warnings]\nenabled = True\nmode = AUTOMATIC\nchannels = 2, 4;x\ntestChannel = 7\nmaxBytes = 9999\n"
            "allowedAuxMethods = extractive_rules@1, other\n[warnIngest]\nhost = 172.17.0.1\nport = abc\n"
            "allowInsecureHttp = True\n"
        )
        values = read_warning_settings(parser)
        self.assertEqual((values["warn_mode"], values["warn_channels"], values["warn_test_channel"]),
                         ("automatic", [2, 4], 7))
        self.assertEqual((values["warn_max_bytes"], values["warn_port"], values["warn_host"]), (228, 8443, "172.17.0.1"))
        self.assertEqual(values["warn_allowed_aux_methods"], ["extractive_rules@1", "other"])
        self.assertEqual(HubConfig(mode="unsinn").normalized().mode, "shadow")


class BridgeStartTests(unittest.TestCase):
    def test_start_from_bot_settings(self):
        """Start wie im Bot: Pfade ab dem Bot-Verzeichnis, Budget höchstens ein Funkpaket, Fehler halten nicht auf."""
        import modules.settings as st
        from modules import globalalert, warn_bridge
        from modules.paths import path_in_repo

        self.addCleanup(hub_module.set_hub, None)
        with tempfile.TemporaryDirectory() as td:
            values = dict(warn_enabled=True, warn_db_path=os.path.join(td, "w.db"), warn_ingest_enabled=False,
                          warn_max_bytes=228, warn_mode="manual", warn_channels=[2], warn_region_file="",
                          warn_tls_cert="", warn_tls_key="")
            with mock.patch.multiple(st, create=True, maxBuffer=200, **values),                     mock.patch.object(globalalert, "item_observers", []):
                self.assertFalse(warn_bridge.active())
                hub = warn_bridge.start()
                try:
                    self.assertIs(hub, warn_bridge.get_hub())
                    self.assertEqual((hub.config.mode, hub.config.max_bytes, hub.config.channels), ("manual", 200, [2]))
                    self.assertIsNone(hub.listener._server)                 # [warnIngest] enabled = False
                    self.assertEqual(globalalert.item_observers, [warn_bridge._observe_online])
                    self.assertIs(warn_bridge.start(), hub)                 # zweiter Aufruf: dieselbe Instanz
                finally:
                    hub.stop()
                    hub_module.set_hub(None)
            with mock.patch.multiple(st, create=True, warn_enabled=False):
                self.assertIsNone(warn_bridge.start())
            # Ein Fehler beim Start (hier: Datenbankpfad ist ein Verzeichnis) hält den Bot nicht auf
            with mock.patch.multiple(st, create=True, maxBuffer=200, **dict(values, warn_db_path=td)),                     mock.patch.object(warn_bridge.logger, "error") as logged:
                self.assertIsNone(warn_bridge.start())
            self.assertIn("nicht gestartet", logged.call_args[0][0])
        self.assertTrue(os.path.isabs(path_in_repo("data/warnings.db")))


class BridgeTests(HubCase):
    def setUp(self):
        super().setUp()
        hub_module.set_hub(self.hub)
        self.addCleanup(hub_module.set_hub, None)

    def test_command_routing_and_offline_place(self):
        from modules import warn_bridge

        envelope = env(text=TEXT)
        self.feed(envelope)
        short_id = self.incident(envelope)["short_id"]
        self.assertTrue(warn_bridge.active())
        self.assertIn("Warnquellen:", warn_bridge.warning_command("!warning status", True))
        self.assertIn(short_id, warn_bridge.warning_command(f"!warning {short_id}", False))
        self.assertIsNone(warn_bridge.warning_command("!warning Friedberg", True))
        self.assertIsNone(warn_bridge.warning_command("!warning", True))
        place = warn_bridge.offline_place("!warning Kassel")
        self.assertEqual(place[2], "Kassel (Ortsliste)")
        self.assertAlmostEqual(place[0], 51.3, delta=0.2)
        self.assertIsNone(warn_bridge.offline_place("!warning Hintertupfingen"))
        lines = warn_bridge.location_lines("50.11", "8.68")
        self.assertIn(short_id, lines[0])
        self.assertIn("!warning <ID>", warn_bridge.help_text())

    def test_send_function_uses_one_unchunked_broadcast(self):
        from modules import warn_bridge

        with mock.patch("modules.system.send_message", return_value=True) as send:
            ids = []
            self.assertTrue(warn_bridge._send("DAB/ASA W7F2: Test", 2, 1, ids))
        args, kwargs = send.call_args
        self.assertEqual(args, ("DAB/ASA W7F2: Test", 2, 0, 1))             # Ziel 0 = Broadcast in den Kanal
        self.assertTrue(kwargs["bypassChuncking"])
        self.assertIs(kwargs["packet_ids_out"], ids)

    def test_online_sources_are_mirrored_and_failures_are_remembered(self):
        from modules import globalalert, warn_bridge

        item = {"id": "mow.DE-HE-1", "i18nTitle": {"de": "Großbrand in Frankfurt"},
                "payload": {"id": "mow.DE-HE-1", "data": {"provider": "MOWAS", "headline": "Großbrand"}}}
        warn_bridge._observe_online(True, [item, "kaputt"])
        row = self.hub.store.one("SELECT * FROM online_warnings")
        self.assertEqual((row["id"], row["provider"], row["title"]), ("mow.DE-HE-1", "MoWaS", "Großbrand in Frankfurt"))
        self.assertIsNone(row["broadcast_at"])
        warn_bridge.mark_online_broadcast()
        self.assertIsNotNone(self.hub.store.scalar("SELECT broadcast_at FROM online_warnings"))
        warn_bridge._observe_online(False, [])
        self.assertTrue(self.hub.store.get_meta("online_last_error"))
        self.assertEqual(globalalert.online_item_summary(item)["id"], "mow.DE-HE-1")

    def test_no_online_answer_does_not_read_like_no_warning(self):
        """Scheitert die Online-Abfrage, heißt die Antwort nicht „keine Meldungen“."""
        from modules import globalalert

        with mock.patch.object(globalalert, "_fetch_warning_items", return_value=[]), \
                mock.patch.dict(globalalert.ONLINE_STATE, {"ok": False}):
            parts = globalalert.build_warning_messages(50.1, 8.7, from_gps=True)
            self.assertIn(globalalert.WARNING_OFFLINE_MSG, " ".join(parts))
            self.assertNotIn(globalalert.WARNING_NONE_MSG, " ".join(parts))
        with mock.patch.object(globalalert, "_fetch_warning_items", return_value=[]), \
                mock.patch.dict(globalalert.ONLINE_STATE, {"ok": True}):
            self.assertIn(globalalert.WARNING_NONE_MSG, " ".join(globalalert.build_warning_messages(50.1, 8.7, True)))

    def test_failed_download_of_the_place_list_is_retried_later_not_cached_forever(self):
        from modules import globalalert

        seen = []
        with mock.patch.object(globalalert, "_gemeinden_points", None), \
                mock.patch.object(globalalert, "_gemeinden_failed_at", 0.0), \
                mock.patch.object(globalalert, "item_observers", [lambda ok, items: seen.append(ok)]), \
                mock.patch.object(globalalert.requests, "get", side_effect=OSError("kein Netz")) as get:
            self.assertEqual(globalalert._load_gemeinden_points(), [])
            self.assertEqual(globalalert._load_gemeinden_points(), [])     # innerhalb der Wartezeit: kein neuer Abruf
            self.assertEqual(get.call_count, 1)
            self.assertEqual(seen, [False])
            self.assertIs(globalalert.ONLINE_STATE["ok"], False)
            globalalert._gemeinden_failed_at -= globalalert._GEMEINDEN_RETRY_SEC + 1
            globalalert._load_gemeinden_points()
            self.assertEqual(get.call_count, 2)                              # danach wird wieder versucht


if __name__ == "__main__":
    unittest.main()
