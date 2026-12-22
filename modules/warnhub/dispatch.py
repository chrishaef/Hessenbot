"""Sendekandidaten, Betriebsmodi, Freigabe und Sendewarteschlange.

Zustände eines Kandidaten:

  shadow                 Test-/Replay-Daten: nur zum Vergleich, nie sendefähig
  candidate              Schattenbetrieb: berechnet, keine Aussendung
  held                   wartet auf Prüfung durch den Betreiber
  approved               freigegeben (Betreiber oder Regel), wartet auf den Versand
  attempted              an den Funkzugang übergeben, Ergebnis noch offen
  accepted_by_transport  vom Funkzugang angenommen (keine Empfangsbestätigung)
  failed                 Übergabe fehlgeschlagen
  uncertain              Ausgang unbekannt (z. B. Neustart während der Übergabe)
  superseded             durch neueren Stand ersetzt
  cancelled              vom Betreiber verworfen

Eine Quelle kann nie einen Sendebefehl geben: Über jede Aussendung entscheidet
diese Schicht anhand des Betriebsmodus und der Regeln unten.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional

from . import geo, message
from .config import HubConfig
from .db import Store
from .util import age_seconds, canonical_json, iso, now_iso, now_utc, sha256_hex, utf8_len

logger = logging.getLogger("warnhub")

SENT_STATES = ("attempted", "accepted_by_transport", "uncertain")
OPEN_STATES = ("shadow", "candidate", "held", "approved", "failed")

# Sendefunktion: (text, channel, interface, packet_ids_out) -> True, wenn der Funkzugang angenommen hat
SendFn = Callable[[str, int, int, list], bool]


class Dispatcher:
    def __init__(self, store: Store, config: HubConfig, area_label: Optional[Callable[[dict], str]] = None,
                 gate: Optional[Callable[[], bool]] = None) -> None:
        self.store = store
        self.config = config
        self.area_label = area_label or (lambda sw: "")
        # gate: zusätzliche Bedingung von außen (z. B. "diese Instanz ist die handelnde im Cluster")
        self.gate = gate
        self._send_lock = threading.Lock()

    # ------------------------------------------------------------ Schalter

    def blocked(self) -> bool:
        return self.store.get_meta("dispatch_blocked", "0") == "1"

    def set_blocked(self, blocked: bool, actor: str) -> None:
        with self.store.tx():
            self.store.set_meta("dispatch_blocked", "1" if blocked else "0")
            self.store.audit(actor, "dispatch_blocked" if blocked else "dispatch_unblocked")

    # ------------------------------------------------------------ Bewertung

    def _facts(self, sw: dict) -> str:
        """Hash der amtlichen Fakten. Gleicher Hash = nichts Neues zu senden."""
        return sha256_hex(canonical_json([
            "all_clear" if sw["kind"] == "all_clear" else "alert",
            sw["test_status"],
            message.normalize_text(sw["text"]),
            json.loads(sw["area_codes"] or "[]"),
            sw["area_scope"],
        ]))

    def _channels(self, sw: dict) -> List[int]:
        if sw["test_status"] == "test":
            return [self.config.test_channel] if self.config.test_channel is not None else [-1]
        return list(self.config.channels) or [-1]

    def _blockers(self, sw: dict, built_reasons: List[str], complete: bool, channel: int) -> List[str]:
        """Gründe, aus denen ein Kandidat nicht automatisch freigegeben wird."""
        cfg = self.config
        out: List[str] = []
        if sw["test_status"] == "test":
            out.append("test")
        elif sw["test_status"] != "actual":
            out.append("test_status_unknown")
        if sw["kind"] == "all_clear":
            out.append("all_clear_needs_review")
        elif sw["kind"] == "unknown":
            out.append("kind_unknown")
        if sw["relevance"] == geo.ENSEMBLE and not cfg.auto_ensemble_scope:
            out.append("area_ensemble_scope")
        elif sw["relevance"] == geo.UNKNOWN:
            out.append("area_unknown")
        if sw["area_status"] != "known":
            out.append("area_partial")
        if sw["content_status"] != "complete":
            out.append(f"content_{sw['content_status']}")
        if not complete and not cfg.auto_partial:
            out.append("partial")
        if "critical_omission" in built_reasons:
            out.append("critical_omission")
        if sw["time_quality"] == "uncertain":
            out.append("time_uncertain")
        age = age_seconds(sw["last_observed_at"])
        if age is None or age > cfg.max_age_min * 60:
            out.append("stale_event")
        elif age < -300:
            out.append("time_in_future")
        if channel < 0:
            out.append("no_channel")
        correlations = self.store.all(
            "SELECT c.*, o.broadcast_at FROM correlations c LEFT JOIN online_warnings o"
            " ON c.other_kind = 'online' AND o.id = c.other_id WHERE c.source_warning_id = ?", (sw["id"],)
        )
        if any(c["state"] == "confirmed" and c["broadcast_at"] for c in correlations):
            out.append("already_broadcast_online")
        if cfg.duplicate_policy == "hold" and any(c["state"] == "possible" for c in correlations):
            out.append("possible_duplicate")
        return out

    def _state_for(self, sw: dict, blockers: List[str]) -> str:
        if sw["mode"] != "live":
            return "shadow"
        if self.config.mode == "shadow":
            return "candidate"
        if self.config.mode == "automatic" and not blockers:
            return "approved"
        return "held"

    def evaluate(self, sw_id: int) -> Optional[int]:
        """Sendekandidaten für den aktuellen Stand einer Warninstanz berechnen."""
        cfg = self.config
        if cfg.mode == "disabled":
            return None
        with self.store.tx():
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (sw_id,))
            if sw is None or sw["relevance"] == geo.OUTSIDE:
                return None  # außerhalb der Zielregion: nur Archiv
            if not sw["text"]:
                return None  # Signal ohne Text: nichts erfinden
            if sw["content_status"] == "partial" and not sw["ended_at"]:
                return None  # Text läuft noch ein
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))
            facts = self._facts(sw)
            existing = self.store.all(
                "SELECT * FROM dispatch_candidates WHERE incident_id = ? AND origin != 'signal_info'",
                (incident["id"],),
            )
            if any(c["facts_sha256"] == facts and c["origin"] == "builder"
                   and c["state"] not in ("superseded", "cancelled") for c in existing):
                return None  # gleiche Fakten (Wiederholung, zweites Gateway): nichts Neues
            sent_before = [c for c in existing if c["state"] in SENT_STATES]
            if any(c["facts_sha256"] == facts for c in sent_before):
                return None
            kind = sw["kind"] if sw["kind"] in ("alert", "update", "all_clear") else "alert"
            if kind == "alert" and sent_before:
                kind = "update"  # Inhalt weicht von bereits Gesendetem ab
            built = message.build(incident["short_id"], kind, sw["test_status"], sw["text"],
                                  self.area_label(sw), cfg.max_bytes)
            for old in existing:
                if old["state"] in OPEN_STATES and old["facts_sha256"] != facts:
                    self._set_state(old["id"], "superseded", ["newer_revision"])
            if not built.ok:
                self.store.audit("system", "candidate_not_built", incident["short_id"], ", ".join(built.reasons))
                return None
            first = None
            for channel in self._channels(sw):
                blockers = self._blockers(sw, built.reasons, built.complete, channel)
                state = self._state_for(sw, blockers)
                reasons = sorted(set(built.reasons + blockers + ([f"mode_{sw['mode']}"] if state == "shadow" else [])))
                candidate_id = self._insert(incident["id"], sw, kind, "builder", built.text, built.complete,
                                            facts, channel, state, reasons,
                                            "policy:auto" if state == "approved" else None)
                first = first or candidate_id
            return first

    def evaluate_enrichment(self, event_id: str) -> Optional[int]:
        """Kandidat aus einem geprüften AUX-Ergebnis (state valid oder review)."""
        cfg = self.config
        if cfg.mode == "disabled":
            return None
        with self.store.tx():
            enrichment = self.store.one("SELECT * FROM enrichments WHERE event_id = ?", (event_id,))
            if enrichment is None or enrichment["state"] not in ("valid", "review"):
                return None
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (enrichment["source_warning_id"],))
            if sw is None or sw["relevance"] == geo.OUTSIDE or not sw["text"]:
                return None
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))
            facts = self._facts(sw)
            existing = self.store.all("SELECT * FROM dispatch_candidates WHERE incident_id = ?", (incident["id"],))
            sent_same = any(c["facts_sha256"] == facts and c["state"] in SENT_STATES for c in existing)
            kind = sw["kind"] if sw["kind"] in ("alert", "update", "all_clear") else "alert"
            label = self.area_label(sw)
            text = (message.prefix_for(incident["short_id"], kind, sw["test_status"])
                    + (f"{label}: " if label else "") + message.normalize_text(enrichment["summary"]))
            first = None
            for channel in self._channels(sw):
                blockers = self._blockers(sw, [], True, channel)
                if enrichment["state"] == "review":
                    blockers.append("method_not_released")
                if utf8_len(text) > cfg.max_bytes:
                    blockers.append("over_budget")
                # Ein neuer Kurztext ohne neue amtliche Fakten löst keine zweite Funkmeldung aus.
                state = "superseded" if sent_same else self._state_for(sw, blockers)
                reasons = sorted(set(blockers + (["facts_already_sent"] if sent_same else [])
                                     + ([f"mode_{sw['mode']}"] if state == "shadow" else [])))
                candidate_id = self._insert(incident["id"], sw, kind, "enrichment", text, True, facts, channel,
                                            state, reasons, "policy:auto" if state == "approved" else None)
                first = first or candidate_id
            return first

    def _insert(self, incident_id: str, sw: dict, kind: str, origin: str, text: str, complete: bool, facts: str,
                channel: int, state: str, reasons: List[str], approved_by: Optional[str]) -> Optional[int]:
        text_hash = sha256_hex(text)
        key = "|".join([incident_id, origin, facts, text_hash, str(channel), str(self.config.interface)])
        if self.store.one("SELECT 1 FROM dispatch_candidates WHERE dedupe_key = ?", (key,)):
            return None
        now = now_iso()
        candidate_id = self.store.execute(
            "INSERT INTO dispatch_candidates (dedupe_key, incident_id, source_warning_id, revision, kind, origin,"
            " text, text_sha256, bytes, complete, facts_sha256, channel, interface, state, reasons, created_at,"
            " updated_at, approved_by, approved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (key, incident_id, sw["id"], sw["revision"], kind, origin, text, text_hash, utf8_len(text),
             int(complete), facts, channel, self.config.interface, state, canonical_json(reasons), now, now,
             approved_by, now if approved_by else None),
        ).lastrowid
        self.store.count(f"candidates_{state}")
        return candidate_id

    def _set_state(self, candidate_id: int, state: str, add_reasons: Optional[List[str]] = None) -> None:
        row = self.store.one("SELECT reasons FROM dispatch_candidates WHERE id = ?", (candidate_id,))
        reasons = json.loads((row or {}).get("reasons") or "[]")
        for reason in add_reasons or []:
            if reason not in reasons:
                reasons.append(reason)
        self.store.execute(
            "UPDATE dispatch_candidates SET state = ?, reasons = ?, updated_at = ? WHERE id = ?",
            (state, canonical_json(reasons), now_iso(), candidate_id),
        )

    # ------------------------------------------------------------ Betreiber

    def _approvable(self, candidate: dict, sw: dict) -> List[str]:
        """Warum sich ein Kandidat nicht freigeben lässt. Leer = möglich."""
        problems: List[str] = []
        if self.config.mode not in ("manual", "automatic"):
            problems.append(f"Betriebsmodus ist „{self.config.mode}“")
        if candidate["state"] != "held":
            problems.append(f"Zustand ist „{candidate['state']}“")
        if sw["mode"] != "live":
            problems.append("Test-/Replay-Daten sind nie sendefähig")
        if candidate["channel"] < 0:
            problems.append("kein Zielkanal konfiguriert")
        if sw["test_status"] == "test" and candidate["channel"] != self.config.test_channel:
            problems.append("Testwarnungen gehen nur auf den Testkanal")
        if candidate["origin"] != "signal_info" and candidate["facts_sha256"] != self._facts(sw):
            problems.append("die Warnung hat inzwischen einen neueren Stand")
        return problems

    def approve(self, candidate_id: int, actor: str, expected_sha256: str) -> List[str]:
        """Freigabe für genau diesen Text und Kanal. Gibt Hinderungsgründe zurück (leer = freigegeben)."""
        with self.store.tx():
            candidate = self.store.one("SELECT * FROM dispatch_candidates WHERE id = ?", (candidate_id,))
            if candidate is None:
                return ["Kandidat unbekannt"]
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (candidate["source_warning_id"],))
            problems = self._approvable(candidate, sw)
            if expected_sha256 != candidate["text_sha256"]:
                problems.append("der Text hat sich seit der Anzeige geändert")
            if problems:
                return problems
            self.store.execute(
                "UPDATE dispatch_candidates SET state = 'approved', approved_by = ?, approved_at = ?,"
                " updated_at = ? WHERE id = ?", (actor, now_iso(), now_iso(), candidate_id),
            )
            self.store.audit(actor, "candidate_approved", str(candidate_id),
                             {"text_sha256": candidate["text_sha256"], "channel": candidate["channel"]})
        return []

    def revoke(self, candidate_id: int, actor: str) -> bool:
        """Freigabe zurücknehmen, solange noch nicht gesendet wurde."""
        with self.store.tx():
            candidate = self.store.one("SELECT * FROM dispatch_candidates WHERE id = ?", (candidate_id,))
            if candidate is None or candidate["state"] not in ("approved", "failed"):
                return False
            self.store.execute(
                "UPDATE dispatch_candidates SET approved_by = NULL, approved_at = NULL WHERE id = ?",
                (candidate_id,),
            )
            self._set_state(candidate_id, "held", ["revoked"])
            self.store.audit(actor, "candidate_revoked", str(candidate_id))
        return True

    def cancel(self, candidate_id: int, actor: str) -> bool:
        with self.store.tx():
            candidate = self.store.one("SELECT * FROM dispatch_candidates WHERE id = ?", (candidate_id,))
            if candidate is None or candidate["state"] not in OPEN_STATES + ("uncertain",):
                return False
            self._set_state(candidate_id, "cancelled")
            self.store.audit(actor, "candidate_cancelled", str(candidate_id))
        return True

    def edit(self, candidate_id: int, new_text: str, actor: str) -> List[str]:
        """Bearbeitete Fassung als eigenen Kandidaten anlegen. Das Original bleibt unberührt."""
        with self.store.tx():
            candidate = self.store.one("SELECT * FROM dispatch_candidates WHERE id = ?", (candidate_id,))
            if candidate is None or candidate["state"] not in ("held", "candidate"):
                return ["Kandidat lässt sich in diesem Zustand nicht bearbeiten"]
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (candidate["source_warning_id"],))
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (candidate["incident_id"],))
            text = message.normalize_text(new_text)
            problems = message.check_manual_text(text, incident["short_id"], candidate["kind"], sw["test_status"],
                                                 self.config.max_bytes)
            if problems:
                return problems
            if text == candidate["text"]:
                return ["Text unverändert"]
            reasons = [r for r in json.loads(candidate["reasons"] or "[]")
                       if r not in ("partial", "critical_omission", "over_budget")] + ["manual_edit"]
            new_id = self._insert(candidate["incident_id"], sw, candidate["kind"], "manual_edit", text, True,
                                  candidate["facts_sha256"], candidate["channel"], candidate["state"],
                                  sorted(set(reasons)), None)
            if new_id is None:
                return ["diese Fassung gibt es schon"]
            self._set_state(candidate_id, "superseded", ["edited"])
            self.store.audit(actor, "candidate_edited", str(new_id), {"from": candidate_id, "text": text})
        return []

    def create_signal_info(self, sw_id: int, actor: str) -> List[str]:
        """Neutrale Mitteilung über ein Warnsignal ohne Text — nur auf Veranlassung des Betreibers."""
        with self.store.tx():
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (sw_id,))
            if sw is None:
                return ["Warnung unbekannt"]
            problems = []
            if sw["text"]:
                problems.append("es liegt Text vor")
            if sw["mode"] != "live":
                problems.append("Test-/Replay-Daten sind nie sendefähig")
            if sw["relevance"] == geo.OUTSIDE:
                problems.append("das Gebiet berührt die Zielregion nicht")
            if self.config.mode not in ("manual", "automatic"):
                problems.append(f"Betriebsmodus ist „{self.config.mode}“")
            if problems:
                return problems
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))
            built = message.build_signal_info(incident["short_id"], sw["test_status"], self.area_label(sw),
                                              self.config.max_bytes)
            created = False
            for channel in self._channels(sw):
                created = bool(self._insert(incident["id"], sw, "alert", "signal_info", built.text, True,
                                            self._facts(sw), channel, "held", ["signal_info"], None)) or created
            if not created:
                return ["Signal-Info gibt es für diese Warnung schon"]
            self.store.audit(actor, "signal_info_created", incident["short_id"])
        return []

    # ------------------------------------------------------------ Versand

    def recover(self) -> int:
        """Nach einem Neustart: offene Übergaben sind von unbekanntem Ausgang, kein blinder zweiter Versuch."""
        with self.store.tx():
            rows = self.store.all("SELECT id FROM dispatch_candidates WHERE state = 'attempted'")
            for row in rows:
                self._set_state(row["id"], "uncertain", ["restart_during_send"])
                self.store.execute(
                    "UPDATE dispatch_attempts SET finished_at = ?, result = 'unknown' WHERE candidate_id = ?"
                    " AND finished_at IS NULL", (now_iso(), row["id"]),
                )
            if rows:
                self.store.audit("system", "dispatch_uncertain_after_restart", "", [r["id"] for r in rows])
        return len(rows)

    def queue_info(self) -> Dict[str, Any]:
        hour_ago = iso(now_utc() - timedelta(hours=1))
        return {
            "blocked": self.blocked(),
            "approved": self.store.scalar("SELECT COUNT(*) FROM dispatch_candidates WHERE state = 'approved'"),
            "held": self.store.scalar("SELECT COUNT(*) FROM dispatch_candidates WHERE state = 'held'"),
            "failed": self.store.scalar("SELECT COUNT(*) FROM dispatch_candidates WHERE state = 'failed'"),
            "uncertain": self.store.scalar("SELECT COUNT(*) FROM dispatch_candidates WHERE state = 'uncertain'"),
            "sent_last_hour": self.store.scalar(
                "SELECT COUNT(*) FROM dispatch_attempts WHERE result = 'accepted' AND finished_at >= ?", (hour_ago,)),
        }

    def run_once(self, send_fn: SendFn) -> int:
        """Freigegebene Kandidaten senden, soweit Schalter und Grenzen es erlauben."""
        cfg = self.config
        if not cfg.dispatcher or cfg.mode not in ("manual", "automatic"):
            return 0
        if not self._send_lock.acquire(blocking=False):
            return 0
        sent = 0
        try:
            while True:
                if self.blocked() or (self.gate is not None and not self.gate()):
                    return sent
                candidate = self._next(cfg)
                if candidate is None:
                    return sent
                with self.store.tx():
                    self._set_state(candidate["id"], "attempted")
                    attempt_id = self.store.execute(
                        "INSERT INTO dispatch_attempts (candidate_id, started_at) VALUES (?, ?)",
                        (candidate["id"], now_iso()),
                    ).lastrowid
                packet_ids: list = []
                error = None
                try:
                    ok: Optional[bool] = bool(
                        send_fn(candidate["text"], candidate["channel"], candidate["interface"], packet_ids)
                    )
                except Exception as exc:  # Ausgang unbekannt: nicht blind wiederholen
                    ok, error = None, f"{type(exc).__name__}: {exc}"
                result = "accepted" if ok else "failed" if ok is False else "unknown"
                state = {"accepted": "accepted_by_transport", "failed": "failed", "unknown": "uncertain"}[result]
                with self.store.tx():
                    self.store.execute(
                        "UPDATE dispatch_attempts SET finished_at = ?, result = ?, packet_ids = ?, error = ?"
                        " WHERE id = ?", (now_iso(), result, canonical_json(packet_ids), error, attempt_id),
                    )
                    self._set_state(candidate["id"], state)
                    self.store.count(f"dispatch_{result}")
                    if result == "accepted":
                        # Andere Fassungen derselben Fakten auf demselben Kanal sind damit erledigt.
                        for sibling in self.store.all(
                            "SELECT id FROM dispatch_candidates WHERE incident_id = ? AND facts_sha256 = ?"
                            " AND channel = ? AND id != ? AND state IN ('held', 'approved', 'candidate', 'failed')"
                            " AND origin != 'signal_info'",
                            (candidate["incident_id"], candidate["facts_sha256"], candidate["channel"],
                             candidate["id"]),
                        ):
                            self._set_state(sibling["id"], "superseded", ["sibling_sent"])
                        sent += 1
                logger.info("warnhub: Kandidat %s Kanal %s: %s", candidate["id"], candidate["channel"], result)
        finally:
            self._send_lock.release()

    def _next(self, cfg: HubConfig) -> Optional[dict]:
        """Nächster sendbarer Kandidat oder None (auch bei erreichter Grenze)."""
        hour_ago = iso(now_utc() - timedelta(hours=1))
        recent = self.store.all(
            "SELECT finished_at FROM dispatch_attempts WHERE result = 'accepted' AND finished_at >= ?"
            " ORDER BY finished_at DESC", (hour_ago,),
        )
        if cfg.max_per_hour > 0 and len(recent) >= cfg.max_per_hour:
            return None
        if recent and (age_seconds(recent[0]["finished_at"]) or 0) < cfg.min_interval_s:
            return None
        for row in self.store.all("SELECT * FROM dispatch_candidates WHERE state = 'approved' ORDER BY id"):
            # Eine Freigabe gilt nicht unbegrenzt: Lag sie zu lange in der Schlange
            # (Sperre, Grenzen, Ausfall), muss neu entschieden werden.
            if (age_seconds(row["approved_at"]) or 0) > cfg.max_age_min * 60:
                with self.store.tx():
                    self._set_state(row["id"], "held", ["approval_expired"])
                    self.store.audit("system", "approval_expired", str(row["id"]))
                continue
            return row
        for failed in self.store.all("SELECT * FROM dispatch_candidates WHERE state = 'failed'"
                                     " AND approved_by IS NOT NULL ORDER BY id"):
            attempts = self.store.all(
                "SELECT finished_at FROM dispatch_attempts WHERE candidate_id = ? ORDER BY id DESC", (failed["id"],)
            )
            if len(attempts) > cfg.retry_limit:
                continue
            if attempts and (age_seconds(attempts[0]["finished_at"]) or 0) < cfg.retry_delay_s:
                continue
            return failed
        return None
