#!/usr/bin/env python3
# Warnspeicher: AUX-Kurztexte aus mehreren Funknachrichten (processor.parts).
# Die Kennungen M01 … M14 verweisen auf die Abnahmefälle der Anpassungsdefinition
# "Hessenbot: Kurztexte aus mehreren Funknachrichten" (M02 ist ein Lauf des Prüfwerkzeugs
# des Gateways gegen den Ingest und steht in docs/dab-warnungen.md). Der Funkzugang ist
# überall simuliert (HubCase._send).
# Run: python -m unittest modules.test_warnhub_multipart

from __future__ import annotations

import configparser
import copy
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from modules.test_warnhub import HESSEN, HubCase, enriched, env, ts
from modules.warnhub import admin as warn_admin
from modules.warnhub import commands, db, message
from modules.warnhub.config import HubConfig, from_settings, split_aux_methods
from modules.warnhub.contracts import DEFAULT_DIR
from modules.warnhub.hub import WarnHub
from modules.warnhub.util import sha256_hex, utf8_len

EXAMPLES = Path(DEFAULT_DIR) / "examples"
METHOD = "mh-warning-shortener/block_table@0.1.0"

# Eine Warnung, die nicht in eine Funknachricht passt, und ihr Kurztext aus zwei Nachrichten
ORIGINAL = ("Großbrand in Frankfurt-Höchst. In einem Betrieb an der Leunastraße brennt eine Lagerhalle. "
            "Es kommt zu starker Rauchentwicklung in Richtung Innenstadt. Schließen Sie Fenster und Türen und "
            "schalten Sie Lüftungen und Klimaanlagen ab. Meiden Sie das betroffene Gebiet. Informieren Sie sich "
            "in den Medien, zum Beispiel im Lokalradio.")
PARTS = ["Großbrand in Frankfurt-Höchst: Fenster/Türen zu, Lüftung/Klima aus; Gebiet meiden; Lokalradio hören. "
         "In einem Betrieb an der Leunastraße brennt eine Lagerhalle.",
         "Es kommt zu starker Rauchentwicklung in Richtung Innenstadt."]
OTHER = ("Großbrand in Frankfurt-Höchst ausgeweitet. Das Feuer hat auf ein Tanklager an der Leunastraße "
         "übergegriffen. Verlassen Sie den Stadtteil Höchst in Richtung Norden. Schließen Sie Fenster und Türen "
         "und schalten Sie Lüftungen und Klimaanlagen ab. Nutzen Sie nicht die Bahnunterführung am Bahnhof Höchst.")


def example(name: str, kind: str) -> dict:
    """Ein Beispiel aus contracts/examples (unverändert, mode = replay)."""
    return json.loads((EXAMPLES / f"{name}.{kind}.json").read_text(encoding="utf-8"))


def live_pair(name: str, gateway: str = "gw-a"):
    """Die Inhalte eines Vertragsbeispiels als Live-Ereignisse: gleiche Texte, Gebiet in Hessen, Zeit jetzt."""
    original, result = example(name, "original"), example(name, "enriched")
    alert = str(uuid.uuid4())
    area = {"description": None, "location_codes": [HESSEN[0]],
            "geometry": {"type": "MultiPolygon", "coordinates": [[HESSEN[1]]]}, "scope": "coded", "status": "known"}
    for envelope in (original, result):
        envelope.update(gateway_id=gateway, mode="live", observed_at=ts(), alert_id=alert, event_id=str(uuid.uuid4()))
        envelope["warning"]["area"] = copy.deepcopy(area)
    result["processor"]["job_id"] = str(uuid.uuid4())
    return original, result


def enriched_parts(original: dict, parts, *, needed=None, incomplete=False, omissions=(), model_id=None):
    """Ein Ergebnis aus mehreren Nachrichten nach Vertrag (processor.schema_version 1.1)."""
    out = enriched(original, parts[0], method="block_table", ruleset="0.1.0",
                   status="over_budget" if incomplete else "candidate", omissions=omissions, incomplete=incomplete)
    out["processor"].update(schema_version="1.1", processor_id="mh-warning-shortener", processor_version="0.1.0",
                            parts=list(parts), parts_needed=len(parts) if needed is None else needed,
                            model_id=model_id, applied_rules=["BBK-ISC-087", "R-SPLIT-INTO-PARTS"])
    return out


class MultipartCase(HubCase):
    MODE = "automatic"
    # duplicate_policy = send: Die Fälle hier spielen mehrere ähnliche Warnungen ein; mögliche Dubletten
    # sind nicht ihr Gegenstand und sollen keine Aussendung anhalten.
    CONFIG = {"multipart": True, "allowed_aux_methods": [METHOD], "part_delay_s": 0, "duplicate_policy": "send"}

    def setUp(self):
        super().setUp()
        # Kanal 2: DAB+, Kanal 7: DAB+-Testwarnungen; beide senden im Modus automatic ohne Freigabe
        self.hub.dispatcher.save_routes({2: ["dab"], 7: ["dab_test"]}, [2, 7], "op")

    def jobs(self, where="1 = 1"):
        return self.candidates(f"origin = 'enrichment' AND {where}")

    def attempts(self):
        return self.hub.store.all("SELECT * FROM dispatch_attempts ORDER BY id")

    def enrichment(self, envelope):
        return self.hub.store.one("SELECT * FROM enrichments WHERE event_id = ?", (envelope["event_id"],))

    def page(self, short_id, **kw):
        args = {"id": short_id} if short_id else {}
        return warn_admin.render(self.hub, args, csrf="t", url="/warnungen", can_write=True, can_admin=True, **kw)

    def start(self):
        """Zweiteiliges Ergebnis einspielen und nach der ersten Nachricht anhalten."""
        self.hub.config.part_delay_s = 3600
        original = env(text=ORIGINAL)
        result = enriched_parts(original, PARTS)
        self.feed(original, result)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.jobs()[0]["state"], "sending")
        return original, result

    def resume(self):
        self.hub.config.part_delay_s = 0
        self.hub.tick()


# --------------------------------------------------------------------------- Abnahmefälle


class AcceptanceTests(MultipartCase):
    def test_m01_two_parts_example_is_accepted_stored_and_never_sent(self):
        """M01 (A1): beide Beispielpaare werden mit 201 angenommen und gespeichert; Wiedergabe geht nie auf Funk."""
        token = self.hub.ingest.add_gateway("mh-dab-01")
        for name in ("two-parts", "incomplete"):
            for kind in ("original", "enriched"):
                raw = (EXAMPLES / f"{name}.{kind}.json").read_bytes()
                status, ack, _ = self.hub.ingest.ingest(token, raw)
                self.assertEqual((status, ack["stored"], ack["duplicate"]), (201, True, False), (name, kind))
        self.hub.tick()
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events WHERE processed_at IS NULL"), 0)
        result = example("two-parts", "enriched")
        row = self.enrichment(result)
        self.assertEqual(json.loads(row["parts"]), result["processor"]["parts"])    # unverändert gespeichert
        self.assertEqual((row["parts_needed"], row["input_sha256"], row["job_id"], row["model_id"]),
                         (2, result["processor"]["input_sha256"], result["processor"]["job_id"], None))
        self.assertEqual(self.enrichment(example("incomplete", "enriched"))["parts_needed"], 4)
        # Wiedergabe: jeder Kandidat ist nur zum Vergleich da, auch im Modus automatic
        self.assertEqual({c["state"] for c in self.candidates()}, {"shadow"})
        self.assertEqual(self.sent, [])
        self.assertEqual(self.attempts(), [])

    def test_m03_multipart_off_sends_nothing_not_even_the_summary(self):
        """M03 (A2, A3): Mehrteil-Versand aus → Archiv und ACP, keine Aussendung, auch nicht von summary allein."""
        self.hub.config.multipart = False
        original = env(text=ORIGINAL)
        result = enriched_parts(original, PARTS)
        self.feed(original, result)
        self.hub.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.jobs(), [])                                 # kein sendbarer Kandidat
        row = self.enrichment(result)
        self.assertEqual((row["state"], json.loads(row["reasons"])), ("unused", ["multipart_disabled"]))
        self.assertEqual(json.loads(row["parts"]), PARTS)
        html = self.page(self.incident(original)["short_id"])
        for part in PARTS:
            self.assertIn(warn_admin._e(part), html)                      # im ACP sichtbar
        self.assertIn("Mehrteil-Versand ist ausgeschaltet", html)
        self.assertNotIn("1/2:", html)

    def test_m04_two_parts_go_out_in_order_with_one_id_and_a_counter(self):
        """M04 (A8, A10, A11, A22): zwei Nachrichten in Reihenfolge, gleiche Kurz-ID, Zähler 1/2 und 2/2, im Limit."""
        original = env(text=ORIGINAL)
        result = enriched_parts(original, PARTS)
        self.feed(original, result)
        short_id = self.incident(original)["short_id"]
        self.assertEqual(self.sent, [(f"DAB {short_id} 1/2: {PARTS[0]}", 2), (f"DAB {short_id} 2/2: {PARTS[1]}", 2)])
        for text, _channel in self.sent:
            self.assertLessEqual(utf8_len(text), self.hub.config.max_bytes)
        # ein Kandidat je Kanal hält den ganzen Auftrag
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_total"], job["parts_sent"], job["approved_by"]),
                         ("accepted_by_transport", 2, 2, "policy:auto"))
        self.assertEqual(json.loads(job["parts"]), [text for text, _ in self.sent])
        # die gekürzte Fassung des Originals geht daneben nicht raus
        self.assertEqual([c["state"] for c in self.candidates("origin = 'builder'")], ["superseded"])
        # jede Nachricht ist für sich festgehalten
        rows = self.attempts()
        self.assertEqual([(a["part"], a["parts_total"], a["result"]) for a in rows],
                         [(1, 2, "accepted"), (2, 2, "accepted")])
        for row, (text, channel) in zip(rows, self.sent):
            self.assertEqual((row["text"], row["text_sha256"], row["bytes"], row["channel"]),
                             (text, sha256_hex(text), utf8_len(text), channel))
            self.assertEqual((row["alert_id"], row["revision"], row["job_id"], row["input_sha256"]),
                             (original["alert_id"], 1, result["processor"]["job_id"], sha256_hex(ORIGINAL)))
            self.assertTrue(row["started_at"] and row["finished_at"])
            self.assertTrue(row["send_key"].endswith(f"|{sha256_hex(ORIGINAL)}|{row['part']}/2"))
        self.assertEqual(json.loads(rows[1]["packet_ids"]), [1002])
        self.hub.tick()
        self.assertEqual(len(self.sent), 2)                               # nichts wird wiederholt

    def test_m05_a_test_warning_carries_the_test_marker_in_every_message(self):
        """M05 (A9, A21): Testwarnung → Kennzeichen in beiden Nachrichten, nur im Kanal für Testwarnungen."""
        original = env(text="Übung: " + ORIGINAL, stage=7, test_status="test")
        result = enriched_parts(original, ["Übung: " + PARTS[0], PARTS[1]])
        self.feed(original, result)
        short_id = self.incident(original)["short_id"]
        self.assertEqual(self.sent, [(f"DAB {short_id} TEST 1/2: Übung: {PARTS[0]}", 7),
                                     (f"DAB {short_id} TEST 2/2: {PARTS[1]}", 7)])
        # das längste Präfix des Bezugsformats passt in die Reserve des Gateways von 20 Byte
        self.assertEqual(utf8_len(message.part_prefix("W7F2", "alert", "test", 4, 4, incomplete=True)), 20)
        self.assertEqual(message.part_prefix("W7F2", "alert", "test", 4, 4, incomplete=True), "DAB W7F2 TEST 4/4+: ")

    def test_m06_a_result_with_one_message_behaves_as_before(self):
        """M06: ein Ergebnis ohne parts (oder mit genau einem Eintrag) geht wie bisher raus – auch ohne Mehrteil-Versand."""
        self.hub.config.multipart = False
        for number, with_parts in enumerate((False, True)):
            original = env(text=ORIGINAL.replace("Höchst", f"Höchst {number}"), iid=5 + number)
            summary = f"Großbrand in Höchst {number}: Fenster und Türen schließen. Gebiet meiden."
            result = enriched(original, summary, method="block_table", ruleset="0.1.0")
            result["processor"]["processor_id"] = "mh-warning-shortener"
            if with_parts:
                result["processor"].update(schema_version="1.1", parts=[summary], parts_needed=1)
            self.feed(original, result)
            short_id = self.incident(original)["short_id"]
            self.assertEqual(self.enrichment(result)["state"], "valid")
            text, channel = self.sent[-1]
            self.assertEqual(len(self.sent), number + 1)
            self.assertEqual((text, channel),
                             (f"DAB/ASA {short_id}: Raum Frankfurt am Main/Offenbach: {summary}", 2))
            job = self.jobs()[-1]
            self.assertEqual((job["state"], job["parts"], job["parts_total"], job["text"]),
                             ("accepted_by_transport", None, 1, text))
            attempt = self.attempts()[-1]
            self.assertEqual((attempt["part"], attempt["parts_total"], attempt["text"]), (1, 1, text))
        # ein unvollständiges Ergebnis aus einer Nachricht bleibt wie bisher abgelehnt
        original = env(text=ORIGINAL.replace("Höchst", "Sindlingen"), iid=9)
        result = enriched(original, "Großbrand in Sindlingen.", method="block_table", ruleset="0.1.0", incomplete=True)
        result["processor"]["processor_id"] = "mh-warning-shortener"
        self.feed(original, result)
        self.assertEqual(self.enrichment(result)["state"], "rejected")
        self.assertEqual(len(self.sent), 2)

    def test_m07_incomplete_example_is_not_sent_and_the_acp_shows_what_is_missing(self):
        """M07 (A4, A17, A19): unvollständig → keine automatische Aussendung; ACP zeigt 2 von 4 und was fehlt."""
        token = self.hub.ingest.add_gateway("mh-dab-01")
        for kind in ("original", "enriched"):
            self.assertEqual(self.hub.ingest.ingest(token, (EXAMPLES / f"incomplete.{kind}.json").read_bytes())[0], 201)
        self.hub.tick()
        result = example("incomplete", "enriched")
        row = self.enrichment(result)
        self.assertEqual(row["state"], "incomplete")
        self.assertEqual(json.loads(row["reasons"]),
                         ["status_over_budget", "incomplete", "critical_omissions", "parts_needed"])
        self.assertEqual(self.sent, [])
        short_id = self.hub.store.scalar(
            "SELECT i.short_id FROM incidents i JOIN source_warnings s ON s.incident_id = i.id WHERE s.alert_id = ?",
            (result["alert_id"],))
        html = self.page(short_id)
        self.assertIn("Unvollständig: 2 von 4 Nachrichten.", html)
        for omission in result["processor"]["critical_omissions"]:
            self.assertIn(warn_admin._e(omission), html)
        self.assertIn("Die Feuerwehr ist mit einem Großaufgebot im Einsatz", html)   # die fehlende Stelle im Wortlaut
        self.assertIn("R-SPLIT-INTO-PARTS", html)                                    # verwendete Regeln
        self.assertIn(warn_admin._e(result["processor"]["diagnostics"]["notes"][0]), html)   # Weggelassenes
        # dieselben Inhalte als Live-Ereignisse: der Auftrag wartet auf Entscheidung, nichts geht von selbst raus
        original, result = live_pair("incomplete")
        self.feed(original, result)
        job = self.jobs("state != 'shadow'")[-1]
        self.assertEqual((job["state"], job["complete"], job["parts_total"]), ("held", 0, 2))
        self.assertEqual(self.reasons(job), ["incomplete"])
        self.assertEqual(self.sent, [])
        self.hub.tick()
        self.assertEqual(self.sent, [])

    def test_m08_incomplete_results_go_out_marked_when_the_operator_allows_it(self):
        """M08 (A18): „Unvollständige senden“ an → beide Nachrichten tragen das Kennzeichen; Original abrufbar."""
        self.hub.config.send_incomplete = True
        original, result = live_pair("incomplete")
        self.feed(original, result)
        short_id = self.incident(original)["short_id"]
        parts = result["processor"]["parts"]
        self.assertEqual(self.sent, [(f"DAB {short_id} TEST 1/2+: {parts[0]}", 7),
                                     (f"DAB {short_id} TEST 2/2+: {parts[1]}", 7)])
        for text, _channel in self.sent:
            self.assertLessEqual(utf8_len(text), self.hub.config.max_bytes)
        job, = self.jobs()
        self.assertEqual((job["state"], job["complete"], job["approved_by"]), ("accepted_by_transport", 0, "policy:auto"))
        # der volle Originaltext ist über die Kurz-ID beim Bot abrufbar
        self.assertIn(short_id, commands.handle(self.hub, short_id, is_dm=True))
        pages = []
        for number in range(1, 20):
            reply = commands.handle(self.hub, f"details {short_id} {number}", is_dm=True)
            pages.append(reply.split("): ", 1)[1].split(" · weiter:")[0])
            if "weiter:" not in reply:
                break
        self.assertEqual(" ".join(pages), message.normalize_text(original["warning"]["original_text"]))

    def test_m09_a_part_that_does_not_fit_with_the_prefix_stops_the_whole_result(self):
        """M09 (A5, A7): eine Nachricht passt mit Präfix nicht ins Limit → ganzes Ergebnis nicht gesendet, Grund im ACP."""
        original = env(text=ORIGINAL)
        long_part = PARTS[0] + " Mehr dazu im Lokalradio."                # allein im Limit, mit „DAB W7F2 1/2: “ darüber
        self.assertLessEqual(utf8_len(long_part), 200)
        self.assertGreater(utf8_len(long_part) + utf8_len("DAB W7F2 1/2: "), 200)
        result = enriched_parts(original, [long_part, PARTS[1]])
        self.feed(original, result)
        row = self.enrichment(result)
        self.assertEqual((row["state"], json.loads(row["reasons"])), ("rejected", ["part_over_budget"]))
        self.assertEqual(self.jobs(), [])
        self.assertEqual(self.sent, [])                                   # auch die passende zweite Nachricht nicht
        html = self.page(self.incident(original)["short_id"])
        self.assertIn("eine Nachricht passt mit dem Präfix des Bots nicht ins Bytebudget", html)
        self.assertIn(warn_admin._e(long_part), html)                     # unverändert angezeigt, nicht gekürzt

    def test_m10_a_revision_with_another_text_aborts_the_job(self):
        """M10 (A14): zwischen Nachricht 1 und 2 trifft eine Revision mit anderem Text ein → Abbruch."""
        original, _result = self.start()
        self.feed(env(original["alert_id"], 2, "warning.updated", text=OTHER))
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"]), ("aborted", 1))    # sofort vermerkt, nicht erst bei Fälligkeit
        self.assertIn("text_changed", self.reasons(job))
        self.resume()
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)                               # Nachricht 2 geht nicht mehr raus
        self.assertEqual([a["part"] for a in self.attempts()], [1])
        audit = self.hub.store.one("SELECT * FROM audit WHERE action = 'job_aborted'")
        self.assertEqual(json.loads(audit["detail"]), {"of": 2, "reason": "text_changed", "sent": 1})
        html = self.page(self.incident(original)["short_id"])
        self.assertIn("abgebrochen – 1 von 2 Nachrichten gesendet", html)
        self.assertIn("Originaltext hat sich geändert", html)
        queue = warn_admin.render(self.hub, {"view": "queue"}, csrf="t", url="/warnungen", can_write=True,
                                  can_admin=True)
        self.assertIn("abgebrochen – 1 von 2 Nachrichten gesendet", queue)    # auch in der Sendeschlange
        # der neue Stand ist als Update gekennzeichnet und wartet (gekürzt) auf Prüfung
        update = self.candidates("origin = 'builder' AND state = 'held'")[-1]
        self.assertIn("UPDATE", update["text"])

    def test_m11_end_of_transmission_does_not_abort_and_the_repeated_result_is_not_sent_again(self):
        """M11 (A14, A15): transmission_ended mit gleichem Text bricht nicht ab; dasselbe Ergebnis neu: keine zweite Aussendung."""
        original, _result = self.start()
        ended = env(original["alert_id"], 2, "warning.transmission_ended", text=ORIGINAL)
        self.feed(ended)
        self.assertEqual(self.jobs()[0]["state"], "sending")
        # das Gateway rechnet den Kurztext für die neue Revision neu und übergibt ihn erneut
        again = enriched_parts(ended, PARTS)
        self.feed(again)
        self.assertEqual(self.enrichment(again)["state"], "valid")
        self.assertEqual(len(self.jobs()), 1)                             # kein zweiter Auftrag
        self.assertEqual(len(self.sent), 1)
        self.resume()
        short_id = self.incident(original)["short_id"]
        self.assertEqual([text for text, _ in self.sent],
                         [f"DAB {short_id} 1/2: {PARTS[0]}", f"DAB {short_id} 2/2: {PARTS[1]}"])
        self.assertEqual(self.jobs()[0]["state"], "accepted_by_transport")
        # auch später löst dasselbe Ergebnis nichts mehr aus
        self.feed(enriched_parts(ended, PARTS))
        self.hub.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.jobs()), 1)

    def test_m12_a_restart_between_two_messages_continues_with_the_next_one(self):
        """M12 (A16): Neustart zwischen Nachricht 1 und 2 → Nachricht 2 wird gesendet, Nachricht 1 nicht noch einmal."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "warnings.db")

            def config(delay):
                return HubConfig(enabled=True, db_path=path, mode="automatic", channels=[2], min_interval_s=0,
                                 multipart=True, allowed_aux_methods=[METHOD], part_delay_s=delay)

            before, after = [], []
            first = WarnHub(config(3600), send_fn=lambda text, ch, iface, ids: before.append(text) or True)
            token = first.ingest.add_gateway("gw-a")
            original = env(text=ORIGINAL)
            for envelope in (original, enriched_parts(original, PARTS)):
                self.assertEqual(first.ingest.ingest(token, json.dumps(envelope).encode())[0], 201)
            first.tick()
            self.assertEqual(len(before), 1)
            self.assertTrue(before[0].endswith(f"1/2: {PARTS[0]}"))
            first.store.close()                                           # Bot stoppt zwischen den Nachrichten

            second = WarnHub(config(0), send_fn=lambda text, ch, iface, ids: after.append(text) or True)
            self.assertEqual(second.dispatcher.recover(), 0)              # keine Übergabe war offen
            second.tick()
            second.tick()
            self.assertEqual(len(after), 1)
            self.assertTrue(after[0].endswith(f"2/2: {PARTS[1]}"))
            self.assertEqual(after[0].split(" ")[1], before[0].split(" ")[1])     # dieselbe Kurz-ID
            job = second.store.one("SELECT * FROM dispatch_candidates WHERE origin = 'enrichment'")
            self.assertEqual((job["state"], job["parts_sent"]), ("accepted_by_transport", 2))
            second.store.close()

    def test_m13_first_part_differing_from_the_summary_is_not_sent(self):
        """M13 (A5): parts[0] weicht von summary ab → nicht gesendet, Grund im ACP."""
        original = env(text=ORIGINAL)
        result = enriched_parts(original, PARTS)
        result["processor"]["summary"] = PARTS[0].replace("Gebiet meiden", "Gebiet aufsuchen")   # von Hand verändert
        result["processor"]["summary_utf8_bytes"] = utf8_len(result["processor"]["summary"])
        self.feed(original, result)
        row = self.enrichment(result)
        self.assertEqual((row["state"], json.loads(row["reasons"])), ("rejected", ["parts_summary_mismatch"]))
        self.assertEqual(self.jobs(), [])
        self.assertEqual(self.sent, [])
        self.assertIn("erste Nachricht weicht von summary ab", self.page(self.incident(original)["short_id"]))

    def test_m14_a_result_with_a_language_model_is_never_automatic(self):
        """M14 (A6): model_id ungleich null → nur Schatten oder Freigabe von Hand, gleich was zugelassen ist."""
        original = env(text=ORIGINAL)
        result = enriched_parts(original, PARTS, model_id="gemma-3-4b")
        self.feed(original, result)
        self.assertEqual(self.enrichment(result)["state"], "review")
        job, = self.jobs()
        self.assertEqual((job["state"], self.reasons(job)), ("held", ["model_generated"]))
        self.assertEqual(self.sent, [])
        self.assertIn("Sprachmodell", self.page(self.incident(original)["short_id"]))
        # auch ein Ergebnis aus einer Nachricht
        single_original = env(text=ORIGINAL.replace("Höchst", "Sindlingen"), iid=9)
        single = enriched(single_original, "Großbrand in Sindlingen: Fenster zu, Gebiet meiden.", method="block_table",
                          ruleset="0.1.0")
        single["processor"].update(processor_id="mh-warning-shortener", model_id="gemma-3-4b")
        self.feed(single_original, single)
        self.assertEqual(self.reasons(self.jobs()[-1]), ["model_generated"])
        self.assertEqual(self.sent, [])
        # von Hand freigegeben geht das Ergebnis als Ganzes raus
        self.assertEqual(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual([text.split(": ", 1)[1] for text, _ in self.sent], PARTS)
        # im Schattenbetrieb wird nur gerechnet
        self.hub.config.mode = "shadow"
        shadow_original = env(text=ORIGINAL.replace("Höchst", "Nied"), iid=11)
        self.feed(shadow_original, enriched_parts(shadow_original, [PARTS[0].replace("Höchst", "Nied"), PARTS[1]],
                                                  model_id="gemma-3-4b"))
        self.assertEqual(self.jobs()[-1]["state"], "candidate")
        self.assertEqual(len(self.sent), 2)


# --------------------------------------------------------------------------- Prüfen und Kennzeichnen


class CheckTests(MultipartCase):
    def test_methods_are_released_by_processor_method_and_ruleset_together(self):
        """A6: Einträge in der früheren Form geben nichts mehr frei; das ACP weist darauf hin."""
        self.assertEqual(split_aux_methods([METHOD, "block_table", "block_table@0.1.0", " a/b@c ", "x/@1", ""]),
                         ([METHOD, "a/b@c"], ["block_table", "block_table@0.1.0", "x/@1"]))
        for entries in (["block_table"], ["block_table@0.1.0"], ["other-processor/block_table@0.1.0"],
                        ["mh-warning-shortener/block_table@0.2.0"]):
            self.hub.config.allowed_aux_methods = entries
            original = env(text=ORIGINAL.replace("Höchst", f"Ort{len(self.jobs())}"), iid=None, ensemble=None)
            result = enriched_parts(original, [PARTS[0].replace("Höchst", f"Ort{len(self.jobs())}"), PARTS[1]])
            self.feed(original, result)
            self.assertEqual(self.enrichment(result)["state"], "review", entries)
            self.assertEqual(self.reasons(self.jobs()[-1]), ["method_not_released"])
        self.assertEqual(self.sent, [])
        self.hub.config.allowed_aux_methods = ["block_table@0.1.0", METHOD]
        html = self.page("")
        self.assertIn("enthält Einträge in der früheren Form", html)
        self.assertIn("block_table@0.1.0", html)
        self.hub.config.allowed_aux_methods = [METHOD]
        self.assertNotIn("enthält Einträge in der früheren Form", self.page(""))

    def test_a_result_is_checked_as_a_whole(self):
        """A5, A7: zu viele Nachrichten, leere oder veränderungsbedürftige Nachrichten → nichts wird gesendet."""
        self.hub.config.max_parts = 2
        cases = {
            "too_many_parts": [PARTS[0], PARTS[1], "Weitere Hinweise folgen."],
            "empty_part": [PARTS[0], "   "],
            "format": [PARTS[0], "Es kommt zu starker Rauchentwicklung\nin Richtung Innenstadt."],
        }
        hidden = [PARTS[0], "Es kommt zu starker​ Rauchentwicklung."]
        for number, (reason, parts) in enumerate(list(cases.items()) + [("format", hidden)]):
            original = env(text=ORIGINAL.replace("Höchst", f"Ort{number}"), iid=None, ensemble=None)
            result = enriched_parts(original, [parts[0].replace("Höchst", f"Ort{number}")] + parts[1:])
            self.feed(original, result)
            row = self.enrichment(result)
            self.assertEqual(row["state"], "rejected", reason)
            self.assertIn(reason, json.loads(row["reasons"]))
        self.assertEqual(self.jobs(), [])
        self.assertEqual(self.sent, [])

    def test_parts_are_never_altered(self):
        """A7: Eine Nachricht geht Zeichen für Zeichen so raus, wie sie geliefert wurde (auch doppelte Leerzeichen)."""
        original = env(text=ORIGINAL)
        parts = [PARTS[0], "Es kommt zu  starker Rauchentwicklung – in Richtung „Innenstadt“."]
        self.feed(original, enriched_parts(original, parts))
        self.assertEqual([text.split(": ", 1)[1] for text, _ in self.sent], parts)

    def test_unknown_test_status_is_never_automatic_and_marked_in_every_part_when_released(self):
        original = env(text=ORIGINAL, test_status="unknown", notes=("test_status_conflict: Text nennt Übung",))
        self.feed(original, enriched_parts(original, PARTS))
        job, = self.jobs()
        self.assertEqual(job["state"], "held")
        self.assertEqual(self.reasons(job), ["test_status_unknown"])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]), [])
        self.hub.tick()
        short_id = self.incident(original)["short_id"]
        self.assertEqual([text.split(": ", 1)[0] for text, _ in self.sent],
                         [f"DAB {short_id} TESTSTATUS UNKLAR 1/2", f"DAB {short_id} TESTSTATUS UNKLAR 2/2"])

    def test_update_and_all_clear_are_marked_in_every_part(self):
        self.assertEqual(message.build_parts("W7F2", "update", "actual", ["a", "b"]),
                         ["DAB W7F2 UPDATE 1/2: a", "DAB W7F2 UPDATE 2/2: b"])
        self.assertEqual(message.build_parts("W7F2", "all_clear", "actual", ["a", "b"], incomplete=True),
                         ["DAB W7F2 ENTWARNUNG 1/2+: a", "DAB W7F2 ENTWARNUNG 2/2+: b"])
        self.assertEqual(message.result_messages({"summary": "s", "parts": []}), ["s"])
        self.assertEqual(message.result_messages({"summary": "s", "parts": ["s", "t"]}), ["s", "t"])
        self.assertEqual(message.result_messages({"summary": None}), [])

    def test_settings_are_read_and_clamped(self):
        from modules.settings import read_warning_settings

        parser = configparser.ConfigParser(interpolation=None)
        values = read_warning_settings(parser)
        self.assertEqual((values["warn_multipart"], values["warn_max_parts"], values["warn_part_delay_s"],
                          values["warn_send_incomplete"]), (False, 4, 10, False))
        parser.read_string("[warnings]\nmultipart = True\nmaxParts = 9\npartDelaySec = 25\nsendIncomplete = True\n"
                           f"allowedAuxMethods = {METHOD}, block_table\n")
        values = read_warning_settings(parser)
        self.assertEqual((values["warn_multipart"], values["warn_max_parts"], values["warn_part_delay_s"],
                          values["warn_send_incomplete"]), (True, 4, 25, True))

        class Settings:
            pass

        settings = Settings()
        for key, value in values.items():
            setattr(settings, key, value)
        config = from_settings(settings)
        self.assertEqual((config.multipart, config.max_parts, config.part_delay_s, config.send_incomplete),
                         (True, 4, 25, True))
        self.assertEqual(config.allowed_aux_methods, [METHOD, "block_table"])
        self.assertEqual(HubConfig(max_parts=0, part_delay_s=-5).normalized().max_parts, 1)
        self.assertEqual(HubConfig(max_parts=9, part_delay_s=-5).normalized().part_delay_s, 0)
        template = configparser.ConfigParser(interpolation=None)
        template.read(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.template"),
                      encoding="utf-8")
        self.assertEqual([template.get("warnings", key) for key in ("multipart", "maxParts", "partDelaySec",
                                                                     "sendIncomplete")], ["False", "4", "10", "False"])


# --------------------------------------------------------------------------- Senden


class JobTests(MultipartCase):
    def test_the_gap_between_parts_is_the_part_delay_and_a_running_job_goes_first(self):
        """A13: zwischen den Nachrichten gilt partDelaySec statt minIntervalSec; danach wieder minIntervalSec."""
        self.hub.config.min_interval_s = 3600
        self.hub.config.part_delay_s = 0
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS))
        self.assertEqual(len(self.sent), 2)                               # der Mindestabstand trennt die Teile nicht
        self.feed(env(text="Hochwasser an der Nidda. Uferbereiche in Bad Vilbel meiden.", iid=9))
        self.assertEqual(len(self.sent), 2)                               # nach der letzten Nachricht gilt er wieder
        self.assertEqual(self.hub.dispatcher.queue_info()["approved"], 1)

    def test_nothing_else_starts_while_a_job_is_running_and_the_loop_wakes_up_in_time(self):
        self.start()
        self.feed(env(text="Hochwasser an der Nidda. Uferbereiche in Bad Vilbel meiden.", iid=9))
        self.assertEqual(len(self.sent), 1)                               # wartet hinter dem laufenden Auftrag
        self.assertEqual(self.hub.dispatcher.queue_info()["sending"], 1)
        self.hub.config.part_delay_s = 7
        due = self.hub.dispatcher.seconds_until_due()
        self.assertTrue(5 < due <= 7, due)
        self.assertTrue(5 < self.hub._idle_timeout() <= 7.1)              # nicht erst nach 15 s
        self.hub.dispatcher.set_blocked(True, "op")
        self.assertIsNone(self.hub.dispatcher.seconds_until_due())
        self.hub.dispatcher.set_blocked(False, "op")
        self.resume()
        self.assertEqual(self.hub._idle_timeout(), 15.0)

    def test_each_channel_gets_its_own_job_and_the_jobs_do_not_interleave(self):
        """A11: alle Nachrichten eines Auftrags gehen in denselben Kanal; der nächste Kanal folgt danach."""
        self.hub.dispatcher.save_routes({2: ["dab"], 3: ["dab"]}, [2, 3], "op")
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS))
        self.assertEqual([(text.split(" ")[2], channel) for text, channel in self.sent],
                         [("1/2:", 2), ("2/2:", 2), ("1/2:", 3), ("2/2:", 3)])
        self.assertEqual([(job["channel"], job["state"]) for job in self.jobs()],
                         [(2, "accepted_by_transport"), (3, "accepted_by_transport")])
        self.assertEqual(len({a["send_key"] for a in self.attempts()}), 4)

    def test_every_part_counts_for_the_hourly_budget_of_the_gateway(self):
        """A12: passen nicht alle Nachrichten ins Kontingent, wird nicht begonnen."""
        self.hub.config.gateway_auto_per_hour = 3
        first = env(text=ORIGINAL, iid=None, ensemble=None)
        self.feed(first, enriched_parts(first, PARTS))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.hub.dispatcher.auto_approved_last_hour("gw-a"), 2)
        second = env(text=OTHER, iid=None, ensemble=None)
        parts = ["Großbrand in Höchst ausgeweitet: Stadtteil Richtung Norden verlassen; Fenster/Türen zu.",
                 "Das Feuer hat auf ein Tanklager an der Leunastraße übergegriffen."]
        self.feed(second, enriched_parts(second, parts))
        job = self.jobs()[-1]
        self.assertEqual((job["state"], job["parts_sent"]), ("held", 0))
        self.assertEqual(self.reasons(job), ["gateway_budget"])
        self.assertEqual(len(self.sent), 2)                               # auch die erste Nachricht nicht

    def test_kill_switch_between_parts_aborts_and_unblocking_does_not_resume(self):
        """A14: Sperre zwischen zwei Nachrichten → abgebrochen; die übrigen gehen auch später nicht raus."""
        self.start()
        self.hub.dispatcher.set_blocked(True, "op")
        job, = self.jobs()
        self.assertEqual((job["state"], self.reasons(job)[-1]), ("aborted", "kill_switch"))
        self.hub.dispatcher.set_blocked(False, "op")
        self.resume()
        self.assertEqual(len(self.sent), 1)
        # eine noch nicht begonnene Freigabe wartet dagegen wie bisher auf das Ende der Sperre
        self.hub.dispatcher.set_blocked(True, "op")
        waiting = env(text=OTHER, iid=9)
        self.feed(waiting, enriched_parts(waiting, [OTHER[:120].rsplit(" ", 1)[0], "Verlassen Sie Höchst."]))
        self.assertEqual(self.jobs()[-1]["state"], "approved")
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual(len(self.sent), 3)

    def test_all_clear_between_parts_aborts_and_goes_out_next(self):
        """A20: Entwarnung, während Nachrichten ausstehen → Abbruch, die Entwarnung geht als Nächstes raus."""
        original, _result = self.start()
        clear = env(event_type="warning.all_clear", kind="all_clear", stage=1,
                    text="Entwarnung: Der Brand in Frankfurt-Höchst ist gelöscht. Es besteht keine Gefahr mehr.",
                    notes=("all_clear_basis: Text",))
        self.feed(clear)
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"]), ("aborted", 1))
        self.assertIn("all_clear_received", self.reasons(job))
        self.assertEqual(self.sw(clear)["incident_id"], self.sw(original)["incident_id"])
        self.assertEqual(len(self.sent), 2)
        self.assertIn("ENTWARNUNG", self.sent[1][0])
        self.resume()
        self.assertEqual(len(self.sent), 2)                               # Nachricht 2 der Warnung bleibt aus

    def test_end_of_transmission_is_not_an_all_clear(self):
        original, _result = self.start()
        self.feed(env(original["alert_id"], 2, "warning.transmission_ended", text=ORIGINAL, phase="unknown"))
        self.resume()
        self.assertEqual(len(self.sent), 2)

    def test_change_of_kind_or_test_status_aborts(self):
        original, _result = self.start()
        self.feed(env(original["alert_id"], 2, "warning.updated", text=ORIGINAL, test_status="unknown"))
        job, = self.jobs()
        self.assertEqual(job["state"], "aborted")
        self.assertIn("kind_or_test_status_changed", self.reasons(job))
        self.resume()
        self.assertEqual(len(self.sent), 1)

    def test_operator_acts_on_the_whole_result(self):
        """A23: Freigabe, Rücknahme und Verwerfen gelten dem Ergebnis; bearbeiten lässt es sich nicht."""
        self.hub.config.mode = "manual"
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS))
        job, = self.jobs()
        self.assertEqual(job["state"], "held")
        short_id = self.incident(original)["short_id"]
        html = self.page(short_id)
        self.assertIn("Alle 2 Nachrichten freigeben für Kanal 2", html)
        self.assertIn("Freigegeben oder verworfen wird das Ergebnis als Ganzes", html)
        self.assertEqual(html.count('name="action" value="edit"'), 1)     # nur die Fassung aus dem Original
        self.assertTrue(self.hub.dispatcher.edit(job["id"], job["text"] + " x", "op"))    # abgelehnt
        self.assertEqual(self.hub.dispatcher.approve(job["id"], "op", "0" * 64),
                         ["der Text hat sich seit der Anzeige geändert"])
        ok, _msg, _back, _notice = warn_admin.apply(
            self.hub, {"action": "approve", "candidate_id": str(job["id"]), "text_sha256": job["text_sha256"]},
            "op", can_admin=False, can_write=True)
        self.assertTrue(ok)
        self.hub.config.part_delay_s = 3600
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        html = self.page(short_id)
        self.assertIn("Versand läuft – 1 von 2 Nachrichten gesendet", html)
        self.assertIn("Auftrag abbrechen", html)
        self.assertIn("· gesendet", html)
        # Rücknahme während des Versands bricht ab; eine neue Freigabe gibt es nicht
        ok, text, _back, _notice = warn_admin.apply(
            self.hub, {"action": "revoke", "candidate_id": str(job["id"])}, "op", can_admin=False, can_write=True)
        self.assertEqual((ok, text), (True, "Auftrag abgebrochen. Die übrigen Nachrichten werden nicht gesendet."))
        job, = self.jobs()
        self.assertEqual((job["state"], self.reasons(job)[-1]), ("aborted", "revoked"))
        self.assertTrue(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]))
        self.resume()
        self.assertEqual(len(self.sent), 1)

    def test_an_incomplete_result_released_by_hand_goes_out_marked(self):
        """A17, A18: Auch von Hand freigegeben trägt jede Nachricht eines unvollständigen Ergebnisses das „+“."""
        original, result = live_pair("incomplete")
        self.feed(original, result)
        job, = self.jobs()
        self.assertEqual((job["state"], self.reasons(job)), ("held", ["incomplete"]))
        html = self.page(self.incident(original)["short_id"])
        self.assertIn("Unvollständig: 2 von 4 Nachrichten.", html)
        self.assertIn("unvollständig (jede Nachricht trägt „+“", html)
        self.assertEqual(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual([text.split(": ", 1)[0].split(" ")[-1] for text, _ in self.sent], ["1/2+", "2/2+"])
        self.assertEqual([channel for _, channel in self.sent], [7, 7])

    def test_multipart_switched_off_later_stops_released_jobs(self):
        self.hub.dispatcher.set_blocked(True, "op")
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS))
        self.assertEqual(self.jobs()[0]["state"], "approved")
        self.hub.config.multipart = False
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        job, = self.jobs()
        self.assertEqual((job["state"], job["approved_by"]), ("held", None))
        self.assertIn("multipart_disabled", self.reasons(job))
        self.assertEqual(self.sent, [])
        self.assertIn("der Mehrteil-Versand ist ausgeschaltet ([warnings] multipart)",
                      self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]))

    def test_a_failed_part_is_retried_before_the_next_one(self):
        """A16: eine gescheiterte Nachricht wird im Retry-Limit wiederholt, bevor die nächste gesendet wird."""
        original = env(text=ORIGINAL)
        results = iter([True, False, False, True])

        def flaky(text, channel, interface, packet_ids):
            ok = next(results)
            if ok:
                self.sent.append((text, channel))
            return ok

        self.hub.send_fn = flaky
        self.feed(original, enriched_parts(original, PARTS))
        for _ in range(4):
            self.hub.tick()
        self.assertEqual([text.split(" ")[2] for text, _ in self.sent], ["1/2:", "2/2:"])
        self.assertEqual([(a["part"], a["result"]) for a in self.attempts()],
                         [(1, "accepted"), (2, "failed"), (2, "failed"), (2, "accepted")])
        self.assertEqual(self.jobs()[0]["state"], "accepted_by_transport")

    def test_a_part_that_finally_fails_leaves_the_job_partly_sent(self):
        """A16: endgültig gescheitert → die folgenden Nachrichten gehen nicht raus; „teilweise gesendet“ im ACP."""
        original = env(text=ORIGINAL)
        parts = PARTS + ["Informieren Sie sich im Lokalradio."]
        outcomes = iter([True] + [False] * 20)
        self.hub.send_fn = lambda text, ch, iface, ids: (next(outcomes) and not self.sent.append((text, ch)))
        self.feed(original, enriched_parts(original, parts))
        for _ in range(6):
            self.hub.tick()
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"]), ("failed", 1))
        self.assertEqual([(a["part"], a["result"]) for a in self.attempts()],
                         [(1, "accepted")] + [(2, "failed")] * 3)          # 1 + retry_limit
        self.assertEqual(len(self.sent), 1)
        html = self.page(self.incident(original)["short_id"])
        self.assertIn("teilweise gesendet, Übergabe fehlgeschlagen – 1 von 3 Nachrichten gesendet", html)
        # der nächste Kandidat wartet nicht ewig hinter dem gescheiterten Auftrag
        self.hub.send_fn = self._send
        self.feed(env(text="Hochwasser an der Nidda. Uferbereiche in Bad Vilbel meiden.", iid=9))
        self.assertEqual(len(self.sent), 2)

    def test_unknown_outcome_of_a_part_stops_the_job(self):
        """A16: Verbleib einer Nachricht unklar → nicht wiederholt, die folgenden gehen nicht raus."""
        self.start()
        self.send_result = RuntimeError("Funkzugang weg")
        self.resume()
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"]), ("uncertain", 1))
        self.send_result = True
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([(a["part"], a["result"]) for a in self.attempts()], [(1, "accepted"), (2, "unknown")])

    def test_restart_during_the_handover_of_a_part_is_an_unknown_outcome(self):
        self.start()
        job, = self.jobs()
        # Zustand wie nach einem Absturz mitten in der Übergabe von Nachricht 2
        self.hub.store.execute("UPDATE dispatch_candidates SET state = 'attempted' WHERE id = ?", (job["id"],))
        self.hub.dispatcher._record_attempt(job, 2, 2, json.loads(job["parts"])[1])
        self.assertEqual(self.hub.dispatcher.recover(), 1)
        self.resume()
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"]), ("uncertain", 1))
        self.assertEqual(len(self.sent), 1)                               # kein blinder zweiter Versuch
        self.assertEqual(self.attempts()[-1]["result"], "unknown")

    def test_a_part_is_never_handed_over_twice(self):
        self.start()
        job, = self.jobs()
        # Fortschritt und Protokoll laufen auseinander: Nachricht 2 steht schon als übergeben im Protokoll
        attempt = self.hub.dispatcher._record_attempt(job, 2, 2, json.loads(job["parts"])[1])
        self.hub.store.execute("UPDATE dispatch_attempts SET result = 'accepted', finished_at = ? WHERE id = ?",
                               (ts(), attempt))
        self.resume()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.jobs()[0]["state"], "aborted")

    def test_a_running_job_does_not_outlive_its_approval(self):
        self.start()
        self.hub.store.execute("UPDATE dispatch_candidates SET approved_at = ?", (ts(90),))
        self.resume()
        job, = self.jobs()
        self.assertEqual((job["state"], self.reasons(job)[-1]), ("aborted", "approval_expired"))
        self.assertEqual(len(self.sent), 1)

    def test_disabling_the_gateway_aborts_its_running_job(self):
        self.start()
        self.hub.ingest.set_gateway_enabled("gw-a", False)
        job, = self.jobs()
        self.assertEqual(job["state"], "aborted")
        self.assertIn("gateway_disabled", self.reasons(job))
        self.resume()
        self.assertEqual(len(self.sent), 1)

    def test_unticking_the_channel_aborts_a_running_job(self):
        self.start()
        self.hub.dispatcher.save_routes({7: ["dab_test"]}, [7], "op")       # DAB+ in Kanal 2 abgewählt
        self.hub.dispatcher.reevaluate_open()
        job, = self.jobs()
        self.assertEqual((job["state"], self.reasons(job)[-1]), ("aborted", "channel_unrouted"))
        self.resume()
        self.assertEqual(len(self.sent), 1)

    # Eingriff während der Übergabe einer Nachricht an den Funk (Zustand attempted): Sperren und
    # Abwählen fassen den Kandidaten in diesem Augenblick nicht an. Die Nachricht in der Übergabe
    # geht noch raus, die folgenden nicht mehr.

    def three_parts(self, during: int, action, delay: int = 0):
        """Dreiteiliges Ergebnis einspielen; während der Übergabe von Nachricht during greift action ein."""
        def send(text, channel, interface, packet_ids):
            if len(self.sent) + 1 == during:
                self.assertEqual(self.jobs()[0]["state"], "attempted")
                action()
            return self._send(text, channel, interface, packet_ids)

        self.hub.send_fn = send
        self.hub.config.part_delay_s = delay
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS + ["Informieren Sie sich im Lokalradio."]))

    def assert_stopped_after(self, sent: int, reason: str):
        for _ in range(3):
            self.hub.tick()
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"], len(self.sent)), ("aborted", sent, sent))
        self.assertIn(reason, self.reasons(job))

    def test_disabling_the_gateway_during_the_first_handover_stops_the_following_parts(self):
        self.three_parts(1, lambda: self.hub.ingest.set_gateway_enabled("gw-a", False))
        self.assert_stopped_after(1, "gateway_disabled")

    def test_disabling_the_gateway_during_the_second_handover_stops_the_last_part(self):
        self.three_parts(2, lambda: self.hub.ingest.set_gateway_enabled("gw-a", False))
        self.assert_stopped_after(2, "gateway_disabled")

    def test_disabling_the_gateway_during_a_handover_aborts_before_the_next_part_is_due(self):
        self.three_parts(1, lambda: self.hub.ingest.set_gateway_enabled("gw-a", False), delay=3600)
        self.assertEqual(self.jobs()[0]["state"], "sending")              # die Übergabe selbst lief zu Ende
        self.hub.tick()                                                   # der nächste Durchlauf bricht ab,
        self.assertEqual(self.jobs()[0]["state"], "aborted")              # nicht erst die fällige Nachricht
        self.hub.config.part_delay_s = 0
        self.assert_stopped_after(1, "gateway_disabled")

    def test_removing_the_gateway_during_a_handover_stops_the_following_parts(self):
        self.three_parts(1, lambda: self.hub.ingest.remove_gateway("gw-a"))
        self.assert_stopped_after(1, "gateway_disabled")

    def test_unticking_the_channel_during_a_handover_stops_the_following_parts(self):
        def untick():
            self.hub.dispatcher.save_routes({7: ["dab_test"]}, [7], "op")   # DAB+ in Kanal 2 abgewählt
            self.hub.dispatcher.reevaluate_open()

        self.three_parts(2, untick)
        self.assert_stopped_after(2, "channel_unrouted")

    def test_disabling_the_gateway_during_the_last_handover_leaves_nothing_to_stop(self):
        self.three_parts(3, lambda: self.hub.ingest.set_gateway_enabled("gw-a", False))
        self.hub.tick()
        job, = self.jobs()
        self.assertEqual((job["state"], job["parts_sent"], len(self.sent)), ("accepted_by_transport", 3, 3))

    def test_a_job_of_a_disabled_gateway_cannot_be_released_by_hand(self):
        """Die Sperre des Gateways gilt für den ganzen Auftrag, auch für die erste Nachricht."""
        self.hub.dispatcher.save_routes({2: ["dab"]}, [], "op")           # Kanal 2 sendet nur nach Freigabe
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS))
        job, = self.jobs()
        self.assertEqual(job["state"], "held")
        self.hub.ingest.set_gateway_enabled("gw-a", False)
        self.assertEqual(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]),
                         ["das Gateway ist gesperrt oder gelöscht"])
        plain, = self.candidates("origin != 'enrichment' AND channel = 2")
        self.assertEqual(self.hub.dispatcher._approvable(plain, self.sw(original)), [])   # wie bisher von Hand
        self.hub.ingest.set_gateway_enabled("gw-a", True)
        self.assertEqual(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent), 2)

    def test_only_the_dispatching_instance_and_only_sending_modes_reach_the_radio(self):
        """A21: Schatten, nicht sendende Instanz und Replay gehen nie auf Funk – für keine einzelne Nachricht."""
        self.start()
        self.hub.config.mode = "shadow"
        self.resume()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.jobs()[0]["state"], "aborted")
        self.assertIn("sending_disabled", self.reasons(self.jobs()[0]))
        self.hub.config.mode = "automatic"
        replay = env(text=OTHER, mode="replay", iid=9)
        self.feed(replay, enriched_parts(replay, [OTHER[:120].rsplit(" ", 1)[0], "Verlassen Sie Höchst."]))
        job = self.jobs()[-1]
        self.assertEqual(job["state"], "shadow")
        self.assertTrue(self.hub.dispatcher.approve(job["id"], "op", job["text_sha256"]))
        self.assertEqual(len(self.sent), 1)

    def test_delivery_log_lists_every_message(self):
        original = env(text=ORIGINAL)
        self.feed(original, enriched_parts(original, PARTS))
        html = warn_admin.render(self.hub, {"view": "logs"}, csrf="t", url="/warnungen", can_write=True,
                                 can_admin=True)
        for text, _channel in self.sent:
            self.assertIn(warn_admin._e(text), html)
        self.assertIn("1/2", html)
        self.assertIn("2/2", html)
        self.assertIn(original["alert_id"], html)

    def test_values_of_the_processor_are_escaped_in_the_acp(self):
        original = env(text=ORIGINAL)
        result = enriched_parts(original, [PARTS[0], "<script>alert(1)</script> Rauch in Richtung Innenstadt."],
                                needed=3, incomplete=True, omissions=("<img src=x onerror=alert(2)>",),
                                model_id="<b>modell</b>")
        result["processor"].update(method="<i>block_table</i>", ruleset_version="<u>0.1.0</u>",
                                   processor_id="<s>proc</s>", applied_rules=["<em>R1</em>"],
                                   diagnostics={"runtime_ms": 1.0, "confidence": None,
                                                "notes": ["Weggelassen: <svg onload=alert(3)>"]})
        self.feed(original, result)
        html = self.page(self.incident(original)["short_id"])
        for raw in ("<script>alert(1)</script>", "<img src=x", "<b>modell</b>", "<i>block_table</i>", "<u>0.1.0</u>",
                    "<s>proc</s>", "<em>R1</em>", "<svg onload"):
            self.assertNotIn(raw, html)
            self.assertIn(warn_admin._e(raw), html)


class MigrationTests(unittest.TestCase):
    def test_upgrade_from_schema_3_keeps_candidates_and_attempts(self):
        """Eine Datenbank im Stand vor dieser Anpassung läuft weiter; vorher entsteht eine Sicherung."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "warnings.db")
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:3]), mock.patch.object(db, "SCHEMA_VERSION", 3):
                old = WarnHub(HubConfig(enabled=True, db_path=path, mode="automatic", channels=[2], min_interval_s=0),
                              send_fn=lambda text, ch, iface, ids: True)
                token = old.ingest.add_gateway("gw-a")
                self.assertEqual(old.store.get_meta("schema_version"), "3")
                old.store.close()
            hub = WarnHub(HubConfig(enabled=True, db_path=path, mode="automatic", channels=[2], min_interval_s=0),
                          send_fn=lambda text, ch, iface, ids: True)
            self.assertEqual(hub.store.get_meta("schema_version"), str(db.SCHEMA_VERSION))
            self.assertTrue(os.path.exists(f"{path}.bak-v3"))
            # ein Kandidat und eine Übergabe, wie sie vor der Anpassung gespeichert wurden
            envelope = env(text="Großbrand in Frankfurt-Höchst. Fenster und Türen geschlossen halten.")
            self.assertEqual(hub.ingest.ingest(token, json.dumps(envelope).encode())[0], 201)
            hub.dispatcher.set_blocked(True, "op")
            hub.tick()
            candidate = hub.store.one("SELECT * FROM dispatch_candidates")
            self.assertEqual((candidate["parts"], candidate["parts_total"], candidate["parts_sent"]), (None, 1, 0))
            hub.store.execute("INSERT INTO dispatch_attempts (candidate_id, started_at, finished_at, result)"
                              " VALUES (?, ?, ?, 'failed')", (candidate["id"], ts(), ts()))
            hub.store.execute("UPDATE dispatch_candidates SET state = 'failed' WHERE id = ?", (candidate["id"],))
            hub.dispatcher.set_blocked(False, "op")
            hub.config.retry_delay_s = 0
            hub.tick()                                                    # alte Zeile ohne Teilnummer zählt als Versuch
            rows = hub.store.all("SELECT part, parts_total, result FROM dispatch_attempts ORDER BY id")
            self.assertEqual([tuple(r.values()) for r in rows], [(None, None, "failed"), (1, 1, "accepted")])
            html = warn_admin.render(hub, {"view": "logs"}, csrf="t", url="/warnungen", can_write=True, can_admin=True)
            self.assertIn("Fenster und Türen geschlossen halten", html)
            hub.store.close()


if __name__ == "__main__":
    unittest.main()
