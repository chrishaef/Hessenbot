#!/usr/bin/env python3
# Warnspeicher, Sicherheit: Zeitangaben und Zahlen aus einem Gateway (Audit M23).
# Ein Datum im Jahr 9999 oder ein NaN darf weder das ACP noch !warning zum Scheitern bringen.
# Run: python -m unittest modules.test_sec_warnhub_input

from __future__ import annotations

import copy
import json
import re
import unittest
import uuid
from unittest import mock

from modules.test_warnhub import TEXT, HubCase, env, ts
from modules.warnhub import admin, commands
from modules.warnhub.util import local_hm, now_iso, timestamp_problem

FAR_FUTURE = "9999-12-31T23:59:59Z"


def status_report(**kw):
    report = {"schema_version": "1.0", "gateway_id": "gw-a", "mode": "live", "observed_at": ts(),
              "time_quality": "synced", "sequence": 1, "boot_id": str(uuid.uuid4()),
              "receiver_state": "receiving", "asa_state": "monitoring", "software_version": "0.1.0"}
    report.update(kw)
    return report


class LocalTimeTests(unittest.TestCase):
    def test_local_hm_never_raises(self):
        for stamp in (FAR_FUTURE, "0001-01-01T00:00:00Z", "2026-13-45T99:99:99Z", "kein Datum", "", None, 17):
            answer = local_hm(stamp)                                       # darf nicht scheitern
            self.assertTrue(answer == "?" or re.fullmatch(r"(\d\d\.\d\d\. )?\d\d:\d\d", answer), (stamp, answer))
        self.assertEqual(local_hm("2026-13-45T99:99:99Z"), "?")
        self.assertRegex(local_hm(now_iso()), r"^\d\d:\d\d$")

    def test_a_failing_conversion_reads_as_unknown(self):
        broken = mock.Mock()
        broken.astimezone.side_effect = OSError(22, "Invalid argument")     # Windows bei 9999-12-31
        with mock.patch("modules.warnhub.util.parse_iso", return_value=broken):
            self.assertEqual(local_hm(FAR_FUTURE), "?")
        broken.astimezone.side_effect = OverflowError("date value out of range")
        with mock.patch("modules.warnhub.util.parse_iso", return_value=broken):
            self.assertEqual(local_hm(FAR_FUTURE), "?")


class TimestampTests(HubCase):
    def ingest(self, envelope):
        raw = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        return self.hub.ingest.ingest(self.tokens[envelope["gateway_id"]], raw)

    def test_implausible_timestamps_are_rejected_with_a_clear_error(self):
        cases = (
            ("observed_at", FAR_FUTURE, "more than 24 hours in the future"),
            ("observed_at", ts(-25 * 60), "more than 24 hours in the future"),
            ("observed_at", "1999-12-31T23:59:59Z", "before the year 2000"),
            ("observed_at", "0001-01-01T00:00:00Z", "before the year 2000"),
            ("observed_at", "2026-13-45T99:99:99Z", "not a valid date and time"),
        )
        for field, value, expected in cases:
            envelope = env(text=TEXT)
            envelope[field] = value
            status, body, _ = self.ingest(envelope)
            self.assertEqual((status, body["error"]), (422, "implausible timestamp"), value)
            self.assertEqual(body["details"], [f"{field}: {expected}"])
        nested = env(text=TEXT)
        nested["warning"]["issued_at"] = FAR_FUTURE
        self.assertEqual(self.ingest(nested)[1]["details"], ["warning.issued_at: more than 24 hours in the future"])
        expiry = env(text=TEXT, expires=FAR_FUTURE)
        self.assertEqual(self.ingest(expiry)[1]["details"], ["warning.expires_at: more than ten years in the future"])
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 0)     # nichts davon gespeichert

    def test_plausible_timestamps_are_accepted_as_before(self):
        late = env(text=TEXT, minutes_ago=3 * 24 * 60)                      # nach einem Ausfall nachgeliefert
        ahead = env(text=TEXT, minutes_ago=-90, iid=6)                      # Uhr des Gateways geht vor
        valid_for_days = env(text=TEXT, expires=ts(-5 * 24 * 60), iid=7)
        for envelope in (late, ahead, valid_for_days):
            self.assertEqual(self.ingest(envelope)[0], 201)
        self.assertIsNone(timestamp_problem({"observed_at": None, "note_at": 5, "area": [{"x_at": None}]}))

    def test_a_gateway_without_a_set_clock_is_accepted_and_waits_for_review(self):
        """Uhr steht auf 1970 und ist als unsicher gemeldet: Die Warnung geht nicht verloren, sie wartet."""
        self.hub.config.mode = "automatic"
        unsynced = env(text=TEXT, time_quality="uncertain")
        unsynced["observed_at"] = "1970-01-01T00:03:20Z"
        self.assertEqual(self.ingest(unsynced)[0], 201)
        self.hub.tick()
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("time_uncertain", self.reasons(candidate))
        self.assertEqual(self.sent, [])
        # Dieselbe Zeit, aber als verlässlich gemeldet: abgewiesen
        claimed = env(text=TEXT, iid=6)
        claimed["observed_at"] = "1970-01-01T00:03:20Z"
        self.assertEqual(self.ingest(claimed)[1]["details"], ["observed_at: before the year 2000"])
        # Vor 1970 und weit in der Zukunft bleibt es auch mit unsicherer Uhr bei der Abweisung
        for value, expected in (("0001-01-01T00:00:00Z", "before the year 1970"),
                                (FAR_FUTURE, "more than 24 hours in the future")):
            bad = env(text=TEXT, time_quality="uncertain", iid=7)
            bad["observed_at"] = value
            self.assertEqual(self.ingest(bad)[1]["details"], [f"observed_at: {expected}"])
        # Der Empfängerstatus eines solchen Gateways kommt an; sein Alter misst der Bot selbst
        raw = json.dumps(status_report(observed_at="1970-01-01T00:03:20Z")).encode("utf-8")
        self.assertEqual(self.hub.ingest.receiver_status(self.tokens["gw-a"], raw)[0], 200)

    def test_receiver_status_with_implausible_timestamps_is_rejected(self):
        token = self.tokens["gw-a"]
        for field in ("observed_at", "last_valid_fib_at", "last_asa_signal_at"):
            raw = json.dumps(status_report(**{field: FAR_FUTURE})).encode("utf-8")
            status, body, _ = self.hub.ingest.receiver_status(token, raw)
            self.assertEqual((status, body["details"]), (422, [f"{field}: more than 24 hours in the future"]))
        self.assertIsNone(self.hub.store.one("SELECT * FROM gateway_status"))
        ok = json.dumps(status_report(last_valid_fib_at=ts(1), snr_db=12.5)).encode("utf-8")
        self.assertEqual(self.hub.ingest.receiver_status(token, ok)[0], 200)

    def test_nan_and_infinity_are_not_json(self):
        token = self.tokens["gw-a"]
        envelope = copy.deepcopy(env(text=TEXT))                           # env() teilt sich die Zellen der Tests
        envelope["warning"]["area"]["geometry"]["coordinates"][0][0][0] = [8.5, float("nan")]
        raw = json.dumps(envelope).encode("utf-8")
        self.assertIn(b"NaN", raw)
        status, body, _ = self.hub.ingest.ingest(token, raw)
        self.assertEqual((status, body["error"]), (400, "body is not a UTF-8 JSON object"))
        for value in (float("nan"), float("inf"), float("-inf")):
            raw = json.dumps(status_report(snr_db=value)).encode("utf-8")
            self.assertEqual(self.hub.ingest.receiver_status(token, raw)[0], 400, value)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 0)


class StoredBadDataTests(HubCase):
    """Daten, die vor der Korrektur angenommen wurden oder aus anderem Grund nicht darstellbar sind."""

    MODE = "manual"

    def render(self, args=None, can_admin=True):
        return admin.render(self.hub, args or {}, csrf="x", url="/warnungen", can_write=True, can_admin=can_admin)

    def store_status(self, **kw):
        self.hub.store.execute(
            "INSERT INTO gateway_status (gateway_id, received_at, payload) VALUES ('gw-a', ?, ?)",
            (now_iso(), json.dumps(status_report(**kw))))

    def assert_switches(self, html):
        self.assertIn('name="action" value="block"', html)                 # Kill-Switch
        self.assertIn('name="action" value="set_mode"', html)
        for action in ("rotate_token", "disable_gateway", "remove_gateway"):
            self.assertEqual(html.count(f'name="action" value="{action}"'), 2, action)   # gw-a und gw-b
        self.assertIn('name="action" value="add_gateway"', html)

    def test_far_future_values_in_the_store_do_not_break_pages_or_commands(self):
        self.store_status(last_valid_fib_at=FAR_FUTURE, last_asa_signal_at=FAR_FUTURE)
        self.hub.store.execute("UPDATE gateways SET last_function_test_at = ? WHERE gateway_id = 'gw-a'",
                               (FAR_FUTURE,))
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.hub.store.execute("UPDATE source_warnings SET last_observed_at = ?, first_observed_at = ?",
                               (FAR_FUTURE, FAR_FUTURE))
        short_id = self.incident(envelope)["short_id"]
        for args in ({}, {"view": "channels"}, {"view": "list"}, {"view": "queue"}, {"view": "logs"}, {"id": short_id}):
            self.assertNotIn("nicht darstellbar", self.render(args), args)
        self.assert_switches(self.render())
        self.assertIn("Letzter ASA-Funktionstest", commands.status_text(self.hub))
        self.assertIn(short_id, commands.handle(self.hub, short_id, False))

    def test_switches_stay_when_a_gateway_row_cannot_be_rendered(self):
        self.store_status()
        with mock.patch("modules.warnhub.admin._gateway_cells", side_effect=OSError(22, "Invalid argument")), \
                self.assertLogs("warnhub", level="ERROR") as logs:
            html = self.render()
        self.assertEqual(html.count("Abschnitt nicht darstellbar"), 2)      # je Gateway eine Zeile
        self.assertTrue(any("gw-a" in line for line in logs.output))
        self.assert_switches(html)

    def test_switches_stay_when_the_data_sections_fail(self):
        with mock.patch.object(self.hub, "gateway_views", side_effect=ValueError("kaputt")), \
                mock.patch.object(self.hub.dispatcher, "queue_info", side_effect=ValueError("kaputt")), \
                mock.patch.object(self.hub.store, "counters", side_effect=ValueError("kaputt")), \
                self.assertLogs("warnhub", level="ERROR"):
            html = self.render()
        self.assertIn("Abschnitt nicht darstellbar: Zustand", html)
        self.assertIn("Abschnitt nicht darstellbar: Zähler", html)
        self.assert_switches(html)
        self.assertNotIn("Traceback", html)
        # ohne die Berechtigung für Quellen und Sperre bleibt es bei der Anzeige
        with mock.patch.object(self.hub, "gateway_views", side_effect=ValueError("kaputt")), \
                self.assertLogs("warnhub", level="ERROR"):
            self.assertNotIn('name="action"', self.render(can_admin=False))

    def test_other_views_keep_the_navigation_when_they_fail(self):
        with mock.patch("modules.warnhub.admin._list", side_effect=ValueError("kaputt")), \
                self.assertLogs("warnhub", level="ERROR"):
            html = self.render({"view": "list"})
        self.assertIn("Abschnitt nicht darstellbar: Warnungen", html)
        self.assertIn("?view=overview", html)

    def test_map_with_unusable_coordinates_does_not_cost_the_detail_page(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.hub.store.execute("UPDATE source_warnings SET geometry = ?", (
            '{"type":"MultiPolygon","coordinates":[[[[8.5,NaN],[8.9,50.0],[8.9,50.3],[8.5,50.3],[8.5,NaN]]]]}',))
        with self.assertLogs("warnhub", level="ERROR"):
            html = self.render({"id": self.incident(envelope)["short_id"]})
        self.assertIn("Abschnitt nicht darstellbar: Karte", html)
        self.assertIn('name="action" value="approve"', html)                # Freigabe bleibt bedienbar


if __name__ == "__main__":
    unittest.main()
