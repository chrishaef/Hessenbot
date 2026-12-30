#!/usr/bin/env python3
# Warnspeicher (modules/warnhub): Vertrag, Ingest, Verarbeitung, Nachrichtenaufbau, Versand.
# Die Kennungen B02 … B22 verweisen auf die Abnahmetests des Entwicklungsauftrags.
# Run: python -m pytest modules/test_warnhub.py -q

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from modules.warnhub import commands, db, geo, message
from modules.warnhub.config import HubConfig
from modules.warnhub.contracts import DEFAULT_DIR, ENVELOPE, INGEST_ACK, LOCK_FILE, Contracts, fixture_envelopes
from modules.warnhub.hub import WarnHub
from modules.warnhub.ingest import RateLimiter
from modules.warnhub.util import canonical_json, iso, sha256_hex, utf8_len

CONTRACTS = Contracts()

# Zelle im Rhein-Main-Gebiet (innerhalb Hessens) und der Test-Standort des ASA-Funktionstests in Paris
HESSEN = ("Z1:AAA", [[8.5, 50.0], [8.9, 50.0], [8.9, 50.3], [8.5, 50.3], [8.5, 50.0]])
KASSEL = ("Z1:BBB", [[9.3, 51.2], [9.7, 51.2], [9.7, 51.4], [9.3, 51.4], [9.3, 51.2]])
PARIS = ("Z1:894095", [[2.28, 48.85], [2.30, 48.85], [2.30, 48.87], [2.28, 48.87], [2.28, 48.85]])
TEXT = "Großbrand in Frankfurt-Höchst. Fenster und Türen geschlossen halten. Meiden Sie den Bereich."


def ts(minutes_ago: float = 0.0) -> str:
    return iso(datetime.now(timezone.utc) - timedelta(minutes=minutes_ago))


def env(alert=None, rev=1, event_type="warning.observed", *, text=None, content=None, mode="live",
        gateway="gw-a", minutes_ago=0.0, stage=0, iid=5, ensemble="10BC", kind="alert", test_status="actual",
        cells=(HESSEN,), scope="coded", area_status="known", notes=(), phase=None, time_quality="synced",
        service="D001", cap=None, expires=None):
    """Ein gültiger Envelope nach Vertrag v1."""
    if content is None:
        content = "complete" if text else "absent"
    if scope != "coded":
        cells = ()
    geometry = {"type": "MultiPolygon", "coordinates": [[c[1]] for c in cells]} if cells else None
    if phase is None:
        phase = {"warning.observed": "trigger", "warning.transmission_ended": "end"}.get(event_type, "sustain")
    return {
        "schema_version": "1.0",
        "event_id": str(uuid.uuid4()),
        "gateway_id": gateway,
        "event_type": event_type,
        "mode": mode,
        "observed_at": ts(minutes_ago),
        "time_quality": time_quality,
        "alert_id": alert or str(uuid.uuid4()),
        "revision": rev,
        "source": {
            "transport": "dab_asa", "channel": "5C", "ensemble_id": ensemble, "ensemble_label": "hr Mux",
            "service_id": service, "subchannel_id": 1, "incident_id": iid, "phase": phase, "stage_raw": stage,
            "other_ensemble_id": None, "cap_identifier": cap, "decoder_name": "test", "decoder_version": "1",
        },
        "warning": {
            "kind": kind, "test_status": test_status, "original_text": text,
            "text_origin": "dls" if text else "none", "content_status": content, "language": "de" if text else None,
            "expires_at": expires,
            "area": {"description": None, "location_codes": [c[0] for c in cells], "geometry": geometry,
                     "scope": scope, "status": area_status},
        },
        "reception": None,
        "processor": None,
        "evidence": {"notes": list(notes), "original_text_sha256": sha256_hex(text) if text else None,
                     "raw_ref": None, "raw_sha256": None},
    }


def enriched(original: dict, summary: str, *, method="extractive_rules", ruleset="1", status="candidate",
             input_sha=None, input_revision=None, omissions=(), incomplete=False):
    out = {k: copy.deepcopy(original[k]) for k in ("schema_version", "gateway_id", "mode", "observed_at",
                                                    "time_quality", "alert_id", "revision", "source", "warning")}
    digest = sha256_hex(original["warning"]["original_text"])
    out.update(
        event_id=str(uuid.uuid4()), event_type="warning.enriched", reception=None,
        evidence={"original_text_sha256": digest, "notes": []},
        processor={
            "schema_version": "1.0", "job_id": str(uuid.uuid4()),
            "input_revision": input_revision or original["revision"], "input_sha256": input_sha or digest,
            "status": status, "method": method, "processor_id": "aux-test", "processor_version": "1",
            "model_id": None, "model_version": None, "ruleset_version": ruleset, "summary": summary,
            "summary_utf8_bytes": utf8_len(summary), "language": "de", "incomplete": incomplete,
            "critical_omissions": list(omissions), "evidence_spans": [],
        },
    )
    return out


class HubCase(unittest.TestCase):
    MODE = "shadow"
    CONFIG = {}

    def setUp(self):
        self.sent = []
        self.send_result = True
        config = HubConfig(enabled=True, db_path=":memory:", mode=self.MODE, channels=[2], test_channel=7,
                           min_interval_s=0, max_per_hour=0, retry_delay_s=0, **self.CONFIG)
        self.hub = WarnHub(config, send_fn=self._send)
        self.addCleanup(self.hub.store.close)
        self.tokens = {g: self.hub.ingest.add_gateway(g) for g in ("gw-a", "gw-b")}

    def _send(self, text, channel, interface, packet_ids):
        if isinstance(self.send_result, Exception):
            raise self.send_result
        if self.send_result:
            self.sent.append((text, channel))
            packet_ids.append(1000 + len(self.sent))
        return self.send_result

    def post(self, envelope, expect=201):
        token = self.tokens[envelope["gateway_id"]]
        status, body, _ = self.hub.ingest.ingest(token, json.dumps(envelope, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(status, expect, body)
        return body

    def feed(self, *envelopes):
        for envelope in envelopes:
            self.post(envelope)
        self.hub.tick()

    def candidates(self, where="1 = 1"):
        return self.hub.store.all(f"SELECT * FROM dispatch_candidates WHERE {where} ORDER BY id")

    def reasons(self, candidate):
        return json.loads(candidate["reasons"])

    def sw(self, envelope):
        return self.hub.store.one("SELECT * FROM source_warnings WHERE gateway_id = ? AND alert_id = ?",
                                  (envelope["gateway_id"], envelope["alert_id"]))

    def incident(self, envelope):
        row = self.hub.store.one("SELECT * FROM incidents WHERE id = ?", (self.sw(envelope)["incident_id"],))
        return self.hub.incident_view(row)


# --------------------------------------------------------------------------- Vertrag


class ContractTests(unittest.TestCase):
    def test_contract_copy_matches_the_recorded_state(self):
        """contracts/ ist eine unveränderte Kopie: jede Datei hat den vermerkten Hash."""
        lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
        found = {}
        for path in sorted(Path(DEFAULT_DIR).rglob("*")):
            if path.is_file():
                found[path.relative_to(DEFAULT_DIR).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(found, lock["files"])
        self.assertEqual(lock["api_version"], "v1")

    def test_every_fixture_is_valid_and_gets_a_valid_acknowledgement(self):
        fixtures = fixture_envelopes()
        self.assertGreaterEqual(len(fixtures), 7)
        hub = WarnHub(HubConfig(enabled=True, db_path=":memory:"))
        self.addCleanup(hub.store.close)
        token = hub.ingest.add_gateway("mh-dab-01")
        count = 0
        for name, envelopes in fixtures.items():
            for envelope in envelopes:
                self.assertEqual(CONTRACTS.errors(ENVELOPE, envelope), [], name)
                raw = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
                status, ack, _ = hub.ingest.ingest(token, raw)
                self.assertEqual(status, 201, name)
                self.assertEqual(CONTRACTS.errors(INGEST_ACK, ack), [])
                status, ack, _ = hub.ingest.ingest(token, raw)
                self.assertEqual((status, ack["duplicate"]), (200, True))
                count += 1
        hub.tick()
        self.assertEqual(hub.store.scalar("SELECT COUNT(*) FROM events WHERE processed_at IS NULL"), 0)
        self.assertEqual(hub.store.scalar("SELECT COUNT(*) FROM events"), count)
        # Alles in den Fixtures ist Replay: nichts davon ist je sendefähig
        states = {c["state"] for c in hub.store.all("SELECT state FROM dispatch_candidates")}
        self.assertLessEqual(states, {"shadow"})

    def test_own_test_envelopes_are_valid(self):
        original = env(text=TEXT)
        for envelope in (env(), original, enriched(original, "Kurz."),
                         env(event_type="warning.all_clear", kind="all_clear", text="Entwarnung.",
                             notes=("all_clear_basis: Text",))):
            self.assertEqual(CONTRACTS.errors(ENVELOPE, envelope), [])


# --------------------------------------------------------------------------- Ingest


class IngestTests(HubCase):
    def test_b02_valid_envelope_is_stored_unchanged_and_acknowledged(self):
        envelope = env(text=TEXT)
        ack = self.post(envelope)
        self.assertEqual(ack, {"event_id": envelope["event_id"], "status": "accepted", "stored": True,
                               "duplicate": False})
        row = self.hub.store.one("SELECT * FROM events WHERE event_id = ?", (envelope["event_id"],))
        self.assertEqual(json.loads(row["payload"]), envelope)
        self.assertIsNone(row["processed_at"])           # Verarbeitung läuft getrennt vom ACK
        self.hub.tick()
        self.assertEqual(self.sw(envelope)["text"], TEXT)

    def test_b03_repeat_after_a_lost_acknowledgement_changes_nothing(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        before = len(self.candidates())
        self.assertEqual(self.post(envelope, expect=200)["duplicate"], True)
        # gleiche Daten in anderer Schreibweise (Leerraum, Reihenfolge) sind dieselbe Wiederholung
        raw = json.dumps(dict(reversed(list(envelope.items()))), indent=2, ensure_ascii=True).encode()
        self.assertEqual(self.hub.ingest.ingest(self.tokens["gw-a"], raw)[0], 200)
        self.hub.tick()
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 1)
        self.assertEqual(len(self.candidates()), before)

    def test_b04_same_id_with_other_content_is_a_conflict_and_overwrites_nothing(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        changed = copy.deepcopy(envelope)
        changed["warning"]["headline"] = "anderer Inhalt"
        self.post(changed, expect=409)
        other_event = dict(copy.deepcopy(changed), event_id=str(uuid.uuid4()))
        self.post(other_event, expect=409)               # dieselbe Revision unter anderer event_id
        stored = self.hub.store.one("SELECT payload FROM events WHERE event_id = ?", (envelope["event_id"],))
        self.assertEqual(json.loads(stored["payload"]), envelope)
        reasons = [c["reason"] for c in self.hub.store.all("SELECT reason FROM conflicts")]
        self.assertEqual(len(reasons), 2)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 1)

    def test_b05_late_older_revision_is_history_and_does_not_roll_back(self):
        alert = str(uuid.uuid4())
        newer = env(alert, 2, "warning.updated", text=TEXT)
        older = env(alert, 1, minutes_ago=3)
        self.feed(newer)
        self.feed(older)
        current = self.sw(newer)
        self.assertEqual((current["revision"], current["text"]), (2, TEXT))
        self.assertEqual(current["first_observed_at"], older["observed_at"])
        outcomes = [r["outcome"] for r in self.hub.store.all("SELECT outcome FROM events ORDER BY seq")]
        self.assertEqual(outcomes, ["applied", "history_only"])

    def test_b18_authentication_and_gateway_binding(self):
        envelope = env()
        raw = json.dumps(envelope).encode()
        self.assertEqual(self.hub.ingest.ingest(None, raw)[0], 401)
        self.assertEqual(self.hub.ingest.ingest("falsch", raw)[0], 401)
        # Token von gw-b, Envelope von gw-a
        self.assertEqual(self.hub.ingest.ingest(self.tokens["gw-b"], raw)[0], 403)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 0)
        self.hub.ingest.set_gateway_enabled("gw-a", False)
        self.assertEqual(self.hub.ingest.ingest(self.tokens["gw-a"], raw)[0], 401)
        self.hub.ingest.set_gateway_enabled("gw-a", True)
        old = self.tokens["gw-a"]
        new = self.hub.ingest.rotate_token("gw-a")
        self.assertEqual(self.hub.ingest.ingest(old, raw)[0], 401)
        self.assertEqual(self.hub.ingest.ingest(new, raw)[0], 201)
        # Tokens stehen nirgends im Klartext
        dump = canonical_json(self.hub.store.all("SELECT * FROM gateways") + self.hub.store.all("SELECT * FROM audit"))
        self.assertNotIn(new, dump)
        self.assertNotIn(old, dump)

    def test_b18_malformed_and_oversize_input(self):
        token = self.tokens["gw-a"]
        self.assertEqual(self.hub.ingest.ingest(token, b"{kein json")[0], 400)
        self.assertEqual(self.hub.ingest.ingest(token, b"\xff\xfe")[0], 400)
        self.assertEqual(self.hub.ingest.ingest(token, b"[1, 2]")[0], 400)
        broken = env()
        broken["event_type"] = "warning.send_now"        # eine Quelle kann keinen Sendebefehl geben
        self.assertEqual(self.hub.ingest.ingest(token, json.dumps(broken).encode())[0], 422)
        broken = env()
        broken["warning"]["area"]["geometry"] = {"type": "Point", "coordinates": [8.6, 50.1]}
        self.assertEqual(self.hub.ingest.ingest(token, json.dumps(broken).encode())[0], 422)
        big = env()
        big["evidence"]["padding"] = "x" * self.hub.config.max_request_bytes
        self.assertEqual(self.hub.ingest.ingest(token, json.dumps(big).encode())[0], 413)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 0)

    def test_unknown_additional_fields_are_accepted(self):
        envelope = env()
        envelope["future_field"] = {"x": 1}
        envelope["source"]["decoder_commit"] = "abc"
        self.post(envelope)

    def test_parallel_ingest_of_different_alerts(self):
        results = []

        def one():
            envelope = env(text=TEXT)
            results.append(self.hub.ingest.ingest(self.tokens["gw-a"], json.dumps(envelope).encode())[0])

        threads = [threading.Thread(target=one) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results, [201] * 8)

    def test_b22_rate_limit_answers_429_with_retry_after(self):
        self.hub.config.rate_limit_per_min = 3
        token = self.tokens["gw-a"]
        codes = [self.hub.ingest.ingest(token, json.dumps(env()).encode()) for _ in range(5)]
        self.assertEqual([c[0] for c in codes], [201, 201, 201, 429, 429])
        self.assertGreaterEqual(int(codes[-1][2]["Retry-After"]), 1)
        limiter = RateLimiter()
        self.assertIsNone(limiter.check("k", 1, now=0.0))
        self.assertIsNotNone(limiter.check("k", 1, now=10.0))
        self.assertIsNone(limiter.check("k", 1, now=61.0))

    def test_receiver_status_and_health(self):
        token = self.tokens["gw-a"]
        self.assertEqual(self.hub.ingest.health(token)[:2], (200, {"status": "ok", "api": "v1"}))
        self.assertEqual(self.hub.ingest.health(None)[0], 401)
        report = {
            "schema_version": "1.0", "gateway_id": "gw-a", "mode": "live", "observed_at": ts(),
            "time_quality": "synced", "sequence": 1, "boot_id": str(uuid.uuid4()), "receiver_state": "receiving",
            "channel": "5C", "rf_locked": True, "snr_db": 18.5, "last_valid_fib_at": ts(), "asa_state": "monitoring",
            "outbox_pending": 0, "software_version": "0.1.0", "uptime_s": 120,
        }
        self.assertEqual(self.hub.ingest.receiver_status(token, json.dumps(report).encode())[0], 200)
        self.assertEqual(self.hub.ingest.receiver_status(
            token, json.dumps(dict(report, receiver_state="fine")).encode())[0], 422)
        self.assertEqual(self.hub.ingest.receiver_status(
            self.tokens["gw-b"], json.dumps(report).encode())[0], 403)
        view = {g["gateway_id"]: g for g in self.hub.gateway_views()}
        self.assertEqual(view["gw-a"]["reception"], "receiving")
        # B07: kein oder veralteter Status ist "Empfang unbekannt", nie "keine Warnung"
        self.assertEqual(view["gw-b"]["reception"], "receive_unknown")
        self.hub.store.execute("UPDATE gateway_status SET received_at = ?", (ts(10),))
        view = {g["gateway_id"]: g for g in self.hub.gateway_views()}
        self.assertEqual(view["gw-a"]["reception"], "receive_unknown")
        self.assertIn("unbekannt", self.hub.reception_summary())


# --------------------------------------------------------------------------- Gebiet


class GeoTests(unittest.TestCase):
    def setUp(self):
        self.region = geo.load_region()

    def rel(self, cells, scope="coded", status="known"):
        geometry = {"type": "MultiPolygon", "coordinates": [[c[1]] for c in cells]} if cells else None
        return geo.relevance(scope, status, geometry, self.region)[0]

    def test_cells_inside_outside_and_at_the_border(self):
        self.assertEqual(self.rel([HESSEN]), geo.INTERSECTS)
        self.assertEqual(self.rel([PARIS]), geo.OUTSIDE)
        self.assertEqual(self.rel([PARIS, KASSEL]), geo.INTERSECTS)
        berlin = ("Z1:92C", [[13.5, 51.75], [14.06, 51.75], [14.06, 52.31], [13.5, 52.31], [13.5, 51.75]])
        self.assertEqual(self.rel([berlin]), geo.OUTSIDE)
        # große Fläche, die Hessen ganz enthält
        germany = ("Z1:9", [[5.0, 47.0], [15.0, 47.0], [15.0, 55.0], [5.0, 55.0], [5.0, 47.0]])
        self.assertEqual(self.rel([germany]), geo.INTERSECTS)
        # Mainz liegt knapp außerhalb; eine Zelle am Rhein gilt wegen der Toleranz als berührt
        mainz = ("Z1:CCC", [[8.20, 49.97], [8.27, 49.97], [8.27, 50.02], [8.20, 50.02], [8.20, 49.97]])
        self.assertEqual(self.rel([mainz]), geo.INTERSECTS)

    def test_b21_missing_or_partial_area_is_never_turned_into_a_statement(self):
        self.assertEqual(self.rel([], scope="unknown", status="unknown"), geo.UNKNOWN)
        self.assertEqual(self.rel([], scope="ensemble"), geo.ENSEMBLE)
        # unvollständig empfangenes Gebiet außerhalb: nicht "nicht betroffen"
        self.assertEqual(self.rel([PARIS], status="partial"), geo.UNKNOWN)

    def test_point_lookup_and_place_names(self):
        geometry = {"type": "MultiPolygon", "coordinates": [[HESSEN[1]]]}
        self.assertTrue(geo.point_in_geometry(50.11, 8.68, geometry))       # Frankfurt
        self.assertFalse(geo.point_in_geometry(51.31, 9.48, geometry))      # Kassel
        places = geo.Places()
        self.assertIn("Frankfurt am Main", places.within(geometry, 3))
        self.assertEqual(places.lookup("kassel")[0], "Kassel")
        self.assertIsNone(places.lookup("Xy"))
        self.assertTrue(self.region.contains_point(50.11, 8.68))
        self.assertFalse(self.region.contains_point(48.86, 2.29))

    def test_broken_region_file_falls_back_to_hessen(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "region.json")
            Path(path).write_text("{kaputt", encoding="utf-8")
            hub = WarnHub(HubConfig(enabled=True, db_path=":memory:", region_file=path))
            self.addCleanup(hub.store.close)
            self.assertEqual(hub.region.name, "Hessen")
            self.assertIn("Zielregion nicht nutzbar", hub.region_error)


# --------------------------------------------------------------------------- Verarbeitung


class LifecycleTests(HubCase):
    def test_b06_signal_without_text_then_text_arrives(self):
        alert = str(uuid.uuid4())
        self.feed(env(alert, 1))
        self.assertEqual(self.candidates(), [])                     # nichts erfinden
        partial = env(alert, 2, "warning.updated", text=TEXT[:40], content="partial")
        self.feed(partial)
        self.assertEqual(self.candidates(), [])                     # Text läuft noch ein
        complete = env(alert, 3, "warning.updated", text=TEXT)
        self.feed(complete)
        found = self.candidates()
        self.assertEqual(len(found), 1)
        self.assertIn(TEXT, found[0]["text"])
        self.assertEqual(found[0]["state"], "candidate")            # Schattenbetrieb
        self.feed(env(alert, 4, "warning.transmission_ended", text=TEXT))
        self.assertEqual(len(self.candidates()), 1)                 # Ende ändert die Fakten nicht
        self.assertEqual(self.sent, [])

    def test_b07_end_of_transmission_is_never_an_all_clear(self):
        alert = str(uuid.uuid4())
        first = env(alert, 1, text=TEXT)
        self.feed(first, env(alert, 2, "warning.transmission_ended", text=TEXT, phase="unknown",
                             notes=("end_phase_not_observed:heartbeat_after_missing_end",)))
        sw = self.sw(first)
        self.assertEqual((sw["status"], sw["phase"], sw["end_observed"]), ("active", "unknown", 0))
        view = self.incident(first)
        self.assertEqual(view["state"], "active")
        self.assertIn("keine Entwarnung", view["state_note"])
        # Lange nach dem Ende: Stand unbekannt — ebenfalls keine Entwarnung
        self.hub.store.execute("UPDATE source_warnings SET ended_at = ?, last_observed_at = ?", (ts(600), ts(600)))
        view = self.incident(first)
        self.assertEqual(view["state"], "unknown")
        self.assertIn("keine Entwarnung", view["state_note"])
        self.assertEqual(self.hub.current_incidents(), [])

    def test_expiry_is_marked_as_expired_not_as_all_clear(self):
        first = env(text=TEXT, expires=ts(5))
        self.feed(first)
        view = self.incident(first)
        self.assertEqual(view["state"], "expired")
        self.assertIn("keine Entwarnung", view["state_note"])

    def test_b08_all_clear_only_for_the_assigned_incident_and_area(self):
        start = env(text=TEXT, cells=(HESSEN, KASSEL), minutes_ago=30)
        other = env(text="Hochwasser an der Fulda. Uferbereiche meiden.", iid=9, cells=(KASSEL,), minutes_ago=30)
        self.feed(start, other)
        # Entwarnung für einen Teil des Gebiets: Vorfall bleibt aktiv, mit Vermerk
        partial = env(event_type="warning.all_clear", kind="all_clear", stage=1, text="Entwarnung für Kassel.",
                      cells=(KASSEL,), notes=("all_clear_basis: Text",))
        self.feed(partial)
        self.assertEqual(self.sw(partial)["incident_id"], self.sw(start)["incident_id"])
        view = self.incident(start)
        self.assertEqual(view["status"], "active")
        self.assertIn("Teil", view["status_note"])
        # Entwarnung für das ganze Gebiet
        full = env(event_type="warning.all_clear", kind="all_clear", stage=1, text="Entwarnung. Gefahr vorüber.",
                   cells=(HESSEN, KASSEL), notes=("all_clear_basis: Text",))
        self.feed(full)
        self.assertEqual(self.incident(start)["state"], "official_all_clear")
        # Der andere Vorfall (anderer IId) ist davon nicht berührt
        self.assertEqual(self.incident(other)["state"], "active")

    def test_all_clear_goes_out_marked_where_the_channel_sends_without_approval(self):
        self.hub.config.mode = "automatic"
        self.hub.dispatcher.save_routes({2: ["dab"], 4: ["dab"]}, [2], "op")   # Kanal 4 nur nach Freigabe
        start = env(text=TEXT)
        clear = env(event_type="warning.all_clear", kind="all_clear", stage=1, text="Entwarnung. Gefahr vorüber.",
                    notes=("all_clear_basis: Text",))
        self.feed(start, clear)
        clears = {c["channel"]: c for c in self.candidates("kind = 'all_clear'")}
        self.assertEqual({ch: c["state"] for ch, c in clears.items()}, {2: "accepted_by_transport", 4: "held"})
        self.assertEqual(self.reasons(clears[4]), ["channel_manual"])
        self.assertTrue(clears[2]["text"].startswith("DAB/ASA "))
        self.assertIn("ENTWARNUNG", clears[2]["text"])
        self.assertEqual([ch for text, ch in self.sent if "ENTWARNUNG" in text], [2])

    def test_b10_same_incident_id_alone_never_merges(self):
        a = env(text=TEXT, ensemble="10BC", iid=5)
        b = env(text=TEXT, ensemble="20AA", iid=5)                      # anderes Ensemble, gleicher IId
        c = env(text=TEXT, ensemble="10BC", iid=5, cells=(KASSEL,))     # gleicher IId, anderes Gebiet
        self.feed(a, b, c)
        incidents = {self.sw(x)["incident_id"] for x in (a, b, c)}
        self.assertEqual(len(incidents), 3)
        # ähnlicher Text + überlappendes Gebiet: als mögliche Dublette vorgemerkt, nicht zusammengeführt
        rows = self.hub.store.all("SELECT * FROM correlations WHERE other_kind = 'incident'")
        self.assertTrue(rows)
        self.assertTrue(all(r["state"] == "possible" for r in rows))
        pairs = {(r["source_warning_id"], r["other_id"]) for r in rows}
        self.assertIn((self.sw(b)["id"], self.sw(a)["incident_id"]), pairs)
        self.assertNotIn((self.sw(c)["id"], self.sw(a)["incident_id"]), pairs)   # Gebiete überlappen nicht

    def test_identical_repeat_is_one_incident_but_other_text_splits(self):
        first = env(text=TEXT, minutes_ago=10)
        repeat = env(text=TEXT, minutes_ago=5)
        self.feed(first, repeat)
        self.assertEqual(self.sw(repeat)["incident_id"], self.sw(first)["incident_id"])
        self.assertEqual(self.sw(repeat)["link_reason"], "identical_repeat")
        self.assertEqual(len(self.candidates()), 1)                     # keine zweite Meldung
        alert = str(uuid.uuid4())
        self.feed(env(alert, 1))
        different = env(alert, 2, "warning.updated", text="Bombenfund in Offenbach. Evakuierung ab 14 Uhr.")
        self.feed(different)
        self.assertNotEqual(self.sw(different)["incident_id"], self.sw(first)["incident_id"])
        self.assertEqual(self.sw(different)["link_reason"], "split_text_differs")

    def test_followup_stage_joins_the_incident_and_becomes_an_update(self):
        start = env(text=TEXT, minutes_ago=20)
        update = env(text="Der Brand ist unter Kontrolle. Fenster weiter geschlossen halten.", stage=1,
                     kind="update", minutes_ago=1)
        self.feed(start, update)
        self.assertEqual(self.sw(update)["incident_id"], self.sw(start)["incident_id"])
        self.assertEqual(self.sw(update)["link_reason"], "incident_followup")
        self.assertEqual(self.incident(start)["status"], "updated")
        states = [(c["kind"], c["state"]) for c in self.candidates()]
        self.assertEqual(states, [("alert", "superseded"), ("update", "candidate")])

    def test_test_stage_does_not_join_a_real_incident(self):
        real = env(text=TEXT)
        test = env(text="Probealarm. Es besteht keine Gefahr.", stage=7, test_status="test")
        self.feed(real, test)
        self.assertNotEqual(self.sw(real)["incident_id"], self.sw(test)["incident_id"])

    def test_replay_never_links_to_live(self):
        live = env(text=TEXT)
        replay = env(text=TEXT, mode="replay")
        self.feed(live, replay)
        self.assertNotEqual(self.sw(live)["incident_id"], self.sw(replay)["incident_id"])

    def test_function_test_is_stored_flagged_and_never_becomes_a_message(self):
        """Bundesweiter ASA-Funktionstest: echte Meldung für Paris, alle fünf Minuten, ohne Text."""
        self.hub.config.mode = "automatic"
        envelopes = []
        for index in range(40):
            alert = str(uuid.uuid4())
            envelopes.append(env(alert, 1, cells=(PARIS,), iid=15, service="10C4", minutes_ago=200 - index * 5,
                                 notes=("asa_function_test",)))
            envelopes.append(env(alert, 2, "warning.transmission_ended", cells=(PARIS,), iid=15, service="10C4",
                                 minutes_ago=199.5 - index * 5,
                                 notes=("asa_function_test", "transmission_ended_is_not_an_all_clear")))
        self.feed(*envelopes)
        self.assertEqual(self.candidates(), [])
        self.assertEqual(self.sent, [])
        rows = self.hub.store.all("SELECT relevance, function_test FROM source_warnings")
        self.assertEqual({(r["relevance"], r["function_test"]) for r in rows}, {("outside", 1)})
        self.assertEqual(self.hub.current_incidents(), [])
        self.assertEqual(len(self.hub.incidents(scope="tests")), 1)      # Wiederholungen: ein Vorfall
        self.assertEqual(self.hub.incidents(scope="relevant"), [])
        gateway = self.hub.store.one("SELECT * FROM gateways WHERE gateway_id = 'gw-a'")
        self.assertEqual(gateway["last_function_test_at"], envelopes[-1]["observed_at"])   # Lebenszeichen
        self.assertIn("Funktionstest", commands.status_text(self.hub))
        # Der Hinweis ersetzt die Gebietsprüfung nicht: mit einem Gebiet in Hessen zählt das Gebiet
        inside = env(text=TEXT, iid=3, notes=("asa_function_test",))
        self.feed(inside)
        self.assertEqual(self.sw(inside)["relevance"], "intersects")
        self.assertEqual(len(self.candidates()), 1)

    def test_retention_removes_function_tests_first(self):
        test = env(cells=(PARIS,), notes=("asa_function_test",))
        outside = env(cells=(PARIS,), iid=3)
        relevant = env(text=TEXT, iid=4)
        self.feed(test, outside, relevant)
        self.hub.store.execute("UPDATE source_warnings SET created_at = ?", (ts(3 * 24 * 60),))
        self.hub.store.execute("UPDATE incidents SET created_at = ?", (ts(3 * 24 * 60),))
        self.assertEqual(self.hub.processor.prune(), {"function_test": 1, "irrelevant": 0, "other": 0})
        self.assertIsNone(self.sw(test))
        self.assertIsNotNone(self.sw(outside))
        self.hub.store.execute("UPDATE source_warnings SET created_at = ?", (ts(20 * 24 * 60),))
        self.assertEqual(self.hub.processor.prune(), {"function_test": 0, "irrelevant": 1, "other": 0})
        self.assertIsNone(self.sw(outside))
        self.assertIsNotNone(self.sw(relevant))                          # Warnungen der Zielregion bleiben
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 1)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM incidents"), 1)
        self.hub.store.execute("UPDATE source_warnings SET created_at = ?", (ts(400 * 24 * 60),))
        self.assertEqual(self.hub.processor.prune()["other"], 1)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 0)

    def test_retention_works_inside_an_endless_chain_of_function_tests(self):
        """Der Funktionstest wiederholt sich ohne Ende und bildet einen Vorfall: Alte Meldungen müssen trotzdem weg."""
        tests = [env(cells=(PARIS,), iid=15, notes=("asa_function_test",), minutes_ago=m) for m in (20, 15, 10)]
        self.feed(*tests)
        self.assertEqual(len({self.sw(t)["incident_id"] for t in tests}), 1)
        for old in tests[:2]:
            self.hub.store.execute("UPDATE source_warnings SET created_at = ? WHERE alert_id = ?",
                                   (ts(3 * 24 * 60), old["alert_id"]))
        self.assertEqual(self.hub.processor.prune()["function_test"], 2)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings"), 1)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 1)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM incidents"), 1)   # der Vorfall lebt weiter
        self.assertIsNotNone(self.sw(tests[2]))

    def test_other_ensemble_reference_and_join_during_sustain(self):
        reference = env(stage=4, iid=2)
        reference["source"]["other_ensemble_id"] = "1234"
        reference["source"]["service_id"] = None
        reference["source"]["subchannel_id"] = None
        joined = env(stage=None, iid=None, kind="unknown", test_status="unknown", scope="unknown",
                     area_status="unknown", phase="sustain", text=TEXT, content="unknown",
                     notes=("joined_during_sustain",))
        self.feed(reference, joined)
        self.assertEqual(self.candidates("source_warning_id = %d" % self.sw(reference)["id"]), [])
        self.assertEqual(self.sw(joined)["relevance"], "unknown")

    def test_a_failing_event_does_not_block_the_queue(self):
        bad, good = env(text=TEXT), env(text=TEXT, iid=9)
        self.post(bad)
        self.post(good)
        real = self.hub.processor._apply_original
        calls = {"n": 0}

        def flaky(envelope):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("kaputt")
            return real(envelope)

        with mock.patch.object(self.hub.processor, "_apply_original", side_effect=flaky), \
                self.assertLogs("warnhub", level="ERROR"):
            self.hub.tick()
        outcomes = [r["outcome"] for r in self.hub.store.all("SELECT outcome FROM events ORDER BY seq")]
        self.assertTrue(outcomes[0].startswith("error"))
        self.assertEqual(outcomes[1], "applied")
        self.assertIsNone(self.sw(bad))                                  # nichts Halbes gespeichert

    def test_disabled_mode_stores_but_does_not_process(self):
        self.hub.config.mode = "disabled"
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.assertIsNone(self.sw(envelope))
        self.assertEqual(self.hub.store.scalar("SELECT outcome FROM events"), "source_disabled")


def online(**kw):
    """Eine Onlinewarnung, wie sie die laufende Abfrage liefert."""
    item = {"id": "mow.DE-HE-F-123", "provider": "MoWaS", "title": "Großbrand in Frankfurt-Höchst",
            "description": "Fenster und Türen geschlossen halten. Meiden Sie den Bereich.",
            "ars": ["06412"], "msg_type": "alert", "sent": ts(1), "expires": None}
    item.update(kw)
    return item


class CorrelationTests(HubCase):
    MODE = "automatic"

    def test_b09_similar_online_warning_is_a_possible_duplicate_and_holds_the_broadcast(self):
        self.hub.processor.sync_online([online()])
        envelope = env(text=TEXT)
        self.feed(envelope)
        rows = self.hub.store.all("SELECT * FROM correlations")
        self.assertEqual([(r["other_kind"], r["state"], r["reason"]) for r in rows],
                         [("incident", "possible", "text_and_area")])
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("possible_duplicate", self.reasons(candidate))
        self.assertEqual(self.sent, [])
        # Beide Originale bleiben erhalten, nichts wird zusammengeführt
        self.assertEqual(self.sw(envelope)["text"], TEXT)
        mirrored = self.hub.store.one("SELECT * FROM source_warnings WHERE transport = 'online'")
        self.assertEqual(mirrored["headline"], "Großbrand in Frankfurt-Höchst")
        self.assertNotEqual(mirrored["incident_id"], self.sw(envelope)["incident_id"])

    def test_b09_same_warning_via_two_sources_is_sent_once_per_channel(self):
        """Gleiche CAP-Kennung: ein Vorfall. Was über die eine Quelle raus ist, geht über die andere nicht nochmal."""
        self.hub.dispatcher.save_routes({2: ["dab", "mowas"]}, [2], "op")
        self.hub.processor.sync_online([online()])
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].startswith("MoWaS "))
        envelope = env(text=TEXT, cap="mow.DE-HE-F-123")
        self.feed(envelope)
        mirrored = self.hub.store.one("SELECT * FROM source_warnings WHERE transport = 'online'")
        self.assertEqual(self.sw(envelope)["incident_id"], mirrored["incident_id"])
        self.assertEqual(self.sw(envelope)["link_reason"], "cap_identifier")
        candidate = self.candidates("source_warning_id = %d" % self.sw(envelope)["id"])[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("already_sent_from_other_source", self.reasons(candidate))
        self.assertEqual(len(self.sent), 1)

    def test_b09_both_sources_arriving_together_still_give_one_broadcast(self):
        """Beide Quellen melden, bevor etwas gesendet ist: Es wird trotzdem nur eine Fassung von selbst gesendet."""
        self.hub.dispatcher.save_routes({2: ["dab", "mowas"]}, [2], "op")
        self.hub.processor.sync_online([online()])                       # freigegeben, noch nicht gesendet
        envelope = env(text=TEXT, cap="mow.DE-HE-F-123")
        self.feed(envelope)                                              # ein Durchlauf verarbeitet und sendet
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].startswith("MoWaS "))
        held = self.candidates("source_warning_id = %d" % self.sw(envelope)["id"])[0]
        self.assertEqual(held["state"], "held")
        self.assertIn("already_sent_from_other_source", self.reasons(held))
        # umgekehrte Reihenfolge: DAB+ zuerst, dann die Onlinequelle. Die amtliche Fassung der
        # Onlinequelle geht trotzdem raus: Eine Meldung über DAB+ hält sie nie auf.
        self.sent.clear()
        other = env(text="Bombenfund in Offenbach am Mainufer. Evakuierung der Innenstadt ab 14 Uhr.",
                    cap="mow.DE-HE-OF-9", iid=6)
        self.post(other)
        self.hub.processor.process_pending()
        self.hub.processor.sync_online([online(), online(
            id="mow.DE-HE-OF-9", title="Bombenfund in Offenbach am Mainufer",
            description="Evakuierung der Innenstadt ab 14 Uhr.", ars=["06413"])])
        self.hub.tick()
        self.assertEqual([text.split(" ")[0] for text, _ in self.sent], ["DAB/ASA", "MoWaS"])
        both = self.hub.store.all("SELECT DISTINCT incident_id FROM source_warnings WHERE cap_identifier = ?",
                                  ("mow.DE-HE-OF-9",))
        self.assertEqual(len(both), 1)                                   # ein Vorfall, eine Kennung

    def test_b09_dab_after_the_legacy_collective_broadcast_waits_for_review(self):
        self.hub.processor.sync_online([online(ars=[])], complete=False)    # nur gespiegelt, ohne Gebiet
        self.hub.store.set_meta("legacy_online_broadcast_at", ts(-1))
        self.feed(env(text=TEXT, cap="mow.DE-HE-F-123"))
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("already_broadcast_online", self.reasons(candidate))
        self.assertEqual(self.sent, [])

    def test_unrelated_online_warning_does_not_hold_anything(self):
        self.hub.processor.sync_online([online(id="dwd:1", provider="DWD", title="Amtliche WARNUNG vor FROST",
                                               description="Es tritt leichter Frost auf.", ars=["06611"])])
        self.feed(env(text=TEXT))
        self.assertEqual(self.hub.store.all("SELECT * FROM correlations"), [])
        self.assertEqual(len(self.sent), 1)

    def test_policy_send_ignores_possible_duplicates(self):
        self.hub.config.duplicate_policy = "send"
        self.hub.processor.sync_online([online()])
        self.feed(env(text=TEXT))
        self.assertEqual(len(self.sent), 1)


# --------------------------------------------------------------------------- Kreise


class DistrictTests(unittest.TestCase):
    def setUp(self):
        self.districts = geo.Districts()

    def test_all_hessian_districts_are_present(self):
        self.assertEqual(len(self.districts.items), 27)                   # 21 Landkreise, 6 kreisfreie Städte
        self.assertEqual(sum(1 for d in self.districts.items if d.is_city), 6)
        self.assertIn("GeoBasis-DE / BKG", self.districts.source)
        self.assertEqual(self.districts.get("064400000000").name, "Wetteraukreis")
        self.assertEqual(self.districts.get("06415").title, "Stadt Hanau")

    def test_point_lookup(self):
        for lat, lon, expected in ((50.11, 8.68, "Stadt Frankfurt am Main"), (50.33, 8.75, "Wetteraukreis"),
                                   (50.13, 8.92, "Stadt Hanau"), (51.31, 9.48, "Stadt Kassel"),
                                   (50.55, 9.68, "Kreis Fulda")):
            self.assertEqual(self.districts.of_point(lat, lon).title, expected)
        self.assertIsNone(self.districts.of_point(48.86, 2.29))           # Paris
        self.assertIsNone(self.districts.of_point(50.0, 8.27))            # Mainz, knapp außerhalb

    def test_name_lookup_needs_an_unambiguous_district(self):
        cases = {"Wetteraukreis": "06440", "wetterau": "06440", "Kreis Offenbach": "06438",
                 "Landkreis Kassel": "06633", "Stadt Kassel": "06611", "lkr giessen": "06531",
                 "Bergstraße": "06431", "Main-Kinzig": "06435"}
        for query, ars in cases.items():
            self.assertEqual(self.districts.lookup(query).ars, ars, query)
        for query in ("Kassel", "Xy", "", "Kreis Paris"):                 # Stadt oder Landkreis Kassel?
            self.assertIsNone(self.districts.lookup(query), query)

    def test_touching_and_region_from_districts(self):
        cell = {"type": "MultiPolygon", "coordinates": [[HESSEN[1]]]}
        names = [d.name for d in self.districts.touching(cell)]
        self.assertIn("Frankfurt am Main", names)
        self.assertIn("Wetteraukreis", names)
        self.assertNotIn("Kassel", names)
        region = self.districts.region(["06440", "Main-Kinzig-Kreis", "gibt es nicht"])
        self.assertEqual(region.name, "Wetteraukreis/Main-Kinzig-Kreis")
        friedberg = {"type": "Polygon", "coordinates": [[[8.7, 50.3], [8.8, 50.3], [8.8, 50.36], [8.7, 50.36], [8.7, 50.3]]]}
        kassel = {"type": "MultiPolygon", "coordinates": [[KASSEL[1]]]}
        self.assertEqual(geo.relevance("coded", "known", friedberg, region)[0], geo.INTERSECTS)
        self.assertEqual(geo.relevance("coded", "known", kassel, region)[0], geo.OUTSIDE)
        self.assertIsNone(self.districts.region(["gibt es nicht"]))

    def test_nina_key_of_main_kinzig_includes_hanau(self):
        """NINA führt Hanau (kreisfrei seit 2026) weiter unter dem Main-Kinzig-Kreis."""
        geometry = self.districts.geometry_for(["064350000000"], online=True)
        self.assertTrue(geo.point_in_geometry(50.13, 8.92, geometry, tolerance_km=0))      # Hanau
        self.assertFalse(geo.point_in_geometry(50.13, 8.92,
                                               self.districts.geometry_for(["06435"]), tolerance_km=0))
        self.assertIsNone(self.districts.geometry_for(["99999"]))

    def test_region_of_single_districts_in_the_hub(self):
        hub = WarnHub(HubConfig(enabled=True, db_path=":memory:", region_districts=["Wetteraukreis"]))
        self.addCleanup(hub.store.close)
        self.assertEqual((hub.region.name, hub.region_error), ("Wetteraukreis", ""))
        broken = WarnHub(HubConfig(enabled=True, db_path=":memory:", region_districts=["Atlantis"]))
        self.addCleanup(broken.store.close)
        self.assertEqual(broken.region.name, "Hessen")
        self.assertIn("regionDistricts", broken.region_error)


# --------------------------------------------------------------------------- Kanal-Übersicht


class RoutingTests(HubCase):
    MODE = "automatic"

    def test_overview_is_seeded_once_from_the_config(self):
        self.assertEqual(self.hub.dispatcher.routes(), {2: {"dab"}, 7: {"dab_test"}})
        self.assertEqual(self.hub.dispatcher.autos(), {2})
        self.hub.dispatcher.save_routes({}, [], "op")
        self.hub.dispatcher.seed_routes()                                 # ein Neustart füllt nichts wieder auf
        self.assertEqual(self.hub.dispatcher.routes(), {})

    def test_saving_replaces_the_overview_and_ignores_unknown_values(self):
        self.hub.dispatcher.save_routes({0: ["mowas", "katwarn", "unsinn"], 5: ["dab", "dwd"], 9: ["dab"]},
                                        [5, 9], "admin")
        self.assertEqual(self.hub.dispatcher.routes(), {0: {"mowas", "katwarn"}, 5: {"dab", "dwd"}})
        self.assertEqual(self.hub.dispatcher.autos(), {5})
        self.assertEqual(self.hub.online_sources_wanted(), ["mowas", "katwarn", "dwd"])
        audit = self.hub.store.one("SELECT * FROM audit WHERE action = 'routes_saved'")
        self.assertEqual(audit["actor"], "admin")

    def test_each_source_goes_only_to_its_ticked_channels(self):
        self.hub.dispatcher.save_routes({0: ["mowas"], 3: ["dab"], 5: ["mowas", "katwarn", "dab", "dwd"]},
                                        [0, 3, 5], "op")
        self.feed(env(text=TEXT))
        self.assertEqual(sorted(ch for _, ch in self.sent), [3, 5])
        self.sent.clear()
        self.hub.processor.sync_online([
            online(title="Bombenfund in Offenbach", description="Evakuierung im Umkreis von 500 Metern.",
                   ars=["06413"]),
            online(id="kat.1", provider="Katwarn", title="Stromausfall in Darmstadt", description="", ars=["06411"]),
            online(id="biw.1", provider="BIWAPP", title="Trinkwasser abkochen in Gießen", description="",
                   ars=["06531"]),
        ])
        self.hub.tick()
        by_channel = {}
        for text, channel in self.sent:
            by_channel.setdefault(channel, []).append(text.split(" ", 1)[0])
        self.assertEqual(by_channel, {0: ["MoWaS"], 5: ["MoWaS", "Katwarn"]})   # BIWAPP ("NINA übrige") nirgends angehakt
        self.assertTrue(all(utf8_len(text) <= 200 for text, _ in self.sent))

    def test_adoption_on_a_test_channel_without_touching_the_public_channel(self):
        """Einführung: im Testkanal geht alles von selbst raus, im öffentlichen Kanal nur nach Freigabe."""
        self.hub.dispatcher.save_routes({0: ["mowas", "dab"], 5: ["mowas", "katwarn", "nina", "dwd", "dab", "dab_test"]},
                                        [5], "op")
        self.feed(env(text=TEXT))
        self.assertEqual([ch for _, ch in self.sent], [5])
        public = self.candidates("channel = 0")[0]
        self.assertEqual(public["state"], "held")
        self.assertEqual(self.reasons(public), ["channel_manual"])
        self.assertEqual(self.hub.dispatcher.approve(public["id"], "op", public["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(sorted(ch for _, ch in self.sent), [0, 5])
        # Testwarnungen des Senders: nur im Kanal mit dem Haken; dort ohne Freigabe, weil der Kanal so eingestellt ist
        self.sent.clear()
        self.feed(env(text="Probealarm. Es besteht keine Gefahr.", stage=7, test_status="test", iid=9))
        test = self.candidates("kind = 'alert' AND text LIKE '%TEST %'")
        self.assertEqual([(c["channel"], c["state"]) for c in test], [(5, "accepted_by_transport")])
        self.assertEqual([ch for _, ch in self.sent], [5])
        self.sent.clear()
        # Replay-Daten gehen auch im Testkanal nie raus
        self.feed(env(text=TEXT, mode="replay", iid=3))
        self.assertEqual(self.sent, [])

    def test_unticking_withdraws_waiting_messages_and_ticking_adds_them_for_running_warnings(self):
        self.hub.dispatcher.save_routes({2: ["dab"]}, [], "op")           # Kanal 2 nur nach Freigabe
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.assertEqual([(c["channel"], c["state"]) for c in self.candidates()], [(2, "held")])
        self.hub.dispatcher.save_routes({4: ["dab"]}, [4], "op")
        self.hub.dispatcher.reevaluate_open()
        self.hub.tick()
        states = {c["channel"]: c["state"] for c in self.candidates()}
        self.assertEqual(states, {2: "superseded", 4: "accepted_by_transport"})
        self.assertEqual([ch for _, ch in self.sent], [4])
        old = self.candidates("channel = 2")[0]
        self.assertTrue(self.hub.dispatcher.approve(old["id"], "op", old["text_sha256"]))   # nicht mehr freizugeben
        # wieder angehakt: für die laufende Warnung entsteht ein neuer Kandidat
        self.hub.dispatcher.save_routes({2: ["dab"], 4: ["dab"]}, [4], "op")
        self.hub.dispatcher.reevaluate_open()
        self.assertEqual([c["state"] for c in self.candidates("channel = 2")], ["held"])
        self.assertEqual(len(self.sent), 1)                               # im Kanal 4 nichts doppelt


# --------------------------------------------------------------------------- Onlinequellen


class OnlineSourceTests(HubCase):
    MODE = "automatic"

    def setUp(self):
        super().setUp()
        self.hub.dispatcher.save_routes({2: ["mowas", "katwarn", "nina", "dwd", "dab"]}, [2], "op")

    def online_sw(self, warning_id="mow.DE-HE-F-123"):
        return self.hub.store.one("SELECT * FROM source_warnings WHERE transport = 'online' AND alert_id = ?",
                                  (warning_id,))

    def sync(self, *items, complete=True):
        stats = self.hub.processor.sync_online(list(items), complete=complete)
        self.hub.tick()
        return stats

    def test_warning_is_stored_like_any_other_with_the_area_of_its_districts(self):
        stats = self.sync(online(ars=["064120000000", "06413"]))
        self.assertEqual(stats, {"new": 1, "changed": 0, "unchanged": 0, "ended": 0})
        sw = self.online_sw()
        self.assertEqual((sw["gateway_id"], sw["revision"], sw["mode"], sw["kind"], sw["relevance"]),
                         ("MoWaS", 1, "live", "alert", "intersects"))
        self.assertEqual(json.loads(sw["area_codes"]), ["ARS:06412", "ARS:06413"])
        self.assertTrue(geo.point_in_geometry(50.11, 8.68, json.loads(sw["geometry"]), tolerance_km=0))
        self.assertIn("Fenster und Türen", sw["text"])                    # Beschreibung bleibt für die Abfrage
        text, channel = self.sent[0]
        short_id = self.hub.store.scalar("SELECT short_id FROM incidents WHERE id = ?", (sw["incident_id"],))
        self.assertEqual(text, f"MoWaS {short_id}: Frankfurt am Main/Offenbach am Main: Großbrand in Frankfurt-Höchst")
        self.assertEqual(channel, 2)
        self.assertLessEqual(utf8_len(text), 200)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events WHERE gateway_id = 'MoWaS'"), 1)

    def test_area_label_summarises_many_districts(self):
        label = self.hub.processor.area_label
        self.sync(online(ars=["06440"]))
        self.assertEqual(label(self.online_sw()), "Wetteraukreis")
        codes = [d.ars for d in self.hub.districts.items if d.ars != "06415"]
        self.sync(online(id="w2", ars=codes[:9]), online(id="w3", ars=codes), online())
        many = label(self.online_sw("w2"))                               # Namen, soweit sie passen, dann die Zahl
        self.assertTrue(many.startswith("Darmstadt/Frankfurt am Main/Offenbach am Main/Wiesbaden/Kr. Bergstraße"))
        self.assertRegex(many, r" \+\d$")
        self.assertLessEqual(utf8_len(many), 90)
        self.assertEqual(label(self.online_sw("w2"), True), "9 Kreise in Hessen")
        self.assertEqual(label(self.online_sw("w3")), "ganz Hessen")
        # Eine lange Überschrift wird nicht gekürzt: lieber die knappe Gebietsangabe
        long_title = ("Trinkwasser im gesamten Versorgungsgebiet verunreinigt – Wasser vor Gebrauch abkochen "
                      "und Hinweise der Stadtwerke beachten")
        self.sync(online(id="w4", ars=codes[:9], title=long_title), online(id="w2", ars=codes[:9]),
                  online(id="w3", ars=codes), online())
        message_text = self.candidates("source_warning_id = %d" % self.online_sw("w4")["id"])[0]["text"]
        self.assertIn(": 9 Kreise in Hessen: Trinkwasser", message_text)
        self.assertLessEqual(utf8_len(message_text), 200)

    def test_repeated_polls_send_nothing_new_and_changes_are_updates(self):
        self.sync(online())
        self.assertEqual(self.sync(online())["unchanged"], 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.online_sw()["revision"], 1)
        stats = self.sync(online(title="Großbrand in Frankfurt-Höchst gelöscht – Fenster wieder öffnen",
                                 msg_type="update"))
        self.assertEqual(stats["changed"], 1)
        self.assertEqual(self.online_sw()["revision"], 2)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("UPDATE ", self.sent[1][0])
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events WHERE gateway_id = 'MoWaS'"), 2)

    def test_dropping_out_of_the_list_is_not_an_all_clear(self):
        self.sync(online())
        self.assertEqual(self.sync(complete=False)["ended"], 0)           # Abfrage unvollständig: nichts folgern
        self.assertIsNone(self.online_sw()["ended_at"])
        self.assertEqual(self.sync()["ended"], 1)
        row = self.hub.store.one("SELECT * FROM incidents WHERE id = ?", (self.online_sw()["incident_id"],))
        view = self.hub.incident_view(row)
        self.assertEqual(view["state"], "active")
        self.assertIn("Nicht mehr gelistet; keine Entwarnung", view["state_note"])
        self.assertEqual(len(self.sent), 1)
        self.sync(online())                                               # taucht wieder auf: kein zweites Mal senden
        self.assertIsNone(self.online_sw()["ended_at"])
        self.assertEqual(len(self.sent), 1)

    def test_official_cancel_is_an_all_clear_and_is_sent_like_any_other_message(self):
        self.sync(online())
        self.sync(online(title="Entwarnung: Großbrand in Frankfurt-Höchst", msg_type="cancel"))
        row = self.hub.store.one("SELECT * FROM incidents WHERE id = ?", (self.online_sw()["incident_id"],))
        self.assertEqual(self.hub.incident_view(row)["state"], "official_all_clear")
        clear = self.candidates("kind = 'all_clear'")[0]
        self.assertEqual(clear["state"], "accepted_by_transport")
        self.assertIn("ENTWARNUNG ", clear["text"])
        self.assertEqual(len(self.sent), 2)
        self.assertIn("ENTWARNUNG ", self.sent[1][0])
        # In einem Kanal ohne „ohne Freigabe senden“ wartet sie wie jede andere Meldung
        self.hub.dispatcher.save_routes({2: ["mowas"]}, [], "op")
        self.sync(online(title="Entwarnung: Großbrand in Frankfurt-Höchst", msg_type="cancel"),
                  online(id="mow.2", title="AUFHEBUNG: Bombenfund in Kassel", ars=["06611"], msg_type="cancel"))
        waiting = self.candidates("kind = 'all_clear' AND state = 'held'")
        self.assertEqual([self.reasons(c) for c in waiting], [["channel_manual"]])
        self.assertEqual(len(self.sent), 2)

    def test_warnings_that_were_issued_long_ago_are_not_sent_on_first_sight(self):
        self.sync(online(sent=ts(180)))
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("stale_event", self.reasons(candidate))
        self.assertEqual(self.sent, [])

    def test_weather_warnings_do_not_repeat_when_the_area_moves(self):
        frost = dict(id="dwd:frost", provider="DWD", title="Amtliche WARNUNG vor FROST", description="Leichter Frost.")
        self.sync(online(**frost, ars=["06440", "06435"]))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].startswith("DWD "))
        self.sync(online(**frost, ars=["06440", "06435", "06631", "06535"]))
        self.assertEqual(self.online_sw("dwd:frost")["revision"], 2)      # gespeichert …
        self.assertEqual(len(self.sent), 1)                               # … aber keine neue Funknachricht

    def test_same_weather_headline_after_a_gap_is_a_new_warning(self):
        """Der DWD-Schlüssel ist die Überschrift: Die nächste Warnlage gleichen Namens muss wieder gesendet werden."""
        rain = dict(id="dwd:regen", provider="DWD", title="Amtliche WARNUNG vor DAUERREGEN", description="Regen.",
                    ars=["06532", "06631"], severity=2)
        self.sync(online(**rain))
        self.assertEqual(len(self.sent), 1)
        self.sync(online(**rain))                                         # läuft weiter: nichts Neues
        self.sync()                                                       # nicht mehr gelistet
        first = self.online_sw("dwd:regen")
        self.assertIsNotNone(first["ended_at"])
        # kurze Lücke (unter weather_gap_min): dieselbe Warnlage, keine zweite Meldung
        self.hub.store.execute("UPDATE source_warnings SET last_observed_at = ? WHERE id = ?", (ts(20), first["id"]))
        self.sync(online(**rain))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings"), 1)
        # zwei Tage später dieselbe Überschrift: neue Warninstanz, neuer Vorfall, neue Meldung
        self.sync()
        self.hub.store.execute("UPDATE source_warnings SET last_observed_at = ? WHERE id = ?", (ts(2880), first["id"]))
        self.sync(online(**dict(rain, ars=["06440"])))
        rows = self.hub.store.all("SELECT * FROM source_warnings ORDER BY id")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["alert_id"], "dwd:regen")
        self.assertTrue(rows[1]["alert_id"].startswith("dwd:regen@"))
        self.assertNotEqual(rows[0]["incident_id"], rows[1]["incident_id"])
        self.assertEqual((rows[1]["revision"], rows[1]["ended_at"]), (1, None))
        self.assertIsNotNone(self.hub.store.one("SELECT ended_at FROM source_warnings WHERE id = ?",
                                                (first["id"],))["ended_at"])
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Wetteraukreis: Amtliche WARNUNG vor DAUERREGEN", self.sent[1][0])
        self.assertNotIn("UPDATE", self.sent[1][0])
        self.assertEqual(self.candidates()[-1]["state"], "accepted_by_transport")   # nicht als Dublette angehalten
        # die neue Warnlage läuft weiter und wandert: gespeichert, aber keine dritte Meldung
        self.sync(online(**dict(rain, ars=["06440", "06435"])))
        self.assertEqual(self.hub.store.one("SELECT revision FROM source_warnings WHERE id = ?",
                                            (rows[1]["id"],))["revision"], 2)
        self.assertEqual((len(self.sent), self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings")), (2, 2))
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events WHERE gateway_id = 'DWD'"), 3)

    def test_other_online_sources_keep_their_identifier_after_a_gap(self):
        self.sync(online())
        self.sync()
        self.hub.store.execute("UPDATE source_warnings SET last_observed_at = ?", (ts(2880),))
        self.sync(online())                                               # amtliche Kennung: dieselbe Warnung
        self.assertEqual((self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings"), len(self.sent)), (1, 1))

    def test_weather_warnings_need_the_minimum_level_chosen_for_the_channel(self):
        """Je Kanal eine Mindeststufe: Der öffentliche Kanal bekommt erst Unwetter, der Testkanal alles."""
        self.hub.dispatcher.save_routes({0: ["dwd"], 5: ["dwd"]}, [0, 5], "op", dwd_min={0: 3, 5: 1})
        self.assertEqual(self.hub.dispatcher.dwd_mins(), {0: 3, 5: 1})
        frost = dict(id="dwd:frost", provider="DWD", title="Amtliche WARNUNG vor FROST", ars=["06440"], severity=1)
        storm = dict(id="dwd:sturm", provider="DWD", title="Amtliche UNWETTERWARNUNG vor ORKANBÖEN", ars=["06440"],
                     severity=3)
        heat = dict(id="dwd:hitze", provider="DWD", title="Amtliche WARNUNG vor HITZE", ars=["06440"], severity=0)
        self.sync(online(**frost), online(**storm), online(**heat))
        by_channel = {}
        for text, channel in self.sent:
            by_channel.setdefault(channel, []).append(text.split(": ")[-1])
        self.assertEqual(sorted(by_channel[5]), ["Amtliche UNWETTERWARNUNG vor ORKANBÖEN", "Amtliche WARNUNG vor FROST",
                                                 "Amtliche WARNUNG vor HITZE"])
        self.assertEqual(by_channel[0], ["Amtliche UNWETTERWARNUNG vor ORKANBÖEN"])   # unbekannte Stufe zählt als unterste
        self.assertEqual(self.online_sw("dwd:sturm")["severity"], 3)
        # Die Lage verschärft sich: aus der Wetterwarnung wird markantes Wetter, dann Unwetter
        self.sent.clear()
        self.sync(online(**dict(frost, severity=2)), online(**storm), online(**heat))
        self.assertEqual(self.sent, [])
        self.sync(online(**dict(frost, severity=3)), online(**storm), online(**heat))
        self.assertEqual([(text.split(": ")[-1], ch) for text, ch in self.sent], [("Amtliche WARNUNG vor FROST", 0)])
        self.assertEqual(self.online_sw("dwd:frost")["revision"], 3)

    def test_raising_the_minimum_level_withdraws_waiting_weather_messages(self):
        self.hub.dispatcher.save_routes({0: ["dwd", "mowas"]}, [], "op")              # Kanal 0 nur nach Freigabe
        self.sync(online(id="dwd:frost", provider="DWD", title="Amtliche WARNUNG vor FROST", ars=["06440"],
                         severity=1), online())
        self.assertEqual(sorted(c["state"] for c in self.candidates()), ["held", "held"])
        self.hub.dispatcher.save_routes({0: ["dwd", "mowas"]}, [], "op", dwd_min={0: 3})
        self.hub.dispatcher.reevaluate_open()
        states = {c["text"].split(" ")[0]: c["state"] for c in self.candidates()}
        self.assertEqual(states, {"DWD": "superseded", "MoWaS": "held"})              # andere Quellen unberührt
        frost = self.candidates("text LIKE 'DWD %'")[0]
        self.assertTrue(self.hub.dispatcher.approve(frost["id"], "op", frost["text_sha256"]))

    def test_unticked_sources_and_areas_outside_the_region_stay_silent(self):
        self.hub.dispatcher.save_routes({2: ["mowas"]}, [2], "op")
        self.sync(online(id="kat.1", provider="Katwarn", title="Stromausfall in Darmstadt", ars=["06411"]))
        self.assertEqual((self.candidates(), self.sent), ([], []))
        self.assertIsNotNone(self.online_sw("kat.1"))                     # gespeichert und sichtbar bleibt sie
        self.sync(online(id="x", ars=[]), online(id="kat.1", provider="Katwarn",
                                                 title="Stromausfall in Darmstadt", ars=["06411"]))
        unknown = self.candidates()[0]                                    # ohne Kreis: Gebiet unbekannt
        self.assertEqual(unknown["state"], "held")
        self.assertIn("area_unknown", self.reasons(unknown))

    def test_region_of_single_districts_filters_online_warnings(self):
        hub = WarnHub(HubConfig(enabled=True, db_path=":memory:", mode="automatic", min_interval_s=0,
                                region_districts=["Wetteraukreis"]), send_fn=self._send)
        self.addCleanup(hub.store.close)
        hub.dispatcher.save_routes({2: ["mowas"]}, [2], "op")
        hub.processor.sync_online([online(id="a", ars=["06611"], title="Bombenfund in Kassel"),
                                   online(id="b", ars=["06440"], title="Chemieunfall in Friedberg")])
        hub.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Friedberg", self.sent[0][0])

    def test_incomplete_mirror_only_adds_to_what_is_known(self):
        self.sync(online(ars=["06412", "06413"]))
        stats = self.sync(online(ars=["06412"], description=""), complete=False)   # ein Kreis, ohne Beschreibung
        self.assertEqual(stats["unchanged"], 1)
        self.assertEqual(json.loads(self.online_sw()["area_codes"]), ["ARS:06412", "ARS:06413"])

    def test_queries_by_id_work_for_online_warnings(self):
        self.sync(online())
        short_id = self.hub.store.scalar("SELECT short_id FROM incidents WHERE id = ?",
                                         (self.online_sw()["incident_id"],))
        summary = commands.handle(self.hub, short_id, is_dm=False)
        self.assertTrue(summary.startswith(f"MoWaS {short_id}: aktiv"))
        self.assertIn("wird von der Quelle gelistet", summary)
        details = commands.handle(self.hub, f"details {short_id}", is_dm=True)
        self.assertIn("(MoWaS)", details)
        self.assertIn("Fenster und Türen geschlossen halten", details)
        # Die Standortabfrage nennt Onlinewarnungen nicht doppelt (das tut die bestehende NINA-Abfrage)
        self.assertEqual(len(commands.location_lines(self.hub, 50.11, 8.68)), 1)

    def test_district_query_lists_local_dab_warnings_touching_the_district(self):
        frankfurt = env(text=TEXT)
        self.feed(frankfurt, env(text="Hochwasser an der Fulda. Uferbereiche meiden.", cells=(KASSEL,), iid=9))
        districts = self.hub.districts
        lines = commands.district_lines(self.hub, districts.get("06412"))
        self.assertEqual(len(lines), 2)
        self.assertIn("Großbrand", lines[0])
        lines = commands.district_lines(self.hub, districts.get("06633"))        # Landkreis Kassel
        self.assertIn("Fulda", lines[0])
        lines = commands.district_lines(self.hub, districts.get("06431"))        # Bergstraße
        self.assertEqual(len(lines), 1)
        self.assertIn("Keine DAB+-Warnung für Kreis Bergstraße", lines[0])
        self.assertIn("DAB-Empfang", lines[0])
        self.assertEqual(self.hub.districts_touched(self.sw(frankfurt))[0], "Stadt Frankfurt am Main")


# --------------------------------------------------------------------------- Nachrichtenaufbau


class MessageTests(unittest.TestCase):
    def test_b12_whole_message_counts_in_bytes_including_prefix_and_umlauts(self):
        built = message.build("W7F2", "alert", "actual", TEXT, "Raum Frankfurt am Main/Offenbach", 200)
        self.assertTrue(built.complete)
        self.assertEqual(built.bytes, len(built.text.encode("utf-8")))
        self.assertGreater(built.bytes, len(built.text))                 # Umlaute zählen doppelt
        self.assertLessEqual(built.bytes, 200)
        self.assertTrue(built.text.startswith("DAB/ASA W7F2: Raum Frankfurt am Main/Offenbach: Großbrand"))
        # genau an der Grenze: ein Byte weniger Budget kürzt satzweise, nie mitten im Wort
        tight = message.build("W7F2", "alert", "actual", TEXT, "Raum Frankfurt am Main/Offenbach", built.bytes - 1)
        self.assertFalse(tight.complete)
        self.assertLessEqual(tight.bytes, built.bytes - 1)
        self.assertTrue(tight.text.endswith("Volltext: !warning W7F2"))
        self.assertIn("Teilinfo", tight.text)
        for sentence in message.split_sentences(TEXT):
            self.assertTrue(sentence in tight.text or sentence in tight.dropped)

    def test_b12_test_marker_is_part_of_the_budget(self):
        text = "Übung: In Musterstadt kommt es zu Rauchentwicklung. Meiden Sie den Bereich."
        built = message.build("W7F2", "alert", "test", text, "Sendegebiet hr", 200)
        self.assertTrue(built.text.startswith("DAB/ASA W7F2: TEST Sendegebiet hr: Übung"))
        self.assertLessEqual(utf8_len(built.text), 200)
        self.assertIn("UPDATE ", message.build("W7F2", "update", "actual", text, "", 200).text)
        self.assertIn("TESTSTATUS UNKLAR ", message.build("W7F2", "alert", "unknown", text, "", 200).text)

    def test_b13_dropping_a_negation_condition_exception_or_time_is_a_critical_omission(self):
        base = "Im Stadtgebiet Hanau ist das Leitungswasser verunreinigt. " * 3
        for sentence in ("Trinken Sie das Wasser nicht.", "Abkochen genügt nur bei klarem Wasser.",
                         "Dies gilt außer für den Stadtteil Steinheim.", "Die Warnung gilt bis 18 Uhr.",
                         "Verlassen Sie das Haus erst, wenn die Sirenen Entwarnung geben."):
            built = message.build("W7F2", "alert", "actual", base + sentence, "Raum Hanau", 200)
            self.assertFalse(built.complete, sentence)
            self.assertIn("critical_omission", built.reasons, sentence)
            self.assertNotIn(sentence, built.text)
        harmless = message.build("W7F2", "alert", "actual", base + "Weitere Informationen folgen.", "Raum Hanau", 200)
        self.assertEqual(harmless.reasons, ["partial"])

    def test_nothing_is_sent_when_not_even_one_sentence_fits(self):
        built = message.build("W7F2", "alert", "actual", "A" * 300 + ". Kurz.", "Raum Hanau", 200)
        self.assertFalse(built.ok)
        self.assertEqual(built.reasons, ["over_budget", "no_safe_minimum"])
        self.assertFalse(message.build("W7F2", "alert", "actual", None, "", 200).ok)

    def test_text_is_only_whitespace_normalised(self):
        built = message.build("W7F2", "alert", "actual", "Erste  Zeile\nzweite\tZeile.", "", 200)
        self.assertTrue(built.text.endswith(": Erste Zeile zweite Zeile."))

    def test_manual_text_keeps_source_id_and_marker(self):
        ok = "DAB/ASA W7F2: TEST Musterstadt: Rauch. Bereich meiden."
        self.assertEqual(message.check_manual_text(ok, "W7F2", "alert", "test", 200), [])
        self.assertTrue(message.check_manual_text("DAB/ASA W7F2: Musterstadt: Rauch.", "W7F2", "alert", "test", 200))
        self.assertTrue(message.check_manual_text("Rauch in Musterstadt", "W7F2", "alert", "actual", 200))
        self.assertTrue(message.check_manual_text("DAB/ASA W7F2: " + "ä" * 100, "W7F2", "alert", "actual", 200))


# --------------------------------------------------------------------------- Betriebsmodi und Versand


class DispatchTests(HubCase):
    MODE = "automatic"

    def test_complete_real_warning_in_the_region_is_sent_once(self):
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.assertEqual(len(self.sent), 1)
        text, channel = self.sent[0]
        self.assertEqual(channel, 2)
        self.assertLessEqual(utf8_len(text), 200)
        self.assertIn("Frankfurt", text)                                 # das betroffene Gebiet steht in der Meldung
        short_id = self.incident(envelope)["short_id"]
        self.assertTrue(text.startswith(f"DAB/ASA {short_id}: "))
        candidate = self.candidates()[0]
        self.assertEqual((candidate["state"], candidate["approved_by"]), ("accepted_by_transport", "policy:auto"))
        attempt = self.hub.store.one("SELECT * FROM dispatch_attempts")
        self.assertEqual((attempt["result"], attempt["packet_ids"]), ("accepted", "[1001]"))
        # Sustain, Ende, Wiederholung: keine weitere Aussendung
        self.feed(env(envelope["alert_id"], 2, "warning.transmission_ended", text=TEXT), env(text=TEXT))
        self.assertEqual(len(self.sent), 1)

    def test_b14_replay_is_never_sent_and_tests_go_only_where_the_channel_overview_sends_them(self):
        replay = env(text=TEXT, mode="replay")
        simulation = env(text=TEXT, mode="simulation", iid=6)
        test = env(text="Probealarm. Es besteht keine Gefahr.", stage=7, test_status="test", iid=7)
        unknown = env(text="Übung: Unwetter in Musterstadt. Bleiben Sie in Gebäuden.", test_status="unknown", iid=8,
                      notes=("test_status_conflict: signalled as actual, text calls the message a test",))
        self.feed(replay, simulation, test, unknown)
        self.assertEqual(self.sent, [])
        by_sw = {c["source_warning_id"]: c for c in self.candidates()}
        for envelope in (replay, simulation):
            candidate = by_sw[self.sw(envelope)["id"]]
            self.assertEqual(candidate["state"], "shadow")
            problems = self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"])
            self.assertTrue(problems)                                    # auch von Hand nicht freizugeben
        candidate = by_sw[self.sw(test)["id"]]
        self.assertEqual((candidate["state"], candidate["channel"]), ("held", 7))   # nur der Testkanal
        self.assertIn("TEST ", candidate["text"])
        self.assertEqual(self.reasons(candidate), ["channel_manual"])    # der Testkanal sendet hier nur nach Freigabe
        candidate = by_sw[self.sw(unknown)["id"]]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("test_status_unknown", self.reasons(candidate))
        self.hub.tick()
        self.assertEqual(self.sent, [])
        # Testwarnung: bewusste Freigabe sendet auf dem Testkanal, mit Kennzeichnung
        test_candidate = by_sw[self.sw(test)["id"]]
        self.assertEqual(self.hub.dispatcher.approve(test_candidate["id"], "op", test_candidate["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual([(t.split(":")[1].strip()[:4], ch) for t, ch in self.sent], [("TEST", 7)])
        # „ohne Freigabe senden“ im Testkanal: Die Testwarnung geht von selbst raus, und nur dort
        self.sent.clear()
        self.hub.dispatcher.save_routes({2: ["dab"], 7: ["dab_test"]}, [2, 7], "op")
        self.feed(env(text="Sirenenprobe der Stadt Kassel um elf Uhr. Kein Handlungsbedarf.", stage=7,
                      test_status="test", iid=4, cells=(KASSEL,)),
                  env(text="Übung: Hochwasser in Musterdorf. Uferbereiche meiden.", test_status="unknown", iid=10,
                      cells=(KASSEL,)),
                  env(text=TEXT, mode="replay", iid=11))
        self.assertEqual([(t.split(":")[1].strip()[:4], ch) for t, ch in self.sent], [("TEST", 7)])

    def test_test_warning_without_test_channel_cannot_be_released(self):
        self.hub.dispatcher.save_routes({2: ["dab"]}, [2], "op")          # kein Kanal für Testwarnungen
        self.feed(env(text="Probealarm. Es besteht keine Gefahr.", stage=7, test_status="test"))
        candidate = self.candidates()[0]
        self.assertEqual(candidate["channel"], -1)
        self.assertTrue(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]))
        self.assertEqual(self.sent, [])

    def test_b21_unclear_area_or_content_waits_for_review(self):
        cases = {
            "area_unknown": env(text=TEXT, scope="unknown", area_status="unknown", iid=1),
            "area_ensemble_scope": env(text=TEXT, scope="ensemble", iid=2),
            "area_partial": env(text=TEXT, area_status="partial", iid=3),
            "content_unknown": env(text=TEXT, content="unknown", iid=4),
            "time_uncertain": env(text=TEXT, time_quality="uncertain", iid=6),
            "kind_unknown": env(text=TEXT, kind="unknown", iid=7),
        }
        self.feed(*cases.values())
        self.assertEqual(self.sent, [])
        for reason, envelope in cases.items():
            candidate = self.candidates("source_warning_id = %d" % self.sw(envelope)["id"])[0]
            self.assertEqual(candidate["state"], "held", reason)
            self.assertIn(reason, self.reasons(candidate))
            self.assertNotIn("Hessen", candidate["text"])                # kein erfundenes "ganz Hessen"
        unknown = self.candidates("source_warning_id = %d" % self.sw(cases["area_unknown"])["id"])[0]
        self.assertTrue(unknown["text"].startswith("DAB/ASA"))
        self.assertIn("Sendegebiet hr Mux",
                      self.candidates("source_warning_id = %d" % self.sw(cases["area_ensemble_scope"])["id"])[0]["text"])

    def test_ensemble_scope_can_be_allowed_explicitly(self):
        self.hub.config.auto_ensemble_scope = True
        self.feed(env(text=TEXT, scope="ensemble"))
        self.assertEqual(len(self.sent), 1)

    def test_b13_shortened_message_with_critical_omission_is_never_automatic(self):
        long_text = ("Im Stadtgebiet Hanau ist das Leitungswasser verunreinigt. " * 3
                     + "Trinken Sie das Wasser nicht.")
        self.hub.config.auto_partial = True
        self.feed(env(text=long_text))
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("critical_omission", self.reasons(candidate))
        self.assertEqual(self.sent, [])
        # harmlose Kürzung geht nur mit autoPartial automatisch raus
        self.feed(env(text="Im Stadtgebiet Hanau ist das Leitungswasser verunreinigt. " * 3
                      + "Weitere Informationen folgen.", iid=9))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Teilinfo", self.sent[0][0])

    def test_b17_events_delivered_late_do_not_trigger_an_old_alarm(self):
        alert = str(uuid.uuid4())
        self.feed(env(alert, 1, text=TEXT, minutes_ago=24 * 60),
                  env(alert, 2, "warning.transmission_ended", text=TEXT, minutes_ago=24 * 60 - 1))
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("stale_event", self.reasons(candidate))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events"), 2)   # aber vollständig archiviert

    def test_b15_two_gateways_one_broadcast(self):
        a = env(text=TEXT, gateway="gw-a")
        b = env(text=TEXT, gateway="gw-b", minutes_ago=0.2)
        self.feed(a, b)
        self.assertEqual(self.sw(a)["incident_id"], self.sw(b)["incident_id"])
        self.assertEqual(self.sw(b)["link_reason"], "same_transmission")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.candidates()), 1)

    def test_b15_only_the_dispatching_instance_sends(self):
        self.hub.config.dispatcher = False
        self.feed(env(text=TEXT))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.candidates()[0]["state"], "approved")
        self.hub.config.dispatcher = True
        acting = {"value": False}
        self.hub.dispatcher.gate = lambda: acting["value"]              # Cluster: Standby sendet nicht
        self.hub.tick()
        self.assertEqual(self.sent, [])
        acting["value"] = True
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)

    def test_b19_restart_between_handover_and_result_is_marked_uncertain(self):
        self.hub.dispatcher.set_blocked(True, "op")
        self.feed(env(text=TEXT))
        candidate = self.candidates()[0]
        # Zustand wie nach einem Absturz mitten in der Übergabe
        self.hub.store.execute("UPDATE dispatch_candidates SET state = 'attempted' WHERE id = ?", (candidate["id"],))
        self.hub.store.execute("INSERT INTO dispatch_attempts (candidate_id, started_at) VALUES (?, ?)",
                               (candidate["id"], ts()))
        self.hub.dispatcher.set_blocked(False, "op")
        self.assertEqual(self.hub.dispatcher.recover(), 1)
        self.hub.tick()
        self.assertEqual(self.sent, [])                                  # kein blinder zweiter Versuch
        self.assertEqual(self.candidates()[0]["state"], "uncertain")
        self.assertEqual(self.hub.store.scalar("SELECT result FROM dispatch_attempts"), "unknown")
        # Auch ein Wiedereintreffen derselben Fakten löst nichts aus
        self.feed(env(text=TEXT, minutes_ago=0.1))
        self.assertEqual(self.sent, [])

    def test_b19_restart_before_dispatch_keeps_the_queue(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "warnings.db")
            config = HubConfig(enabled=True, db_path=path, mode="automatic", channels=[2], min_interval_s=0)
            first = WarnHub(config)                                      # ohne Funkzugang
            token = first.ingest.add_gateway("gw-a")
            envelope = env(text=TEXT)
            self.assertEqual(first.ingest.ingest(token, json.dumps(envelope).encode())[0], 201)
            first.store.close()                                          # "Absturz" direkt nach dem ACK
            sent = []
            second = WarnHub(HubConfig(enabled=True, db_path=path, mode="automatic", channels=[2], min_interval_s=0),
                             send_fn=lambda text, ch, iface, ids: sent.append(text) or True)
            second.dispatcher.recover()
            second.tick()
            self.assertEqual(len(sent), 1)
            second.tick()
            self.assertEqual(len(sent), 1)
            second.store.close()

    def test_failed_handover_is_retried_a_limited_number_of_times(self):
        self.send_result = False
        self.feed(env(text=TEXT))
        for _ in range(5):
            self.hub.tick()
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM dispatch_attempts"), 3)   # 1 + retry_limit
        self.assertEqual(self.candidates()[0]["state"], "failed")
        self.send_result = RuntimeError("Funkzugang weg")
        self.feed(env(text="Hochwasser an der Nidda. Uferbereiche in Bad Vilbel meiden.", iid=9))
        self.assertEqual(self.candidates()[-1]["state"], "uncertain")    # Ausnahme: Ausgang unbekannt

    def test_b20_kill_switch_stops_waiting_jobs_and_revocation_works(self):
        self.hub.dispatcher.set_blocked(True, "op")
        envelope = env(text=TEXT)
        self.feed(envelope)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.candidates()[0]["state"], "approved")
        self.assertIsNotNone(self.sw(envelope))                          # Empfang und Archiv laufen weiter
        self.assertTrue(self.hub.dispatcher.revoke(self.candidates()[0]["id"], "op"))
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual(self.sent, [])                                  # widerrufen bleibt widerrufen
        candidate = self.candidates()[0]
        self.assertEqual(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        actions = [a["action"] for a in self.hub.store.all("SELECT action FROM audit ORDER BY id")]
        for expected in ("dispatch_blocked", "candidate_revoked", "dispatch_unblocked", "candidate_approved"):
            self.assertIn(expected, actions)

    def test_an_approval_expires_while_the_queue_is_blocked(self):
        self.hub.dispatcher.set_blocked(True, "op")
        self.feed(env(text=TEXT))
        self.hub.store.execute("UPDATE dispatch_candidates SET approved_at = ?", (ts(90),))
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual(self.sent, [])
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("approval_expired", self.reasons(candidate))

    def test_b22_airtime_limits_hold_back_instead_of_dropping(self):
        """Die Höchstzahl je Stunde bremst Wetterwarnungen, der Mindestabstand jede Aussendung."""
        self.hub.dispatcher.save_routes({2: ["dab", "dwd"]}, [2], "op")
        self.hub.config.max_per_hour = 2
        weather = [online(id=f"dwd:{i}", provider="DWD", title=f"Amtliche WARNUNG vor Wetterlage {i}", description="",
                          ars=["06440"], severity=1) for i in range(6)]
        self.hub.processor.sync_online(weather)
        self.hub.tick()
        self.assertEqual(len(self.sent), 2)
        info = self.hub.dispatcher.queue_info()
        self.assertEqual((info["approved"], info["sent_last_hour"], info["weather_last_hour"]), (4, 2, 2))
        # Eine Gefahrenwarnung wartet nicht auf das Kontingent der Wetterwarnungen
        self.feed(env(text=TEXT))
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(self.sent[2][0].startswith("DAB/ASA "))
        info = self.hub.dispatcher.queue_info()
        self.assertEqual((info["approved"], info["sent_last_hour"], info["weather_last_hour"]), (4, 3, 2))
        self.hub.config.max_per_hour = 0
        self.hub.config.min_interval_s = 3600
        self.feed(env(text="Hochwasser an der Nidda. Uferbereiche in Bad Vilbel meiden.", iid=9))
        self.assertEqual(len(self.sent), 3)                              # Mindestabstand greift, auch für DAB+
        self.assertEqual(self.hub.dispatcher.queue_info()["approved"], 5)

    def test_b22_queue_sends_danger_warnings_before_weather_and_tests_last(self):
        self.hub.dispatcher.save_routes({2: ["dab", "dab_test", "mowas", "katwarn", "nina", "dwd"]}, [2], "op")
        self.hub.dispatcher.set_blocked(True, "op")
        self.hub.processor.sync_online([
            online(id="dwd:frost", provider="DWD", title="Amtliche WARNUNG vor FROST", description="", ars=["06440"],
                   severity=1),
            online(id="dwd:orkan", provider="DWD", title="Amtliche UNWETTERWARNUNG vor ORKANBÖEN", description="",
                   ars=["06440"], severity=3),
            online(id="biw.1", provider="BIWAPP", title="Stromausfall in Darmstadt", description="", ars=["06411"]),
            online(id="kat.1", provider="Katwarn", title="Trinkwasser in Fulda abkochen", description="", ars=["06631"]),
            online(id="mow.1", provider="MoWaS", title="Bombenfund in Kassel", description="", ars=["06611"]),
        ])
        self.feed(env(alert="11111111-2222-4333-8444-555555555555", text="Probealarm der Leitstelle. Es besteht keine Gefahr.", test_status="test",
                      stage=7, iid=3),
                  env(text=TEXT))
        self.assertEqual({c["state"] for c in self.candidates()}, {"approved"})
        self.assertEqual(self.sent, [])
        self.hub.dispatcher.set_blocked(False, "op")
        self.hub.tick()
        self.assertEqual([text.split(" ")[0] for text, _ in self.sent],
                         ["MoWaS", "DAB/ASA", "BIWAPP", "Katwarn", "DWD", "DWD", "DAB/ASA"])
        self.assertIn("ORKANBÖEN", self.sent[4][0])                       # höhere Stufe zuerst
        self.assertIn("FROST", self.sent[5][0])
        self.assertIn(" TEST ", self.sent[6][0])

    def test_several_channels_get_one_message_each(self):
        self.hub.dispatcher.save_routes({2: ["dab"], 4: ["dab"]}, [2, 4], "op")
        self.feed(env(text=TEXT))
        self.assertEqual(sorted(ch for _, ch in self.sent), [2, 4])
        self.feed(env(text=TEXT, minutes_ago=0.1))
        self.assertEqual(len(self.sent), 2)

    def test_without_channel_nothing_can_be_sent(self):
        self.hub.dispatcher.save_routes({}, [], "op")
        self.feed(env(text=TEXT))
        candidate = self.candidates()[0]
        self.assertEqual((candidate["state"], candidate["channel"]), ("held", -1))
        self.assertTrue(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]))


class ManualModeTests(HubCase):
    MODE = "manual"

    def test_release_is_bound_to_text_channel_and_current_revision(self):
        alert = str(uuid.uuid4())
        first = env(alert, 1, text=TEXT)
        self.feed(first)
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.hub.dispatcher.approve(candidate["id"], "op", "0" * 64))     # anderer Text angezeigt
        # Neue Revision mit anderem Inhalt: der alte Kandidat ist ersetzt und nicht mehr freizugeben
        self.feed(env(alert, 2, "warning.updated", text=TEXT + " Die Warnung gilt bis 18 Uhr."))
        old, new = self.candidates()
        self.assertEqual(old["state"], "superseded")
        self.assertTrue(self.hub.dispatcher.approve(old["id"], "op", old["text_sha256"]))
        self.assertEqual(self.hub.dispatcher.approve(new["id"], "op", new["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("18 Uhr", self.sent[0][0])
        self.assertEqual(self.candidates()[1]["approved_by"], "op")

    def test_edited_version_is_a_separate_candidate_and_cannot_drop_the_test_marker(self):
        test = env(text="Probealarm. Es besteht keine Gefahr.", stage=7, test_status="test")
        self.feed(test)
        candidate = self.candidates()[0]
        short_id = self.incident(test)["short_id"]
        problems = self.hub.dispatcher.edit(candidate["id"], f"DAB/ASA {short_id}: Probealarm in Hessen.", "op")
        self.assertTrue(any("TEST" in p for p in problems))
        self.assertEqual(self.hub.dispatcher.edit(
            candidate["id"], f"DAB/ASA {short_id}: TEST Probealarm, keine Gefahr.", "op"), [])
        old, new = self.candidates()
        self.assertEqual((old["state"], new["state"], new["origin"], new["channel"]),
                         ("superseded", "held", "manual_edit", 7))
        self.assertEqual(self.sw(test)["text"], "Probealarm. Es besteht keine Gefahr.")   # Original unberührt
        self.assertTrue(self.hub.dispatcher.edit(new["id"], "x" * 300, "op"))

    def test_signal_info_only_on_request_and_only_after_release(self):
        signal = env()
        outside = env(cells=(PARIS,), iid=15)
        replay = env(mode="replay", iid=3)
        self.feed(signal, outside, replay)
        self.assertEqual(self.candidates(), [])
        self.assertTrue(self.hub.dispatcher.create_signal_info(self.sw(outside)["id"], "op"))
        self.assertTrue(self.hub.dispatcher.create_signal_info(self.sw(replay)["id"], "op"))
        self.assertEqual(self.hub.dispatcher.create_signal_info(self.sw(signal)["id"], "op"), [])
        candidate = self.candidates()[0]
        self.assertEqual((candidate["state"], candidate["origin"]), ("held", "signal_info"))
        self.assertIn("ohne Text", candidate["text"])
        self.assertNotIn("Brand", candidate["text"])
        self.hub.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]), [])
        self.hub.tick()
        self.assertEqual(len(self.sent), 1)

    def test_shadow_mode_never_allows_a_release(self):
        self.hub.config.mode = "shadow"
        self.feed(env(text=TEXT))
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "candidate")
        self.assertTrue(self.hub.dispatcher.approve(candidate["id"], "op", candidate["text_sha256"]))
        self.assertEqual(self.sent, [])


# --------------------------------------------------------------------------- AUX-Ergebnisse


class EnrichmentTests(HubCase):
    MODE = "automatic"
    # Zugelassen wird ein Verfahren über processor_id, method und ruleset_version zusammen
    CONFIG = {"allowed_aux_methods": ["aux-test/extractive_rules@1"], "max_bytes": 150}
    LONG = ("Im Stadtgebiet Hanau ist das Leitungswasser verunreinigt. Die Ursache wird noch untersucht. "
            "Trinken Sie das Wasser nicht.")

    def states(self):
        return [r["state"] for r in self.hub.store.all("SELECT state FROM enrichments ORDER BY received_at, rowid")]

    def test_b11_valid_candidate_of_a_released_method_is_used(self):
        original = env(text=self.LONG)
        self.feed(original)
        builder = self.candidates()[0]
        self.assertEqual(builder["state"], "held")                       # gekürzt, kritische Auslassung
        self.feed(enriched(original, "Hanau: Leitungswasser verunreinigt. Nicht trinken."))
        self.assertEqual(self.states(), ["valid"])
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].endswith("Hanau: Leitungswasser verunreinigt. Nicht trinken."))
        self.assertLessEqual(utf8_len(self.sent[0][0]), 150)             # Budget einschließlich Bot-Zusätzen
        self.assertEqual([c["state"] for c in self.candidates()], ["superseded", "accepted_by_transport"])
        self.assertEqual(self.sw(original)["text"], self.LONG)           # Original nie überschrieben
        # Ein weiterer Kurztext ohne neue Fakten löst keine zweite Funkmeldung aus
        self.feed(enriched(original, "Hanau: Wasser nicht trinken."))
        self.assertEqual(len(self.sent), 1)

    def test_b11_method_not_released_is_only_offered_for_manual_release(self):
        original = env(text=self.LONG)
        self.feed(original, enriched(original, "Hanau: Wasser nicht trinken.", method="llm_summary"))
        self.assertEqual(self.states(), ["review"])
        candidate = self.candidates("origin = 'enrichment'")[0]
        self.assertEqual(candidate["state"], "held")
        self.assertIn("method_not_released", self.reasons(candidate))
        self.assertEqual(self.sent, [])

    def test_b11_stale_manipulated_incomplete_and_over_budget_results_are_rejected(self):
        alert = str(uuid.uuid4())
        rev1 = env(alert, 1, text=self.LONG)
        rev2 = env(alert, 2, "warning.updated", text=self.LONG + " Die Warnung gilt bis 18 Uhr.")
        self.feed(rev1, rev2)
        cases = {
            "stale_revision": enriched(rev1, "Hanau: Wasser nicht trinken."),
            "hash_mismatch": enriched(rev2, "Hanau: alles in Ordnung.", input_sha="0" * 64),
            "revision_mismatch": enriched(rev2, "Hanau: Wasser nicht trinken.", input_revision=1),
            "critical_omissions": enriched(rev2, "Hanau: Wasser verunreinigt.", omissions=("Trinkverbot",)),
            "incomplete": enriched(rev2, "Hanau: Wasser verunreinigt.", incomplete=True),
            "over_budget": enriched(rev2, "Hanau: " + "sehr langer Text " * 8),
            "status_over_budget": enriched(rev2, "Hanau: Wasser nicht trinken.", status="over_budget"),
        }
        wrong_count = enriched(rev2, "Hanau: Wasser nicht trinken.")
        wrong_count["processor"]["summary_utf8_bytes"] += 1
        cases["byte_count_wrong"] = wrong_count
        for reason, envelope in cases.items():
            self.feed(envelope)
            row = self.hub.store.one("SELECT * FROM enrichments WHERE event_id = ?", (envelope["event_id"],))
            self.assertIn(row["state"], ("rejected", "stale"), reason)
            self.assertIn(reason, json.loads(row["reasons"]), reason)
        self.assertEqual(self.candidates("origin = 'enrichment'"), [])
        self.assertEqual(self.sent, [])

    def test_b11_result_before_its_original_is_parked_and_discarded_after_the_limit(self):
        original = env(text=self.LONG)
        result = enriched(original, "Hanau: Leitungswasser verunreinigt. Nicht trinken.")
        self.feed(result)
        self.assertEqual(self.states(), ["parked"])
        self.assertEqual(self.sent, [])
        self.feed(original)                                              # Original trifft ein: Ergebnis wird geprüft
        self.assertEqual(self.states(), ["valid"])
        orphan = enriched(env(text=self.LONG, iid=9), "Hanau: Wasser nicht trinken.")
        self.feed(orphan)
        self.hub.store.execute("UPDATE events SET parked_until = ? WHERE event_id = ?", (ts(1), orphan["event_id"]))
        self.hub.tick()
        row = self.hub.store.one("SELECT * FROM enrichments WHERE event_id = ?", (orphan["event_id"],))
        self.assertEqual(row["state"], "rejected")
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM events WHERE processed_at IS NULL"), 0)

    def test_result_stays_valid_after_the_transmission_ended_with_the_same_text(self):
        alert = str(uuid.uuid4())
        rev1 = env(alert, 1, text=self.LONG)
        self.feed(rev1, env(alert, 2, "warning.transmission_ended", text=self.LONG))
        self.feed(enriched(rev1, "Hanau: Leitungswasser verunreinigt. Nicht trinken."))
        self.assertEqual(self.states(), ["valid"])

    def test_a_candidate_never_changes_kind_or_test_status(self):
        original = env(text="Übung: " + self.LONG, stage=7, test_status="test")
        self.feed(original, enriched(original, "Hanau: Wasser nicht trinken."))
        candidate = self.candidates("origin = 'enrichment'")[0]
        self.assertIn("TEST ", candidate["text"])
        self.assertEqual((candidate["state"], candidate["channel"]), ("held", 7))
        self.assertEqual(self.sent, [])


# --------------------------------------------------------------------------- Abfragen


class CommandTests(HubCase):
    def test_parse_distinguishes_ids_from_places_and_grids(self):
        self.assertEqual(commands.parse("status"), ("status", "", 1))
        self.assertEqual(commands.parse("w7f2"), ("short", "W7F2", 1))
        self.assertEqual(commands.parse("details W7F2 3"), ("details", "W7F2", 3))
        for place in ("Friedberg", "JO40", "JO40AA", "50.34 8.76", "Bonn", "status Kassel", ""):
            self.assertIsNone(commands.parse(place), place)
        self.assertEqual(commands.strip_command("!warning details W7F2 2"), "details W7F2 2")
        self.assertEqual(commands.strip_command("@bot warning Friedberg"), "Friedberg")
        self.assertEqual(commands.strip_command("!warning"), "")

    def test_short_ids_have_the_documented_form_and_are_unique(self):
        ids = set()
        for _ in range(300):
            incident_id = self.hub.processor._new_incident()
            ids.add(self.hub.store.scalar("SELECT short_id FROM incidents WHERE id = ?", (incident_id,)))
        self.assertEqual(len(ids), 300)
        self.assertTrue(all(commands.SHORT_ID_PATTERN.match(i) for i in ids))

    def test_summary_and_details_come_from_the_local_store(self):
        long_text = " ".join(f"Satz {i} der Warnung für Frankfurt am Main mit Umlauten äöü." for i in range(12))
        envelope = env(text=long_text)
        self.feed(envelope)
        short_id = self.incident(envelope)["short_id"]
        summary = commands.handle(self.hub, short_id.lower(), is_dm=False)
        self.assertIn(f"DAB/ASA {short_id}: aktiv", summary)
        self.assertIn("Frankfurt", summary)
        self.assertIn("nur per DM", commands.handle(self.hub, f"details {short_id}", is_dm=False))
        pages = []
        for page in range(1, 20):
            reply = commands.handle(self.hub, f"details {short_id} {page}", is_dm=True)
            self.assertLessEqual(utf8_len(reply), 228)
            pages.append(reply)
            if "weiter:" not in reply:
                break
        joined = " ".join(p.split("): ", 1)[1].split(" · weiter:")[0] for p in pages)
        self.assertEqual(joined, long_text)                              # vollständig und unverändert
        self.assertIsNone(commands.handle(self.hub, "A2B3", is_dm=True))  # unbekannte ID: Ortsabfrage
        self.assertIn("nicht bekannt", commands.handle(self.hub, "details A2B3", is_dm=True))

    def test_signal_without_text_is_described_as_such(self):
        envelope = env()
        self.feed(envelope)
        summary = commands.handle(self.hub, self.incident(envelope)["short_id"], is_dm=True)
        self.assertIn("ohne Text", summary)
        self.assertIn("nicht bekannt", summary)

    def test_location_answer_names_the_state_of_the_source(self):
        # Kein Gateway meldet sich: "keine Warnung im Bestand" steht nie ohne den Empfangszustand da
        lines = commands.location_lines(self.hub, 50.11, 8.68)
        self.assertEqual(len(lines), 1)
        self.assertIn("DAB-Empfang unbekannt", lines[0])
        self.assertNotIn("warnungsfrei", lines[0].lower())
        envelope = env(text=TEXT)
        self.feed(envelope, env(text="Hochwasser an der Fulda. Uferbereiche meiden.", cells=(KASSEL,), iid=9),
                  env(text=TEXT, mode="replay", iid=3))
        lines = commands.location_lines(self.hub, 50.11, 8.68)          # Frankfurt
        self.assertEqual(len(lines), 2)
        self.assertIn(self.incident(envelope)["short_id"], lines[0])
        self.assertIn("Großbrand", lines[0])
        self.assertNotIn("Fulda", " ".join(lines))                       # Kassel betrifft Frankfurt nicht
        ensemble = env(text="Stromausfall im Sendegebiet. Radio eingeschaltet lassen.", scope="ensemble", iid=11)
        self.feed(ensemble)
        lines = commands.location_lines(self.hub, 51.31, 9.48)          # Kassel
        self.assertEqual(len(lines), 3)
        # Reihenfolge nach letzter Änderung (Sekunden): hier nicht festgelegt, deshalb beide Zeilen zusammen prüfen
        warnings_text = " ".join(lines[:2])
        self.assertIn("Fulda", warnings_text)
        self.assertIn("Ausdehnung nicht übertragen", warnings_text)      # Gebiet unbekannt: genannt, nicht verschwiegen

    def test_status_reports_sources_and_block(self):
        self.hub.processor.record_online_failure()
        self.hub.dispatcher.set_blocked(True, "op")
        text = commands.status_text(self.hub)
        self.assertIn("DAB-Empfang unbekannt", text)
        self.assertIn("nicht erreichbar", text)
        self.assertIn("gesperrt", text)
        self.hub.processor.record_online_ok()
        self.assertIn("zuletzt ok", commands.status_text(self.hub))

    def test_active_api_lists_only_real_current_warnings_without_internals(self):
        envelope = env(text=TEXT)
        self.feed(envelope, env(text=TEXT, mode="replay", iid=3), env(cells=(PARIS,), iid=15))
        page = self.hub.active_page()
        self.assertEqual([i["short_id"] for i in page["items"]], [self.incident(envelope)["short_id"]])
        self.assertEqual(set(page["items"][0]), {"short_id", "status", "test", "area", "text", "content_status",
                                                 "last_observed_at"})


# --------------------------------------------------------------------------- Speicher


class StoreTests(unittest.TestCase):
    def test_data_survives_a_restart_and_the_schema_version_is_recorded(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "sub", "warnings.db")
            store = db.Store(path)
            store.set_meta("k", "v")
            store.close()
            store = db.Store(path)
            self.assertEqual(store.get_meta("k"), "v")
            self.assertEqual(store.get_meta("schema_version"), str(db.SCHEMA_VERSION))
            store.close()

    def test_migration_makes_a_backup_first_and_a_newer_file_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "warnings.db")
            store = db.Store(path)
            store.set_meta("k", "v")
            store.close()
            extra = db.MIGRATIONS + ["ALTER TABLE gateways ADD COLUMN note TEXT"]
            with mock.patch.object(db, "MIGRATIONS", extra), mock.patch.object(db, "SCHEMA_VERSION", len(extra)):
                store = db.Store(path)
                self.assertEqual(store.get_meta("schema_version"), str(len(extra)))
                store.execute("SELECT note FROM gateways")
                store.close()
            backup = f"{path}.bak-v{db.SCHEMA_VERSION}"
            self.assertTrue(os.path.exists(backup))
            # Rollback: die Sicherung ist eine vollständige Datenbank im alten Schema
            old = db.Store(backup)
            self.assertEqual(old.get_meta("k"), "v")
            old.close()
            with self.assertRaises(RuntimeError):
                db.Store(path)                                           # Datei ist neuer als diese Version

    def test_failed_transaction_leaves_nothing_behind(self):
        store = db.Store(":memory:")
        with self.assertRaises(ValueError):
            with store.tx():
                store.set_meta("a", "1")
                raise ValueError("abbruch")
        self.assertEqual(store.get_meta("a", "fehlt"), "fehlt")
        store.close()

    def test_upgrade_from_the_first_schema_keeps_data_and_makes_a_backup(self):
        """Datenbank aus dem ersten Stand (ohne Kanal-Übersicht) wird beim Start angehoben."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "warnings.db")
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:1]), mock.patch.object(db, "SCHEMA_VERSION", 1):
                old = db.Store(path)
                old.execute("INSERT INTO gateways (gateway_id, token_sha256, created_at) VALUES ('gw-a', 'x', 'jetzt')")
                old.execute("INSERT INTO online_warnings (id, first_seen_at, last_seen_at) VALUES ('w', 'a', 'b')")
                old.close()
            hub = WarnHub(HubConfig(enabled=True, db_path=path, channels=[3], test_channel=6))
            self.assertEqual(hub.store.get_meta("schema_version"), str(db.SCHEMA_VERSION))
            self.assertIsNotNone(hub.store.one("SELECT 1 FROM gateways WHERE gateway_id = 'gw-a'"))
            self.assertEqual(hub.dispatcher.routes(), {3: {"dab"}, 6: {"dab_test"}})   # aus config.ini vorbelegt
            self.assertIsNone(hub.store.one("SELECT 1 FROM sqlite_master WHERE name = 'online_warnings'"))
            hub.store.close()
            self.assertTrue(os.path.exists(f"{path}.bak-v1"))               # Sicherung im alten Schema

    def test_mode_set_in_the_acp_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "warnings.db")
            hub = WarnHub(HubConfig(enabled=True, db_path=path, mode="shadow"))
            hub.store.set_meta("mode_override", "manual")
            hub.store.close()
            hub = WarnHub(HubConfig(enabled=True, db_path=path, mode="shadow"))
            self.assertEqual(hub.config.mode, "manual")
            hub.store.close()


if __name__ == "__main__":
    unittest.main()
