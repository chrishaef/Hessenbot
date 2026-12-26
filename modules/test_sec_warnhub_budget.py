#!/usr/bin/env python3
# Warnspeicher, Sicherheit: Kontingente je Gateway (Audit M26).
# Ein einzelnes Gateway kann weder die Sendeschlange noch den Datenträger noch den Vorrat an Kennungen füllen.
# Run: python -m unittest modules.test_sec_warnhub_budget

from __future__ import annotations

import configparser
import json
import unittest

from modules.test_warnhub import KASSEL, TEXT, HubCase, env, online
from modules.warnhub import commands, db
from modules.warnhub.core import _ID_DIGITS, _ID_LETTERS, SHORT_ID_PATTERN
from modules.warnhub.util import now_iso


def distinct(number, **kw):
    """Meldung mit eigenem Wortlaut und eigenem Vorfall (keine Dublette einer anderen)."""
    text = f"Lage {number}: alpha{number} beta{number} gamma{number} delta{number} epsilon{number} zeta{number}."
    return env(text=text, iid=None, ensemble=None, **kw)


class GatewayAutoBudgetTests(HubCase):
    MODE = "automatic"

    def setUp(self):
        super().setUp()
        self.hub.dispatcher.save_routes({2: ["dab", "katwarn", "mowas"]}, [2], "op")

    def by_gateway(self, gateway, state):
        return self.hub.store.all(
            "SELECT c.* FROM dispatch_candidates c JOIN source_warnings s ON s.id = c.source_warning_id"
            " WHERE s.gateway_id = ? AND c.state = ? ORDER BY c.id", (gateway, state))

    def test_default_is_ten_per_gateway_and_hour(self):
        self.assertEqual(self.hub.config.gateway_auto_per_hour, 10)

    def test_beyond_the_hourly_budget_messages_wait_for_approval_and_are_not_lost(self):
        for number in range(13):
            self.post(distinct(number))
        self.hub.processor.process_pending()
        approved, held = self.by_gateway("gw-a", "approved"), self.by_gateway("gw-a", "held")
        self.assertEqual((len(approved), len(held)), (10, 3))
        for candidate in held:
            self.assertEqual(self.reasons(candidate), ["gateway_budget"])
        self.hub.tick()
        self.assertEqual(len(self.sent), 10)
        # von Hand geht es weiter
        waiting = held[0]
        self.assertEqual(self.hub.dispatcher.approve(waiting["id"], "op", waiting["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent), 11)
        self.assertEqual(self.sent[-1][0], waiting["text"])
        # eine Freigabe von Hand zählt nicht aufs Kontingent, die automatischen bleiben gezählt
        self.assertEqual(self.hub.dispatcher.auto_approved_last_hour("gw-a"), 10)

    def test_budget_is_per_gateway_and_leaves_other_sources_alone(self):
        self.hub.config.gateway_auto_per_hour = 2
        for number in range(4):
            self.post(distinct(number))
        self.post(distinct(50, gateway="gw-b", cells=(KASSEL,)))
        self.hub.processor.process_pending()
        self.hub.processor.sync_online([
            online(id="kat.1", provider="Katwarn", title="Bombenfund in Offenbach, Evakuierung", ars=["06413"]),
            online(id="mow.1", provider="MoWaS", title="Gefahrstoffaustritt in Wiesbaden", ars=["06414"],
                   description="Bitte Lüftungen abschalten."),
        ])
        self.assertEqual(len(self.by_gateway("gw-a", "approved")), 2)
        self.assertEqual(len(self.by_gateway("gw-a", "held")), 2)
        self.assertEqual(len(self.by_gateway("gw-b", "approved")), 1)
        self.assertEqual(len(self.by_gateway("Katwarn", "approved")), 1)
        self.assertEqual(len(self.by_gateway("MoWaS", "approved")), 1)
        # Reihenfolge bleibt: DAB+ und MoWaS, dann Katwarn — aber hinter höchstens zwei Meldungen je Gateway
        self.hub.tick()
        self.assertEqual([text.split(" ")[0] for text, _ in self.sent], ["DAB/ASA"] * 3 + ["MoWaS", "Katwarn"])

    def test_the_budget_frees_up_after_an_hour(self):
        self.hub.config.gateway_auto_per_hour = 1
        self.feed(distinct(1))
        self.feed(distinct(2))
        self.assertEqual(len(self.by_gateway("gw-a", "held")), 1)
        self.hub.store.execute("UPDATE dispatch_candidates SET approved_at = '2020-01-01T00:00:00Z'"
                               " WHERE approved_by = 'policy:auto'")
        self.feed(distinct(3))
        self.assertEqual(len(self.sent), 2)

    def test_zero_switches_the_budget_off(self):
        self.hub.config.gateway_auto_per_hour = 0
        for number in range(14):
            self.post(distinct(number))
        self.hub.tick()
        self.assertEqual(len(self.sent), 14)

    def test_setting_is_read_from_the_configuration(self):
        from modules.settings import read_warning_settings

        parser = configparser.ConfigParser(interpolation=None)
        self.assertEqual(read_warning_settings(parser)["warn_gateway_auto_per_hour"], 10)
        self.assertEqual(read_warning_settings(parser)["warn_max_bytes_per_day"], 50 * 1024 * 1024)
        parser.read_string("[warnings]\ngatewayAutoPerHour = 3\n[warnIngest]\nmaxBytesPerDay = 1000000\n")
        values = read_warning_settings(parser)
        self.assertEqual((values["warn_gateway_auto_per_hour"], values["warn_max_bytes_per_day"]), (3, 1000000))


class StorageBudgetTests(HubCase):
    CONFIG = {"max_bytes_per_day": 6000}

    def raw(self, envelope):
        return json.dumps(envelope, ensure_ascii=False).encode("utf-8")

    def test_daily_byte_budget_per_gateway(self):
        token = self.tokens["gw-a"]
        statuses = [self.hub.ingest.ingest(token, self.raw(env(text=TEXT)))[0] for _ in range(8)]
        accepted = statuses.count(201)
        self.assertGreaterEqual(accepted, 2)
        self.assertEqual(statuses, [201] * accepted + [429] * (8 - accepted))
        self.assertGreaterEqual(self.hub.ingest.stored_bytes_today("gw-a"), 6000)
        status, body, headers = self.hub.ingest.ingest(token, self.raw(env(text=TEXT)))
        self.assertEqual((status, body["limit"]), (429, 6000))
        self.assertTrue(60 <= int(headers["Retry-After"]) <= 3600)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), accepted)     # nichts weiter gespeichert
        # ein anderes Gateway ist nicht betroffen, der Empfängerstatus des gesperrten auch nicht
        self.post(env(text=TEXT, gateway="gw-b"))
        self.assertEqual(self.hub.ingest.health(token)[0], 200)
        # am nächsten Tag (UTC) ist das Kontingent wieder frei
        self.hub.store.set_meta("ingest_bytes:gw-a", "2020-01-01:999999999")
        self.assertEqual(self.hub.ingest.stored_bytes_today("gw-a"), 0)
        self.post(env(text=TEXT))
        # die Ablehnungen sind gezählt, ohne dass jede einen Schreibvorgang gekostet hat
        self.hub.ingest.flush_counts()
        self.assertEqual(self.hub.store.counters()["ingest_over_budget"], 8 - accepted + 1)

    def test_zero_means_no_budget(self):
        self.hub.config.max_bytes_per_day = 0
        for _ in range(8):
            self.post(env(text=TEXT))

    def test_conflict_payloads_are_stored_truncated_and_count_towards_the_budget(self):
        self.hub.config.max_bytes_per_day = 10 ** 9
        first = env(text=TEXT)
        self.post(first)
        used = self.hub.ingest.stored_bytes_today("gw-a")
        self.assertEqual(used, len(self.hub.store.one("SELECT payload FROM events")["payload"].encode("utf-8")))
        other = dict(first, warning=dict(first["warning"], original_text="Ä" * 60000))
        other["evidence"] = dict(first["evidence"], original_text_sha256=None)
        self.post(other, expect=409)
        row = self.hub.store.one("SELECT * FROM conflicts")
        self.assertLessEqual(len(row["payload"].encode("utf-8")), db.CONFLICT_PAYLOAD_BYTES)
        self.assertTrue(row["payload"].startswith("{"))
        self.assertEqual(row["event_id"], first["event_id"])
        grown = self.hub.ingest.stored_bytes_today("gw-a") - used
        self.assertTrue(db.CONFLICT_ROW_BYTES < grown <= db.CONFLICT_ROW_BYTES + db.CONFLICT_PAYLOAD_BYTES)
        # auch Konflikte ohne Inhalt zählen
        self.post(env(text=TEXT, gateway="gw-b"), expect=201)
        status, _, _ = self.hub.ingest.ingest(self.tokens["gw-a"], self.raw(env(text=TEXT, gateway="gw-b")))
        self.assertEqual(status, 403)
        self.assertEqual(self.hub.ingest.stored_bytes_today("gw-a") - used - grown, db.CONFLICT_ROW_BYTES)


class ShortIdTests(HubCase):
    def test_ids_grow_in_the_same_style_when_four_characters_run_out(self):
        now = now_iso()
        with self.hub.store.tx():
            number = 0
            for a in _ID_LETTERS:
                for b in _ID_DIGITS:
                    for c in _ID_LETTERS:
                        for d in _ID_DIGITS:
                            number += 1
                            self.hub.store.execute(
                                "INSERT INTO incidents (id, short_id, created_at, updated_at, status)"
                                " VALUES (?, ?, ?, ?, 'active')", (f"voll-{number}", a + b + c + d, now, now))
        self.assertEqual(number, 33856)
        envelope = env(text=TEXT)
        self.feed(envelope)
        short_id = self.incident(envelope)["short_id"]
        self.assertEqual(len(short_id), 6)
        self.assertTrue(SHORT_ID_PATTERN.match(short_id))
        self.assertEqual(commands.parse(short_id.lower()), ("short", short_id, 1))
        self.assertEqual(commands.parse(f"details {short_id} 2"), ("details", short_id, 2))
        self.assertTrue(commands.handle(self.hub, short_id, False).startswith(f"DAB/ASA {short_id}: aktiv"))
        candidate = self.candidates()[0]
        self.assertTrue(candidate["text"].startswith(f"DAB/ASA {short_id}: "))

    def test_pattern_accepts_only_the_letter_digit_style(self):
        for good in ("W7F2", "W7F2K3", "W7F2K3M4"):
            self.assertTrue(SHORT_ID_PATTERN.match(good), good)
        for bad in ("W7F", "W7F2K", "W7F2K3M4P5", "X1A2B3C", "JO40AA", "JN49", "A1B2", "W7I2", "50.1"):
            self.assertIsNone(SHORT_ID_PATTERN.match(bad), bad)
        self.assertIsNone(commands.parse("JO40AA"))                        # Locator bleibt eine Standortabfrage


if __name__ == "__main__":
    unittest.main()
