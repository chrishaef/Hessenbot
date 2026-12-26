#!/usr/bin/env python3
# Warnspeicher, Sicherheit: Ein Gateway-Token gilt nur für die eigenen Warnungen (Audit H7).
# Ein Gateway kann Warnungen anderer Quellen weder zurückhalten noch aufheben noch für sie sprechen.
# Run: python -m unittest modules.test_sec_warnhub_sources

from __future__ import annotations

import unittest

from modules.test_warnhub import HESSEN, KASSEL, TEXT, HubCase, env, online
from modules.warnhub import commands
from modules.warnhub.core import Processor

CAP = "mow.DE-HE-F-SE042-20261226-42-000"
HARMLESS = "Übung beendet. Es besteht keine Gefahr."


def all_clear(text, **kw):
    return env(event_type="warning.all_clear", kind="all_clear", text=text,
               notes=("all_clear_basis: Text",), **kw)


class SourceCase(HubCase):
    MODE = "automatic"
    ROUTES = {2: ["dab", "mowas"]}
    AUTOS = (2,)

    def setUp(self):
        super().setUp()
        self.hub.dispatcher.save_routes(self.ROUTES, self.AUTOS, "op")

    def mowas(self, **kw):
        self.hub.processor.sync_online([online(id=CAP, **kw)])
        self.hub.tick()
        return self.hub.store.one("SELECT * FROM source_warnings WHERE transport = 'online' AND alert_id = ?", (CAP,))

    def incident_of(self, sw):
        return self.hub.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))

    def sent_with(self, word):
        return [text for text, _channel in self.sent if word in text]


class CapIdentifierTests(SourceCase):
    """Szenario (a): Die amtliche Kennung in einer Meldung des Gateways belegt nicht dieselbe Warnung."""

    def test_gateway_cannot_hold_back_the_official_warning_by_claiming_its_identifier(self):
        claim = env(text=HARMLESS, cap=CAP)                     # vor der nächsten Abfrage der Onlinequelle
        self.feed(claim)
        official = self.mowas()
        self.assertNotEqual(self.sw(claim)["incident_id"], official["incident_id"])
        self.assertEqual(official["link_reason"], "new")
        candidate = self.candidates("source_warning_id = %d" % official["id"])[0]
        self.assertEqual(candidate["state"], "accepted_by_transport")
        self.assertEqual(self.reasons(candidate), [])
        self.assertEqual(len(self.sent_with("MoWaS ")), 1)
        self.assertIn("Großbrand in Frankfurt-Höchst", self.sent_with("MoWaS ")[0])
        # Die Berufung auf die Kennung bleibt sichtbar: als mögliche Zuordnung an der DAB+-Meldung
        rows = self.hub.store.all("SELECT * FROM correlations")
        self.assertEqual([(r["source_warning_id"], r["other_id"], r["state"], r["reason"]) for r in rows],
                         [(self.sw(claim)["id"], official["incident_id"], "possible", "cap_identifier")])

    def test_claim_arriving_after_the_official_warning_stays_a_separate_incident(self):
        official = self.mowas()
        claim = env(text=HARMLESS, cap=CAP)
        self.feed(claim)
        sw = self.sw(claim)
        self.assertNotEqual(sw["incident_id"], official["incident_id"])
        self.assertNotEqual(self.incident_of(sw)["short_id"], self.incident_of(official)["short_id"])
        candidate = self.candidates("source_warning_id = %d" % sw["id"])[0]
        self.assertEqual(candidate["state"], "held")                      # offene Zuordnung: wartet auf Prüfung
        self.assertIn("possible_duplicate", self.reasons(candidate))
        self.assertEqual(self.sent_with("DAB/ASA"), [])
        # !warning <ID> der amtlichen Warnung nennt weiter deren Text
        answer = commands.handle(self.hub, self.incident_of(official)["short_id"], False)
        self.assertIn("Großbrand", answer)
        self.assertNotIn("Übung beendet", answer)

    def test_similar_text_and_overlapping_area_still_join_but_never_hold_the_official_text(self):
        first = env(text=TEXT, cap=CAP)                                    # DAB+ zuerst, gleicher Inhalt
        self.feed(first)
        official = self.mowas()
        self.assertEqual(self.sw(first)["incident_id"], official["incident_id"])
        self.assertEqual(official["link_reason"], "cap_identifier")
        self.assertEqual([text.split(" ")[0] for text, _ in self.sent], ["DAB/ASA", "MoWaS"])
        candidate = self.candidates("source_warning_id = %d" % official["id"])[0]
        self.assertNotIn("already_sent_from_other_source", self.reasons(candidate))

    def test_similar_text_elsewhere_does_not_join(self):
        official = self.mowas()
        elsewhere = env(text=TEXT, cap=CAP, cells=(KASSEL,))               # gleicher Text, anderes Gebiet
        self.feed(elsewhere)
        self.assertNotEqual(self.sw(elsewhere)["incident_id"], official["incident_id"])

    def test_gateway_cannot_swap_the_text_after_joining(self):
        official = self.mowas()
        joined = env(text=TEXT, cap=CAP)
        self.feed(joined)
        self.assertEqual(self.sw(joined)["incident_id"], official["incident_id"])
        swapped = env(alert=joined["alert_id"], rev=2, event_type="warning.updated", text=HARMLESS, cap=CAP)
        self.feed(swapped)
        sw = self.sw(joined)
        self.assertNotEqual(sw["incident_id"], official["incident_id"])
        self.assertEqual(sw["link_reason"], "split_cap_differs")
        self.assertEqual([c["state"] for c in self.candidates("source_warning_id = %d AND revision = 2" % sw["id"])],
                         ["held"])
        self.assertEqual(self.sent_with("Übung"), [])
        short_id = self.incident_of(official)["short_id"]
        self.assertNotIn("Übung", commands.handle(self.hub, short_id, False))
        self.assertEqual(self.hub.incident_view(self.incident_of(official))["source_label"], "MoWaS")

    def test_other_text_in_the_same_incident_is_not_held_as_already_sent(self):
        """already_sent_from_other_source setzt gleichen Inhalt voraus, nicht nur denselben Vorfall."""
        official = self.mowas()
        joined = env(text=TEXT, cap=CAP)
        self.feed(joined)
        sw = self.sw(joined)
        self.assertIn("already_sent_from_other_source",
                      self.reasons(self.candidates("source_warning_id = %d" % sw["id"])[0]))
        self.hub.store.execute("UPDATE source_warnings SET text = ? WHERE id = ?",
                               ("Stromausfall im Stadtgebiet. Aufzüge nicht benutzen.", sw["id"]))
        blockers = self.hub.dispatcher._blockers(self.hub.processor.source_warning(sw["id"]), [], True, 2)
        self.assertNotIn("already_sent_from_other_source", blockers)
        self.assertEqual(official["incident_id"], sw["incident_id"])


class SimilarTextTests(SourceCase):
    """Ohne Kennung: Ein ähnlicher Text aus DAB+ hält die amtliche Onlinewarnung nicht an."""

    def test_similar_gateway_text_before_the_poll_does_not_hold_the_official_warning(self):
        first = env(text=TEXT)                                             # DAB+ zuerst, ohne CAP-Kennung
        self.feed(first)
        official = self.mowas()
        self.assertNotEqual(self.sw(first)["incident_id"], official["incident_id"])
        candidate = self.candidates("source_warning_id = %d" % official["id"])[0]
        self.assertEqual((candidate["state"], self.reasons(candidate)), ("accepted_by_transport", []))
        self.assertEqual([text.split(" ")[0] for text, _ in self.sent], ["DAB/ASA", "MoWaS"])
        # Die mögliche Dublette bleibt sichtbar: als Vermerk an der DAB+-Meldung
        rows = self.hub.store.all("SELECT * FROM correlations")
        self.assertEqual([(r["source_warning_id"], r["other_id"], r["state"], r["reason"]) for r in rows],
                         [(self.sw(first)["id"], official["incident_id"], "possible", "text_and_area")])

    def test_gateway_text_after_the_official_warning_still_waits_as_possible_duplicate(self):
        official = self.mowas()
        later = env(text=TEXT)
        self.feed(later)
        candidate = self.candidates("source_warning_id = %d" % self.sw(later)["id"])[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("possible_duplicate", self.reasons(candidate))
        self.assertEqual([text.split(" ")[0] for text, _ in self.sent], ["MoWaS"])
        rows = self.hub.store.all("SELECT * FROM correlations")
        self.assertEqual([(r["source_warning_id"], r["other_id"]) for r in rows],
                         [(self.sw(later)["id"], official["incident_id"])])


class AllClearTests(SourceCase):
    """Szenarien (b) und (c): Eine Entwarnung zählt nur aus der Quelle der Warnung."""

    ROUTES = {2: ["mowas"], 3: ["dab"]}
    AUTOS = (2, 3)

    def test_gateway_cannot_clear_a_warning_of_an_online_source(self):
        official = self.mowas()
        short_id = self.incident_of(official)["short_id"]
        ensemble_wide = all_clear("Die Gefahr ist vorüber.", cap=CAP, scope="ensemble", ensemble=None, iid=None)
        coded = all_clear("Entwarnung: Die Warnung ist aufgehoben.", cap=CAP)
        self.feed(ensemble_wide, coded)
        incident = self.incident_of(official)
        self.assertEqual((incident["status"], incident["status_note"]), ("active", None))
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings WHERE incident_id = ?",
                                               (incident["id"],)), 1)
        answer = commands.handle(self.hub, short_id, False)
        self.assertTrue(answer.startswith(f"MoWaS {short_id}: aktiv"), answer)
        self.assertNotIn("Entwarnung", answer)
        self.assertEqual(self.sent_with("ENTWARNUNG"), [])
        self.assertEqual(self.sent_with(f" {short_id}"), self.sent_with("MoWaS "))    # nichts unter dieser Kennung
        for envelope in (ensemble_wide, coded):
            for candidate in self.candidates("source_warning_id = %d" % self.sw(envelope)["id"]):
                self.assertEqual(candidate["state"], "held")
                self.assertIn("all_clear_other_source", self.reasons(candidate))

    def test_claimed_all_clear_waits_even_when_possible_duplicates_do_not_hold(self):
        self.hub.config.duplicate_policy = "send"
        self.mowas()
        coded = all_clear("Entwarnung: Die Warnung ist aufgehoben.", cap=CAP)
        self.feed(coded)
        candidate = self.candidates("source_warning_id = %d" % self.sw(coded)["id"])[0]
        self.assertEqual((candidate["state"], self.reasons(candidate)), ("held", ["all_clear_other_source"]))
        self.assertEqual(self.sent_with("ENTWARNUNG"), [])

    def test_all_clear_with_matching_content_joins_but_does_not_clear_the_official_warning(self):
        official = self.mowas()
        clear = all_clear("Entwarnung zum Großbrand in Frankfurt-Höchst. Fenster und Türen wieder öffnen. "
                          "Der Bereich ist freigegeben.", cap=CAP)
        self.feed(clear)
        self.assertEqual(self.sw(clear)["incident_id"], official["incident_id"])
        incident = self.incident_of(official)
        self.assertEqual(incident["status"], "active")
        self.assertIn("nicht sicher zugeordnet", incident["status_note"])
        candidate = self.candidates("source_warning_id = %d" % self.sw(clear)["id"])[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("all_clear_other_source", self.reasons(candidate))
        self.assertEqual(self.sent_with("ENTWARNUNG"), [])

    def test_all_clear_of_another_gateway_waits_for_review(self):
        self.hub.dispatcher.save_routes({2: ["dab"]}, [2], "op")
        start = env(gateway="gw-b", text=TEXT)
        self.feed(start)
        clear = all_clear("Entwarnung für Frankfurt-Höchst.", gateway="gw-a", stage=1)
        self.feed(clear)
        self.assertEqual(self.sw(clear)["incident_id"], self.sw(start)["incident_id"])
        candidate = self.candidates("kind = 'all_clear'")[0]
        self.assertEqual((candidate["state"], self.reasons(candidate)), ("held", ["all_clear_other_source"]))
        self.assertEqual(self.sent_with("ENTWARNUNG"), [])
        # Der Betreiber kann sie freigeben
        self.assertEqual(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent_with("ENTWARNUNG")), 1)

    def test_all_clear_from_the_source_of_the_warning_still_goes_out_by_itself(self):
        self.hub.dispatcher.save_routes({2: ["dab", "mowas"]}, [2], "op")
        start = env(text="Hochwasser an der Fulda. Uferbereiche meiden.", cells=(KASSEL,))
        self.feed(start)
        self.feed(all_clear("Entwarnung. Gefahr vorüber.", stage=1, cells=(KASSEL,)))      # dasselbe Gateway
        self.mowas()
        self.mowas(msg_type="cancel", title="Entwarnung: Großbrand in Frankfurt-Höchst")  # MoWaS hebt MoWaS auf
        clears = self.candidates("kind = 'all_clear'")
        self.assertEqual([(c["state"], self.reasons(c)) for c in clears], [("accepted_by_transport", [])] * 2)
        self.assertEqual(len(self.sent_with("ENTWARNUNG")), 2)

    def test_clear_covers_only_the_own_source(self):
        def sw(**kw):
            row = {"transport": "dab_asa", "gateway_id": "gw-a", "link_reason": "incident_followup",
                   "area_scope": "coded", "area_status": "known", "area_codes": '["Z1:AAA"]',
                   "ensemble_id": "10BC", "incident_iid": 5}
            row.update(kw)
            return row

        covers = Processor._clear_covers
        self.assertTrue(covers(sw(), [sw()]))
        self.assertTrue(covers(sw(), [sw(gateway_id="gw-b")]))                             # dieselbe Aussendung
        self.assertFalse(covers(sw(), [sw(gateway_id="gw-b", ensemble_id="20AA")]))
        self.assertFalse(covers(sw(incident_iid=None), [sw(gateway_id="gw-b", incident_iid=None)]))
        self.assertFalse(covers(sw(ensemble_id=None), [sw(gateway_id="gw-b", ensemble_id=None)]))
        self.assertFalse(covers(sw(), [sw(transport="online", gateway_id="MoWaS")]))
        # ganzes Sendegebiet: eine fehlende Ensemble-Kennung stimmt mit nichts überein
        self.assertTrue(covers(sw(area_scope="ensemble"), [sw()]))
        self.assertFalse(covers(sw(area_scope="ensemble", ensemble_id=None), [sw(ensemble_id=None)]))
        self.assertFalse(covers(sw(area_scope="ensemble", ensemble_id=None),
                                [sw(transport="online", gateway_id="MoWaS", ensemble_id=None)]))


if __name__ == "__main__":
    unittest.main()
