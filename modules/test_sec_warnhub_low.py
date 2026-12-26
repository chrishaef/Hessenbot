#!/usr/bin/env python3
# Warnspeicher, Sicherheit: kleinere Befunde des Audits (L1 bis L4 und Hinweise).
#   L1  Sperre, Verwerfen und Rücknahme gelten bis zur Übergabe an den Funkzugang
#   L2  Sperren oder Löschen eines Gateways hält an, was es schon geliefert hat
#   L3  Steuer- und unsichtbare Zeichen kommen nicht in die Funknachricht
#   L4  Anfragen ohne gültigen Token: kein Einlesen des Inhalts, kein Schreibvorgang, kein wachsender Speicher
# Run: python -m unittest modules.test_sec_warnhub_low

from __future__ import annotations

import io
import json
import sys
import types
import unittest
from unittest import mock

from modules.test_warnhub import KASSEL, TEXT, HubCase, env, online
from modules.warnhub import message
from modules.warnhub.ingest import RateLimiter
from modules.warnhub.listener import INGEST_PATH, STATUS_PATH, UNREAD_DISCARD_BYTES, create_app


class ClaimTests(HubCase):
    """L1: Die Übernahme eines Kandidaten prüft Sperre und Freigabe im selben Schritt."""

    MODE = "manual"

    def approved(self, text=TEXT, **kw):
        envelope = env(text=text, **kw)
        self.post(envelope)
        self.hub.processor.process_pending()                                # verarbeiten, noch nicht senden
        candidate = self.candidates("source_warning_id = %d" % self.sw(envelope)["id"])[0]
        self.assertEqual(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]), [])
        return candidate["id"]

    def between_selection_and_handover(self, action):
        """Der Betreiber handelt, nachdem der Versand den Kandidaten ausgewählt hat."""
        real = self.hub.dispatcher._next
        seen = []

        def racy(cfg):
            row = real(cfg)
            if row is not None and row["id"] not in seen:
                seen.append(row["id"])
                action(row["id"])
            return row

        return mock.patch.object(self.hub.dispatcher, "_next", side_effect=racy)

    def state(self, candidate_id):
        return self.hub.store.one("SELECT state FROM dispatch_candidates WHERE id = ?", (candidate_id,))["state"]

    def test_cancel_just_before_the_handover_wins(self):
        candidate_id = self.approved()
        with self.between_selection_and_handover(lambda cid: self.assertTrue(self.hub.dispatcher.cancel(cid, "op"))):
            self.hub.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.state(candidate_id), "cancelled")              # nicht überschrieben
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM dispatch_attempts"), 0)

    def test_kill_switch_just_before_the_handover_wins(self):
        candidate_id = self.approved()
        with self.between_selection_and_handover(lambda cid: self.hub.dispatcher.set_blocked(True, "op")):
            self.hub.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.state(candidate_id), "approved")               # bleibt freigegeben liegen
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)

    def test_revoke_just_before_the_handover_wins(self):
        candidate_id = self.approved()
        with self.between_selection_and_handover(lambda cid: self.assertTrue(self.hub.dispatcher.revoke(cid, "op"))):
            self.hub.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.state(candidate_id), "held")

    def test_a_withdrawn_candidate_does_not_hold_up_the_next_one(self):
        first = self.approved()
        second = self.approved(cells=(KASSEL,), iid=9, text="Hochwasser an der Fulda. Uferbereiche meiden.")
        with self.between_selection_and_handover(
                lambda cid: self.hub.dispatcher.cancel(cid, "op") if cid == first else None):
            self.hub.tick()
        self.assertEqual([self.state(first), self.state(second)], ["cancelled", "accepted_by_transport"])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Fulda", self.sent[0][0])


class GatewayStopTests(HubCase):
    """L2: Sperren und Löschen wirken auch auf das, was schon eingegangen ist."""

    MODE = "automatic"

    def test_events_delivered_before_the_block_are_not_processed(self):
        for stop in (lambda: self.hub.ingest.set_gateway_enabled("gw-a", False, "op"),
                     lambda: self.hub.ingest.remove_gateway("gw-b", "op")):
            gateway = "gw-a" if not self.hub.store.scalar("SELECT COUNT(*) FROM events") else "gw-b"
            envelope = env(text=TEXT, gateway=gateway)
            self.post(envelope)                                             # angenommen, noch nicht verarbeitet
            stop()
            self.hub.tick()
            self.assertEqual(self.sent, [])
            self.assertIsNone(self.sw(envelope))
            row = self.hub.store.one("SELECT outcome, processed_at FROM events WHERE event_id = ?",
                                     (envelope["event_id"],))
            self.assertEqual(row["outcome"], "gateway_disabled")
            self.assertIsNotNone(row["processed_at"])                      # bleibt gespeichert, ist aber erledigt
        details = [json.loads(a["detail"]) for a in self.hub.store.all(
            "SELECT detail FROM audit WHERE action IN ('gateway_disabled', 'gateway_removed') ORDER BY id")]
        self.assertEqual(details, [{"candidates_held": 0, "events_stopped": 1}] * 2)

    def test_approved_messages_of_a_blocked_gateway_wait_again(self):
        self.hub.dispatcher.set_blocked(True, "op")                         # Meldung bleibt freigegeben liegen
        mine = env(text=TEXT)
        other = env(text="Hochwasser an der Fulda. Uferbereiche meiden.", gateway="gw-b", cells=(KASSEL,), iid=9)
        self.feed(mine, other)
        self.assertEqual([c["state"] for c in self.candidates()], ["approved", "approved"])
        self.hub.ingest.set_gateway_enabled("gw-a", False, "op")
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Fulda", self.sent[0][0])                             # das andere Gateway sendet weiter
        held = self.candidates("source_warning_id = %d" % self.sw(mine)["id"])[0]
        self.assertEqual((held["state"], held["approved_by"]), ("held", None))
        self.assertIn("gateway_disabled", self.reasons(held))
        # von Hand geht es weiter
        self.assertEqual(self.hub.dispatcher.approve(held["id"], "op", held["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent), 2)

    def test_processing_checks_the_gateway_itself(self):
        envelope = env(text=TEXT)
        self.post(envelope)
        self.hub.store.execute("UPDATE gateways SET enabled = 0 WHERE gateway_id = 'gw-a'")   # an _stop_pending vorbei
        self.hub.tick()
        self.assertEqual(self.hub.store.scalar("SELECT outcome FROM events"), "gateway_disabled")
        self.assertEqual(self.sent, [])
        # wieder entsperrt: neue Ereignisse laufen wie gewohnt, das alte bleibt liegen
        self.hub.ingest.set_gateway_enabled("gw-a", True, "op")
        self.feed(env(text=TEXT, iid=6))
        self.assertEqual(len(self.sent), 1)

    def test_running_warning_of_a_blocked_gateway_is_not_sent_into_a_newly_ticked_channel(self):
        self.feed(env(text=TEXT))
        self.assertEqual(len(self.sent), 1)
        self.hub.ingest.set_gateway_enabled("gw-a", False, "op")
        self.hub.dispatcher.save_routes({2: ["dab"], 4: ["dab"]}, [2, 4], "op")
        self.hub.dispatcher.reevaluate_open()
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        new = self.candidates("channel = 4")[0]
        self.assertEqual((new["state"], self.reasons(new)), ("held", ["gateway_disabled"]))

    def test_an_online_source_of_the_same_name_is_untouched(self):
        self.hub.dispatcher.save_routes({2: ["mowas"]}, [2], "op")
        self.hub.dispatcher.set_blocked(True, "op")
        self.hub.ingest.add_gateway("MoWaS")
        self.hub.processor.sync_online([online()])
        self.hub.ingest.remove_gateway("MoWaS", "op")
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].startswith("MoWaS "))


class TextHygieneTests(HubCase):
    """L3: Steuerzeichen, unsichtbare Zeichen und Zeichen zur Umkehr der Schreibrichtung."""

    MODE = "automatic"
    DIRTY = "Achtung\x07\x1b[2J\u202eGNUNRAW\x00 Ende. Bitte\u200b war\u00adten\ufeff.\x9b"

    def test_normalize_text_drops_hidden_characters_and_keeps_the_wording(self):
        self.assertEqual(message.normalize_text(self.DIRTY), "Achtung[2JGNUNRAW Ende. Bitte warten.")
        self.assertEqual(message.normalize_text("  Zeile eins\r\n\tZeile\u00a0zwei \u2028 drei "),
                         "Zeile eins Zeile zwei drei")
        plain = "Großbrand in Frankfurt-Höchst – „Fenster schließen“ … 100 % sicher? Ja! ČŠŽ €"
        self.assertEqual(message.normalize_text(plain), plain)
        self.assertEqual(message.normalize_text(None), "")
        self.assertEqual(message.normalize_text("\x00\u200b"), "")

    def test_radio_text_carries_no_hidden_characters(self):
        self.feed(env(text=self.DIRTY))
        self.assertEqual(len(self.sent), 1)
        text = self.sent[0][0]
        self.assertFalse(message.has_hidden_characters(text), ascii(text))
        self.assertTrue(text.endswith("Achtung[2JGNUNRAW Ende. Bitte warten."))
        self.assertEqual(self.candidates()[0]["text"], text)

    def test_manual_edit_with_hidden_characters_is_rejected(self):
        self.hub.config.mode = "manual"
        envelope = env(text=TEXT)
        self.feed(envelope)
        candidate = self.candidates()[0]
        short_id = self.incident(envelope)["short_id"]
        for hidden in ("\u202e", "\x07", "\u200b", "\x00", "\x9b"):
            problems = self.hub.dispatcher.edit(candidate["id"], f"DAB/ASA {short_id}: Kurz{hidden}fassung.", "op")
            self.assertEqual(problems, ["Text enthält Steuerzeichen oder unsichtbare Zeichen"], ascii(hidden))
        self.assertEqual(len(self.candidates()), 1)
        # Zeilenumbrüche aus dem Eingabefeld sind Leerraum und kein Grund zur Ablehnung
        self.assertEqual(self.hub.dispatcher.edit(candidate["id"], f"DAB/ASA {short_id}:\r\nKurzfassung.", "op"), [])
        self.assertEqual(self.candidates("origin = 'manual_edit'")[0]["text"], f"DAB/ASA {short_id}: Kurzfassung.")


class UnauthenticatedTests(HubCase):
    """L4: Erst Token und Limit, dann der Inhalt."""

    def setUp(self):
        super().setUp()
        self.client = create_app(self.hub.ingest, self.hub.active_page).test_client()
        self.auth = {"Authorization": f"Bearer {self.tokens['gw-a']}"}

    def send(self, size, headers=None, path=INGEST_PATH, data=None):
        """Anfrage senden. Gibt (Status, vom Inhalt gelesene Byte) zurück."""
        body = io.BytesIO(data if data is not None else b"x" * size)
        response = self.client.post(path, input_stream=body, content_length=len(body.getvalue()),
                                    headers=headers or {})
        return response.status_code, body.tell()

    def test_body_is_not_read_without_a_valid_token(self):
        big = 200000
        for headers in ({}, {"Authorization": "Bearer falsch"}, {"Authorization": "Basic abc"}):
            status, read = self.send(big, headers)
            self.assertEqual(status, 401)
            self.assertLessEqual(read, UNREAD_DISCARD_BYTES)                # nur ein kleiner Rest wird verworfen
        status, read = self.send(big, {"Authorization": "Bearer falsch"}, path=STATUS_PATH)
        self.assertEqual((status, read <= UNREAD_DISCARD_BYTES), (401, True))
        # ein kleiner Inhalt wird ganz verworfen, damit die Antwort sauber ankommt
        self.assertEqual(self.send(900), (401, 900))
        # mit gültigem Token wird gelesen wie bisher
        raw = json.dumps(env(text=TEXT)).encode("utf-8")
        self.assertEqual(self.send(0, self.auth, data=raw), (201, len(raw)))
        self.assertEqual(self.send(big, self.auth)[0], 400)

    def test_rate_limited_requests_are_answered_without_reading(self):
        for _ in range(self.hub.config.unauth_limit_per_min):
            self.assertEqual(self.send(10)[0], 401)
        status, read = self.send(200000)
        self.assertEqual(status, 429)
        self.assertLessEqual(read, UNREAD_DISCARD_BYTES)
        self.hub.config.rate_limit_per_min = 1
        raw = json.dumps(env(text=TEXT)).encode("utf-8")
        self.assertEqual(self.send(0, self.auth, data=raw)[0], 201)
        with mock.patch.object(self.hub.ingest, "_parse") as parse:
            self.assertEqual(self.send(0, self.auth, data=raw)[0], 429)
        parse.assert_not_called()

    def test_unauthorised_requests_do_not_write_to_the_store(self):
        with mock.patch.object(self.hub.store, "execute", wraps=self.hub.store.execute) as execute:
            for _ in range(5):
                self.assertEqual(self.hub.ingest.ingest("falsch", b"{}", "198.51.100.7")[0], 401)
            self.assertEqual(self.hub.ingest.receiver_status(None, b"{}", "198.51.100.7")[0], 401)
        execute.assert_not_called()
        self.assertNotIn("ingest_unauthorized", self.hub.store.counters())
        self.hub.tick()                                                     # gesammelt geschrieben
        self.assertEqual(self.hub.store.counters()["ingest_unauthorized"], 6)

    def test_rate_limiter_forgets_keys_that_never_come_back(self):
        limiter = RateLimiter()
        for number in range(50000):
            limiter.check(f"unauth:10.{number >> 16}.{(number >> 8) & 255}.{number & 255}", 60, now=0.0)
        self.assertEqual(len(limiter._hits), 50000)
        limiter.check("unauth:später", 60, now=10000.0)
        self.assertEqual(list(limiter._hits), ["unauth:später"])
        # das Fenster selbst gilt unverändert
        limiter = RateLimiter()
        self.assertIsNone(limiter.check("k", 1, now=0.0))
        self.assertIsNotNone(limiter.check("k", 1, now=59.0))
        self.assertIsNone(limiter.check("andere", 1, now=59.5))
        self.assertIsNotNone(limiter.check("k", 1, now=59.9))
        self.assertIsNone(limiter.check("k", 1, now=60.5))


class ClusterGateTests(unittest.TestCase):
    """Hinweis: Ist der Cluster eingeschaltet, aber nicht ladbar, sendet diese Instanz nicht."""

    def gate(self, enabled, module):
        from modules import warn_bridge
        import modules.settings as st

        with mock.patch.object(st, "cluster_enabled", enabled, create=True), \
                mock.patch.dict(sys.modules, {"modules.cluster": module}):
            return warn_bridge._cluster_gate()

    def test_without_cluster_there_is_no_condition(self):
        self.assertIsNone(self.gate(False, None))

    def test_unloadable_cluster_module_fails_closed(self):
        from modules.log import logger

        with mock.patch.object(logger, "error") as error:
            gate = self.gate(True, None)                                    # None: Import schlägt fehl
        self.assertIs(gate(), False)
        self.assertEqual(error.call_count, 1)
        self.assertIn("sendet nicht", error.call_args[0][0])
        with mock.patch.object(logger, "error") as error:
            gate = self.gate(True, types.ModuleType("modules.cluster"))     # Modul da, Funktion fehlt
        self.assertIs(gate(), False)
        self.assertEqual(error.call_count, 1)

    def test_loadable_cluster_module_decides(self):
        module = types.ModuleType("modules.cluster")
        module.is_acting_node = lambda: True
        self.assertIs(self.gate(True, module), module.is_acting_node)


if __name__ == "__main__":
    unittest.main()
