#!/usr/bin/env python3
# Tests für die Antennenpflege (Befehl ant, Portal /antenne, Übertragung) — ohne Radio.
# Netz nur auf Loopback (lokaler Test-HTTP-Server für die Webadmin-API).
# Run: python -m pytest modules/test_antenna.py -q
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

parent_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, parent_path)

import modules.antenna as ant
import modules.settings as st

try:
    from modules.admin_web import create_app

    FLASK_OK = True
    IMPORT_ERR = None
except Exception as e:  # Flask-Stack fehlt (lokale Minimal-Umgebung) → Web-Tests skippen
    FLASK_OK = False
    IMPORT_ERR = e

NODE = 0xA1B2C3D4
NODE_HEX = "!a1b2c3d4"


class _AntennaCase(unittest.TestCase):
    """Temp-DB und Einstellungen je Test; Namen aus der NodeDB sind gestubbt."""

    api_url = ""
    api_token = ""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmpdir.name, "antenna.db")
        self._patches = [
            mock.patch.object(ant, "_db_path", return_value=self.db),
            mock.patch.object(ant, "_node_names", return_value=("A1B2", "Dachnode")),
            mock.patch.object(st, "antenna_enabled", True, create=True),
            mock.patch.object(st, "antenna_api_url", self.api_url, create=True),
            mock.patch.object(st, "antenna_api_token", self.api_token, create=True),
            mock.patch.object(st, "antenna_sync_interval_sec", 300, create=True),
            mock.patch.object(st, "web_admin_public_url", "https://bot.example.org", create=True),
            mock.patch.object(st, "web_admin_secret_key", "test-secret", create=True),
        ]
        for p in self._patches:
            p.start()
        ant._last_tick_ts = 0.0
        ant.initialize_antenna_database()

    def tearDown(self):
        ant.wait_for_sync(5.0)
        for p in reversed(self._patches):
            p.stop()
        self._tmpdir.cleanup()

    def cmd(self, text, *, node=NODE, is_dm=True):
        return ant.handle_antenna_command(text, node, 1, is_dm=is_dm)


class ParserTests(unittest.TestCase):
    def test_orientation_degrees_snap_to_16_codes(self):
        self.assertEqual(ant.parse_orientation("0"), ("n", None))
        self.assertEqual(ant.parse_orientation("360"), ("n", None))
        self.assertEqual(ant.parse_orientation("270"), ("w", None))
        self.assertEqual(ant.parse_orientation("225°"), ("sw", None))
        self.assertEqual(ant.parse_orientation("33"), ("nne", None))
        self.assertEqual(ant.parse_orientation("349"), ("n", None))
        self.assertIsNone(ant.parse_orientation("361")[0])
        self.assertIsNone(ant.parse_orientation("-5")[0])

    def test_orientation_german_and_english_words(self):
        # Deutsch: o = Ost, so = Südost, no = Nordost
        self.assertEqual(ant.parse_orientation("O")[0], "e")
        self.assertEqual(ant.parse_orientation("so")[0], "se")
        self.assertEqual(ant.parse_orientation("NO")[0], "ne")
        self.assertEqual(ant.parse_orientation("ono")[0], "ene")
        self.assertEqual(ant.parse_orientation("Süd-West")[0], "sw")
        self.assertEqual(ant.parse_orientation("ne")[0], "ne")
        self.assertEqual(ant.parse_orientation("e")[0], "e")
        self.assertEqual(ant.parse_orientation("nnw")[0], "nnw")
        self.assertIsNone(ant.parse_orientation("links")[0])
        self.assertIsNone(ant.parse_orientation("")[0])

    def test_numbers_and_limits(self):
        self.assertEqual(ant.parse_height("7,54"), (7.5, None))
        self.assertEqual(ant.parse_height("12m"), (12.0, None))
        self.assertIsNone(ant.parse_height("450")[0])
        self.assertIsNone(ant.parse_height("-1")[0])
        self.assertIsNone(ant.parse_height("hoch")[0])
        self.assertEqual(ant.parse_gain("5.5"), (5.5, None))
        self.assertEqual(ant.parse_gain("6dBd"), (8.15, None))
        self.assertEqual(ant.parse_gain("3 dBi"), (3.0, None))
        self.assertIsNone(ant.parse_gain("99")[0])
        self.assertEqual(ant.parse_beam("60°"), (60.0, None))
        self.assertIsNone(ant.parse_beam("0")[0])
        self.assertIsNone(ant.parse_beam("361")[0])

    def test_note_cleanup(self):
        self.assertEqual(ant.clean_note("  5 m H155,\n Hauswand\tim Norden "), ("5 m H155, Hauswand im Norden", None))
        self.assertEqual(ant.clean_note("-"), (None, None))
        self.assertEqual(ant.clean_note(""), (None, None))
        self.assertIsNotNone(ant.clean_note("x" * (ant.NOTE_MAX_LEN + 1))[1])

    def test_command_args(self):
        ok = ant.parse_command_args("h12 g5,5 o")[0]
        self.assertEqual(ok, {"height_m": 12.0, "gain_dbi": 5.5, "placement": "outdoor"})
        self.assertEqual(
            ant.parse_command_args("W60 A270 I")[0],
            {"beam_deg": 60.0, "orientation": "w", "placement": "indoor"},
        )
        self.assertIsNotNone(ant.parse_command_args("h 7.5 g = 3")[1])
        self.assertEqual(ant.parse_command_args("h=7.5 g:3")[0], {"height_m": 7.5, "gain_dbi": 3.0})
        self.assertEqual(ant.parse_command_args("h 7.5")[0], {"height_m": 7.5})
        self.assertEqual(ant.parse_command_args("r")[0], {"omni": True})
        # "aussen" ist Platzierung, nicht Ausrichtung "ussen"
        self.assertEqual(ant.parse_command_args("aussen")[0], {"placement": "outdoor"})
        # Zusatzinfo: alles nach z, Schreibweise bleibt, Tokens darin zählen nicht
        self.assertEqual(
            ant.parse_command_args("h5 z 5 m H155, Dach o i")[0],
            {"height_m": 5.0, "note": "5 m H155, Dach o i"},
        )
        self.assertEqual(ant.parse_command_args("z-")[0], {"note": None})
        self.assertEqual(ant.parse_command_args("h")[1], "Wert fehlt nach h")
        self.assertEqual(ant.parse_command_args("12 5")[1], "Unbekannt: 12")
        self.assertIsNotNone(ant.parse_command_args("")[1])


class CommandTests(_AntennaCase):
    def test_status_without_entry_and_help(self):
        out = self.cmd("ant")
        self.assertIn(NODE_HEX, out)
        self.assertIn("keine Antennendaten", out)
        self.assertIn("ant h12 g5 o", out)
        for text in ("ant ?", "ant?", "!ant help", "ant hilfe"):
            self.assertIn("Antenne pflegen", self.cmd(text), text)
        # Hilfe passt in zwei Funkpakete
        self.assertLessEqual(len(ant.usage()), 320)

    def test_save_merge_and_status(self):
        out = self.cmd("!ant h12 g5,5 o")
        self.assertIn("gespeichert", out)
        self.assertIn("12 m ü. Grund · 5,5 dBi · Rundstrahler · Outdoor", out)
        entry = ant.get_entry(NODE)
        self.assertEqual(
            (entry["height_m"], entry["gain_dbi"], entry["kind"], entry["placement"], entry["source"]),
            (12.0, 5.5, "rundstrahler", "outdoor", "rf"),
        )
        self.assertEqual(entry["sync_state"], "pending")

        # Teiländerung: nur was geschickt wird, ändert sich
        self.cmd("ant g8")
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["height_m"], entry["gain_dbi"], entry["placement"]), (12.0, 8.0, "outdoor"))

        self.cmd("ant z 5 m H155, Hauswand im Norden")
        self.assertEqual(ant.get_entry(NODE)["note"], "5 m H155, Hauswand im Norden")
        status = self.cmd("ant")
        self.assertIn("Info: 5 m H155", status)
        self.cmd("ant z-")
        self.assertIsNone(ant.get_entry(NODE)["note"])

    def test_directional_needs_both_and_omni_resets(self):
        self.cmd("ant h10")
        out = self.cmd("ant w60")
        self.assertIn("braucht Öffnungswinkel und Richtung", out)
        self.assertEqual(ant.get_entry(NODE)["kind"], "rundstrahler")

        out = self.cmd("ant w60 aSW")
        self.assertIn("Richtantenne 60° nach SW", out)
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["kind"], entry["beam_deg"], entry["orientation"]), ("richtantenne", 60.0, "sw"))

        # Nur die Richtung drehen: Winkel bleibt
        self.cmd("ant a90")
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["beam_deg"], entry["orientation"]), (60.0, "e"))

        self.assertIn("schließen sich aus", self.cmd("ant r w30"))
        self.cmd("ant r")
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["kind"], entry["beam_deg"], entry["orientation"]), ("rundstrahler", None, None))

    def test_errors_do_not_store(self):
        for text in ("ant h450", "ant g99", "ant foo", "ant w0 a10", "ant a links w60"):
            out = self.cmd(text)
            self.assertTrue(out.startswith("❌"), (text, out))
            self.assertIn("Hilfe: ant ?", out)
        self.assertIsNone(ant.get_entry(NODE))

    def test_note_alone_is_not_an_entry(self):
        out = self.cmd("ant z 5 m H155, Hauswand im Norden")
        self.assertTrue(out.startswith("❌"), out)
        self.assertIn("Zusatzinfo allein reicht nicht", out)
        self.assertIsNone(ant.get_entry(NODE))
        # Zusammen mit einer Antennenangabe geht sie durch
        self.assertIn("gespeichert", self.cmd("ant h12 z 5 m H155"))
        self.assertEqual(ant.get_entry(NODE)["note"], "5 m H155")

    def test_height_above_ground_hint_and_missing_fields(self):
        out = self.cmd("ant h120")
        self.assertIn("über Grund, nicht über NN", out)
        self.assertIn("Fehlt noch: g Gewinn, o/i Platzierung", out)
        out = self.cmd("ant h12 g5 o")
        self.assertNotIn("Fehlt noch", out)
        self.assertNotIn("über NN", out)

    def test_entries_are_per_node(self):
        self.cmd("ant h12", node=NODE)
        self.cmd("ant h3", node=0x11111111)
        self.assertEqual(ant.get_entry(NODE)["height_m"], 12.0)
        self.assertEqual(ant.get_entry(0x11111111)["height_m"], 3.0)
        self.assertEqual(len(ant.list_entries()), 2)

    def test_changes_only_by_dm(self):
        for text in ("!ant h12", "!ant del", "!ant web"):
            out = self.cmd(text, is_dm=False)
            self.assertIn("nur per DM", out, text)
        self.assertIsNone(ant.get_entry(NODE))
        # Status und Hilfe gehen auch im Kanal
        self.assertIn("keine Antennendaten", self.cmd("!ant", is_dm=False))
        self.assertIn("Antenne pflegen", self.cmd("!ant?", is_dm=False))

    def test_delete(self):
        self.assertIn("keine Antennendaten", self.cmd("ant del"))
        self.cmd("ant h12")
        self.assertIn("gelöscht", self.cmd("ant del"))
        self.assertIsNone(ant.get_entry(NODE))
        # Nie übertragen → kein Löschvermerk nötig
        self.assertIsNone(ant._get_row(NODE))

    def test_disabled(self):
        with mock.patch.object(st, "antenna_enabled", False):
            self.assertIn("deaktiviert", self.cmd("ant h12"))
        self.assertIsNone(ant.get_entry(NODE))


class WebCodeTests(_AntennaCase):
    def test_issue_and_consume_once(self):
        out = self.cmd("ant web")
        m = re.search(r"Antennen-Code: (\d{8})\b", out)
        self.assertTrue(m, out)
        self.assertIn("https://bot.example.org/antenne", out)
        nid, err = ant.consume_web_code(m.group(1))
        self.assertEqual((nid, err), (NODE, None))
        nid, err = ant.consume_web_code(m.group(1))
        self.assertIsNone(nid)
        self.assertIn("ungültig oder abgelaufen", err)

    def test_rate_limit_expiry_and_bad_input(self):
        code, err = ant.issue_web_code(NODE)
        self.assertIsNone(err)
        again, err = ant.issue_web_code(NODE)
        self.assertIsNone(again)
        self.assertIn("warten", err)
        self.assertIsNone(ant.consume_web_code("12")[0])
        self.assertIsNone(ant.consume_web_code("abcde")[0])
        with mock.patch.object(ant.time, "time", return_value=ant.time.time() + ant.WEB_CODE_TTL_SEC + 5):
            self.assertIsNone(ant.consume_web_code(code)[0])

    def test_new_code_replaces_old_one(self):
        first, _ = ant.issue_web_code(NODE)
        with mock.patch.object(ant.time, "time", return_value=ant.time.time() + 60):
            second, err = ant.issue_web_code(NODE)
            self.assertIsNone(err)
            if second != first:
                self.assertIsNone(ant.consume_web_code(first)[0])
            self.assertEqual(ant.consume_web_code(second)[0], NODE)


class WebFormTests(_AntennaCase):
    def test_full_form_replaces_entry(self):
        self.cmd("ant h12 g5 o z alt")
        ok, msg = ant.apply_web_form(
            NODE,
            {"height_m": "20", "gain_dbi": "", "kind": "richtantenne", "beam_deg": "60",
             "orientation": "sw", "placement": "indoor", "note": ""},
        )
        self.assertTrue(ok, msg)
        entry = ant.get_entry(NODE)
        self.assertEqual(entry["height_m"], 20.0)
        self.assertIsNone(entry["gain_dbi"], "leeres Feld im Formular leert den Wert")
        self.assertEqual((entry["kind"], entry["beam_deg"], entry["orientation"]), ("richtantenne", 60.0, "sw"))
        self.assertEqual(entry["placement"], "indoor")
        self.assertIsNone(entry["note"])
        self.assertEqual(entry["source"], "web")

    def test_form_validation(self):
        cases = [
            {"height_m": "450"},
            {"height_m": "5", "kind": "yagi"},
            {"height_m": "5", "kind": "richtantenne", "beam_deg": "60"},
            {"height_m": "5", "kind": "richtantenne", "orientation": "n"},
            {"height_m": "5", "placement": "dachboden"},
            {"height_m": "5", "note": "x" * 121},
            {},
            {"kind": "rundstrahler"},
            {"kind": "rundstrahler", "note": "nur eine Zusatzinfo"},
        ]
        for form in cases:
            ok, msg = ant.apply_web_form(NODE, form)
            self.assertFalse(ok, form)
            self.assertTrue(msg)
        self.assertIsNone(ant.get_entry(NODE))

    def test_note_alone_message_names_what_is_missing(self):
        ok, msg = ant.apply_web_form(NODE, {"kind": "rundstrahler", "note": "nur eine Zusatzinfo"})
        self.assertFalse(ok)
        for word in ("Höhe", "Gewinn", "Platzierung", "Richtantenne", "Zusatzinfo allein"):
            self.assertIn(word, msg)
        # Eine Richtantenne ohne Höhe/Gewinn ist eine Angabe zur Antenne
        ok, msg = ant.apply_web_form(
            NODE, {"kind": "richtantenne", "beam_deg": "60", "orientation": "sw", "note": "Yagi"}
        )
        self.assertTrue(ok, msg)

    def test_omni_form_drops_directional_values(self):
        ok, _ = ant.apply_web_form(
            NODE, {"height_m": "5", "kind": "rundstrahler", "beam_deg": "60", "orientation": "n"}
        )
        self.assertTrue(ok)
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["kind"], entry["beam_deg"], entry["orientation"]), ("rundstrahler", None, None))


class SyncTests(_AntennaCase):
    api_url = "https://webadmin.example.org"
    api_token = "test-token-0123456789"

    def setUp(self):
        super().setUp()
        self.calls = []
        self.response = (201, {"ok": True, "gateway_profile": False})

        def fake(method, node_id, payload):
            self.calls.append((method, node_id, payload))
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

        self._http = mock.patch.object(ant, "_http_request", side_effect=fake)
        self._http.start()
        # Kein Hintergrund-Thread in diesen Tests: Sync wird gezielt aufgerufen.
        self._kick = mock.patch.object(ant, "kick_sync")
        self._kick.start()

    def tearDown(self):
        self._kick.stop()
        self._http.stop()
        super().tearDown()

    def test_payload_is_full_state(self):
        self.cmd("ant h12 g5,5 o z 5 m H155")
        payload = ant.build_payload(ant.get_entry(NODE))
        self.assertEqual(payload["height_m"], 12.0)
        self.assertEqual(payload["gain_dbi"], 5.5)
        self.assertEqual(payload["type"], "rundstrahler")
        self.assertIsNone(payload["beam_angle"])
        self.assertIsNone(payload["orientation"])
        self.assertEqual(payload["placement"], "outdoor")
        self.assertEqual(payload["note"], "5 m H155")
        self.assertEqual((payload["short_name"], payload["long_name"]), ("A1B2", "Dachnode"))
        self.assertEqual(payload["source"], "rf")
        self.assertRegex(payload["updated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")

        self.cmd("ant w60 a225")
        payload = ant.build_payload(ant.get_entry(NODE))
        self.assertEqual((payload["type"], payload["beam_angle"], payload["orientation"]), ("richtantenne", 60.0, "sw"))

    def test_success_marks_synced_and_keeps_gateway_hint(self):
        self.cmd("ant h12")
        self.response = (201, {"ok": True, "gateway_profile": True})
        self.assertEqual(ant.sync_pending(), 1)
        entry = ant.get_entry(NODE)
        self.assertEqual(entry["sync_state"], "synced")
        self.assertGreater(entry["sync_ts"], 0)
        self.assertTrue(entry["gateway_profile"])
        self.assertEqual([(m, n) for m, n, _ in self.calls], [("PUT", NODE)])
        # Nichts offen → kein weiterer Aufruf
        self.assertEqual(ant.sync_pending(), 0)
        self.assertEqual(len(self.calls), 1)
        # Änderung macht den Eintrag wieder offen
        self.cmd("ant h13")
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "pending")

    def test_failure_keeps_pending_with_backoff(self):
        self.cmd("ant h12")
        self.response = (503, {"ok": False, "error": "api_disabled"})
        self.assertEqual(ant.sync_pending(), 0)
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["sync_state"], entry["sync_attempts"]), ("pending", 1))
        self.assertIn("503", entry["sync_error"])
        # Sofortiger zweiter Lauf: Wartezeit noch nicht um
        self.assertEqual(ant.sync_pending(), 0)
        self.assertEqual(len(self.calls), 1)
        # Nach dem Intervall wieder dran — und diesmal klappt es
        self.response = (200, {"ok": True})
        with mock.patch.object(ant.time, "time", return_value=ant.time.time() + 301):
            self.assertEqual(ant.sync_pending(), 1)
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "synced")

    def test_network_error_does_not_leak_details(self):
        self.cmd("ant h12")
        self.response = ConnectionError("https://webadmin.example.org refused, token test-token-0123456789")
        self.assertEqual(ant.sync_pending(), 0)
        entry = ant.get_entry(NODE)
        self.assertEqual(entry["sync_state"], "pending")
        self.assertEqual(entry["sync_error"], "ConnectionError")

    def test_422_is_not_retried(self):
        self.cmd("ant h12")
        self.response = (422, {"ok": False, "error": "validation_failed", "message": "Höhe"})
        self.assertEqual(ant.sync_pending(), 0)
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "rejected")
        with mock.patch.object(ant.time, "time", return_value=ant.time.time() + 99999):
            self.assertEqual(ant.sync_pending(), 0)
        self.assertEqual(len(self.calls), 1)

    def test_delete_after_sync_sends_delete_then_forgets(self):
        self.cmd("ant h12")
        ant.sync_pending()
        self.assertIn("gelöscht", self.cmd("ant del"))
        self.assertIsNone(ant.get_entry(NODE))
        self.assertTrue(ant._get_row(NODE)["deleted"], "Löschvermerk bis zur Übertragung")
        self.response = (200, {"ok": True, "deleted": True})
        self.assertEqual(ant.sync_pending(), 1)
        self.assertEqual([m for m, _, _ in self.calls], ["PUT", "DELETE"])
        self.assertIsNone(ant._get_row(NODE))

    def test_new_entry_after_delete_revives_row(self):
        self.cmd("ant h12")
        ant.sync_pending()
        self.cmd("ant del")
        self.cmd("ant h20")
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["height_m"], entry["sync_state"]), (20.0, "pending"))
        ant.sync_pending()
        self.assertEqual([m for m, _, _ in self.calls], ["PUT", "PUT"])

    def test_change_during_transfer_stays_pending(self):
        self.cmd("ant h12")

        def racing(method, node_id, payload):
            self.calls.append((method, node_id, payload))
            # Nutzer ändert den Eintrag, während die Übertragung läuft
            ant.save_entry(NODE, {"height_m": 30.0, "kind": "rundstrahler"}, source="rf")
            return (200, {"ok": True})

        with mock.patch.object(ant, "_http_request", side_effect=racing):
            ant.sync_pending()
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["height_m"], entry["sync_state"]), (30.0, "pending"))

    def test_not_configured_never_calls(self):
        with mock.patch.object(st, "antenna_api_token", ""):
            self.cmd("ant h12")
            self.assertFalse(ant.sync_configured())
            self.assertEqual(ant.sync_pending(), 0)
        with mock.patch.object(st, "antenna_api_url", "ftp://webadmin.example.org"):
            self.assertFalse(ant.sync_configured())
        self.assertEqual(self.calls, [])

    def test_tick_respects_interval(self):
        ant.sync_tick()
        ant.sync_tick()
        self.assertEqual(ant.kick_sync.call_count, 1)
        with mock.patch.object(ant.time, "time", return_value=ant.time.time() + 301):
            ant.sync_tick()
        self.assertEqual(ant.kick_sync.call_count, 2)


class BackgroundSyncTests(_AntennaCase):
    """kick_sync mit echtem Hintergrund-Thread, die HTTP-Schicht ist ersetzt."""

    api_url = "https://webadmin.example.org"
    api_token = "test-token-0123456789"

    def test_kick_during_running_pass_is_not_lost(self):
        other = 0x11111111
        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow(method, node_id, payload):
            calls.append(node_id)
            if len(calls) == 1:
                # Erste Übertragung hängt, bis die zweite Node ihren Eintrag geschickt hat
                started.set()
                release.wait(5)
            return (201, {"ok": True})

        with mock.patch.object(ant, "_http_request", side_effect=slow), \
                mock.patch.object(ant, "sync_tick") as tick:
            self.cmd("ant h12")
            self.assertTrue(started.wait(5), "Sync-Thread läuft nicht an")
            self.cmd("ant h3", node=other)
            release.set()
            ant.wait_for_sync(5.0)
            tick.assert_not_called()

        self.assertEqual(calls, [NODE, other], "zweiter Eintrag geht ohne sync_tick raus")
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "synced")
        self.assertEqual(ant.get_entry(other)["sync_state"], "synced")
        self.assertFalse(ant._sync_running)

    def test_next_kick_after_finished_pass_starts_again(self):
        calls = []

        def fake(method, node_id, payload):
            calls.append(node_id)
            return (201, {"ok": True})

        with mock.patch.object(ant, "_http_request", side_effect=fake):
            self.cmd("ant h12")
            ant.wait_for_sync(5.0)
            self.cmd("ant h13")
            ant.wait_for_sync(5.0)
        self.assertEqual(calls, [NODE, NODE])
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "synced")

    def test_failed_thread_start_does_not_block_later_kicks(self):
        with mock.patch.object(ant, "_http_request", return_value=(201, {"ok": True})):
            with mock.patch.object(ant.threading.Thread, "start", side_effect=RuntimeError("can't start")):
                self.cmd("ant h12")
            self.assertFalse(ant._sync_running)
            self.assertEqual(ant.get_entry(NODE)["sync_state"], "pending")
            ant.kick_sync()
            ant.wait_for_sync(5.0)
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "synced")


class ConfigIntegrationTests(unittest.TestCase):
    """ACP: Beschriftungen und der Reload-Fallback kennen [antenna]."""

    KEYS = ("enabled", "antenna_db", "apiUrl", "apiToken", "syncIntervalMin")

    def test_template_keys_have_labels(self):
        import configparser

        from modules import admin_config

        template = configparser.ConfigParser()
        template.optionxform = str
        template.read(os.path.join(parent_path, "config.template"), encoding="utf-8")
        self.assertEqual(sorted(template["antenna"].keys()), sorted(self.KEYS))
        for key in self.KEYS:
            self.assertNotEqual(admin_config.field_label("antenna", key), key, key)

    def test_reload_fallback_reads_antenna_section_only(self):
        import configparser
        import types

        try:
            from modules import admin_web_ops as ops
        except Exception as e:  # Flask-Stack fehlt
            self.skipTest(f"admin_web_ops nicht importierbar: {e}")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.ini")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write(
                    "[antenna]\n"
                    "enabled = True\n"
                    "antenna_db = data/other.db\n"
                    "apiUrl = https://webadmin.example.org/\n"
                    "apiToken = fallback-token-0123456789\n"
                    "syncIntervalMin = 7\n"
                    "\n"
                    # Gleiche Schlüsselnamen in einer späteren Sektion dürfen nichts überschreiben
                    "[zzOther]\n"
                    "enabled = False\n"
                    "apiUrl = https://elsewhere.example.org\n"
                    "apiToken = other\n"
                    "syncIntervalMin = 99\n"
                )
            cfg = configparser.ConfigParser()
            cfg.optionxform = str
            fake = types.SimpleNamespace(
                config=cfg,
                config_file=cfg_path,
                read_antenna_settings=st.read_antenna_settings,
                antenna_enabled=False,
                antenna_db="data/antenna.db",
                antenna_api_url="",
                antenna_api_token="",
                antenna_sync_interval_sec=300,
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("HESSENBOT_ANTENNA_")}
            with mock.patch.dict(os.environ, env, clear=True):
                ops._patch_settings_from_config(fake)

        self.assertIs(fake.antenna_enabled, True)
        self.assertEqual(fake.antenna_db, "data/other.db")
        self.assertEqual(fake.antenna_api_url, "https://webadmin.example.org")
        self.assertEqual(fake.antenna_api_token, "fallback-token-0123456789")
        self.assertEqual(fake.antenna_sync_interval_sec, 7 * 60)

    def test_reader_clamps_interval_and_defaults_without_section(self):
        import configparser

        cfg = configparser.ConfigParser()
        env = {k: v for k, v in os.environ.items() if not k.startswith("HESSENBOT_ANTENNA_")}
        with mock.patch.dict(os.environ, env, clear=True):
            values = st.read_antenna_settings(cfg)
            self.assertEqual(
                values,
                {
                    "antenna_enabled": False,
                    "antenna_db": "data/antenna.db",
                    "antenna_api_url": "",
                    "antenna_api_token": "",
                    "antenna_sync_interval_sec": 300,
                },
            )
            cfg.read_string("[antenna]\nsyncIntervalMin = 0\n")
            self.assertEqual(st.read_antenna_settings(cfg)["antenna_sync_interval_sec"], 60)
            cfg.read_string("[antenna]\nsyncIntervalMin = 99999\n")
            self.assertEqual(st.read_antenna_settings(cfg)["antenna_sync_interval_sec"], 1440 * 60)


class _FakeWebadmin(BaseHTTPRequestHandler):
    seen = []

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        type(self).seen.append(
            {"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"), "body": body}
        )
        out = json.dumps({"ok": True, "created": True, "gateway_profile": False}).encode("utf-8")
        self.send_response(201 if self.command == "PUT" else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_PUT = _handle
    do_DELETE = _handle

    def log_message(self, *args):
        pass


class HttpRoundtripTests(_AntennaCase):
    """Echter HTTP-Aufruf gegen einen lokalen Server: URL, Token und Body stimmen."""

    api_token = "test-token-0123456789"

    def setUp(self):
        _FakeWebadmin.seen = []
        self.server = HTTPServer(("127.0.0.1", 0), _FakeWebadmin)
        self.api_url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self._srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._srv_thread.start()
        super().setUp()
        # settings.py schneidet den Schrägstrich am Ende ab; hier direkt gesetzt.
        st.antenna_api_url = self.api_url.rstrip("/")

    def tearDown(self):
        super().tearDown()
        self.server.shutdown()
        self.server.server_close()

    def test_put_and_delete_reach_the_api(self):
        self.cmd("ant h12 g5,5 o")
        ant.wait_for_sync(5.0)
        self.assertEqual(ant.get_entry(NODE)["sync_state"], "synced")
        put = _FakeWebadmin.seen[0]
        self.assertEqual((put["method"], put["path"]), ("PUT", "/api/v1/node-antennas/a1b2c3d4"))
        self.assertEqual(put["auth"], "Bearer test-token-0123456789")
        body = json.loads(put["body"])
        self.assertEqual((body["height_m"], body["gain_dbi"], body["placement"]), (12.0, 5.5, "outdoor"))

        self.cmd("ant del")
        ant.wait_for_sync(5.0)
        self.assertEqual(_FakeWebadmin.seen[-1]["method"], "DELETE")
        self.assertIsNone(ant._get_row(NODE))


@unittest.skipUnless(FLASK_OK, f"Flask-Stack nicht installiert: {IMPORT_ERR}")
class PortalPageTests(_AntennaCase):
    def _client(self):
        app = create_app(
            alert_path="alert.txt",
            news_path="alert.txt",
            log_dir=self._tmpdir.name,
            admin_username="admin",
            admin_password="pw",
            secret_key="test-secret",
            users_db_path=os.path.join(self._tmpdir.name, "users.db"),
        )
        return app.test_client()

    @staticmethod
    def _csrf(html):
        m = re.search(r'name="csrf_token" value="([^"]+)"', html)
        assert m, "kein CSRF-Feld im Formular"
        return m.group(1)

    def test_page_is_404_and_hidden_when_disabled(self):
        with mock.patch.object(st, "antenna_enabled", False):
            c = self._client()
            self.assertEqual(c.get("/antenne").status_code, 404)
            self.assertNotIn('href="/antenne"', c.get("/faq").get_data(as_text=True))

    def test_nav_link_when_enabled(self):
        html = self._client().get("/faq").get_data(as_text=True)
        self.assertIn('href="/antenne"', html)

    def test_locked_page_shows_code_form_and_guide(self):
        html = self._client().get("/antenne").get_data(as_text=True)
        self.assertIn("ant web", html)
        self.assertIn('name="code"', html)
        self.assertIn("Höhe über Grund, nicht über dem Meer", html)
        self.assertIn("LMR-400", html)
        self.assertNotIn('name="height_m"', html)

    def test_post_without_csrf_is_rejected(self):
        c = self._client()
        code, _ = ant.issue_web_code(NODE)
        c.get("/antenne")
        r = c.post("/antenne", data={"action": "unlock", "code": code}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Sicherheits-Token", html)
        self.assertNotIn('name="height_m"', html)
        # Der Code ist dabei nicht verbraucht worden
        self.assertEqual(ant.consume_web_code(code)[0], NODE)

    def test_unlock_save_delete_logout(self):
        c = self._client()
        token = self._csrf(c.get("/antenne").get_data(as_text=True))

        # Ohne Freischaltung wird nichts gespeichert
        c.post("/antenne", data={"csrf_token": token, "action": "save", "height_m": "5"})
        self.assertEqual(ant.list_entries(), [])

        r = c.post("/antenne", data={"csrf_token": token, "action": "unlock", "code": "00000000"}, follow_redirects=True)
        self.assertIn("ungültig oder abgelaufen", r.get_data(as_text=True))

        code, _ = ant.issue_web_code(NODE)
        r = c.post("/antenne", data={"csrf_token": token, "action": "unlock", "code": code}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn(NODE_HEX, html)
        self.assertIn("Dachnode", html)
        self.assertIn('name="height_m"', html)
        self.assertIn("noch nichts eingetragen", html)

        # Fehler: nichts gespeichert, Eingaben bleiben stehen
        r = c.post("/antenne", data={"csrf_token": token, "action": "save", "height_m": "450", "note": "bleibt <b>"})
        html = r.get_data(as_text=True)
        self.assertIn("Höhe über Grund: 0–300 m", html)
        self.assertIn('value="450"', html)
        self.assertIn("bleibt &lt;b&gt;", html)
        self.assertIsNone(ant.get_entry(NODE))

        r = c.post(
            "/antenne",
            data={"csrf_token": token, "action": "save", "height_m": "12", "gain_dbi": "5,5",
                  "kind": "richtantenne", "beam_deg": "60", "orientation": "sw",
                  "placement": "outdoor", "note": "5 m H155"},
            follow_redirects=True,
        )
        html = r.get_data(as_text=True)
        self.assertIn("Antennendaten gespeichert.", html)
        self.assertIn('value="5,5"', html)
        self.assertIn('<option value="sw" selected>', html)
        entry = ant.get_entry(NODE)
        self.assertEqual((entry["height_m"], entry["gain_dbi"], entry["kind"], entry["source"]), (12.0, 5.5, "richtantenne", "web"))

        r = c.post("/antenne", data={"csrf_token": token, "action": "delete"}, follow_redirects=True)
        self.assertIn("Antennendaten gelöscht.", r.get_data(as_text=True))
        self.assertIsNone(ant.get_entry(NODE))

        r = c.post("/antenne", data={"csrf_token": token, "action": "logout"}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn('name="code"', html)
        self.assertNotIn('name="height_m"', html)

    def test_session_is_bound_to_the_code_node(self):
        other = 0x0BADF00D
        ant.save_entry(other, {"height_m": 99.0, "kind": "rundstrahler"}, source="rf")
        c = self._client()
        token = self._csrf(c.get("/antenne").get_data(as_text=True))
        code, _ = ant.issue_web_code(NODE)
        c.post("/antenne", data={"csrf_token": token, "action": "unlock", "code": code})
        # Ein eingeschleustes node_id-Feld ändert nichts an der Zuordnung
        c.post("/antenne", data={"csrf_token": token, "action": "save", "height_m": "7", "node_id": str(other)})
        self.assertEqual(ant.get_entry(NODE)["height_m"], 7.0)
        self.assertEqual(ant.get_entry(other)["height_m"], 99.0)


if __name__ == "__main__":
    unittest.main()
