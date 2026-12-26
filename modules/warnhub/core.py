"""Verarbeitung gespeicherter Ereignisse: Warninstanz, Vorfall, Korrelation, Relevanz.

Der Ingest speichert nur. Diese Schicht läuft getrennt davon (eigener Thread)
und liest die unverarbeiteten Ereignisse in der Reihenfolge ihres Eingangs.

Drei Zustände bleiben getrennt:

  phase    Zustand der ASA-Aussendung (trigger, sustain, end, unknown)
  status   fachlicher Zustand (active, updated, official_all_clear; beim Lesen
           zusätzlich expired und unknown)
  state    Verarbeitung und Zustellung eines Sendekandidaten (dispatch.py)

Das Ende einer Aussendung, ein verstummtes Gateway oder eine abgelaufene Frist
sind nie eine Entwarnung.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import TRANSPORT_DAB, TRANSPORT_ONLINE, geo, message
from .config import HubConfig, online_source_key
from .db import Store
from .ingest import ORIGINAL_EVENTS
from .util import age_seconds, canonical_json, iso, now_iso, now_utc, parse_iso, sha256_hex

logger = logging.getLogger("warnhub")

START_STAGES = (0, 4)       # Level 1 Start, Level 2 Start: beginnt einen neuen Vorfall
FOLLOWUP_STAGES = (1, 2, 3, 5, 6)  # Update, Repeat, Critical
TEST_STAGE = 7
FUNCTION_TEST_NOTE = "asa_function_test"
AREA_LABEL_BYTES = 36
ENSEMBLE_LABEL_BYTES = 40   # Name des Sendegebiets, wie ihn das Gateway meldet
ONLINE_AREA_BYTES = 90   # Onlinewarnungen haben kurze Überschriften: Platz für die Namen der Kreise

# Zuordnungen, die auf einer festen Regel beruhen (keine Ähnlichkeitsvermutung)
SURE_LINKS = ("same_transmission", "incident_followup", "identical_repeat", "continuation_hint",
              "cap_identifier")

_ID_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"
_ID_DIGITS = "23456789"
# Üblich sind vier Zeichen (W7F2). Sind die knapp, wird die Kennung in derselben Art länger.
SHORT_ID_PATTERN = re.compile(r"^(?:[A-HJ-NPR-Z][2-9]){2,4}$")

_STOP_WORDS = frozenset(
    "eine einer einem einen eines der die das den dem des und oder nicht sie ihre ihren bitte werden wird "
    "sind ist wurde wurden durch nach über unter sowie auch noch aber kann können beim vom zum zur bis für "
    "mit von auf aus dass sich wie bei warnung meldung information amtliche gefahr".split()
)


def tokens(text: Optional[str]) -> frozenset:
    words = re.findall(r"[a-zäöüß0-9]{4,}", (text or "").casefold())
    return frozenset(w for w in words if w not in _STOP_WORDS)


def similarity(a: Optional[str], b: Optional[str]) -> float:
    """Anteil gemeinsamer Wörter am kürzeren Text (0..1). Unter fünf Wörtern: 0."""
    ta, tb = tokens(a), tokens(b)
    if min(len(ta), len(tb)) < 5:
        return 0.0
    return len(ta & tb) / float(min(len(ta), len(tb)))


# Ab dieser Ähnlichkeit gelten zwei Texte als dieselbe Meldung. Zwischen DAB+ und einer
# Onlinequelle liegt die Schwelle niedriger: Die Fassungen sind dort nie wortgleich.
SIMILAR_SAME_TRANSPORT = 0.8
SIMILAR_CROSS_TRANSPORT = 0.6
# So viele andere Warninstanzen (die jüngsten) werden auf mögliche Dubletten verglichen
DUPLICATE_CANDIDATES = 500


def same_content(text_a: Optional[str], geometry_a: Any, text_b: Optional[str], geometry_b: Any,
                 threshold: float, effort: Optional[geo.Effort] = None) -> Optional[float]:
    """Ähnlicher Text und überlappendes Gebiet: Grad der Übereinstimmung, sonst None.

    Die Flächen kommen als GeoJSON (Dict oder gespeicherter Text). Hat eine der
    beiden Meldungen keine Fläche, entscheidet der Text allein. effort begrenzt die
    Rechenzeit des Flächenvergleichs; reicht er nicht, gelten die Gebiete als überlappend.
    """
    score = similarity(text_a, text_b)
    if score < threshold:
        return None
    if geometry_a and geometry_b:
        a = json.loads(geometry_a) if isinstance(geometry_a, str) else geometry_a
        b = json.loads(geometry_b) if isinstance(geometry_b, str) else geometry_b
        if not geo.geometries_overlap(a, b, effort=effort):
            return None
    return score


class Processor:
    def __init__(self, store: Store, config: HubConfig, region: geo.Region, places: geo.Places,
                 dispatcher: Any = None, districts: Optional[geo.Districts] = None) -> None:
        self.store = store
        self.config = config
        self.region = region
        self.places = places
        self.dispatcher = dispatcher
        self.districts = districts if districts is not None else geo.Districts()
        # Gebietsprüfung eines Ereignisses, vor der Transaktion gerechnet (event_id → Ergebnis)
        self._areas: Dict[str, Tuple[Optional[dict], str, str]] = {}
        # Ortsnamen zum Gebiet einer Warninstanz ((id, Revision) → Namen). Jede Ansicht eines
        # Vorfalls braucht sie; gerechnet wird je Fassung nur einmal.
        self._place_names: Dict[Tuple[Any, Any], List[str]] = {}

    # ------------------------------------------------------------ Schleife

    def process_pending(self, limit: int = 2000) -> int:
        """Alle unverarbeiteten Ereignisse abarbeiten. Gibt die Anzahl zurück."""
        done = 0
        progressed = True
        while progressed and done < limit:
            progressed = False
            rows = self.store.all(
                "SELECT * FROM events WHERE processed_at IS NULL ORDER BY seq LIMIT ?", (limit - done,)
            )
            for row in rows:
                outcome = self._process_one(row)
                if outcome is not None:
                    done += 1
                    progressed = True
        return done

    def _process_one(self, row: dict) -> Optional[str]:
        try:
            envelope = json.loads(row["payload"])
            if self.config.mode != "disabled" and row["event_type"] in ORIGINAL_EVENTS:
                # Die Gebietsprüfung rechnet nur. Sie läuft vor der Transaktion, damit ein
                # aufwendiges Gebiet den Speicher nicht für alle anderen sperrt.
                self._areas[envelope["event_id"]] = self._area(envelope)
            with self.store.tx():
                if self.config.mode == "disabled":
                    outcome: Optional[str] = "source_disabled"
                elif not self.store.one("SELECT 1 FROM gateways WHERE gateway_id = ? AND enabled = 1",
                                        (row["gateway_id"],)):
                    # Gateway inzwischen gesperrt oder gelöscht: Was es noch geliefert hat, bleibt liegen.
                    outcome = "gateway_disabled"
                elif row["event_type"] in ORIGINAL_EVENTS:
                    outcome = self._apply_original(envelope)
                else:
                    outcome = self._apply_enrichment(envelope, row)
                if outcome is None:
                    return None
                self.store.execute(
                    "UPDATE events SET processed_at = ?, outcome = ? WHERE seq = ?",
                    (now_iso(), outcome, row["seq"]),
                )
                return outcome
        except Exception as error:  # ein fehlerhaftes Ereignis darf die Schlange nicht blockieren
            logger.exception("warnhub: Ereignis %s nicht verarbeitet", row.get("event_id"))
            with self.store.tx():
                self.store.execute(
                    "UPDATE events SET processed_at = ?, outcome = ? WHERE seq = ?",
                    (now_iso(), f"error: {type(error).__name__}: {error}"[:300], row["seq"]),
                )
                self.store.audit("system", "processing_error", row.get("event_id") or "", str(error)[:500])
                self.store.count("processing_errors")
            return "error"
        finally:
            self._areas.pop(row.get("event_id"), None)

    def _area(self, envelope: dict) -> Tuple[Optional[dict], str, str]:
        """Fläche eines Ereignisses und ihre Relevanz für die Zielregion: (Geometrie, Relevanz, Vermerk).

        Ein Gebiet aus einem Gateway mit mehr als geo.MAX_EVENT_POINTS Punkten wird nicht
        ausgewertet und nicht als Fläche übernommen: Es gilt als unbekannt. Das unveränderte
        Ereignis bleibt in events erhalten. Onlinewarnungen tragen die mitgelieferten
        Flächen der Kreise; für sie gilt die Grenze nicht.
        """
        area = envelope["warning"]["area"]
        geometry = area.get("geometry") or None
        dropped = ""
        if geometry and (envelope["source"].get("transport") or TRANSPORT_DAB) == TRANSPORT_DAB:
            points = geo.point_count(geometry)
            if points > geo.MAX_EVENT_POINTS:
                geometry = None
                dropped = f"Gebiet mit {points} Punkten nicht ausgewertet (Grenze {geo.MAX_EVENT_POINTS})"
        rel, note = geo.relevance(area.get("scope"), area.get("status"), geometry, self.region)
        return geometry, rel, (dropped if dropped and rel == geo.UNKNOWN else note)

    # ------------------------------------------------------------ Originalereignisse

    def _apply_original(self, envelope: dict) -> str:
        src, warning = envelope["source"], envelope["warning"]
        area = warning["area"]
        gateway_id, alert_id = envelope["gateway_id"], envelope["alert_id"]
        revision, observed = envelope["revision"], envelope["observed_at"]
        notes = list((envelope.get("evidence") or {}).get("notes") or [])
        transport = src.get("transport") or TRANSPORT_DAB
        current = self.store.one(
            "SELECT * FROM source_warnings WHERE transport = ? AND gateway_id = ? AND alert_id = ?",
            (transport, gateway_id, alert_id),
        )
        if current is not None and revision < current["revision"]:
            # Verspätete ältere Revision: bleibt als Historie in events, der Stand wird nicht zurückgedreht.
            if observed < (current["first_observed_at"] or observed):
                self.store.execute(
                    "UPDATE source_warnings SET first_observed_at = ? WHERE id = ?", (observed, current["id"])
                )
            return "history_only"

        text = warning.get("original_text")
        text_hash = sha256_hex(text) if text else None
        ended = envelope["event_type"] == "warning.transmission_ended"
        if envelope["event_type"] == "warning.all_clear":
            status = "official_all_clear"
        elif current is not None and current["status"] == "official_all_clear":
            status = "official_all_clear"
        elif warning["kind"] == "update":
            status = "updated"
        elif current is not None and current["text_sha256"] and text_hash and current["text_sha256"] != text_hash \
                and current["content_status"] == "complete":
            status = "updated"
        else:
            status = current["status"] if current is not None else "active"
        geometry, rel, rel_note = self._areas.get(envelope["event_id"]) or self._area(envelope)
        fields: Dict[str, Any] = {
            "revision": revision,
            "mode": envelope["mode"],
            "kind": warning["kind"],
            "test_status": warning["test_status"],
            "status": status,
            "phase": src.get("phase") or "unknown",
            "stage_raw": src.get("stage_raw"),
            "channel": src.get("channel"),
            "ensemble_id": src.get("ensemble_id"),
            "ensemble_label": src.get("ensemble_label"),
            "service_id": src.get("service_id"),
            "incident_iid": src.get("incident_id"),
            "other_ensemble_id": src.get("other_ensemble_id"),
            "cap_identifier": src.get("cap_identifier"),
            "text": text,
            "text_sha256": text_hash,
            "text_origin": warning.get("text_origin"),
            "content_status": warning.get("content_status"),
            "headline": warning.get("headline"),
            "area_scope": area.get("scope") or "unknown",
            "area_status": area.get("status"),
            "area_codes": canonical_json(sorted(area.get("location_codes") or [])),
            "area_description": area.get("description"),
            "geometry": canonical_json(geometry) if geometry else None,
            "relevance": rel,
            "relevance_note": rel_note,
            "time_quality": envelope["time_quality"],
            "last_observed_at": observed,
            # Zeitpunkt, zu dem diese Fassung herausgegeben bzw. empfangen wurde: Maß für "alt"
            "issued_at": warning.get("issued_at") or observed,
            "content_sha256": envelope.get("content_sha256"),
            "severity": int(warning.get("severity_level") or 0),
            "expires_at": warning.get("expires_at"),
            "notes": canonical_json(notes),
            # Bundesweiter ASA-Funktionstest (Hinweis des Gateways). Über die Relevanz
            # entscheidet weiter allein das Gebiet; der Hinweis dient der Anzeige, der
            # kürzeren Aufbewahrung und als Lebenszeichen der Empfangskette.
            "function_test": 1 if any(n.split(":", 1)[0].strip() == FUNCTION_TEST_NOTE for n in notes) else 0,
        }
        if fields["function_test"]:
            self.store.execute(
                "UPDATE gateways SET last_function_test_at = MAX(COALESCE(last_function_test_at, ''), ?)"
                " WHERE gateway_id = ?", (observed, gateway_id),
            )
        if ended:
            fields["ended_at"] = observed
            fields["end_observed"] = 1 if src.get("phase") == "end" else 0

        if current is None:
            incident_id, reason = self._assign_incident(envelope, geometry)
            fields.update(
                incident_id=incident_id, transport=transport, gateway_id=gateway_id, alert_id=alert_id,
                first_observed_at=observed, link_reason=reason, created_at=now_iso(),
            )
            columns = ", ".join(fields)
            marks = ", ".join("?" for _ in fields)
            sw_id = self.store.execute(
                f"INSERT INTO source_warnings ({columns}) VALUES ({marks})", list(fields.values())
            ).lastrowid
            self.store.count("warnings_new")
            self._note_cap_claims(sw_id)
        else:
            sw_id = current["id"]
            assignments = ", ".join(f"{name} = ?" for name in fields)
            self.store.execute(
                f"UPDATE source_warnings SET {assignments} WHERE id = ?", list(fields.values()) + [sw_id]
            )
        self._reconsider_repeat(sw_id)
        self._reconsider_cap_link(sw_id)
        self._find_possible_duplicates(sw_id)
        sw = self.source_warning(sw_id)
        self._refresh_incident(sw["incident_id"])
        if self.dispatcher is not None:
            self.dispatcher.evaluate(sw_id)
        return "applied"

    # ------------------------------------------------------------ Vorfall

    def _new_incident(self) -> str:
        incident_id = str(uuid.uuid4())
        # Vier Zeichen, solange welche frei sind; sonst sechs, dann acht. Jede Kennung bleibt
        # in der Art Buchstabe-Ziffer und damit über !warning <ID> abfragbar.
        for pairs in (2,) * 200 + (3,) * 200 + (4,) * 2000:
            short_id = "".join(secrets.choice(_ID_LETTERS) + secrets.choice(_ID_DIGITS) for _ in range(pairs))
            if not self.store.one("SELECT 1 FROM incidents WHERE short_id = ?", (short_id,)):
                break
        else:
            raise RuntimeError("keine freie Kennung für einen neuen Vorfall")
        now = now_iso()
        self.store.execute(
            "INSERT INTO incidents (id, short_id, created_at, updated_at, status) VALUES (?, ?, ?, ?, 'active')",
            (incident_id, short_id, now, now),
        )
        return incident_id

    def _assign_incident(self, envelope: dict, geometry: Optional[dict] = None) -> Tuple[str, str]:
        """Vorfall für eine neue Warninstanz. Nur feste Regeln führen zusammen.

        Der Incident Identifier allein genügt nie: Er hat 16 Werte und wird
        vom Sender wiederverwendet. geometry ist die übernommene Fläche (_area).
        """
        src, area = envelope["source"], envelope["warning"]["area"]
        gateway_id, mode = envelope["gateway_id"], envelope["mode"]
        transport = src.get("transport") or TRANSPORT_DAB
        cap = src.get("cap_identifier")
        if cap:
            # Dieselbe amtliche Kennung in einer anderen Quelle. Die Kennung allein belegt nichts:
            # Ein Gateway liefert sie selbst mit, und die Kennungen der Onlinequellen sind öffentlich.
            # Zusammengeführt wird nur, wenn auch Text und Gebiet zusammenpassen. Sonst entsteht ein
            # eigener Vorfall mit vorgemerkter möglicher Zuordnung (_note_cap_claims).
            text = envelope["warning"].get("original_text")
            for other in self.store.all(
                "SELECT incident_id, text, geometry FROM source_warnings WHERE mode = ? AND transport != ?"
                " AND (alert_id = ? OR cap_identifier = ?) ORDER BY id LIMIT 20",
                (mode, transport, cap, cap),
            ):
                if same_content(text, geometry, other["text"], other["geometry"],
                                SIMILAR_CROSS_TRANSPORT) is not None:
                    return other["incident_id"], "cap_identifier"
        if transport != TRANSPORT_DAB:
            return self._new_incident(), "new"
        for note in (envelope.get("evidence") or {}).get("notes") or []:
            if note.startswith("possible_continuation_of:"):
                ref = note.split(":", 1)[1].strip().split(" ")[0]
                other = self.store.one(
                    "SELECT * FROM source_warnings WHERE transport = ? AND gateway_id = ? AND alert_id = ?"
                    " AND mode = ?", (TRANSPORT_DAB, gateway_id, ref, mode),
                )
                if other and (src.get("incident_id") is None or other["incident_iid"] is None
                              or other["incident_iid"] == src.get("incident_id")):
                    return other["incident_id"], "continuation_hint"
        ensemble, iid, stage = src.get("ensemble_id"), src.get("incident_id"), src.get("stage_raw")
        observed = parse_iso(envelope["observed_at"])
        if ensemble is None or iid is None or observed is None:
            return self._new_incident(), "new"
        since = iso(observed - timedelta(minutes=self.config.incident_window_min))
        candidates = self.store.all(
            "SELECT * FROM source_warnings WHERE transport = ? AND ensemble_id = ? AND incident_iid = ?"
            " AND mode = ? AND last_observed_at >= ? ORDER BY last_observed_at DESC, id DESC",
            (TRANSPORT_DAB, ensemble, iid, mode, since),
        )
        codes = canonical_json(sorted(area.get("location_codes") or []))
        for other in candidates:
            if (other["stage_raw"] == TEST_STAGE) != (stage == TEST_STAGE):
                continue
            if stage in FOLLOWUP_STAGES:
                return other["incident_id"], "incident_followup"
            if other["gateway_id"] != gateway_id and other["stage_raw"] == stage:
                gap = abs((age_seconds(other["first_observed_at"], observed) or 1e9))
                if gap <= self.config.multi_gateway_window_s:
                    return other["incident_id"], "same_transmission"
            if (other["area_codes"] == codes and other["area_scope"] == (area.get("scope") or "unknown")
                    and other["service_id"] == src.get("service_id") and other["stage_raw"] == stage):
                return other["incident_id"], "identical_repeat"
        return self._new_incident(), "new"

    def _note_cap_claims(self, sw_id: int) -> None:
        """Gleiche amtliche Kennung in einer anderen Quelle, aber ein anderer Vorfall: nur vormerken.

        Die Zuordnung steht immer an der DAB+-Meldung. Die Kennung hat das Gateway genannt; eine
        offene Zuordnung hält deshalb dessen Meldung an, nie die amtliche Onlinewarnung.
        """
        sw = self.source_warning(sw_id)
        cap = sw["cap_identifier"]
        if not cap:
            return
        now = now_iso()
        for other in self.store.all(
            "SELECT id, incident_id, transport, text FROM source_warnings WHERE mode = ? AND transport != ?"
            " AND (alert_id = ? OR cap_identifier = ?) AND incident_id != ? ORDER BY id LIMIT 20",
            (sw["mode"], sw["transport"], cap, cap, sw["incident_id"]),
        ):
            claimant, official = (sw, other) if sw["transport"] == TRANSPORT_DAB else (other, sw)
            self.store.execute(
                "INSERT OR IGNORE INTO correlations (source_warning_id, other_kind, other_id, state, score,"
                " reason, created_at) VALUES (?, 'incident', ?, 'possible', ?, 'cap_identifier', ?)",
                (claimant["id"], official["incident_id"], similarity(sw["text"], other["text"]), now),
            )

    def _reconsider_cap_link(self, sw_id: int) -> None:
        """Eine DAB+-Meldung, die nicht mehr zur Onlinewarnung gleicher Kennung passt, ist ein eigener Vorfall.

        Die Zusammenführung über die amtliche Kennung setzt ähnlichen Text und überlappendes
        Gebiet voraus. Das muss auch für jede spätere Revision des Gateways gelten; sonst ließe
        sich nach der Zuordnung ein beliebiger Text unter der Kennung der amtlichen Warnung führen.
        """
        sw = self.source_warning(sw_id)
        if sw["transport"] != TRANSPORT_DAB or not sw["cap_identifier"] or not sw["text"]:
            return
        partners = self.store.all(
            "SELECT text, geometry FROM source_warnings WHERE incident_id = ? AND transport != ?"
            " AND (alert_id = ? OR cap_identifier = ?)",
            (sw["incident_id"], sw["transport"], sw["cap_identifier"], sw["cap_identifier"]),
        )
        if not partners or any(same_content(sw["text"], sw["geometry"], p["text"], p["geometry"],
                                            SIMILAR_CROSS_TRANSPORT) is not None for p in partners):
            return
        old = sw["incident_id"]
        new = self._new_incident()
        self.store.execute(
            "UPDATE source_warnings SET incident_id = ?, link_reason = 'split_cap_differs' WHERE id = ?",
            (new, sw_id),
        )
        self.store.execute(
            "UPDATE dispatch_candidates SET incident_id = ? WHERE source_warning_id = ?", (new, sw_id)
        )
        self.store.audit("system", "incident_split", new, f"aus {old}: gleiche amtliche Kennung, anderer Inhalt")
        self._note_cap_claims(sw_id)
        self._refresh_incident(old)

    def _reconsider_repeat(self, sw_id: int) -> None:
        """Eine als Wiederholung zugeordnete Meldung mit anderem Text ist ein eigener Vorfall."""
        sw = self.source_warning(sw_id)
        if sw["link_reason"] != "identical_repeat" or not sw["text_sha256"] or sw["content_status"] != "complete":
            return
        siblings = self.store.all(
            "SELECT text_sha256 FROM source_warnings WHERE incident_id = ? AND id != ?"
            " AND content_status = 'complete' AND text_sha256 IS NOT NULL",
            (sw["incident_id"], sw_id),
        )
        if not siblings or any(s["text_sha256"] == sw["text_sha256"] for s in siblings):
            return
        old = sw["incident_id"]
        new = self._new_incident()
        self.store.execute(
            "UPDATE source_warnings SET incident_id = ?, link_reason = 'split_text_differs' WHERE id = ?",
            (new, sw_id),
        )
        self.store.execute(
            "UPDATE dispatch_candidates SET incident_id = ? WHERE source_warning_id = ?", (new, sw_id)
        )
        self.store.audit("system", "incident_split", new, f"aus {old}: gleiche Signalisierung, anderer Text")
        self._refresh_incident(old)

    def _find_possible_duplicates(self, sw_id: int) -> None:
        """Ähnliche Warnungen anderer Vorfälle vormerken — nie zusammenführen.

        Verglichen wird über alle Quellen (DAB+ und Onlinequellen): ähnlicher
        Text und überlappendes Gebiet. Zwei Meldungen desselben Online-Anbieters
        gelten nicht als Dublette; er gibt sie bewusst getrennt heraus.

        Zwischen DAB+ und einer Onlinequelle steht der Vermerk immer an der
        DAB+-Meldung, gleich welche zuerst kam. Eine offene mögliche Dublette
        hält die Aussendung an (duplicatePolicy = hold); die amtliche
        Onlinewarnung darf deshalb nie warten, weil ein Gateway vorher einen
        ähnlichen Text geliefert hat.
        """
        sw = self.source_warning(sw_id)
        if not sw["text"] or sw["relevance"] == geo.OUTSIDE:
            return
        now = now_iso()
        since = iso(now_utc() - timedelta(minutes=self.config.incident_window_min))
        # Die jüngsten zuerst und nicht beliebig viele: Der Vergleich läuft unter der Sperre des Speichers.
        others = self.store.all(
            "SELECT id, incident_id, transport, gateway_id, text, geometry FROM source_warnings"
            " WHERE incident_id != ? AND mode = ? AND text IS NOT NULL"
            " AND last_observed_at >= ? AND relevance != ? ORDER BY id DESC LIMIT ?",
            (sw["incident_id"], sw["mode"], since, geo.OUTSIDE, DUPLICATE_CANDIDATES),
        )
        geometry = json.loads(sw["geometry"]) if sw["geometry"] else None
        effort = geo.Effort(geo.MAX_OVERLAP_EFFORT)   # ein Vorrat für alle Flächenvergleiche dieser Meldung
        for other in others:
            if sw["transport"] == TRANSPORT_ONLINE and other["transport"] == TRANSPORT_ONLINE \
                    and other["gateway_id"] == sw["gateway_id"]:
                continue
            score = same_content(
                sw["text"], geometry, other["text"], other["geometry"],
                SIMILAR_CROSS_TRANSPORT if sw["transport"] != other["transport"] else SIMILAR_SAME_TRANSPORT,
                effort)
            if score is None:
                continue
            holder, incident = sw_id, other["incident_id"]
            if sw["transport"] == TRANSPORT_ONLINE and other["transport"] != TRANSPORT_ONLINE:
                holder, incident = other["id"], sw["incident_id"]
            self.store.execute(
                "INSERT OR IGNORE INTO correlations (source_warning_id, other_kind, other_id, state, score,"
                " reason, created_at) VALUES (?, 'incident', ?, 'possible', ?, 'text_and_area', ?)",
                (holder, incident, score, now),
            )

    def _refresh_incident(self, incident_id: str) -> None:
        sws = self.store.all("SELECT * FROM source_warnings WHERE incident_id = ? ORDER BY id", (incident_id,))
        if not sws:
            return
        status, note = "active", None
        if any(s["status"] == "updated" for s in sws):
            status = "updated"
        clears = [s for s in sws if s["status"] == "official_all_clear"]
        if clears:
            others = [s for s in sws if s["status"] != "official_all_clear"]
            if all(self._clear_covers(c, others) for c in clears[-1:]):
                status = "official_all_clear"
            else:
                note = "Entwarnung nur für einen Teil des Gebiets oder nicht sicher zugeordnet"
        self.store.execute(
            "UPDATE incidents SET status = ?, status_note = ?, updated_at = ? WHERE id = ?",
            (status, note, now_iso(), incident_id),
        )

    @staticmethod
    def _clear_covers(clear: dict, others: List[dict]) -> bool:
        """Deckt eine Entwarnung das Gebiet der übrigen Meldungen des Vorfalls?"""
        if clear["link_reason"] not in SURE_LINKS + ("new",):
            return False
        # Eine Entwarnung hebt nur Meldungen der eigenen Quelle auf: gleicher Übertragungsweg, bei
        # DAB+ dasselbe Gateway oder dieselbe Aussendung (Ensemble und Incident Identifier, beide
        # auf beiden Seiten bekannt). Ein Gateway kann so keine Warnung einer Onlinequelle aufheben.
        for other in others:
            if other["transport"] != clear["transport"]:
                return False
            if other["gateway_id"] != clear["gateway_id"] and (
                    clear["transport"] != TRANSPORT_DAB
                    or clear["ensemble_id"] is None or other["ensemble_id"] != clear["ensemble_id"]
                    or clear["incident_iid"] is None or other["incident_iid"] != clear["incident_iid"]):
                return False
        if clear["area_scope"] == "ensemble":
            # Eine fehlende Ensemble-Kennung stimmt mit nichts überein, auch nicht mit einer fehlenden.
            return all(clear["ensemble_id"] is not None and o["ensemble_id"] == clear["ensemble_id"]
                       for o in others)
        if clear["area_scope"] != "coded" or clear["area_status"] != "known":
            return False
        cleared = set(json.loads(clear["area_codes"] or "[]"))
        for other in others:
            if other["area_scope"] != "coded":
                return False
            if not set(json.loads(other["area_codes"] or "[]")) <= cleared:
                return False
        return True

    # ------------------------------------------------------------ Aufbereitung (AUX)

    def _apply_enrichment(self, envelope: dict, row: dict) -> Optional[str]:
        gateway_id, alert_id, revision = envelope["gateway_id"], envelope["alert_id"], envelope["revision"]
        processor = envelope.get("processor") or {}
        original = self.store.one(
            "SELECT e.payload FROM revisions r JOIN events e ON e.event_id = r.event_id"
            " WHERE r.gateway_id = ? AND r.alert_id = ? AND r.revision = ?",
            (gateway_id, alert_id, revision),
        )
        sw = self.store.one(
            "SELECT * FROM source_warnings WHERE transport = ? AND gateway_id = ? AND alert_id = ?",
            (TRANSPORT_DAB, gateway_id, alert_id),
        )
        # Die Nachrichten des Ergebnisses: parts, wenn die Liste nicht leer ist, sonst summary allein.
        messages = message.result_messages(processor)
        needed = processor.get("parts_needed")
        base = (row["event_id"], sw["id"] if sw else None, gateway_id, alert_id, revision, row["received_at"],
                processor.get("status"), processor.get("method"), processor.get("processor_id"),
                processor.get("ruleset_version"), processor.get("summary"),
                len((processor.get("summary") or "").encode("utf-8")),
                canonical_json(messages), needed if isinstance(needed, int) else None,
                processor.get("input_sha256"), processor.get("job_id"), processor.get("model_id"))
        insert = ("INSERT OR REPLACE INTO enrichments (event_id, source_warning_id, gateway_id, alert_id, revision,"
                  " received_at, status, method, processor_id, ruleset_version, summary, summary_bytes, parts,"
                  " parts_needed, input_sha256, job_id, model_id, state, reasons)"
                  " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
        if original is None or sw is None:
            # Ergebnis vor seinem Original: begrenzt parken, nie verwenden.
            if not row["parked_until"]:
                until = iso(now_utc() + timedelta(minutes=self.config.enrichment_park_min))
                self.store.execute("UPDATE events SET parked_until = ? WHERE seq = ?", (until, row["seq"]))
                self.store.execute(insert, base + ("parked", canonical_json(["original_missing"])))
                return None
            if (age_seconds(row["parked_until"]) or 0) < 0:
                return None
            self.store.execute(insert, base + ("rejected", canonical_json(["original_missing"])))
            self.store.audit("system", "enrichment_discarded", row["event_id"], "Original nicht eingetroffen")
            self.store.count("enrichments_rejected")
            return "enrichment_without_original"
        original_envelope = json.loads(original["payload"])
        original_text = original_envelope["warning"].get("original_text")
        incident = self.store.one("SELECT * FROM incidents WHERE id = ?", (sw["incident_id"],))
        prefix = message.prefix_for(incident["short_id"], sw["kind"], sw["test_status"])
        label = self.area_label(sw)
        prefix_bytes = len((prefix + (f"{label}: " if label else "")).encode("utf-8"))
        reasons = message.check_enrichment(
            processor,
            current_revision=sw["revision"],
            event_revision=revision,
            text_sha256=sha256_hex(original_text) if original_text else None,
            envelope_text_sha256=(envelope.get("evidence") or {}).get("original_text_sha256"),
            original_text=original_text,
            prefix_bytes=prefix_bytes,
            max_bytes=self.config.max_bytes,
            allowed_methods=self.config.allowed_aux_methods,
            max_parts=self.config.max_parts,
            short_id=incident["short_id"],
            kind=sw["kind"],
            test_status=sw["test_status"],
        )
        # Dieselbe Textfassung kann unter einer späteren Revision weiterleben
        # (z. B. nach dem Ende der Aussendung). Dann ist das Ergebnis nicht überholt.
        if "stale_revision" in reasons and original_text and sha256_hex(original_text) == sw["text_sha256"]:
            reasons.remove("stale_revision")
        state = self._enrichment_state(reasons, len(messages) > 1)
        self.store.execute(insert, base + (state, canonical_json(reasons)))
        if state in ("rejected", "stale"):
            self.store.count("enrichments_rejected")
            self.store.audit("system", "enrichment_rejected", row["event_id"], ", ".join(reasons))
        elif state == "unused":
            self.store.count("enrichments_unused")
        elif self.dispatcher is not None:
            self.dispatcher.evaluate_enrichment(row["event_id"])
        return f"enrichment_{state}"

    def _enrichment_state(self, reasons: List[str], multipart: bool) -> str:
        """Zustand eines geprüften AUX-Ergebnisses aus den Gründen der Prüfung.

          valid       formal gültig, Verfahren zugelassen
          review      formal gültig, aber nur von Hand freizugeben (Verfahren nicht zugelassen
                      oder Sprachmodell beteiligt)
          incomplete  mehrere Nachrichten, als unvollständig gemeldet: wartet auf Entscheidung
                      oder geht mit sendIncomplete gekennzeichnet raus
          unused      mehrere Nachrichten, aber der Mehrteil-Versand ist aus: nur Archiv und ACP
          stale       überholt
          rejected    nicht verwendbar

        Ein Ergebnis aus einer Nachricht, das als unvollständig gemeldet ist, bleibt wie bisher
        abgelehnt. reasons wird um multipart_disabled ergänzt, wenn das der Grund ist.
        """
        soft = message.INCOMPLETE_REASONS + message.REVIEW_REASONS
        if any(reason not in soft for reason in reasons):
            return "stale" if "stale_revision" in reasons else "rejected"
        if any(reason in message.INCOMPLETE_REASONS for reason in reasons):
            state = "incomplete" if multipart else "rejected"
        else:
            state = "review" if reasons else "valid"
        if multipart and state != "rejected" and not self.config.multipart:
            reasons.append("multipart_disabled")
            return "unused"
        return state

    # ------------------------------------------------------------ Onlinequellen

    def sync_online(self, warnings: List[dict], complete: bool = True) -> Dict[str, int]:
        """Aktuellen Stand der Onlinequellen (NINA-Schnittstelle, DWD) übernehmen.

        warnings: je Warnung ein Dict mit id, provider, title, description, ars
        (Liste der Kreise), msg_type (alert/update/cancel), sent, expires.
        Eine Warnung wird wie eine DAB+-Warninstanz gespeichert: mit Revisionen,
        Gebiet (Flächen der Kreise), Vorfall und Sendekandidat.

        complete: Die Abfrage hat alle Kreise erreicht. Nur dann gelten nicht
        mehr gelistete Warnungen als beendet — das ist keine Entwarnung.

        Wetterwarnungen des DWD tragen als Kennung ihre Überschrift (der DWD
        vergibt je Kreis eine eigene). Dieselbe Überschrift kommt deshalb bei
        jeder neuen Warnlage wieder. War eine Wetterwarnung länger als
        weather_gap_min nicht gelistet, beginnt mit ihrem Wiederauftauchen eine
        neue Warninstanz mit eigenem Vorfall — sonst bliebe jede spätere
        Warnlage gleichen Namens stumm.
        """
        now = now_iso()
        stats = {"new": 0, "changed": 0, "unchanged": 0, "ended": 0}
        seen = set()
        with self.store.tx():
            for item in warnings:
                warning_id = str(item.get("id") or "").strip()[:200]
                provider = (str(item.get("provider") or "").strip() or "NINA")[:40]
                title = message.normalize_text(item.get("title"))[:300]
                if not warning_id or not title:
                    continue
                description = str(item.get("description") or "").strip()[:8000]
                ars = sorted({str(a)[:5] for a in item.get("ars") or [] if str(a)[:5].isdigit()})
                msg_type = str(item.get("msg_type") or "").casefold()
                kind = {"update": "update", "cancel": "all_clear"}.get(msg_type, "alert")
                expires = iso(parse_iso(item.get("expires"))) if parse_iso(item.get("expires")) else None
                try:
                    severity = max(0, min(4, int(item.get("severity") or 0)))
                except (TypeError, ValueError):
                    severity = 0
                content = sha256_hex(canonical_json([title, description, ars, kind, expires, severity]))
                columns = "id, alert_id, revision, content_sha256, area_codes, text, headline, severity, last_observed_at"
                if online_source_key(provider) == "dwd":
                    # jüngste Warnlage unter dieser Überschrift
                    current = self.store.one(
                        f"SELECT {columns} FROM source_warnings WHERE transport = ? AND gateway_id = ?"
                        " AND (alert_id = ? OR substr(alert_id, 1, ?) = ?) ORDER BY id DESC LIMIT 1",
                        (TRANSPORT_ONLINE, provider, warning_id, len(warning_id) + 1, warning_id + "@"),
                    )
                    gap_s = max(int(self.config.weather_gap_min), 3 * int(self.config.online_poll_min)) * 60
                    if current is not None and (age_seconds(current["last_observed_at"]) or 0) > gap_s:
                        current = None
                        warning_id = f"{warning_id}@{now}"
                    elif current is not None:
                        warning_id = current["alert_id"]
                else:
                    current = self.store.one(
                        f"SELECT {columns} FROM source_warnings WHERE transport = ? AND gateway_id = ? AND alert_id = ?",
                        (TRANSPORT_ONLINE, provider, warning_id),
                    )
                seen.add((provider, warning_id))
                if current is not None and not complete:
                    # Teilabfrage (ein Kreis, ohne Beschreibung): Bekanntes ergänzen, nie verkürzen
                    known = [c[4:] for c in json.loads(current["area_codes"] or "[]") if c.startswith("ARS:")]
                    ars = sorted(set(ars) | set(known))
                    if not description and (current["text"] or "").startswith(current["headline"] or "\x00"):
                        description = current["text"][len(current["headline"]):].strip()
                    severity = max(severity, current["severity"] or 0)
                    content = sha256_hex(canonical_json([title, description, ars, kind, expires, severity]))
                if current is not None and current["content_sha256"] == content:
                    self.store.execute(
                        "UPDATE source_warnings SET last_observed_at = ?, ended_at = NULL WHERE id = ?",
                        (now, current["id"]),
                    )
                    stats["unchanged"] += 1
                    continue
                revision = current["revision"] + 1 if current is not None else 1
                geometry = self.districts.geometry_for(ars, online=True)
                names = [d.title for d in (self.districts.get(a) for a in ars) if d is not None]
                text = f"{title}\n{description}" if description else title
                issued = iso(parse_iso(item.get("sent"))) if parse_iso(item.get("sent")) else now
                envelope = {
                    "schema_version": "1.0",
                    "event_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{provider}|{warning_id}|{revision}|{content}")),
                    "gateway_id": provider,
                    "event_type": "warning.all_clear" if kind == "all_clear" else
                                  "warning.observed" if current is None else "warning.updated",
                    "mode": "live",
                    "observed_at": now,
                    "time_quality": "synced",
                    "alert_id": warning_id,
                    "revision": revision,
                    "content_sha256": content,
                    "source": {"transport": TRANSPORT_ONLINE, "phase": "listed", "cap_identifier": warning_id},
                    "warning": {
                        "kind": kind, "test_status": "actual", "original_text": text, "text_origin": "other",
                        "content_status": "complete", "headline": title, "language": "de",
                        "severity_level": severity,
                        "issued_at": issued, "expires_at": expires,
                        "area": {
                            "description": None, "location_codes": [f"ARS:{a}" for a in ars], "geometry": geometry,
                            "scope": "coded" if geometry else "unknown", "status": "known" if geometry else "unknown",
                            "districts": names,
                        },
                    },
                    "evidence": {"notes": []},
                }
                self.store.execute(
                    "INSERT OR IGNORE INTO events (event_id, gateway_id, alert_id, revision, event_type, mode,"
                    " payload_sha256, payload, received_at, processed_at, outcome)"
                    " VALUES (?, ?, ?, ?, ?, 'live', ?, ?, ?, ?, 'applied')",
                    (envelope["event_id"], provider, warning_id, revision, envelope["event_type"], content,
                     canonical_json(envelope), now, now),
                )
                self._apply_original(envelope)
                stats["new" if current is None else "changed"] += 1
            if complete:
                for row in self.store.all(
                    "SELECT id, incident_id, gateway_id, alert_id FROM source_warnings WHERE transport = ?"
                    " AND ended_at IS NULL", (TRANSPORT_ONLINE,),
                ):
                    if (row["gateway_id"], row["alert_id"]) in seen:
                        continue
                    self.store.execute(
                        "UPDATE source_warnings SET ended_at = ?, end_observed = 1 WHERE id = ?", (now, row["id"])
                    )
                    self._refresh_incident(row["incident_id"])
                    stats["ended"] += 1
            self.store.set_meta("online_last_ok", now)
        return stats

    def record_online_ok(self) -> None:
        self.store.set_meta("online_last_ok", now_iso())

    def record_online_failure(self) -> None:
        self.store.set_meta("online_last_error", now_iso())

    # ------------------------------------------------------------ Lesen

    def source_warning(self, sw_id: int) -> dict:
        row = self.store.one("SELECT * FROM source_warnings WHERE id = ?", (sw_id,))
        if row is None:
            raise KeyError(sw_id)
        return row

    def area_label(self, sw: dict, compact: bool = False) -> str:
        """Gebiet in Worten für Funknachricht und Anzeige. Leer = unbekannt.

        compact: kürzeste Form, wenn die Nachricht sonst nicht ins Budget passt.
        """
        if sw.get("transport") == TRANSPORT_ONLINE:
            codes = [c[4:] for c in json.loads(sw.get("area_codes") or "[]") if c.startswith("ARS:")]
            found = [d for d in (self.districts.get(c) for c in codes) if d is not None]
            # Hanau zählt bei NINA zum Main-Kinzig-Kreis und hat dort keinen eigenen Schlüssel
            total = len([d for d in self.districts.items if d.ars != "06415"])
            names = [d.short for d in found]
            if not found:
                label = ""
            elif len(found) >= total:
                label = "ganz Hessen"
            elif compact:
                label = names[0] if len(names) == 1 else f"{len(names)} Kreise in Hessen"
            else:
                label = "/".join(names)
                if len(label.encode("utf-8")) > ONLINE_AREA_BYTES:
                    kept: List[str] = []
                    for name in names:
                        if len("/".join(kept + [name]).encode("utf-8")) > ONLINE_AREA_BYTES - 5:
                            break
                        kept.append(name)
                    label = "/".join(kept) + f" +{len(names) - len(kept)}"
        elif sw.get("area_description"):
            label = message.normalize_text(sw["area_description"])[:60]
        elif sw.get("area_scope") == "ensemble":
            # Der Name kommt vom Gateway: einzeilig und kurz, sonst trüge er eigene Zeilen in die Funknachricht.
            name = (message.normalize_text(sw.get("ensemble_label")) or message.normalize_text(sw.get("channel"))
                    or message.normalize_text(sw.get("ensemble_id")))
            label = f"Sendegebiet {message.clip_bytes(name, ENSEMBLE_LABEL_BYTES).strip()}".strip()
        elif sw.get("geometry"):
            geometry = json.loads(sw["geometry"])
            names = list(self._names_in(sw, geometry))
            # Höchstens so viele Orte, wie in rund 36 Byte passen: Die Angabe zählt zum Budget.
            while len(names) > 1 and len(("Raum " + "/".join(names)).encode("utf-8")) > AREA_LABEL_BYTES:
                names.pop()
            if names:
                label = "Raum " + "/".join(names)
            else:
                center = geo.center_of(geometry)
                label = f"Gebiet um {center[0]:.2f}N {center[1]:.2f}E" if center else ""
        else:
            label = ""
        if label and sw.get("area_status") == "partial":
            label += " (unvollst.)"
        return label

    def _names_in(self, sw: dict, geometry: dict) -> List[str]:
        """Die größten Orte im Gebiet einer Warninstanz, je Fassung einmal gerechnet."""
        key = (sw.get("id"), sw.get("revision"))
        if None in key:
            return self.places.within(geometry, 3)
        names = self._place_names.get(key)
        if names is None:
            if len(self._place_names) >= 2000:
                self._place_names.clear()
            names = self._place_names[key] = self.places.within(geometry, 3)
        return names

    def incident_state(self, incident: dict, sws: List[dict]) -> Tuple[str, str]:
        """Fachlicher Zustand zum jetzigen Zeitpunkt, mit Erläuterung.

        expired und unknown ergeben sich aus der Zeit und werden deshalb beim
        Lesen bestimmt. Keiner der beiden Werte ist eine Entwarnung.
        """
        if incident["status"] == "official_all_clear":
            return "official_all_clear", "amtliche Entwarnung empfangen"
        note = incident.get("status_note") or ""
        expiries = [s["expires_at"] for s in sws]
        if sws and all(expiries) and all((age_seconds(e) or 0) > 0 for e in expiries):
            return "expired", "Gültigkeit abgelaufen; keine Entwarnung bekannt"
        hold = self.config.active_hold_min * 60
        recent = [s for s in sws if (age_seconds(s["ended_at"] or s["last_observed_at"]) or 1e12) <= hold]
        ongoing = [s for s in recent if not s["ended_at"]]
        online = bool(sws) and all(s["transport"] == TRANSPORT_ONLINE for s in sws)
        if ongoing:
            return incident["status"], note or ("wird von der Quelle gelistet" if online else "Aussendung läuft")
        ended = "Nicht mehr gelistet" if online else "Aussendung beendet"
        if recent:
            return incident["status"], note or f"{ended}; keine Entwarnung bekannt"
        return "unknown", note or f"{ended}; aktueller Stand unbekannt, keine Entwarnung bekannt"

    def source_label(self, sw: Optional[dict]) -> str:
        """Kennzeichnung der Quelle am Anfang einer Funknachricht."""
        if sw is not None and sw.get("transport") == TRANSPORT_ONLINE:
            return sw.get("gateway_id") or "NINA"
        return message.SOURCE_LABEL

    def message_text(self, sw: dict) -> Optional[str]:
        """Der Text, aus dem die Funknachricht entsteht.

        Bei Onlinewarnungen die amtliche Überschrift: Sie ist als Kurzfassung
        gedacht, die Beschreibung bleibt für die Abfrage beim Bot.
        """
        return sw.get("headline") if sw.get("transport") == TRANSPORT_ONLINE else sw.get("text")

    def is_test(self, sws: List[dict]) -> bool:
        return any(s["test_status"] == "test" for s in sws)

    # ------------------------------------------------------------ Aufbewahrung

    def prune(self) -> Dict[str, int]:
        """Alte Warninstanzen nach der Aufbewahrungsregel löschen.

        Maßgeblich ist, wann der Bot eine Warninstanz zuerst erhalten hat (nicht
        die Uhr des Gateways). Gehört sie zu einem Vorfall, der die Zielregion
        berührt oder dessen Gebiet unklar ist, gilt retain_days. Sonst gilt für
        Meldungen des ASA-Funktionstests retain_function_test_days und für
        alles andere außerhalb der Region retain_irrelevant_days. Ein Vorfall
        verschwindet, wenn keine Warninstanz mehr zu ihm gehört.
        """
        removed = {"function_test": 0, "irrelevant": 0, "other": 0}
        now = now_utc()
        limits = {
            "function_test": iso(now - timedelta(days=self.config.retain_function_test_days)),
            "irrelevant": iso(now - timedelta(days=self.config.retain_irrelevant_days)),
            "other": iso(now - timedelta(days=self.config.retain_days)),
        }
        with self.store.tx():
            relevant = {r["incident_id"] for r in self.store.all(
                "SELECT DISTINCT incident_id FROM source_warnings WHERE relevance != ?", (geo.OUTSIDE,))}
            rows = self.store.all(
                "SELECT id, incident_id, gateway_id, alert_id, function_test, created_at FROM source_warnings"
                " WHERE created_at < ?", (max(limits.values()),))
            for sw in rows:
                group = ("other" if sw["incident_id"] in relevant
                         else "function_test" if sw["function_test"] else "irrelevant")
                if sw["created_at"] >= limits[group]:
                    continue
                scope = (sw["gateway_id"], sw["alert_id"])
                self.store.execute("DELETE FROM events WHERE gateway_id = ? AND alert_id = ?", scope)
                self.store.execute("DELETE FROM revisions WHERE gateway_id = ? AND alert_id = ?", scope)
                self.store.execute("DELETE FROM enrichments WHERE gateway_id = ? AND alert_id = ?", scope)
                self.store.execute("DELETE FROM correlations WHERE source_warning_id = ?", (sw["id"],))
                self.store.execute(
                    "DELETE FROM dispatch_attempts WHERE candidate_id IN"
                    " (SELECT id FROM dispatch_candidates WHERE source_warning_id = ?)", (sw["id"],))
                self.store.execute("DELETE FROM dispatch_candidates WHERE source_warning_id = ?", (sw["id"],))
                self.store.execute("DELETE FROM source_warnings WHERE id = ?", (sw["id"],))
                removed[group] += 1
            self.store.execute(
                "DELETE FROM incidents WHERE NOT EXISTS"
                " (SELECT 1 FROM source_warnings s WHERE s.incident_id = incidents.id) AND created_at < ?",
                (max(limits.values()),))
            self.store.execute("DELETE FROM conflicts WHERE at < ?", (limits["other"],))
            self.store.execute("DELETE FROM audit WHERE at < ?", (limits["other"],))
            if any(removed.values()):
                self.store.audit("system", "retention", "", removed)
        return removed
