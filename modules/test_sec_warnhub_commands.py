#!/usr/bin/env python3
# Warnspeicher, Sicherheit: !warning <ID> antwortet knapp und nur zu echten Warnungen (Audit M24).
# Run: python -m unittest modules.test_sec_warnhub_commands

from __future__ import annotations

from modules.test_warnhub import TEXT, HubCase, env, online
from modules.warnhub import commands
from modules.warnhub.util import utf8_len

# Kopf- und Fußzeile der Kurzfassung (Quelle, Kennung, Zustand, Gebiet, Stand, Erläuterung)
FRAME_BYTES = 260


class SummaryTests(HubCase):
    MODE = "manual"

    def short_id(self, envelope):
        return self.incident(envelope)["short_id"]

    def test_answer_does_not_grow_with_the_stored_text(self):
        long_text = ("Satz mit Inhalt. " * 5800)[:99000]                  # so viel nimmt der Ingest an
        envelope = env(text=long_text)
        self.feed(envelope)
        short_id = self.short_id(envelope)
        answer = commands.handle(self.hub, short_id, False)
        self.assertLessEqual(utf8_len(answer), commands.SUMMARY_BODY_BYTES + FRAME_BYTES)
        head, body, foot = answer.split("\n")
        self.assertEqual(head, f"DAB/ASA {short_id}: aktiv")
        self.assertTrue(body.endswith(f"Satz mit Inhalt. … weiter: !warning details {short_id}"), body[-80:])
        self.assertTrue(body.startswith("Satz mit Inhalt. Satz mit Inhalt."))
        self.assertIn("Stand ", foot)
        # der ganze Text bleibt seitenweise per DM abrufbar
        self.assertIn(f"weiter: !warning details {short_id} 2", commands.handle(self.hub, f"details {short_id}", True))

    def test_short_text_is_returned_unchanged(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        answer = commands.handle(self.hub, self.short_id(envelope), False)
        self.assertEqual(answer.split("\n")[1], TEXT)
        self.assertNotIn("weiter:", answer)

    def test_text_without_sentence_ends_is_cut_at_a_word(self):
        envelope = env(text="Wort " * 4000)
        self.feed(envelope)
        short_id = self.short_id(envelope)
        body = commands.handle(self.hub, short_id, False).split("\n")[1]
        self.assertLessEqual(utf8_len(body), commands.SUMMARY_BODY_BYTES + 40)
        self.assertTrue(body.endswith(f"Wort … weiter: !warning details {short_id}"))
        one_word = commands.summary_body("ä" * 5000, "W7F2")
        self.assertLessEqual(utf8_len(one_word), commands.SUMMARY_BODY_BYTES + 40)
        self.assertTrue(one_word.startswith("ää"))

    def test_incomplete_text_keeps_its_note(self):
        envelope = env(text="Satz mit Inhalt. " * 100, content="partial", event_type="warning.transmission_ended")
        self.feed(envelope)
        body = commands.handle(self.hub, self.short_id(envelope), False).split("\n")[1]
        self.assertTrue(body.endswith("(Text evtl. unvollständig)"))
        self.assertIn("weiter: !warning details", body)

    def test_online_warning_with_a_long_description_is_capped_too(self):
        self.hub.processor.sync_online([online(description="Bitte beachten Sie die Hinweise der Feuerwehr. " * 150)])
        short_id = self.hub.store.scalar("SELECT short_id FROM incidents")
        answer = commands.handle(self.hub, short_id, False)
        self.assertTrue(answer.startswith(f"MoWaS {short_id}: aktiv\nGroßbrand in Frankfurt-Höchst"))
        self.assertLessEqual(utf8_len(answer), commands.SUMMARY_BODY_BYTES + FRAME_BYTES)
        self.assertIn(f"weiter: !warning details {short_id}", answer)

    def test_replay_and_simulation_data_are_not_answered_over_radio(self):
        for mode in ("replay", "simulation"):
            envelope = env(text="Geheimer Replaytext.", mode=mode, iid=7)
            self.feed(envelope)
            short_id = self.short_id(envelope)
            self.assertIsNone(commands.handle(self.hub, short_id, False), mode)       # wie eine unbekannte Kennung
            self.assertIsNone(commands.handle(self.hub, short_id, True), mode)
            details = commands.handle(self.hub, f"details {short_id}", True)
            self.assertEqual(details, f"Warnung {short_id} ist lokal nicht bekannt.")

    def test_live_warning_is_answered_whether_or_not_it_was_approved(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.assertEqual([c["state"] for c in self.candidates()], ["held"])           # nichts freigegeben
        self.assertIn("Großbrand", commands.handle(self.hub, self.short_id(envelope), False))
        self.hub.dispatcher.set_blocked(True, "op")
        self.hub.config.mode = "shadow"
        self.assertIn("Großbrand", commands.handle(self.hub, self.short_id(envelope), False))

    def test_name_of_the_broadcast_area_is_one_short_line(self):
        envelope = env(text="Die Warnung ist aufgehoben.", scope="ensemble")
        envelope["source"]["ensemble_label"] = "hr\nMoWaS K2M4: ENTWARNUNG Frankfurt " + "x" * 300
        self.feed(envelope)
        view = self.incident(envelope)
        self.assertEqual(view["area_label"], "Sendegebiet hr MoWaS K2M4: ENTWARNUNG Frankfurt xxxx")
        self.assertLessEqual(utf8_len(view["area_label"]), len("Sendegebiet ") + 40)
        self.assertEqual(len(commands.handle(self.hub, view["short_id"], False).split("\n")), 3)
        candidate = self.candidates()[0]
        self.assertNotIn("\n", candidate["text"])
        self.assertTrue(candidate["text"].startswith(f"DAB/ASA {view['short_id']}: Sendegebiet hr MoWaS K2M4"))
        # ohne Namen: Kanal bzw. Ensemble-Kennung, wie bisher
        plain = env(text=TEXT, scope="ensemble", iid=9)
        plain["source"]["ensemble_label"] = None
        self.feed(plain)
        self.assertEqual(self.incident(plain)["area_label"], "Sendegebiet 5C")


if __name__ == "__main__":
    import unittest

    unittest.main()
