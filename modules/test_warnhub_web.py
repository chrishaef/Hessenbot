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
from modules.test_warnhub import HESSEN, KASSEL, PARIS, TEXT, HubCase, env, online, ts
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

    def test_unbindable_host_does_not_exit_the_process(self):
        """Werkzeug make_server beendet bei Bind-Fehler mit sys.exit; der Listener fängt das ab."""
        # 192.0.2.1 ist TEST-NET-1 und liegt auf keinem normalen Host.
        hub = self._hub(host="192.0.2.1", allow_insecure_http=True)
        with self.assertLogs("warnhub", level="ERROR") as captured:
            self.assertFalse(hub.listener.start())
        self.assertIsNone(hub.listener._server)
        self.assertIn("nicht verfügbar", hub.listener.error)
        self.assertTrue(any("nicht verfügbar" in line for line in captured.output))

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
        for query in ("", "?view=channels", "?view=list", "?view=list&scope=tests", "?view=list&scope=outside",
                      "?view=list&scope=all", "?view=queue", "?view=logs", f"?id={short_id}", "?id=A2B3"):
            response = self.client.get("/warnungen" + query)
            self.assertEqual(response.status_code, 200, query)
        html = self.client.get(f"/warnungen?id={short_id}").get_data(as_text=True)
        self.assertIn("Großbrand in Frankfurt-Höchst", html)
        self.assertIn("<svg", html)                                      # Karte aus lokalen Daten
        self.assertIn("Berührte Kreise: Stadt Frankfurt am Main", html)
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

    def test_manager_post_to_release_is_denied(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        candidate = self.candidates()[0]
        short_id = self.incident(envelope)["short_id"]
        state_before = candidate["state"]
        store = self.app.config["ACP_USER_STORE"]
        ok, msg, uid = store.create_user(username="warnmgr", password="demopass99", role=awa.ROLE_MANAGER)
        self.assertTrue(ok, msg)
        manager = self.app.test_client()
        login = manager.post("/admin", data={"username": "warnmgr", "password": "demopass99"})
        self.assertIn(login.status_code, (302, 303))
        self.assertEqual(manager.get("/warnungen").status_code, 200)
        with manager.session_transaction() as session:
            token = awa.ensure_csrf_token(session)
        response = manager.post("/warnungen", data={
            "csrf_token": token,
            "action": "approve",
            "candidate_id": candidate["id"],
            "id": short_id,
            "text_sha256": candidate["text_sha256"],
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.candidates()[0]["state"], state_before)
        self.assertEqual(self.sent, [])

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
                                              "manager", can_admin=False, can_write=True)
            self.assertFalse(ok, action)
            self.assertIn("Berechtigung", text)
        self.assertEqual(self.hub.config.mode, "manual")
        self.assertIsNotNone(self.hub.store.one("SELECT 1 FROM gateways WHERE gateway_id = 'gw-a'"))
        ok, text, _, _ = warn_admin.apply(self.hub, {"action": "approve", "candidate_id": "1"},
                                          "manager", can_admin=False, can_write=False)
        self.assertFalse(ok)
        self.assertIn("Schreibberechtigung", text)
        # Ohne Schreibrecht zeigt die Seite keine Aktionen an
        self.feed(env(text=TEXT))
        html = warn_admin.render(self.hub, {"view": "queue"}, csrf="t", url="/warnungen", can_write=False,
                                 can_admin=False)
        self.assertNotIn("<form", html)
        html = warn_admin.render(self.hub, {}, csrf="t", url="/warnungen", can_write=True, can_admin=False)
        self.assertNotIn("add_gateway", html)

    def test_correlation_decision(self):
        self.hub.processor.sync_online([online()])
        envelope = env(text=TEXT)
        self.feed(envelope)
        short_id = self.incident(envelope)["short_id"]
        html = self.client.get(f"/warnungen?id={short_id}").get_data(as_text=True)
        self.assertIn("Mögliche Dubletten", html)
        self.assertIn("MoWaS ", html)
        row = self.hub.store.one("SELECT * FROM correlations")
        self.form(action="reject_correlation", correlation_id=row["id"], id=short_id)
        row = self.hub.store.one("SELECT * FROM correlations")
        self.assertEqual((row["state"], row["decided_by"]), ("rejected", "admin"))

    def test_channel_overview_shows_and_saves_the_matrix(self):
        from modules import warn_bridge

        names = [(0, "MeshHessen"), (2, "Warnungen"), (5, "Hessentest")]
        with mock.patch.object(warn_bridge, "channel_list", return_value=names):
            html = self.client.get("/warnungen?view=channels").get_data(as_text=True)
            for label in ("MoWaS", "Katwarn", "NINA (übrige)", "DWD Wetter", "DAB+", "DAB+ Testwarnungen",
                          "ohne Freigabe senden", "MeshHessen", "Hessentest"):
                self.assertIn(label, html)
            self.assertIn('name="r_2_dab" aria-label="DAB+ in Warnungen" checked', html)      # aus config.ini vorbelegt
            self.assertIn('name="auto_2" aria-label="ohne Freigabe in Warnungen" checked', html)
            self.assertNotIn('name="r_5_dab" aria-label="DAB+ in Hessentest" checked', html)
            self.assertIn('name="r_7_dab_test"', html)                    # angehakter Kanal bleibt sichtbar
            # Testkanal 5 für alles anhaken, öffentlicher Kanal 0 nur MoWaS und nur nach Freigabe
            # Wetterwarnungen haben statt eines Hakens eine Mindeststufe
            self.assertIn('<select class="form-select form-select-sm w-auto d-inline" name="dwd_5" '
                          'aria-label="DWD Wetter in Hessentest">', html)
            for choice in ("aus", "alle", "ab markantem Wetter", "ab Unwetter", "nur extremes Unwetter"):
                self.assertIn(f">{choice}</option>", html)
            # Testkanal 5 für alles anhaken, öffentlicher Kanal 0: MoWaS und Wetter erst ab Unwetter, nach Freigabe
            data = {"action": "save_routes", "auto_5": "on", "r_0_mowas": "on", "r_9_dab": "on", "r_5_unsinn": "on",
                    "dwd_5": "1", "dwd_0": "3", "dwd_2": "0", "dwd_1": "9"}
            data.update({f"r_5_{key}": "on" for key in ("mowas", "katwarn", "nina", "dab", "dab_test")})
            html = self.form(**data).get_data(as_text=True)
            self.assertIn("Kanal-Übersicht gespeichert", html)
            self.assertIn('name="dwd_5" aria-label="DWD Wetter in Hessentest"><option value="0">aus</option>'
                          '<option value="1" selected>alle</option>', html)
            self.assertIn('<option value="3" selected>ab Unwetter</option>', html)
            self.assertNotIn('name="r_2_dab" aria-label="DAB+ in Warnungen" checked', html)
            overview = self.client.get("/warnungen").get_data(as_text=True)
            self.assertIn("Hessentest (5): MoWaS, Katwarn, NINA (übrige), DWD Wetter, DAB+, DAB+ Testwarnungen", overview)
            self.assertIn("MeshHessen (0): MoWaS, DWD Wetter ab Unwetter", overview)
        self.assertEqual(self.hub.dispatcher.routes(),
                         {0: {"mowas", "dwd"}, 5: {"mowas", "katwarn", "nina", "dwd", "dab", "dab_test"}})
        self.assertEqual(self.hub.dispatcher.autos(), {5})
        self.assertEqual(self.hub.dispatcher.dwd_mins(), {0: 3, 5: 1})       # "aus" und unbekannte Werte: kein Haken

    def test_saving_the_overview_applies_to_running_warnings(self):
        self.hub.config.mode = "automatic"
        envelope = env(text=TEXT)
        self.feed(envelope)                                              # Kanal 2 aus config.ini, ohne Freigabe
        self.assertEqual([ch for _, ch in self.sent], [2])
        self.form(action="save_routes", r_5_dab="on", auto_5="on")
        self.hub.tick()
        self.assertEqual([ch for _, ch in self.sent], [2, 5])             # laufende Warnung auch im neuen Kanal

    def test_overview_is_read_only_without_the_source_permission(self):
        html = warn_admin.render(self.hub, {"view": "channels"}, csrf="t", url="/warnungen", can_write=True,
                                 can_admin=False)
        self.assertIn("disabled", html)
        self.assertNotIn("Übersicht speichern", html)
        ok, text, _, _ = warn_admin.apply(self.hub, {"action": "save_routes", "r_0_dab": "on"}, "manager",
                                          can_admin=False, can_write=True)
        self.assertFalse(ok)
        self.assertEqual(self.hub.dispatcher.routes(), {2: {"dab"}, 7: {"dab_test"}})

    def test_hint_when_the_collective_broadcast_runs_in_parallel(self):
        import modules.settings as st
        from modules import warn_bridge

        self.assertEqual(warn_bridge.acp_hints(), [])
        self.hub.dispatcher.save_routes({2: ["mowas"]}, [], "op")
        with mock.patch.multiple(st, create=True, enableDEalerts=True, deAlertAutoBroadcast=True):
            hints = warn_bridge.acp_hints()
            self.assertEqual(len(hints), 1)
            self.assertIn("deAlertAutoBroadcast", hints[0])
            self.assertIn("deAlertAutoBroadcast", self.client.get("/warnungen").get_data(as_text=True))
        with mock.patch.multiple(st, create=True, enableDEalerts=True, deAlertAutoBroadcast=False):
            self.assertEqual(warn_bridge.acp_hints(), [])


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
        self.assertEqual((config.region_districts, config.online_poll_min), ([], 10))
        self.assertEqual(config.retain_function_test_days, 2)

    def test_values_are_read_and_clamped_and_missing_sections_are_fine(self):
        from modules.settings import read_warning_settings

        parser = configparser.ConfigParser(interpolation=None)
        self.assertFalse(read_warning_settings(parser)["warn_enabled"])     # alte config.ini ohne die Abschnitte
        parser.read_string(
            "[warnings]\nenabled = True\nmode = AUTOMATIC\nchannels = 2, 4;x\ntestChannel = 7\nmaxBytes = 9999\n"
            "allowedAuxMethods = aux-test/extractive_rules@1, other\nregionDistricts = Wetteraukreis, 06435\n"
            "onlinePollMin = 5\n[warnIngest]\nhost = 172.17.0.1\nport = abc\n"
            "allowInsecureHttp = True\n"
        )
        values = read_warning_settings(parser)
        self.assertEqual((values["warn_mode"], values["warn_channels"], values["warn_test_channel"]),
                         ("automatic", [2, 4], 7))
        self.assertEqual((values["warn_max_bytes"], values["warn_port"], values["warn_host"]), (228, 8443, "172.17.0.1"))
        self.assertEqual(values["warn_allowed_aux_methods"], ["aux-test/extractive_rules@1", "other"])
        self.assertEqual((values["warn_region_districts"], values["warn_online_poll_min"]),
                         (["Wetteraukreis", "06435"], 5))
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
                    self.assertIsNone(hub.listener._server)                 # kein eigener Port eingetragen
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
            # Ingest-Bind auf eine Adresse, die es auf dem Gerät nicht gibt: Hub bleibt, Bot auch
            bad_bind = dict(values, warn_ingest_enabled=True, warn_own_listener=True, warn_host="192.0.2.1",
                            warn_allow_insecure_http=True, warn_port=0)
            with mock.patch.multiple(st, create=True, maxBuffer=200, **bad_bind), \
                    mock.patch.object(globalalert, "item_observers", []), \
                    self.assertLogs("warnhub", level="ERROR") as captured:
                hub = warn_bridge.start()
                try:
                    self.assertIsNotNone(hub)
                    self.assertTrue(warn_bridge.active())
                    self.assertIsNone(hub.listener._server)
                    self.assertIn("nicht verfügbar", hub.listener.error)
                    self.assertTrue(any("nicht verfügbar" in line for line in captured.output))
                finally:
                    if hub is not None:
                        hub.stop()
                    hub_module.set_hub(None)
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

    NINA_ITEM = {"id": "mow.DE-HE-1", "i18nTitle": {"de": "Großbrand in Frankfurt"}, "sent": "2026-01-01T10:00:00+01:00",
                 "payload": {"id": "mow.DE-HE-1", "type": "ALERT",
                             "data": {"provider": "MOWAS", "headline": "Großbrand", "msgType": "Alert"}}}

    def test_item_summary_for_the_store(self):
        from modules import globalalert

        summary = globalalert.online_item_summary(self.NINA_ITEM)
        self.assertEqual((summary["id"], summary["provider"], summary["title"], summary["msg_type"]),
                         ("mow.DE-HE-1", "MoWaS", "Großbrand in Frankfurt", "alert"))
        self.assertEqual(summary["sent"], "2026-01-01T10:00:00+01:00")
        cancel = {"id": "kat.1", "i18nTitle": {"de": "Entwarnung"},
                  "payload": {"id": "kat.1", "data": {"provider": "KATWARN", "msgType": "Cancel"}}}
        self.assertEqual(globalalert.online_item_summary(cancel)["msg_type"], "cancel")
        # Der DWD vergibt je Kreis eine eigene Kennung: dieselbe Warnlage bekommt hier eine gemeinsame
        frost_a = globalalert._dwd_item_to_dashboard("106440000", {"headline": "Amtliche WARNUNG vor FROST", "warnId": "a"})
        frost_b = globalalert._dwd_item_to_dashboard("106435000", {"headline": "Amtliche WARNUNG vor FROST", "warnId": "b"})
        ids = {globalalert.online_item_summary(i)["id"] for i in (frost_a, frost_b)}
        self.assertEqual(len(ids), 1)
        self.assertTrue(ids.pop().startswith("dwd:"))

    def test_warning_level_from_dwd_and_cap_fields(self):
        from modules import globalalert

        def dwd(level):
            return globalalert.online_item_summary(
                globalalert._dwd_item_to_dashboard("106440000", {"headline": "Amtliche WARNUNG", "level": level}))

        self.assertEqual([dwd(level)["severity"] for level in (2, 3, 4, 5)], [1, 2, 3, 4])
        # Hitze (10), UV (20), fehlend, unlesbar: außerhalb der Skala, also unbekannt
        self.assertEqual([dwd(level)["severity"] for level in (10, 20, None, "x", 1)], [0, 0, 0, 0, 0])
        for text, expected in (("Minor", 1), ("Moderate", 2), ("Severe", 3), ("Extreme", 4), ("Unknown", 0), (None, 0)):
            item = {"id": "mow.1", "i18nTitle": {"de": "x"},
                    "payload": {"id": "mow.1", "data": {"provider": "MOWAS", "severity": text}}}
            self.assertEqual(globalalert.online_item_summary(item)["severity"], expected, text)

    def test_online_sources_are_mirrored_and_failures_are_remembered(self):
        """Ohne angehakte Onlinequelle: Meldungen werden nur zum Vergleich gespiegelt, nichts wird gesendet."""
        from modules import warn_bridge

        warn_bridge._observe_online(True, [self.NINA_ITEM, "kaputt"])
        row = self.hub.store.one("SELECT * FROM source_warnings WHERE transport = 'online'")
        self.assertEqual((row["alert_id"], row["gateway_id"], row["headline"], row["relevance"]),
                         ("mow.DE-HE-1", "MoWaS", "Großbrand in Frankfurt", "unknown"))
        self.assertEqual(self.candidates(), [])
        self.assertTrue(self.hub.store.get_meta("online_last_ok"))
        warn_bridge.mark_online_broadcast()
        self.assertTrue(self.hub.store.get_meta("legacy_online_broadcast_at"))
        warn_bridge._observe_online(False, [])
        self.assertTrue(self.hub.store.get_meta("online_last_error"))

    def test_polling_runs_only_for_ticked_sources_and_merges_districts(self):
        from modules import globalalert, warn_bridge

        self.hub.config.mode = "automatic"
        ars_list = ("064120000000", "064130000000", "064400000000")
        frost = {"headline": "Amtliche WARNUNG vor FROST", "description": "Leichter Frost.", "warnId": "x", "level": 2}
        katwarn = {"id": "kat.9", "i18nTitle": {"de": "Stromausfall"},
                   "payload": {"id": "kat.9", "data": {"provider": "KATWARN"}}}
        calls = []

        def dashboard(ars):
            calls.append(ars)
            return [dict(self.NINA_ITEM, sent=ts(1)), katwarn] if ars != "064400000000" else [katwarn]

        with mock.patch.object(globalalert, "HESSEN_KREIS_ARS", ars_list), \
                mock.patch.object(globalalert, "fetch_nina_dashboard", side_effect=dashboard), \
                mock.patch.object(globalalert, "fetch_dwd_warnapp_warnings", return_value={}), \
                mock.patch.object(globalalert, "fetch_dwd_alerts_for_ars",
                                  side_effect=lambda ars: [globalalert._dwd_item_to_dashboard("1" + ars[:5] + "000", frost)]), \
                mock.patch.object(globalalert, "_fetch_warning_description", return_value="Fenster schließen.") as detail:
            self.assertIsNone(warn_bridge.poll_online_once())             # nichts angehakt: keine Abfrage
            self.assertEqual(calls, [])
            self.hub.dispatcher.save_routes({2: ["mowas", "dwd"]}, [2], "op")
            stats = warn_bridge.poll_online_once()
            self.assertEqual((stats["new"], stats["failed"]), (2, 0))    # MoWaS und DWD; Katwarn ist nicht angehakt
            self.assertEqual(sorted(calls), sorted(ars_list))
            self.assertIsNone(warn_bridge.poll_online_once())             # innerhalb des Abstands: keine neue Abfrage
            mowas = self.hub.store.one("SELECT * FROM source_warnings WHERE alert_id = 'mow.DE-HE-1'")
            self.assertEqual(json.loads(mowas["area_codes"]), ["ARS:06412", "ARS:06413"])
            self.assertIn("Fenster schließen.", mowas["text"])            # Beschreibung einmal nachgeladen
            dwd = self.hub.store.one("SELECT * FROM source_warnings WHERE gateway_id = 'DWD'")
            self.assertEqual(len(json.loads(dwd["area_codes"])), 3)       # eine Warnlage, drei Kreise
            self.assertEqual(dwd["severity"], 1)                          # Stufe 2 des DWD = Wetterwarnung
            self.assertIsNone(self.hub.store.one("SELECT 1 FROM source_warnings WHERE gateway_id = 'Katwarn'"))
            self.hub.tick()
            self.assertEqual(sorted(text.split(" ")[0] for text, _ in self.sent), ["DWD", "MoWaS"])
            stats = warn_bridge.poll_online_once(force=True)
            self.assertEqual((stats["new"], stats["changed"], stats["unchanged"]), (0, 0, 2))
            self.assertEqual(detail.call_count, 1)                        # bekannte Warnung: kein erneuter Abruf
            self.hub.tick()
            self.assertEqual(len(self.sent), 2)

    def test_partial_and_total_failure_of_the_online_query(self):
        from modules import globalalert, warn_bridge

        self.hub.dispatcher.save_routes({2: ["mowas"]}, [2], "op")
        self.hub.processor.sync_online([online()])
        ars_list = ("064120000000", "064130000000")

        def flaky(ars):
            if ars == "064130000000":
                raise OSError("Zeitüberschreitung")
            return []

        with mock.patch.object(globalalert, "HESSEN_KREIS_ARS", ars_list):
            with mock.patch.object(globalalert, "fetch_nina_dashboard", side_effect=flaky):
                stats = warn_bridge.poll_online_once(force=True)
                self.assertEqual((stats["failed"], stats["ended"]), (1, 0))     # unvollständig: nichts gilt als beendet
            with mock.patch.object(globalalert, "fetch_nina_dashboard", side_effect=OSError("kein Netz")):
                self.assertEqual(warn_bridge.poll_online_once(force=True), {"failed": 2})
                self.assertTrue(self.hub.store.get_meta("online_last_error"))
            with mock.patch.object(globalalert, "fetch_nina_dashboard", return_value=[]):
                self.assertEqual(warn_bridge.poll_online_once(force=True)["ended"], 1)
        self.hub.config.online_poll_min = 0
        self.assertIsNone(warn_bridge.poll_online_once(force=True))       # abgeschaltet

    def test_channel_names_come_from_the_radio(self):
        import sys
        import types

        from modules import warn_bridge

        fake = types.ModuleType("modules.system")
        fake.build_channel_cache = lambda: [
            {"interface_id": 2, "channels": {"Fremd": {"number": 0}}},
            {"interface_id": 1, "channels": {"MeshHessen": {"number": 0, "label": "#MeshHessen"},
                                             "Hessentest": {"number": 5}, "kaputt": "x", "zu hoch": {"number": 9}}},
        ]
        with mock.patch.dict(sys.modules, {"modules.system": fake}):
            self.assertEqual(warn_bridge.channel_list(1), [(0, "#MeshHessen"), (5, "Hessentest")])
        with mock.patch.dict(sys.modules):
            sys.modules.pop("modules.system", None)
            self.assertEqual(warn_bridge.channel_list(1), [])             # Funkgerät unbekannt: Seite zeigt 0 bis 7

    def test_district_query(self):
        import modules.settings as st
        from modules import globalalert, warn_bridge

        self.feed(env(text=TEXT), env(text="Hochwasser an der Fulda. Uferbereiche meiden.", cells=(KASSEL,), iid=9))
        with mock.patch.multiple(st, create=True, enableDEalerts=True), \
                mock.patch.object(globalalert, "build_warning_messages_for_ars",
                                  return_value=["📍 Wetteraukreis", "DWD: Frost"]) as online_part:
            parts = warn_bridge.district_reply("!warning Wetteraukreis", True)
            self.assertEqual(parts[:2], ["📍 Wetteraukreis", "DWD: Frost"])
            self.assertIn("Großbrand", parts[2])                          # die Zelle berührt den Wetteraukreis
            self.assertEqual(online_part.call_args[0][:2], ("064400000000", "Wetteraukreis"))
            warn_bridge.district_reply("!warning Stadt Hanau", True)      # NINA kennt Hanau nur im Main-Kinzig-Kreis
            self.assertEqual(online_part.call_args[0][0], "064350000000")
            # Orte bleiben Ortsabfragen, auch wenn ein Kreis so heißt
            for place in ("!warning Fulda", "!warning Offenbach", "!warning Kassel", "!warning Friedberg", "!warning"):
                self.assertIsNone(warn_bridge.district_reply(place, True), place)
            self.assertIn("Fulda", " ".join(warn_bridge.district_reply("!warning Landkreis Kassel", True)))
        with mock.patch.multiple(st, create=True, enableDEalerts=False):
            parts = warn_bridge.district_reply("!warning Kreis Bergstraße", False)
            self.assertEqual(len(parts), 1)
            self.assertIn("Keine DAB+-Warnung für Kreis Bergstraße", parts[0])

    def test_district_messages_from_the_online_sources(self):
        from modules import globalalert

        item = {"id": "mow.1", "i18nTitle": {"de": "Großbrand in Friedberg"},
                "payload": {"id": "mow.1", "data": {"provider": "MOWAS", "area": "Friedberg"}}}
        with mock.patch.object(globalalert, "fetch_alerts_for_ars", return_value=[item]) as fetch:
            parts = globalalert.build_warning_messages_for_ars("064400000000", "Wetteraukreis")
            self.assertIn("Wetteraukreis", parts[0])
            self.assertIn("Großbrand", " ".join(parts))
            fetch.assert_called_once()
        with mock.patch.object(globalalert, "fetch_alerts_for_ars", return_value=[]), \
                mock.patch.dict(globalalert.ONLINE_STATE, {"ok": False}):
            self.assertIn(globalalert.WARNING_OFFLINE_MSG,
                          " ".join(globalalert.build_warning_messages_for_ars("064400000000", "Wetteraukreis")))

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


class PortalIngestTests(AcpTests):
    """Der Ingest über das Webportal: dieselben Pfade am Port von Portal und ACP."""

    def setUp(self):
        super().setUp()
        self.gateway = self.app.test_client()          # ein Gateway hat keine Sitzung
        self.auth = {"Authorization": f"Bearer {self.tokens['gw-a']}"}

    def test_gateway_delivers_through_the_portal_port(self):
        envelope = env(text=TEXT)
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        self.assertEqual(self.gateway.post(INGEST, data=body).status_code, 401)
        self.assertEqual(self.gateway.post(INGEST, data=body, headers={"Authorization": "Bearer falsch"}).status_code, 401)
        response = self.gateway.post(INGEST, data=body, headers=self.auth)
        self.assertEqual((response.status_code, response.get_json()["event_id"]), (201, envelope["event_id"]))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.gateway.post(INGEST, data=body, headers=self.auth).status_code, 200)       # Dublette
        self.assertEqual(self.gateway.post(INGEST, data=b"{nicht json", headers=self.auth).status_code, 400)
        too_big = b"x" * (self.hub.config.max_request_bytes + 1)
        self.assertEqual(self.gateway.post(INGEST, data=too_big, headers=self.auth).status_code, 413)
        self.assertEqual(self.gateway.get(INGEST, headers=self.auth).status_code, 405)
        health = self.gateway.get(HEALTH, headers=self.auth)
        self.assertEqual((health.status_code, health.get_json()), (200, {"status": "ok", "api": "v1"}))
        self.assertEqual(self.gateway.get(HEALTH).status_code, 401)
        self.assertEqual(self.gateway.get(ACTIVE, headers=self.auth).status_code, 200)
        self.assertEqual(self.gateway.post(STATUS, data=b"{}", headers=self.auth).status_code, 422)
        self.hub.tick()
        self.assertEqual(self.hub.store.one("SELECT COUNT(*) AS n FROM events")["n"], 1)
        # Der Token eines Gateways öffnet nichts anderes am Portal
        self.assertIn(self.gateway.get("/warnungen", headers=self.auth).status_code, (301, 302))
        self.assertEqual(self.gateway.get("/api/v1/whoami", headers=self.auth).status_code, 503)        # Service-API aus

    def test_token_of_one_gateway_cannot_deliver_for_another(self):
        body = json.dumps(env(text=TEXT, gateway="gw-b"), ensure_ascii=False).encode("utf-8")
        self.assertEqual(self.gateway.post(INGEST, data=body, headers=self.auth).status_code, 403)

    def test_a_logged_in_browser_session_does_not_get_in_the_way(self):
        """Die POST-Pfade sind vom CSRF-Schutz der Sitzungen ausgenommen; es zählt allein der Token."""
        body = json.dumps(env(text=TEXT), ensure_ascii=False).encode("utf-8")
        self.assertEqual(self.client.post(INGEST, data=body, headers=self.auth).status_code, 201)
        self.assertEqual(self.client.post(INGEST, data=body).status_code, 401)                           # Sitzung ersetzt den Token nicht

    def test_not_offered_without_warn_store_or_when_switched_off(self):
        body = json.dumps(env(text=TEXT), ensure_ascii=False).encode("utf-8")
        for switch in ("via_portal", "ingest_enabled"):
            setattr(self.hub.config, switch, False)
            response = self.gateway.post(INGEST, data=body, headers=self.auth)
            self.assertEqual(response.status_code, 404, switch)
            self.assertIn("not enabled", response.get_json()["error"])
            self.assertEqual(self.gateway.get(HEALTH, headers=self.auth).status_code, 404, switch)
            setattr(self.hub.config, switch, True)
        hub_module.set_hub(None)                                                                          # [warnings] aus
        self.assertEqual(self.gateway.post(INGEST, data=body, headers=self.auth).status_code, 404)
        hub_module.set_hub(self.hub)
        self.assertEqual(self.gateway.post(INGEST, data=body, headers=self.auth).status_code, 201)

    def test_an_internal_error_asks_the_gateway_to_retry(self):
        body = json.dumps(env(text=TEXT), ensure_ascii=False).encode("utf-8")
        with mock.patch.object(self.hub.ingest, "ingest", side_effect=RuntimeError("kaputt")), \
                self.assertLogs("warnhub", level="ERROR"):
            response = self.gateway.post(INGEST, data=body, headers=self.auth)
        self.assertEqual((response.status_code, response.headers["Retry-After"]), (503, "5"))

    def test_overview_names_the_address_for_the_gateway(self):
        html = self.client.get("/warnungen").get_data(as_text=True)
        self.assertIn("über das Webportal: <code>http://localhost</code>", html)
        self.assertNotIn("host.docker.internal", html)                      # ohne Port in der Adresse kein Hinweis
        self.assertNotIn("eigener Listener", html)
        info = warn_admin._ingest_info(self.hub, "http://192.168.1.50:5000")
        self.assertIn("<code>http://192.168.1.50:5000</code>", info)
        self.assertIn("<code>http://host.docker.internal:5000</code>", info)
        self.assertNotIn("host.docker.internal", warn_admin._ingest_info(self.hub, "https://bot.example:8443"))
        self.hub.config.own_listener = True                                 # Port gesetzt, Start misslungen
        self.assertIn("eigener Listener: nicht gestartet", self.client.get("/warnungen").get_data(as_text=True))
        self.hub.config.own_listener = False
        self.hub.config.via_portal = False
        self.assertIn("nirgends erreichbar", self.client.get("/warnungen").get_data(as_text=True))
        self.hub.config.ingest_enabled = False
        self.assertIn("[warnIngest] enabled = False", self.client.get("/warnungen").get_data(as_text=True))

    def test_own_listener_only_with_a_port_in_the_configuration(self):
        from modules.settings import read_warning_settings

        def read(text):
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(text)
            values = read_warning_settings(parser)
            return values["warn_ingest_enabled"], values["warn_via_portal"], values["warn_own_listener"], values["warn_port"]

        self.assertEqual(read("[warnings]\nenabled = True\n"), (True, True, False, 8443))             # Abschnitt fehlt
        self.assertEqual(read("[warnIngest]\nport =\n"), (True, True, False, 8443))
        self.assertEqual(read("[warnIngest]\nport = 0\n"), (True, True, False, 8443))
        self.assertEqual(read("[warnIngest]\nport = 8443\n"), (True, True, True, 8443))               # wie bisher
        self.assertEqual(read("[warnIngest]\nportal = False\nport = 9443\n"), (True, False, True, 9443))
        self.assertEqual(read("[warnIngest]\nenabled = False\n"), (False, True, False, 8443))

        class Settings:
            warn_enabled, warn_db_path, warn_port, warn_own_listener = True, ":memory:", 0, False

        self.addCleanup(hub_module.set_hub, self.hub)
        for own, ingest, expected in ((False, True, False), (True, False, False), (True, True, True)):
            hub_module.set_hub(None)
            Settings.warn_own_listener, Settings.warn_ingest_enabled = own, ingest
            hub = hub_module.start_from_settings(Settings)
            try:
                self.assertEqual(hub.listener.running, expected, (own, ingest))
            finally:
                hub.stop()


if __name__ == "__main__":
    unittest.main()
