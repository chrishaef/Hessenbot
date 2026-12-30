"""Sendekandidaten, Kanal-Übersicht, Betriebsmodi, Freigabe und Sendewarteschlange.

Zustände eines Kandidaten:

  shadow                 Test-/Replay-Daten: nur zum Vergleich, nie sendefähig
  candidate              Schattenbetrieb: berechnet, keine Aussendung
  held                   wartet auf Prüfung durch den Betreiber
  approved               freigegeben (Betreiber oder Regel), wartet auf den Versand
  attempted              an den Funkzugang übergeben, Ergebnis noch offen
  sending                Sendeauftrag aus mehreren Nachrichten läuft: ein Teil ist raus, weitere folgen
  accepted_by_transport  vom Funkzugang angenommen (keine Empfangsbestätigung)
  failed                 Übergabe fehlgeschlagen
  uncertain              Ausgang unbekannt (z. B. Neustart während der Übergabe)
  aborted                Sendeauftrag aus mehreren Nachrichten abgebrochen, nachdem ein Teil raus war
  superseded             durch neueren Stand ersetzt
  cancelled              vom Betreiber verworfen

Ein AUX-Kurztext aus mehreren Funknachrichten ist ein Kandidat je Kanal und damit ein
Sendeauftrag: parts hält die fertigen Nachrichten in Sendereihenfolge, parts_sent den
Fortschritt. Freigabe, Rücknahme und Verwerfen gelten dem ganzen Ergebnis. Vor jeder
einzelnen Nachricht wird geprüft, ob der Auftrag noch gilt (_job_problem); jede Übergabe
steht für sich in dispatch_attempts.

Die Kanal-Übersicht legt fest, welche Quelle in welchem Kanal ausgespielt wird
(MoWaS, Katwarn, übrige NINA-Meldungen, DWD, DAB+, DAB+-Testwarnungen), und je
Kanal, ob im Modus automatic ohne Freigabe gesendet wird. Eine Quelle kann nie
einen Sendebefehl geben: Über jede Aussendung entscheidet diese Schicht.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from . import TRANSPORT_ONLINE, geo, message
from .config import ROUTE_KEYS, SOURCE_DAB, SOURCE_DAB_TEST, HubConfig, online_source_key
from .core import SIMILAR_CROSS_TRANSPORT, similarity
from .db import Store
from .util import age_seconds, canonical_json, iso, now_iso, now_utc, sha256_hex, utf8_len

logger = logging.getLogger("warnhub")

SENT_STATES = ("attempted", "sending", "accepted_by_transport", "uncertain", "aborted")
OPEN_STATES = ("shadow", "candidate", "held", "approved", "failed")
SENDING_MODES = ("manual", "automatic")

# Sendefunktion: (text, channel, interface, packet_ids_out) -> True, wenn der Funkzugang angenommen hat
SendFn = Callable[[str, int, int, list], bool]


def source_key(sw: dict) -> str:
    """Spalte der Kanal-Übersicht, unter der eine Warninstanz läuft."""
    if sw.get("transport") == TRANSPORT_ONLINE:
        return online_source_key(sw.get("gateway_id") or "")
    return SOURCE_DAB_TEST if sw.get("test_status") == "test" else SOURCE_DAB


# Reihenfolge in der Sendeschlange: Gefahrenwarnungen vor Wetter, Tests zuletzt.
# Das ist eine Reihenfolge nach Quelle, keine Einstufung der Gefahr.
_SEND_ORDER = {SOURCE_DAB: 0, "mowas": 0, "katwarn": 1, "nina": 1, "dwd": 2, SOURCE_DAB_TEST: 3}


def is_weather(sw: Optional[dict]) -> bool:
    return bool(sw) and source_key(sw) == "dwd"


def send_rank(sw: Optional[dict]) -> Tuple[int, int]:
    """Sortierschlüssel einer Warninstanz für die Sendeschlange (kleiner = früher).

    DAB+ und MoWaS zuerst, dann Katwarn und übrige NINA-Meldungen, dann
    Wetterwarnungen des DWD (höhere Stufe zuerst), zuletzt Testwarnungen.
    """
    if not sw:
        return (len(_SEND_ORDER), 0)
    key = source_key(sw)
    return (_SEND_ORDER.get(key, 1), -int(sw.get("severity") or 0) if key == "dwd" else 0)


class Dispatcher:
    def __init__(self, store: Store, config: HubConfig, area_label: Optional[Callable[[dict], str]] = None,
                 gate: Optional[Callable[[], bool]] = None) -> None:
        self.store = store
        self.config = config
        self.area_label = area_label or (lambda sw, compact=False: "")
        # gate: zusätzliche Bedingung von außen (z. B. "diese Instanz ist die handelnde im Cluster")
        self.gate = gate
        self._send_lock = threading.Lock()
        self.seed_routes()

    # ------------------------------------------------------------ Schalter

    def blocked(self) -> bool:
        return self.store.get_meta("dispatch_blocked", "0") == "1"

    def set_blocked(self, blocked: bool, actor: str) -> None:
        with self.store.tx():
            self.store.set_meta("dispatch_blocked", "1" if blocked else "0")
            self.store.audit(actor, "dispatch_blocked" if blocked else "dispatch_unblocked")
            if blocked:
                # Ein laufender Auftrag aus mehreren Nachrichten wird nicht angehalten, sondern
                # abgebrochen: Seine übrigen Nachrichten gehen auch nach dem Aufheben nicht mehr raus.
                for row in self._in_progress():
                    self._abort(row, "kill_switch")

    # ------------------------------------------------------------ Kanal-Übersicht

    def seed_routes(self) -> None:
        """Beim ersten Start die Übersicht aus config.ini vorbelegen (channels, testChannel)."""
        if self.store.get_meta("routes_seeded") == "1":
            return
        with self.store.tx():
            for channel in self.config.channels:
                self.store.execute(
                    "INSERT OR IGNORE INTO channel_routes (channel, source) VALUES (?, ?)", (channel, SOURCE_DAB))
                self.store.execute(
                    "INSERT OR IGNORE INTO channel_settings (channel, auto) VALUES (?, 1)", (channel,))
            if self.config.test_channel is not None:
                self.store.execute(
                    "INSERT OR IGNORE INTO channel_routes (channel, source) VALUES (?, ?)",
                    (self.config.test_channel, SOURCE_DAB_TEST))
            self.store.set_meta("routes_seeded", "1")

    def routes(self) -> Dict[int, Set[str]]:
        out: Dict[int, Set[str]] = {}
        for row in self.store.all("SELECT channel, source FROM channel_routes ORDER BY channel"):
            out.setdefault(row["channel"], set()).add(row["source"])
        return out

    def autos(self) -> Set[int]:
        return {r["channel"] for r in self.store.all("SELECT channel FROM channel_settings WHERE auto = 1")}

    def routed_sources(self) -> Set[str]:
        return {r["source"] for r in self.store.all("SELECT DISTINCT source FROM channel_routes")}

    def channels_for(self, key: str) -> List[int]:
        return [r["channel"] for r in self.store.all(
            "SELECT channel FROM channel_routes WHERE source = ? ORDER BY channel", (key,))]

    def dwd_mins(self) -> Dict[int, int]:
        """Kanal → Mindeststufe für Wetterwarnungen des DWD (fehlt ein Kanal: 1 = alle)."""
        return {r["channel"]: r["dwd_min"] for r in self.store.all("SELECT channel, dwd_min FROM channel_settings")}

    def routed(self, sw: dict, channel: int) -> bool:
        """Wird diese Warninstanz in diesem Kanal ausgespielt?

        Die Quelle muss angehakt sein. Wetterwarnungen des DWD brauchen außerdem
        mindestens die für den Kanal gewählte Stufe; eine unbekannte Stufe zählt
        als unterste.
        """
        key = source_key(sw)
        if key not in self.routes().get(channel, set()):
            return False
        if key == "dwd":
            return max(1, sw.get("severity") or 0) >= self.dwd_mins().get(channel, 1)
        return True

    def save_routes(self, matrix: Dict[int, Iterable[str]], autos: Iterable[int], actor: str,
                    dwd_min: Optional[Dict[int, int]] = None) -> None:
        """Die Übersicht vollständig ersetzen.

        matrix: Kanal → angehakte Quellen. dwd_min: Kanal → Mindeststufe für
        Wetterwarnungen (1 alle, 2 ab markantem Wetter, 3 ab Unwetter, 4 nur extremes Unwetter).
        """
        clean = {int(ch): sorted({s for s in sources if s in ROUTE_KEYS}) for ch, sources in matrix.items()}
        auto_set = {int(ch) for ch in autos}
        levels = {int(ch): max(1, min(4, int(level))) for ch, level in (dwd_min or {}).items()}
        with self.store.tx():
            self.store.execute("DELETE FROM channel_routes")
            self.store.execute("DELETE FROM channel_settings")
            for channel in sorted(set(clean) | auto_set | set(levels)):
                if not 0 <= channel <= 7:
                    continue
                for source in clean.get(channel, []):
                    self.store.execute(
                        "INSERT INTO channel_routes (channel, source) VALUES (?, ?)", (channel, source))
                level = levels.get(channel, 1)
                if channel in auto_set or level != 1:
                    self.store.execute(
                        "INSERT INTO channel_settings (channel, auto, dwd_min) VALUES (?, ?, ?)",
                        (channel, int(channel in auto_set), level))
            self.store.set_meta("routes_seeded", "1")
            self.store.audit(actor, "routes_saved", "", {
                "routes": {str(k): v for k, v in clean.items() if v}, "auto": sorted(auto_set),
                "dwd_min": {str(k): v for k, v in levels.items() if v != 1}})

    # ------------------------------------------------------------ Bewertung

    def _text(self, sw: dict) -> Optional[str]:
        """Text, aus dem die Funknachricht entsteht (Onlinewarnung: die amtliche Überschrift)."""
        return sw.get("headline") if sw.get("transport") == TRANSPORT_ONLINE else sw.get("text")

    def _source(self, sw: dict) -> str:
        if sw.get("transport") == TRANSPORT_ONLINE:
            return sw.get("gateway_id") or "NINA"
        return message.SOURCE_LABEL

    def _facts(self, sw: dict) -> str:
        """Hash der amtlichen Fakten. Gleicher Hash = nichts Neues zu senden.

        Wetterwarnungen des DWD wandern von Kreis zu Kreis. Damit nicht jede
        Verschiebung eine neue Funknachricht auslöst, zählt bei ihnen das Gebiet
        nicht zu den Fakten: je Warnlage gibt es eine Meldung.
        """
        weather = sw.get("transport") == TRANSPORT_ONLINE and online_source_key(sw.get("gateway_id") or "") == "dwd"
        return sha256_hex(canonical_json([
            "all_clear" if sw["kind"] == "all_clear" else "alert",
            sw["test_status"],
            message.normalize_text(self._text(sw)),
            [] if weather else json.loads(sw["area_codes"] or "[]"),
            "weather" if weather else sw["area_scope"],
        ]))

    def _channels(self, sw: dict) -> List[int]:
        channels = [ch for ch in self.channels_for(source_key(sw)) if self.routed(sw, ch)]
        if channels or sw.get("transport") == TRANSPORT_ONLINE:
            return channels
        return [-1]  # DAB+ ohne Kanal: Kandidat zum Vergleich, nicht sendbar

    def _blockers(self, sw: dict, built_reasons: List[str], complete: bool, channel: int,
                  messages: int = 1) -> List[str]:
        """Gründe, aus denen ein Kandidat nicht automatisch freigegeben wird.

        messages: Zahl der Funknachrichten des Kandidaten. Jede zählt für das Stundenkontingent
        des Gateways voll; passen nicht alle hinein, wird nicht begonnen.

        Die Art der Meldung ist kein Grund: Testwarnungen und Entwarnungen gehen
        in einem Kanal mit „ohne Freigabe senden“ von selbst raus wie jede andere
        Meldung. Wohin sie gehen, regelt allein die Kanal-Übersicht (Testwarnungen
        nur in Kanäle mit dem Haken „DAB+ Testwarnungen“). Gehalten wird, was
        unklar, unvollständig, alt oder schon gesendet ist. Unklar ist auch eine
        Entwarnung, die nicht aus der Quelle der Warnung stammt.
        """
        cfg = self.config
        out: List[str] = []
        if sw["test_status"] not in ("test", "actual"):
            out.append("test_status_unknown")
        if sw["kind"] == "unknown":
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
        age = age_seconds(sw.get("issued_at") or sw["last_observed_at"])
        if age is None or age > cfg.max_age_min * 60:
            out.append("stale_event")
        elif age < -300:
            out.append("time_in_future")
        if channel < 0:
            out.append("no_channel")
        # Warnungen eines gesperrten oder gelöschten Gateways gehen nicht mehr von selbst raus,
        # auch nicht in einen Kanal, der erst danach angehakt wird.
        if sw["transport"] != TRANSPORT_ONLINE and not self.store.one(
                "SELECT 1 FROM gateways WHERE gateway_id = ? AND enabled = 1", (sw["gateway_id"],)):
            out.append("gateway_disabled")
        # Ein einzelnes Gateway darf die Sendeschlange nicht füllen: Über seinem Stundenkontingent
        # wartet eine Meldung auf Freigabe. Onlinequellen betrifft das nicht.
        if sw["transport"] != TRANSPORT_ONLINE and cfg.gateway_auto_per_hour > 0 \
                and self.auto_approved_last_hour(sw["gateway_id"]) + max(1, messages) > cfg.gateway_auto_per_hour:
            out.append("gateway_budget")
        if sw["kind"] == "all_clear" and self._clear_from_other_source(sw):
            out.append("all_clear_other_source")
        # Dieselbe Warnung (sicher zugeordnet, gleicher Inhalt) ging in diesem Kanal schon über eine
        # andere Quelle raus oder ist dort dafür freigegeben. Sonst gingen zwei Fassungen raus, wenn
        # beide Quellen fast gleichzeitig melden. Das gilt nur in eine Richtung: Eine Meldung über
        # DAB+ hält nie die amtliche Fassung einer Onlinequelle auf.
        online = sw["transport"] == TRANSPORT_ONLINE
        taken = ", ".join(repr(x) for x in SENT_STATES + ("approved",))
        if not online:
            facts = self._facts(sw)
            for other in self.store.all(
                "SELECT c.facts_sha256, s.text FROM dispatch_candidates c"
                " JOIN source_warnings s ON s.id = c.source_warning_id"
                f" WHERE c.incident_id = ? AND c.channel = ? AND s.transport != ? AND c.state IN ({taken})",
                (sw["incident_id"], channel, sw["transport"]),
            ):
                same_text = similarity(sw["text"], other["text"]) >= SIMILAR_CROSS_TRANSPORT
                if other["facts_sha256"] == facts or same_text:
                    out.append("already_sent_from_other_source")
                    break
        correlations = self.store.all("SELECT * FROM correlations WHERE source_warning_id = ?", (sw["id"],))
        for correlation in correlations:
            if correlation["state"] == "confirmed" and self.store.one(
                "SELECT 1 FROM dispatch_candidates c JOIN source_warnings s ON s.id = c.source_warning_id"
                f" WHERE c.incident_id = ? AND c.channel = ? AND c.state IN ({taken})"
                " AND (? = 0 OR s.transport = ?)",
                (correlation["other_id"], channel, int(online), TRANSPORT_ONLINE),
            ) and "already_sent_from_other_source" not in out:
                out.append("already_sent_from_other_source")
        if cfg.duplicate_policy == "hold" and any(c["state"] == "possible" for c in correlations):
            out.append("possible_duplicate")
        # Bestehende Sammel-Aussendung der Onlinewarnungen (deAlertAutoBroadcast) lief nach deren Eingang
        legacy = self.store.get_meta("legacy_online_broadcast_at")
        if legacy and sw["transport"] != TRANSPORT_ONLINE:
            sibling = self.store.one(
                "SELECT first_observed_at FROM source_warnings WHERE incident_id = ? AND transport = ?"
                " ORDER BY id LIMIT 1", (sw["incident_id"], TRANSPORT_ONLINE))
            if sibling and (sibling["first_observed_at"] or "") <= legacy:
                out.append("already_broadcast_online")
        return out

    def auto_approved_last_hour(self, gateway_id: str) -> int:
        """Funknachrichten eines Gateways, die in der letzten Stunde ohne Betreiber freigegeben wurden.

        Ein Kandidat aus mehreren Nachrichten zählt mit jeder einzelnen.
        """
        return int(self.store.scalar(
            "SELECT COALESCE(SUM(c.parts_total), 0) FROM dispatch_candidates c"
            " JOIN source_warnings s ON s.id = c.source_warning_id"
            " WHERE s.transport != ? AND s.gateway_id = ? AND c.approved_by = 'policy:auto' AND c.approved_at >= ?",
            (TRANSPORT_ONLINE, gateway_id, iso(now_utc() - timedelta(hours=1))),
        ) or 0)

    def _clear_from_other_source(self, sw: dict) -> bool:
        """Stammt eine Entwarnung aus einer anderen Quelle als die Warnung, die sie aufhebt?

        Andere Quelle heißt: anderer Übertragungsweg oder ein anderes Gateway bzw. ein anderer
        Online-Anbieter. Das trifft zu, wenn der Vorfall Warnungen einer anderen Quelle enthält
        oder wenn sich die Entwarnung auf die Kennung einer anderen Quelle beruft, ohne dass
        die Zuordnung bestätigt ist. Eine solche Entwarnung geht nie von selbst raus.
        """
        if self.store.one(
            "SELECT 1 FROM source_warnings WHERE incident_id = ? AND id != ? AND kind != 'all_clear'"
            " AND (transport != ? OR gateway_id != ?) LIMIT 1",
            (sw["incident_id"], sw["id"], sw["transport"], sw["gateway_id"]),
        ):
            return True
        return bool(self.store.one(
            "SELECT 1 FROM correlations WHERE source_warning_id = ? AND reason = 'cap_identifier'"
            " AND state != 'rejected' LIMIT 1", (sw["id"],)))

    def _state_for(self, sw: dict, blockers: List[str], channel: int) -> str:
        if sw["mode"] != "live":
            return "shadow"
        if self.config.mode == "shadow":
            return "candidate"
        if self.config.mode == "automatic" and not blockers and channel in self.autos():
            return "approved"
        return "held"

    def _reasons(self, sw: dict, base: List[str], blockers: List[str], state: str, channel: int) -> List[str]:
        extra = []
        if state == "shadow":
            extra.append(f"mode_{sw['mode']}")
        if state == "held" and self.config.mode == "automatic" and not blockers and channel not in self.autos():
            extra.append("channel_manual")
        return sorted(set(base + blockers + extra))

    def evaluate(self, sw_id: int) -> Optional[int]:
        """Sendekandidaten für den aktuellen Stand einer Warninstanz berechnen."""
        cfg = self.config
        if cfg.mode == "disabled":
            return None
        with self.store.tx():
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (sw_id,))
            if sw is None or sw["relevance"] == geo.OUTSIDE:
                return None  # außerhalb der Zielregion: nur Archiv
            text = self._text(sw)
            if not text:
                return None  # Signal ohne Text: nichts erfinden
            if sw["content_status"] == "partial" and not sw["ended_at"]:
                return None  # Text läuft noch ein
            channels = self._channels(sw)
            if not channels:
                return None  # Quelle ist in keinem Kanal angehakt
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))
            facts = self._facts(sw)
            existing = self.store.all(
                "SELECT * FROM dispatch_candidates WHERE source_warning_id = ? AND origin != 'signal_info'",
                (sw_id,),
            )
            sent_before = [c for c in existing if self._on_air(c)]
            # Dieselben Fakten einer anderen Warninstanz derselben Quelle (Wiederholung, zweites Gateway)
            siblings = self.store.all(
                "SELECT c.* FROM dispatch_candidates c JOIN source_warnings s ON s.id = c.source_warning_id"
                " WHERE c.incident_id = ? AND c.source_warning_id != ? AND s.transport = ?"
                " AND c.origin != 'signal_info'", (incident["id"], sw_id, sw["transport"]),
            )
            sent_before += [c for c in siblings if self._on_air(c)]
            kind = sw["kind"] if sw["kind"] in ("alert", "update", "all_clear") else "alert"
            if kind == "alert" and any(c["facts_sha256"] != facts for c in sent_before):
                kind = "update"  # Inhalt weicht von bereits Gesendetem ab
            built = message.build(incident["short_id"], kind, sw["test_status"], text, self.area_label(sw),
                                  cfg.max_bytes, source=self._source(sw))
            if not built.complete and sw["transport"] == TRANSPORT_ONLINE:
                # Die Namen der Kreise passen nicht mehr: knappe Gebietsangabe statt gekürzter Überschrift
                built = message.build(incident["short_id"], kind, sw["test_status"], text,
                                      self.area_label(sw, True), cfg.max_bytes, source=self._source(sw))
            for old in existing + siblings:
                if old["state"] in OPEN_STATES and old["facts_sha256"] != facts:
                    self._withdraw(old, "newer_revision")
            if not built.ok:
                self.store.audit("system", "candidate_not_built", incident["short_id"], ", ".join(built.reasons))
                return None
            first = None
            for channel in channels:
                # Gleiche Fakten in diesem Kanal gab es schon (auch verworfen oder bearbeitet): nichts Neues.
                # Ausnahme: Der Kanal war zwischendurch abgewählt.
                same = [c for c in existing + siblings if c["facts_sha256"] == facts and c["channel"] == channel
                        and c["origin"] in ("builder", "manual_edit")
                        and "channel_unrouted" not in (c["reasons"] or "")]
                if same or any(c["facts_sha256"] == facts and c["channel"] == channel for c in sent_before):
                    continue
                blockers = self._blockers(sw, built.reasons, built.complete, channel)
                state = self._state_for(sw, blockers, channel)
                candidate_id = self._insert(incident["id"], sw, kind, "builder", built.text, built.complete,
                                            facts, channel, state,
                                            self._reasons(sw, built.reasons, blockers, state, channel),
                                            "policy:auto" if state == "approved" else None)
                first = first or candidate_id
            return first

    def evaluate_enrichment(self, event_id: str) -> Optional[int]:
        """Kandidat aus einem geprüften AUX-Ergebnis (state valid, review oder incomplete).

        Ein Ergebnis aus einer Nachricht wird wie bisher zu einer Funknachricht im Format des
        Message Builders. Ein Ergebnis aus mehreren Nachrichten wird ein Kandidat je Kanal, der
        alle fertigen Nachrichten in Sendereihenfolge hält; summary allein wird dann nie gesendet.
        Ist der Mehrteil-Versand aus, entsteht kein Kandidat.
        """
        cfg = self.config
        if cfg.mode == "disabled":
            return None
        with self.store.tx():
            enrichment = self.store.one("SELECT * FROM enrichments WHERE event_id = ?", (event_id,))
            if enrichment is None or enrichment["state"] not in ("valid", "review", "incomplete"):
                return None
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (enrichment["source_warning_id"],))
            if sw is None or sw["relevance"] == geo.OUTSIDE or not sw["text"]:
                return None
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))
            facts = self._facts(sw)
            existing = self.store.all("SELECT * FROM dispatch_candidates WHERE incident_id = ?", (incident["id"],))
            kind = sw["kind"] if sw["kind"] in ("alert", "update", "all_clear") else "alert"
            messages = json.loads(enrichment["parts"] or "[]") or [enrichment["summary"] or ""]
            # Nur von Hand freizugeben: Verfahren nicht zugelassen oder Sprachmodell beteiligt
            manual_only = [r for r in json.loads(enrichment["reasons"] or "[]") if r in message.REVIEW_REASONS]
            job = {"input_sha256": enrichment["input_sha256"], "job_id": enrichment["job_id"],
                   "enrichment_event_id": event_id, "src_kind": sw["kind"], "src_test_status": sw["test_status"]}
            parts: Optional[List[str]] = None
            incomplete = False
            if len(messages) > 1:
                if not cfg.multipart:
                    return None  # Mehrteil-Versand aus: nur Archiv und ACP, auch summary allein geht nicht raus
                # Unvollständig bleibt unvollständig: jede Nachricht trägt das "+", auch nach Freigabe von Hand.
                incomplete = enrichment["state"] == "incomplete"
                parts = message.build_parts(incident["short_id"], kind, sw["test_status"], messages, incomplete)
                text = "\n".join(parts)
            else:
                label = self.area_label(sw)
                text = (message.prefix_for(incident["short_id"], kind, sw["test_status"])
                        + (f"{label}: " if label else "") + message.normalize_text(messages[0]))
            first = None
            for channel in self._channels(sw):
                sent_same = any(c["facts_sha256"] == facts and c["channel"] == channel
                                and self._on_air(c) for c in existing)
                blockers = self._blockers(sw, [], True, channel, messages=len(messages))
                blockers.extend(manual_only)
                if parts is None and utf8_len(text) > cfg.max_bytes:
                    blockers.append("over_budget")
                if parts is not None and any(utf8_len(part) > cfg.max_bytes for part in parts):
                    blockers.append("part_over_budget")
                if incomplete and not cfg.send_incomplete:
                    blockers.append("incomplete")
                # Ein neuer Kurztext ohne neue amtliche Fakten löst keine zweite Funkmeldung aus. Dasselbe
                # Ergebnis für eine neue Revision (gleicher Originaltext, gleiche Nachrichten) trägt denselben
                # Sendeschlüssel wie der gesendete oder laufende Auftrag und legt gar nichts Neues an.
                state = "superseded" if sent_same else self._state_for(sw, blockers, channel)
                reasons = self._reasons(sw, ["facts_already_sent"] if sent_same else [], blockers, state, channel)
                candidate_id = self._insert(incident["id"], sw, kind, "enrichment", text, not incomplete, facts,
                                            channel, state, reasons, "policy:auto" if state == "approved" else None,
                                            parts=parts, job=job)
                first = first or candidate_id
            return first

    @staticmethod
    def _on_air(candidate: dict) -> bool:
        """Ist von diesem Kandidaten etwas auf Funk gegangen oder gerade unterwegs?"""
        return candidate["state"] in SENT_STATES or (candidate.get("parts_sent") or 0) > 0

    def _insert(self, incident_id: str, sw: dict, kind: str, origin: str, text: str, complete: bool, facts: str,
                channel: int, state: str, reasons: List[str], approved_by: Optional[str],
                parts: Optional[List[str]] = None, job: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """Kandidaten anlegen. parts: die fertigen Funknachrichten eines mehrteiligen Kurztextes;
        job: woran ein Kandidat aus einem AUX-Ergebnis gebunden ist."""
        job = job or {}
        text_hash = sha256_hex(text)
        key = "|".join([incident_id, str(sw["id"]), origin, facts, text_hash, str(channel),
                        str(self.config.interface)])
        if parts:
            # Sendeschlüssel eines Auftrags aus mehreren Nachrichten: zusätzlich der Hash des Originaltextes.
            # Die Nummer des Teils kommt je Übergabe hinzu (dispatch_attempts.send_key).
            key += "|" + str(job.get("input_sha256") or "")
        now = now_iso()
        known = self.store.one("SELECT id, state, reasons FROM dispatch_candidates WHERE dedupe_key = ?", (key,))
        if known is not None:
            if known["state"] == "superseded" and "channel_unrouted" in (known["reasons"] or ""):
                # Der Kanal war abgewählt und ist wieder angehakt: denselben Kandidaten neu bewerten
                self.store.execute(
                    "UPDATE dispatch_candidates SET state = ?, reasons = ?, updated_at = ?, approved_by = ?,"
                    " approved_at = ? WHERE id = ?",
                    (state, canonical_json(reasons), now, approved_by, now if approved_by else None, known["id"]),
                )
                return known["id"]
            return None
        size = sum(utf8_len(part) for part in parts) if parts else utf8_len(text)
        candidate_id = self.store.execute(
            "INSERT INTO dispatch_candidates (dedupe_key, incident_id, source_warning_id, revision, kind, origin,"
            " text, text_sha256, bytes, complete, facts_sha256, channel, interface, state, reasons, created_at,"
            " updated_at, approved_by, approved_at, parts, parts_total, input_sha256, job_id,"
            " enrichment_event_id, src_kind, src_test_status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (key, incident_id, sw["id"], sw["revision"], kind, origin, text, text_hash, size,
             int(complete), facts, channel, self.config.interface, state, canonical_json(reasons), now, now,
             approved_by, now if approved_by else None, canonical_json(parts) if parts else None,
             len(parts) if parts else 1, job.get("input_sha256"), job.get("job_id"),
             job.get("enrichment_event_id"), job.get("src_kind"), job.get("src_test_status")),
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

    def _withdraw(self, candidate: dict, reason: str) -> None:
        """Kandidaten zurückziehen. Ging schon ein Teil auf Funk, gilt der Auftrag als abgebrochen."""
        if (candidate.get("parts_sent") or 0) > 0:
            self._abort(candidate, reason)
        else:
            self._set_state(candidate["id"], "superseded", [reason])

    def _abort(self, candidate: dict, reason: str) -> None:
        """Begonnenen Sendeauftrag abbrechen: Die übrigen Nachrichten werden nicht gesendet."""
        self._set_state(candidate["id"], "aborted", [reason])
        self.store.audit("system", "job_aborted", str(candidate["id"]),
                         {"reason": reason, "sent": candidate.get("parts_sent") or 0,
                          "of": candidate.get("parts_total") or 1})
        self.store.count("jobs_aborted")

    def reevaluate_open(self) -> int:
        """Nach einer Änderung der Kanal-Übersicht: laufende Warnungen neu bewerten.

        Kandidaten für Kanäle, in denen die Quelle nicht mehr angehakt ist, werden
        ersetzt; für neu angehakte Kanäle entstehen Kandidaten, soweit die Warnung
        noch läuft.
        """
        count = 0
        with self.store.tx():
            for candidate in self.store.all(
                "SELECT c.* FROM dispatch_candidates c"
                " WHERE c.state IN ('candidate', 'held', 'approved', 'failed', 'sending') AND c.channel >= 0"
            ):
                sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (candidate["source_warning_id"],))
                if sw is None or not self.routed(sw, candidate["channel"]):
                    self._withdraw(candidate, "channel_unrouted")
            hold = iso(now_utc() - timedelta(minutes=self.config.active_hold_min))
            for sw in self.store.all(
                "SELECT id FROM source_warnings WHERE ended_at IS NULL AND last_observed_at >= ?", (hold,)
            ):
                if self.evaluate(sw["id"]):
                    count += 1
        return count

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
            problems.append("kein Zielkanal angehakt")
        elif not self.routed(sw, candidate["channel"]):
            if sw["test_status"] == "test":
                problems.append("Testwarnungen gehen nur in Kanäle, in denen „DAB+ Testwarnungen“ angehakt ist")
            else:
                problems.append("die Quelle ist in diesem Kanal nicht (mehr) für diese Warnung angehakt")
        if candidate["origin"] != "signal_info" and candidate["facts_sha256"] != self._facts(sw):
            problems.append("die Warnung hat inzwischen einen neueren Stand")
        if candidate.get("parts"):
            # Kurztext aus mehreren Nachrichten: Auch von Hand geht nur raus, was der Bot senden darf.
            parts = json.loads(candidate["parts"])
            if not self.config.multipart:
                problems.append("der Mehrteil-Versand ist ausgeschaltet ([warnings] multipart)")
            if len(parts) > self.config.max_parts:
                problems.append(f"{len(parts)} Nachrichten, erlaubt sind {self.config.max_parts}")
            for number, part in enumerate(parts, 1):
                if utf8_len(part) > self.config.max_bytes:
                    problems.append(f"Nachricht {number} hat {utf8_len(part)} Byte, erlaubt sind "
                                    f"{self.config.max_bytes}")
            reason = self._job_problem(candidate)
            if reason and reason not in ("multipart_disabled", "mode_not_live", "channel_unrouted"):
                problems.append(JOB_PROBLEMS.get(reason, reason))
        return problems

    def approve(self, candidate_id: int, actor: str, expected_sha256: str) -> List[str]:
        """Freigabe für genau diesen Text und Kanal. Gibt Hinderungsgründe zurück (leer = freigegeben).

        Bei einem Kurztext aus mehreren Nachrichten gilt die Freigabe dem ganzen Ergebnis:
        text_sha256 deckt alle Nachrichten in ihrer Reihenfolge.
        """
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
                             {"text_sha256": candidate["text_sha256"], "channel": candidate["channel"],
                              "messages": candidate["parts_total"]})
        return []

    def revoke(self, candidate_id: int, actor: str) -> bool:
        """Freigabe zurücknehmen, solange noch nicht gesendet wurde.

        Läuft ein Auftrag aus mehreren Nachrichten schon, bricht die Rücknahme ihn ab: Die
        übrigen Nachrichten gehen nicht mehr raus, und er lässt sich nicht erneut freigeben.
        """
        with self.store.tx():
            candidate = self.store.one("SELECT * FROM dispatch_candidates WHERE id = ?", (candidate_id,))
            if candidate is None or candidate["state"] not in ("approved", "failed", "sending"):
                return False
            if (candidate["parts_sent"] or 0) > 0:
                self._abort(candidate, "revoked")
                self.store.audit(actor, "candidate_revoked", str(candidate_id))
                return True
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
            if candidate is None or candidate["state"] not in OPEN_STATES + ("uncertain", "sending"):
                return False
            if candidate["state"] == "sending":
                self._abort(candidate, "cancelled")     # ein Teil ist schon raus: abgebrochen, nicht verworfen
            else:
                self._set_state(candidate_id, "cancelled")
            self.store.audit(actor, "candidate_cancelled", str(candidate_id))
        return True

    def edit(self, candidate_id: int, new_text: str, actor: str) -> List[str]:
        """Bearbeitete Fassung als eigenen Kandidaten anlegen. Das Original bleibt unberührt."""
        with self.store.tx():
            candidate = self.store.one("SELECT * FROM dispatch_candidates WHERE id = ?", (candidate_id,))
            if candidate is None or candidate["state"] not in ("held", "candidate"):
                return ["Kandidat lässt sich in diesem Zustand nicht bearbeiten"]
            if candidate["parts"]:
                return ["ein Kurztext aus mehreren Nachrichten lässt sich nicht bearbeiten; freigegeben oder "
                        "verworfen wird das Ergebnis als Ganzes"]
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (candidate["source_warning_id"],))
            incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (candidate["incident_id"],))
            # Geprüft wird die Eingabe selbst: Steuer- und unsichtbare Zeichen werden abgelehnt, nicht entfernt.
            problems = message.check_manual_text(new_text, incident["short_id"], candidate["kind"],
                                                 sw["test_status"], self.config.max_bytes, source=self._source(sw))
            text = message.normalize_text(new_text)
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
        """Nach einem Neustart: offene Übergaben sind von unbekanntem Ausgang, kein blinder zweiter Versuch.

        Das gilt auch für eine einzelne Nachricht eines mehrteiligen Auftrags: War sie gerade in
        der Übergabe, ist ihr Verbleib unklar, und die folgenden gehen nicht mehr raus. Ein
        Auftrag, der zwischen zwei Nachrichten stand (sending), bleibt, wie er ist, und wird
        mit der nächsten nicht gesendeten Nachricht fortgesetzt.
        """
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
            "sending": self.store.scalar("SELECT COUNT(*) FROM dispatch_candidates WHERE state = 'sending'"),
            "uncertain": self.store.scalar("SELECT COUNT(*) FROM dispatch_candidates WHERE state = 'uncertain'"),
            "sent_last_hour": self.store.scalar(
                "SELECT COUNT(*) FROM dispatch_attempts WHERE result = 'accepted' AND finished_at >= ?", (hour_ago,)),
            "weather_last_hour": self._weather_sent_since(hour_ago),
        }

    def _weather_sent_since(self, since: str) -> int:
        """Angenommene Aussendungen von Wetterwarnungen seit einem Zeitpunkt."""
        rows = self.store.all(
            "SELECT s.transport, s.gateway_id, s.test_status FROM dispatch_attempts a"
            " JOIN dispatch_candidates c ON c.id = a.candidate_id"
            " JOIN source_warnings s ON s.id = c.source_warning_id"
            " WHERE a.result = 'accepted' AND a.finished_at >= ?", (since,))
        return sum(1 for row in rows if is_weather(row))

    def run_once(self, send_fn: SendFn) -> int:
        """Freigegebene Kandidaten senden, soweit Schalter und Grenzen es erlauben.

        Gibt die Zahl der angenommenen Funknachrichten zurück. Ein Kandidat aus mehreren
        Nachrichten wird Nachricht für Nachricht übergeben; zwischen zweien liegt
        part_delay_s, und vor jeder wird neu geprüft, ob der Auftrag noch gilt.
        """
        cfg = self.config
        if not self._send_lock.acquire(blocking=False):
            return 0
        sent = 0
        passed_over: Set[int] = set()
        try:
            self._sweep_running()
            if not cfg.dispatcher or cfg.mode not in SENDING_MODES:
                return 0
            while True:
                if self.blocked() or (self.gate is not None and not self.gate()):
                    return sent
                candidate = self._next(cfg)
                if candidate is None or candidate["id"] in passed_over:
                    return sent
                multi = bool(candidate["parts"])
                number = (candidate["parts_sent"] or 0) + 1 if multi else 1
                total = candidate["parts_total"] or 1
                text = json.loads(candidate["parts"])[number - 1] if multi else candidate["text"]
                # Übernahme in einem Schritt: Zwischen der Auswahl und hier kann der Betreiber gesperrt,
                # verworfen oder die Freigabe zurückgenommen haben. Gesendet wird nur, was in diesem
                # Augenblick noch freigegeben ist. Für jede Nachricht eines mehrteiligen Auftrags wird
                # hier außerdem geprüft, ob er noch gilt.
                attempt_id = None
                with self.store.tx():
                    if self.blocked():
                        return sent
                    # Der Stand von eben: Hat der Betreiber inzwischen eingegriffen, bleibt es dabei.
                    current = self.store.one(
                        "SELECT state, approved_by, parts_sent FROM dispatch_candidates WHERE id = ?",
                        (candidate["id"],))
                    claimable = (current is not None and current["approved_by"] is not None
                                 and current["state"] in ("approved", "failed", "sending")
                                 and (current["parts_sent"] or 0) == (candidate["parts_sent"] or 0))
                    problem = self._job_problem(candidate) if multi and claimable else None
                    if problem is None and multi and claimable and self._handed_over(candidate, number, total):
                        problem = "part_already_handed_over"
                    if not claimable:
                        claimed = 0
                    elif problem is not None:
                        self._stop_job(candidate, problem)
                        claimed = 0
                    else:
                        claimed = self.store.execute(
                            "UPDATE dispatch_candidates SET state = 'attempted', updated_at = ? WHERE id = ?"
                            " AND state IN ('approved', 'failed', 'sending') AND approved_by IS NOT NULL"
                            " AND parts_sent = ?",
                            (now_iso(), candidate["id"], candidate["parts_sent"] or 0),
                        ).rowcount
                        if claimed:
                            attempt_id = self._record_attempt(candidate, number, total, text)
                if not claimed:
                    passed_over.add(candidate["id"])
                    continue
                packet_ids: list = []
                error = None
                try:
                    ok: Optional[bool] = bool(send_fn(text, candidate["channel"], candidate["interface"], packet_ids))
                except Exception as exc:  # Ausgang unbekannt: nicht blind wiederholen
                    ok, error = None, f"{type(exc).__name__}: {exc}"
                result = "accepted" if ok else "failed" if ok is False else "unknown"
                state = {"accepted": "accepted_by_transport", "failed": "failed", "unknown": "uncertain"}[result]
                if result == "accepted" and number < total:
                    state = "sending"       # weitere Nachrichten dieses Auftrags stehen aus
                with self.store.tx():
                    self.store.execute(
                        "UPDATE dispatch_attempts SET finished_at = ?, result = ?, packet_ids = ?, error = ?"
                        " WHERE id = ?", (now_iso(), result, canonical_json(packet_ids), error, attempt_id),
                    )
                    if result == "accepted":
                        self.store.execute(
                            "UPDATE dispatch_candidates SET parts_sent = ? WHERE id = ?", (number, candidate["id"]))
                    self._set_state(candidate["id"], state)
                    self.store.count(f"dispatch_{result}")
                    if result == "accepted":
                        if number == 1:
                            # Andere Fassungen derselben Fakten auf demselben Kanal sind damit erledigt.
                            # Bei mehreren Nachrichten gilt das ab der ersten: Sonst ginge daneben noch
                            # die gekürzte Fassung des Originals raus.
                            for sibling in self.store.all(
                                "SELECT id FROM dispatch_candidates WHERE incident_id = ? AND facts_sha256 = ?"
                                " AND channel = ? AND id != ? AND state IN ('held', 'approved', 'candidate', 'failed')"
                                " AND origin != 'signal_info' AND parts_sent = 0",
                                (candidate["incident_id"], candidate["facts_sha256"], candidate["channel"],
                                 candidate["id"]),
                            ):
                                self._set_state(sibling["id"], "superseded", ["sibling_sent"])
                        sent += 1
                logger.info("warnhub: Kandidat %s Kanal %s Nachricht %s/%s: %s", candidate["id"],
                            candidate["channel"], number, total, result)
        finally:
            self._send_lock.release()

    def _record_attempt(self, candidate: dict, number: int, total: int, text: str) -> int:
        """Die Übergabe einer Funknachricht festhalten, bevor sie beginnt.

        Je Nachricht: Warninstanz und Revision, Auftrag des Processors, Hash des Originaltextes,
        Teil k von N, der exakt gesendete Text samt Präfix mit Hash und Bytezahl, Kanal, Zeit.
        Das Ergebnis des Funkzugangs kommt danach in dieselbe Zeile.
        """
        sw = self.store.one("SELECT alert_id FROM source_warnings WHERE id = ?", (candidate["source_warning_id"],))
        return self.store.execute(
            "INSERT INTO dispatch_attempts (candidate_id, started_at, part, parts_total, text, text_sha256, bytes,"
            " channel, alert_id, revision, job_id, input_sha256, send_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (candidate["id"], now_iso(), number, total, text, sha256_hex(text), utf8_len(text),
             candidate["channel"], (sw or {}).get("alert_id"), candidate["revision"], candidate["job_id"],
             candidate["input_sha256"], self._send_key(candidate, number, total)),
        ).lastrowid

    @staticmethod
    def _send_key(candidate: dict, number: int, total: int) -> str:
        """Sendeschlüssel einer einzelnen Nachricht: Schlüssel des Kandidaten, Originaltext, Teil."""
        return "|".join([candidate["dedupe_key"], candidate["input_sha256"] or "", f"{number}/{total}"])

    def _handed_over(self, candidate: dict, number: int, total: int) -> bool:
        """Wurde genau diese Nachricht schon übergeben (angenommen, unklar oder noch offen)?

        Kein Teil geht zweimal raus, auch wenn Fortschritt und Protokoll einmal auseinanderlaufen.
        """
        return bool(self.store.one(
            "SELECT 1 FROM dispatch_attempts WHERE send_key = ?"
            " AND (result IS NULL OR result IN ('accepted', 'unknown')) LIMIT 1",
            (self._send_key(candidate, number, total),)))

    # ------------------------------------------------------------ Aufträge aus mehreren Nachrichten

    def _job_problem(self, candidate: dict) -> Optional[str]:
        """Gilt ein Sendeauftrag aus mehreren Nachrichten noch? Grund, aus dem nicht; sonst None.

        Geprüft vor jeder einzelnen Nachricht: Der Originaltext ist derselbe (eine neue Revision
        mit gleichem Text, etwa das Ende der Aussendung, bricht nicht ab), Art und Teststatus
        sind unverändert, es liegt keine Entwarnung vor, die Daten sind live, der
        Mehrteil-Versand ist eingeschaltet, das Gateway ist nicht gesperrt oder gelöscht, und
        die Quelle ist im Kanal noch angehakt. Sperre, Betriebsmodus und Rücknahme prüft der Versand.

        Gateway und Kanal stehen hier, weil Sperren und Abwählen nur Kandidaten anfassen, die
        gerade nicht in der Übergabe an den Funk sind (Zustand attempted): Wer während der
        Übergabe einer Nachricht eingreift, hält damit die folgenden an.
        """
        if not self.config.multipart:
            return "multipart_disabled"
        sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (candidate["source_warning_id"],))
        if sw is None:
            return "source_gone"
        if sw["mode"] != "live":
            return "mode_not_live"
        if not candidate["input_sha256"] or candidate["input_sha256"] != sw["text_sha256"]:
            return "text_changed"
        if (candidate["src_kind"], candidate["src_test_status"]) != (sw["kind"], sw["test_status"]):
            return "kind_or_test_status_changed"
        if candidate["kind"] != "all_clear" and self._cleared(sw):
            return "all_clear_received"
        if sw["transport"] != TRANSPORT_ONLINE and not self.store.one(
                "SELECT 1 FROM gateways WHERE gateway_id = ? AND enabled = 1", (sw["gateway_id"],)):
            return "gateway_disabled"
        if candidate["channel"] >= 0 and not self.routed(sw, candidate["channel"]):
            return "channel_unrouted"
        return None

    def _cleared(self, sw: dict) -> bool:
        """Liegt zu dieser Warnung eine Entwarnung vor?

        Es zählt die Entwarnung der eigenen Quelle (gleicher Übertragungsweg, gleiches Gateway)
        und der als amtlich entwarnt geführte Vorfall. Die Entwarnung einer anderen Quelle, die
        dem Vorfall nicht sicher zugeordnet ist, bricht nichts ab: Sie wartet selbst auf Freigabe.
        Das Ende der Aussendung ist keine Entwarnung.
        """
        incident = self.store.one("SELECT status FROM incidents WHERE id = ?", (sw["incident_id"],))
        if incident is not None and incident["status"] == "official_all_clear":
            return True
        return bool(self.store.one(
            "SELECT 1 FROM source_warnings WHERE incident_id = ? AND transport = ? AND gateway_id = ?"
            " AND (kind = 'all_clear' OR status = 'official_all_clear') LIMIT 1",
            (sw["incident_id"], sw["transport"], sw["gateway_id"])))

    def _stop_job(self, candidate: dict, reason: str) -> None:
        """Einen Auftrag aus mehreren Nachrichten anhalten, der nicht mehr gilt.

        Ist schon eine Nachricht raus, wird er abgebrochen. Sonst wird nicht begonnen: Ist nur
        der Versand nicht (mehr) zulässig, wartet er wieder auf Prüfung; hat sich die Warnung
        geändert, ist er ersetzt.
        """
        if (candidate["parts_sent"] or 0) > 0:
            self._abort(candidate, reason)
        elif reason in ("multipart_disabled", "mode_not_live", "gateway_disabled"):
            self.store.execute(
                "UPDATE dispatch_candidates SET approved_by = NULL, approved_at = NULL WHERE id = ?",
                (candidate["id"],))
            self._set_state(candidate["id"], "held", [reason])
        else:
            self._set_state(candidate["id"], "superseded", [reason])

    def _part_attempts(self, candidate: dict) -> List[dict]:
        """Übergaben der Nachricht, die als nächste dran ist; die jüngste zuerst."""
        return self.store.all(
            "SELECT finished_at FROM dispatch_attempts WHERE candidate_id = ? AND COALESCE(part, 1) = ?"
            " ORDER BY id DESC", (candidate["id"], (candidate["parts_sent"] or 0) + 1))

    def _in_progress(self) -> List[dict]:
        """Begonnene Aufträge aus mehreren Nachrichten, bei denen noch etwas zu senden ist.

        Das sind Aufträge zwischen zwei Nachrichten und solche, deren nächste Nachricht
        gescheitert ist und noch wiederholt wird. Ist das Retry-Limit erreicht, ist der Auftrag
        nicht mehr unterwegs: Er bleibt als teilweise gesendet stehen.
        """
        rows = self.store.all(
            "SELECT * FROM dispatch_candidates WHERE parts_total > 1 AND parts_sent > 0 AND parts_sent < parts_total"
            " AND state IN ('sending', 'failed') AND approved_by IS NOT NULL ORDER BY id")
        return [row for row in rows
                if row["state"] == "sending" or len(self._part_attempts(row)) <= self.config.retry_limit]

    def _sweep_running(self) -> None:
        """Begonnene Aufträge abbrechen, die nicht mehr gelten. Die übrigen Nachrichten entfallen.

        Läuft vor jedem Versand, damit ein Abbruch sofort sichtbar ist und nicht erst, wenn die
        nächste Nachricht fällig wäre. Gründe: Sperre, kein sendender Betriebsmodus mehr,
        abgelaufene Freigabe (max_age_min) und alles aus _job_problem.
        """
        cfg = self.config
        if not self._in_progress():
            return  # der Normalfall: nichts unterwegs, keine Transaktion nötig
        with self.store.tx():
            for row in self._in_progress():
                if not cfg.dispatcher or cfg.mode not in SENDING_MODES:
                    reason: Optional[str] = "sending_disabled"
                elif self.blocked():
                    reason = "kill_switch"
                elif (age_seconds(row["approved_at"]) or 0) > cfg.max_age_min * 60:
                    reason = "approval_expired"
                else:
                    reason = self._job_problem(row)
                if reason is not None:
                    self._abort(row, reason)

    def _running(self) -> Optional[Tuple[dict, float]]:
        """Der laufende Auftrag und die Sekunden, bis seine nächste Nachricht fällig ist.

        Zwischen zwei Nachrichten eines Auftrags liegt part_delay_s (statt min_interval_s), vor
        der Wiederholung einer gescheiterten Nachricht retry_delay_s.
        """
        cfg = self.config
        for row in self._in_progress():
            if row["state"] == "sending":
                last = self.store.one(
                    "SELECT finished_at FROM dispatch_attempts WHERE candidate_id = ? AND result = 'accepted'"
                    " ORDER BY id DESC LIMIT 1", (row["id"],))
                waited = age_seconds(last["finished_at"]) if last else None
                return row, cfg.part_delay_s - (cfg.part_delay_s if waited is None else waited)
            attempts = self._part_attempts(row)
            waited = age_seconds(attempts[0]["finished_at"]) if attempts else None
            return row, cfg.retry_delay_s - (cfg.retry_delay_s if waited is None else waited)
        return None

    def seconds_until_due(self) -> Optional[float]:
        """Sekunden, bis die nächste Nachricht eines laufenden Auftrags fällig ist. None: keiner läuft."""
        cfg = self.config
        if not cfg.dispatcher or cfg.mode not in SENDING_MODES or self.blocked():
            return None
        running = self._running()
        return None if running is None else max(0.0, running[1])

    def _next(self, cfg: HubConfig) -> Optional[dict]:
        """Nächster sendbarer Kandidat oder None (auch bei erreichter Grenze).

        Ein begonnener Auftrag aus mehreren Nachrichten wird zu Ende gebracht, bevor ein
        anderer Kandidat beginnt; solange seine nächste Nachricht nicht fällig ist, wird
        nichts gesendet. Nach seiner letzten Nachricht gilt wieder der Mindestabstand.

        Der Mindestabstand gilt für jede Aussendung. Die Höchstzahl je Stunde
        gilt nur für Wetterwarnungen: Eine Gefahrenwarnung darf nie warten, weil
        Wetterwarnungen das Kontingent verbraucht haben. Gesendet wird in der
        Reihenfolge von send_rank, innerhalb gleicher Stufe nach Eingang.
        """
        running = self._running()
        if running is not None:
            return running[0] if running[1] <= 0 else None
        hour_ago = iso(now_utc() - timedelta(hours=1))
        last = self.store.one(
            "SELECT finished_at FROM dispatch_attempts WHERE result = 'accepted' AND finished_at >= ?"
            " ORDER BY finished_at DESC LIMIT 1", (hour_ago,),
        )
        if last and (age_seconds(last["finished_at"]) or 0) < cfg.min_interval_s:
            return None
        weather_full = cfg.max_per_hour > 0 and self._weather_sent_since(hour_ago) >= cfg.max_per_hour
        ready: List[Tuple[Tuple[int, int], int, int, dict]] = []

        def consider(row: dict, retry: int) -> None:
            sw = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (row["source_warning_id"],))
            if weather_full and is_weather(sw):
                return  # bleibt freigegeben in der Schlange
            ready.append((send_rank(sw), retry, row["id"], row))

        for row in self.store.all("SELECT * FROM dispatch_candidates WHERE state = 'approved' ORDER BY id"):
            # Eine Freigabe gilt nicht unbegrenzt: Lag sie zu lange in der Schlange
            # (Sperre, Grenzen, Ausfall), muss neu entschieden werden.
            if (age_seconds(row["approved_at"]) or 0) > cfg.max_age_min * 60:
                with self.store.tx():
                    self._set_state(row["id"], "held", ["approval_expired"])
                    self.store.audit("system", "approval_expired", str(row["id"]))
                continue
            consider(row, 0)
        for failed in self.store.all("SELECT * FROM dispatch_candidates WHERE state = 'failed'"
                                     " AND approved_by IS NOT NULL ORDER BY id"):
            # Je Nachricht gilt das Retry-Limit für sich. Ist es erreicht, bleibt der Kandidat stehen;
            # bei mehreren Nachrichten gehen die folgenden dann nicht mehr raus.
            attempts = self._part_attempts(failed)
            if len(attempts) > cfg.retry_limit:
                continue
            if attempts and (age_seconds(attempts[0]["finished_at"]) or 0) < cfg.retry_delay_s:
                continue
            consider(failed, 1)
        return min(ready, key=lambda entry: entry[:3])[3] if ready else None


# Gründe, aus denen ein Auftrag aus mehreren Nachrichten nicht (weiter) gesendet wird, in Worten
JOB_PROBLEMS = {
    "multipart_disabled": "der Mehrteil-Versand ist ausgeschaltet",
    "source_gone": "die Warnung ist nicht mehr gespeichert",
    "mode_not_live": "Test-/Replay-Daten sind nie sendefähig",
    "text_changed": "der Originaltext hat sich geändert",
    "kind_or_test_status_changed": "Art oder Teststatus der Warnung haben sich geändert",
    "all_clear_received": "zu dieser Warnung liegt eine Entwarnung vor",
    "part_already_handed_over": "diese Nachricht wurde schon einmal übergeben",
    "gateway_disabled": "das Gateway ist gesperrt oder gelöscht",
    "channel_unrouted": "die Quelle ist in diesem Kanal nicht mehr angehakt",
    "kill_switch": "die Aussendung wurde gesperrt",
    "sending_disabled": "der Betriebsmodus lässt keine Aussendung mehr zu",
    "approval_expired": "die Freigabe ist abgelaufen",
    "revoked": "die Freigabe wurde zurückgenommen",
    "cancelled": "vom Betreiber verworfen",
}
