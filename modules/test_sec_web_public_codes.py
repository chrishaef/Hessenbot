#!/usr/bin/env python3
# Sicherheit (M9): Web-Codes für /mein-blitzwatch und /antenne — 8 Ziffern, gemeinsame
# Bremse für Fehlversuche, CSRF auf beiden Seiten, Sitzung ohne Verlängerung.
# Run: python -m pytest modules/test_sec_web_public_codes.py -q

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import modules.antenna as ant
import modules.blitzwatch as bw
import modules.settings as st
from modules import web_code_brake as brake

NODE = 0xA1B2C3D4
PUBLIC_URL = "https://bot.example.org"


def _wrong(code: str) -> str:
    """A well-formed code that is certainly not ``code``."""
    return f"{(int(code) + 1) % 10 ** len(code):0{len(code)}d}"


class _CodeCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._patches = [
            mock.patch.object(bw, "_db_path", return_value=os.path.join(self._tmpdir.name, "bw.db")),
            mock.patch.object(ant, "_db_path", return_value=os.path.join(self._tmpdir.name, "ant.db")),
            mock.patch.object(ant, "_node_names", return_value=("A1B2", "Dachnode")),
            mock.patch.object(st, "antenna_enabled", True, create=True),
            mock.patch.object(st, "antenna_api_url", "", create=True),
            mock.patch.object(st, "antenna_api_token", "", create=True),
            mock.patch.object(st, "blitz_watch_enabled", True, create=True),
            mock.patch.object(st, "location_enabled", True, create=True),
            mock.patch.object(st, "web_admin_public_url", PUBLIC_URL, create=True),
            mock.patch.object(st, "web_admin_secret_key", "test-secret", create=True),
        ]
        for p in self._patches:
            p.start()
        bw.initialize_blitzwatch_database()
        ant.initialize_antenna_database()
        brake.reset_for_tests()

    def tearDown(self):
        brake.reset_for_tests()
        ant.wait_for_sync(5.0)
        for p in reversed(self._patches):
            p.stop()
        self._tmpdir.cleanup()


class CodeFormatTests(_CodeCase):
    def test_codes_have_eight_digits(self):
        code_bw, err = bw.issue_web_setup_code(NODE)
        self.assertIsNone(err)
        code_ant, err = ant.issue_web_code(NODE)
        self.assertIsNone(err)
        for code in (code_bw, code_ant):
            self.assertRegex(code, r"^\d{8}$")
        # Ein alter 5-stelliger Code wird schon an der Länge abgewiesen.
        self.assertIn("8-stelligen", bw.consume_web_setup_code("12345")[1])
        self.assertIn("8-stelligen", ant.consume_web_code("12345")[1])

    def test_radio_replies_announce_the_code_and_fit_one_packet(self):
        # Nur diesen einen Eintrag tauschen: patch.dict(sys.modules) würde alle Module
        # wieder entfernen, die währenddessen zum ersten Mal geladen werden.
        fake_system = types.ModuleType("modules.system")
        fake_system._nodedb_fresh_position = lambda *a, **k: (50.5, 9.6, None)
        had = sys.modules.get("modules.system")
        sys.modules["modules.system"] = fake_system
        try:
            out_bw = bw.handle_blitzwatch_command("!blitzwatch web", NODE, 1, is_dm=True)
        finally:
            if had is None:
                sys.modules.pop("modules.system", None)
            else:
                sys.modules["modules.system"] = had
        out_ant = ant.handle_antenna_command("ant web", NODE, 1, is_dm=True)
        self.assertRegex(out_bw, r"^Blitzwatch-Code: \d{8}\n15 Min\., einmalig\.\n")
        self.assertRegex(out_ant, r"^Antennen-Code: \d{8}\n15 Min\., einmalig\.\n")
        self.assertTrue(out_bw.endswith(PUBLIC_URL + "/mein-blitzwatch"))
        self.assertTrue(out_ant.endswith(PUBLIC_URL + "/antenne"))
        for out in (out_bw, out_ant):
            self.assertLessEqual(len(out.encode("utf-8")), 160)

    def test_pages_ask_for_eight_digits(self):
        from modules import admin_web_ops as ops
        from modules.web_antenna import build_antenna_public_html

        with mock.patch("modules.web_commands_help.render_blitzwatch_guide", return_value=""):
            html_bw = ops.build_blitzwatch_public_html(
                node_id=None, global_on=True, location_on=True, csrf_token="tok"
            )
        html_ant = build_antenna_public_html(node_id=None, csrf_token="tok")
        for page in (html_bw, html_ant):
            self.assertIn("8-stelligen Code", page)
            self.assertIn('pattern="[0-9]{8}"', page)
            self.assertIn('maxlength="8"', page)
            self.assertIn('name="csrf_token" value="tok"', page)


class BrakeTests(_CodeCase):
    def test_wrong_codes_pause_redemption_and_keep_codes_valid(self):
        code, _ = ant.issue_web_code(NODE)
        wrong = _wrong(code)
        for _ in range(brake.MAX_FAILS - 1):
            self.assertIn("ungültig oder abgelaufen", ant.consume_web_code(wrong)[1])
        self.assertFalse(brake.redemption_paused())
        self.assertIn("ungültig oder abgelaufen", ant.consume_web_code(wrong)[1])
        self.assertTrue(brake.redemption_paused())
        # Während der Pause wird auch der richtige Code nicht angenommen …
        nid, err = ant.consume_web_code(code)
        self.assertIsNone(nid)
        self.assertEqual(err, brake.PAUSED_MESSAGE)
        # … er ist danach aber noch gültig.
        later = time.time() + brake.PAUSE_SEC + 1
        with mock.patch.object(brake.time, "time", return_value=later):
            self.assertFalse(brake.redemption_paused())
            self.assertEqual(ant.consume_web_code(code), (NODE, None))

    def test_the_counter_is_shared_by_both_pages(self):
        code_bw, _ = bw.issue_web_setup_code(NODE)
        code_ant, _ = ant.issue_web_code(NODE)
        for i in range(brake.MAX_FAILS):
            if i % 2:
                bw.consume_web_setup_code(_wrong(code_bw))
            else:
                ant.consume_web_code(_wrong(code_ant))
        self.assertTrue(brake.redemption_paused())
        self.assertEqual(bw.consume_web_setup_code(code_bw), (None, brake.PAUSED_MESSAGE))
        later = time.time() + brake.PAUSE_SEC + 1
        with mock.patch.object(brake.time, "time", return_value=later):
            self.assertEqual(bw.consume_web_setup_code(code_bw), (NODE, None))

    def test_malformed_input_and_old_failures_do_not_count(self):
        for _ in range(brake.MAX_FAILS * 2):
            ant.consume_web_code("12")
            bw.consume_web_setup_code("abc")
        self.assertFalse(brake.redemption_paused())
        t0 = 1_000_000.0
        for i in range(brake.MAX_FAILS - 1):
            self.assertFalse(brake.record_failure(t0 + i))
        # Der nächste Fehlversuch liegt außerhalb des 15-Minuten-Fensters.
        self.assertFalse(brake.record_failure(t0 + brake.FAIL_WINDOW_SEC + 60))
        self.assertFalse(brake.redemption_paused(t0 + brake.FAIL_WINDOW_SEC + 61))

    def test_a_success_does_not_count_as_failure(self):
        code, _ = bw.issue_web_setup_code(NODE)
        self.assertEqual(bw.consume_web_setup_code(code), (NODE, None))
        code, _ = ant.issue_web_code(NODE)
        self.assertEqual(ant.consume_web_code(code), (NODE, None))
        self.assertEqual(len(brake._fails), 0)
        # Ein verbrauchter Code ist danach ein Fehlversuch wie jeder andere.
        self.assertIsNone(ant.consume_web_code(code)[0])
        self.assertEqual(len(brake._fails), 1)


class PortalRouteTests(_CodeCase):
    def _client(self):
        from modules.admin_web import create_app

        app = create_app(
            alert_path="alert.txt",
            news_path="alert.txt",
            log_dir=self._tmpdir.name,
            admin_username="admin",
            admin_password="pw",
            secret_key="test-secret",
            users_db_path=os.path.join(self._tmpdir.name, "users.db"),
        )
        app.config["TESTING"] = True
        return app.test_client()

    @staticmethod
    def _csrf(page: str) -> str:
        m = re.search(r'name="csrf_token" value="([^"]+)"', page)
        assert m, "kein CSRF-Feld im Formular"
        return m.group(1)

    def test_blitzwatch_post_without_csrf_is_rejected(self):
        c = self._client()
        code, _ = bw.issue_web_setup_code(NODE)
        with mock.patch("modules.web_commands_help.render_blitzwatch_guide", return_value=""):
            page = c.get("/mein-blitzwatch").get_data(as_text=True)
            self.assertIn('name="csrf_token"', page)
            self.assertIn('<meta name="csrf-token"', page)
            r = c.post(
                "/mein-blitzwatch",
                data={"action": "unlock", "code": code},
                follow_redirects=True,
            )
            self.assertIn("Sicherheits-Token", r.get_data(as_text=True))
            with c.session_transaction() as sess:
                self.assertIsNone(sess.get("bw_portal_nid"))
            # Der Code ist dabei nicht verbraucht worden.
            r = c.post(
                "/mein-blitzwatch",
                data={"action": "unlock", "code": code, "csrf_token": self._csrf(page)},
            )
            self.assertEqual(r.status_code, 302)
            with c.session_transaction() as sess:
                self.assertEqual(sess.get("bw_portal_nid"), NODE)

    def test_blitzwatch_session_is_not_extended_by_later_posts(self):
        from modules import admin_web_ops as ops

        c = self._client()
        code, _ = bw.issue_web_setup_code(NODE)
        with mock.patch("modules.web_commands_help.render_blitzwatch_guide", return_value=""), mock.patch.object(
            ops, "build_blitzwatch_node_editor_html", return_value=""
        ), mock.patch.object(
            ops, "apply_blitzwatch_admin_form", return_value=(True, "gespeichert", None)
        ) as apply_form:
            token = self._csrf(c.get("/mein-blitzwatch").get_data(as_text=True))
            c.post("/mein-blitzwatch", data={"action": "unlock", "code": code, "csrf_token": token})
            with c.session_transaction() as sess:
                exp = sess["bw_portal_exp"]
            time.sleep(0.02)
            c.post("/mein-blitzwatch", data={"action": "save", "csrf_token": token})
            apply_form.assert_called_once()
            self.assertEqual(apply_form.call_args.args[0]["node_id"], str(NODE))
            with c.session_transaction() as sess:
                self.assertEqual(sess["bw_portal_exp"], exp)

    def test_antenna_session_is_not_extended_by_later_posts(self):
        c = self._client()
        token = self._csrf(c.get("/antenne").get_data(as_text=True))
        code, _ = ant.issue_web_code(NODE)
        c.post("/antenne", data={"csrf_token": token, "action": "unlock", "code": code})
        with c.session_transaction() as sess:
            exp = sess["ant_portal_exp"]
        time.sleep(0.02)
        c.post("/antenne", data={"csrf_token": token, "action": "save", "height_m": "7"})
        self.assertEqual(ant.get_entry(NODE)["height_m"], 7.0)
        with c.session_transaction() as sess:
            self.assertEqual(sess["ant_portal_exp"], exp)

    def test_wrong_codes_on_one_page_pause_the_other_too(self):
        c = self._client()
        token = self._csrf(c.get("/antenne").get_data(as_text=True))
        code_bw, _ = bw.issue_web_setup_code(NODE)
        for _ in range(brake.MAX_FAILS):
            ant.consume_web_code(_wrong(code_bw))
        with mock.patch("modules.web_commands_help.render_blitzwatch_guide", return_value=""):
            r = c.post(
                "/mein-blitzwatch",
                data={"action": "unlock", "code": code_bw, "csrf_token": token},
                follow_redirects=True,
            )
        self.assertIn("Zu viele falsche Codes", r.get_data(as_text=True))
        with c.session_transaction() as sess:
            self.assertIsNone(sess.get("bw_portal_nid"))


if __name__ == "__main__":
    unittest.main()
