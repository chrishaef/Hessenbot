"""Annahme der Ereignisse eines Gateways (API v1), unabhängig vom Web-Framework.

Reihenfolge der Prüfungen: Token, Rate-Limit, Tageskontingent, Größe, JSON, Schema,
Zuordnung Token → gateway_id, Idempotenz, Revisionskonflikt. Erst nach dem COMMIT
gibt es ein ACK. Das ACK bestätigt die gespeicherte Übernahme, keine Aussendung.

Für vorübergehende Probleme gibt es nie einen 4xx-Code: Das Gateway legt solche
Ereignisse sonst endgültig beiseite.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, Optional, Tuple, Union

from . import TRANSPORT_DAB
from .config import HubConfig
from .contracts import ENVELOPE, RECEIVER_STATUS, Contracts
from .db import Store
from .util import EARLIEST_YEAR_UNSYNCED, canonical_json, now_iso, now_utc, sha256_hex, timestamp_problem

Response = Tuple[int, Dict[str, Any], Dict[str, str]]
Body = Union[bytes, Callable[[], bytes]]

ORIGINAL_EVENTS = ("warning.observed", "warning.updated", "warning.transmission_ended", "warning.all_clear")


class RateLimiter:
    """Gleitendes Fenster von 60 s je Schlüssel."""

    WINDOW_S = 60.0

    def __init__(self) -> None:
        self._hits: Dict[str, deque] = {}
        self._lock = threading.Lock()
        self._swept = 0.0

    def check(self, key: str, limit: int, now: Optional[float] = None) -> Optional[int]:
        """None = erlaubt, sonst Sekunden bis zum nächsten freien Platz."""
        if limit <= 0:
            return None
        now = time.monotonic() if now is None else now
        with self._lock:
            self._sweep(now)
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.WINDOW_S:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(self.WINDOW_S - (now - hits[0])) + 1)
            hits.append(now)
        return None

    def _sweep(self, now: float) -> None:
        """Schlüssel vergessen, deren jüngster Treffer älter als das Fenster ist.

        Läuft höchstens einmal je Fenster: Ein Schlüssel, der nie wiederkommt, bliebe sonst
        für immer im Speicher.
        """
        if now - self._swept < self.WINDOW_S:
            return
        self._swept = now
        for stale in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.WINDOW_S]:
            del self._hits[stale]


class IngestService:
    def __init__(self, store: Store, contracts: Contracts, config: HubConfig,
                 on_stored: Optional[Callable[[], None]] = None) -> None:
        self.store = store
        self.contracts = contracts
        self.config = config
        self.on_stored = on_stored or (lambda: None)
        self.limiter = RateLimiter()
        # Zähler abgelehnter Anfragen: im Speicher gesammelt, damit nicht jede Ablehnung
        # einen Schreibvorgang auslöst (flush_counts schreibt sie gesammelt weg).
        self._counts: Dict[str, int] = {}
        self._counts_lock = threading.Lock()

    # ------------------------------------------------------------ Zähler und Kontingent

    def _note(self, name: str) -> None:
        with self._counts_lock:
            self._counts[name] = self._counts.get(name, 0) + 1

    def flush_counts(self) -> None:
        """Gesammelte Zähler in den Speicher schreiben (je Durchlauf und mit jedem angenommenen Ereignis)."""
        with self._counts_lock:
            counts, self._counts = self._counts, {}
        if counts:
            with self.store.tx():
                for name, value in counts.items():
                    self.store.count(name, value)

    def stored_bytes_today(self, gateway_id: str) -> int:
        """Byte, die heute (UTC) für dieses Gateway gespeichert wurden: Ereignisse und Konflikteinträge."""
        day, _, used = self.store.get_meta(f"ingest_bytes:{gateway_id}").partition(":")
        return int(used) if day == now_iso()[:10] and used.isdigit() else 0

    def _add_stored_bytes(self, gateway_id: str, count: int) -> None:
        self.store.set_meta(f"ingest_bytes:{gateway_id}",
                            f"{now_iso()[:10]}:{self.stored_bytes_today(gateway_id) + int(count)}")

    def _over_budget(self, gateway_id: str) -> Optional[Response]:
        """429, wenn das Tageskontingent des Gateways aufgebraucht ist. Das Gateway behält seine Ereignisse."""
        limit = int(self.config.max_bytes_per_day)
        if limit <= 0 or self.stored_bytes_today(gateway_id) < limit:
            return None
        self._note("ingest_over_budget")
        now = now_utc()
        midnight = 86400 - (now.hour * 3600 + now.minute * 60 + now.second)
        return (429, {"error": "daily storage budget of this gateway is used up", "limit": limit},
                {"Retry-After": str(max(60, min(3600, midnight)))})

    # ------------------------------------------------------------ Gateways

    def add_gateway(self, gateway_id: str, label: str = "", actor: str = "system") -> str:
        """Gateway anlegen. Gibt den Token zurück; gespeichert wird nur sein Hash."""
        gateway_id = gateway_id.strip()
        if not _valid_gateway_id(gateway_id):
            raise ValueError("gateway_id: 2 bis 63 Zeichen aus A-Z a-z 0-9 . _ -, am Anfang kein Sonderzeichen")
        token = secrets.token_urlsafe(32)
        with self.store.tx():
            if self.store.one("SELECT 1 FROM gateways WHERE gateway_id = ?", (gateway_id,)):
                raise ValueError(f"Gateway {gateway_id} gibt es schon")
            self.store.execute(
                "INSERT INTO gateways (gateway_id, label, token_sha256, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
                (gateway_id, label.strip()[:80], sha256_hex(token), now_iso()),
            )
            self.store.audit(actor, "gateway_added", gateway_id)
        return token

    def rotate_token(self, gateway_id: str, actor: str = "system") -> str:
        token = secrets.token_urlsafe(32)
        with self.store.tx():
            changed = self.store.execute(
                "UPDATE gateways SET token_sha256 = ?, rotated_at = ? WHERE gateway_id = ?",
                (sha256_hex(token), now_iso(), gateway_id),
            ).rowcount
            if not changed:
                raise ValueError(f"Gateway {gateway_id} unbekannt")
            self.store.audit(actor, "gateway_token_rotated", gateway_id)
        return token

    def set_gateway_enabled(self, gateway_id: str, enabled: bool, actor: str = "system") -> None:
        with self.store.tx():
            self.store.execute("UPDATE gateways SET enabled = ? WHERE gateway_id = ?", (int(enabled), gateway_id))
            stopped = None if enabled else self._stop_pending(gateway_id)
            self.store.audit(actor, "gateway_enabled" if enabled else "gateway_disabled", gateway_id,
                             stopped or "")

    def remove_gateway(self, gateway_id: str, actor: str = "system") -> None:
        """Zugang löschen. Bereits gespeicherte Ereignisse bleiben erhalten."""
        with self.store.tx():
            self.store.execute("DELETE FROM gateways WHERE gateway_id = ?", (gateway_id,))
            self.store.audit(actor, "gateway_removed", gateway_id, self._stop_pending(gateway_id))

    def _stop_pending(self, gateway_id: str) -> Dict[str, int]:
        """Anhalten, was ein gesperrtes oder gelöschtes Gateway schon geliefert hat.

        Noch nicht verarbeitete Ereignisse werden nicht mehr verarbeitet (outcome
        gateway_disabled; sie bleiben gespeichert). Freigegebene, noch nicht gesendete
        Meldungen aus seinen Warnungen warten wieder auf Freigabe. Ein Sendeauftrag aus
        mehreren Nachrichten, von dem schon ein Teil raus ist, wird abgebrochen.

        Eine Nachricht, die in diesem Augenblick an den Funk übergeben wird (Zustand attempted),
        lässt sich nicht mehr aufhalten und bleibt hier unberührt. Die folgenden Nachrichten
        desselben Auftrags hält der Versand an: Er prüft das Gateway vor jeder Nachricht
        (Dispatcher._job_problem).
        """
        now = now_iso()
        events = self.store.execute(
            "UPDATE events SET processed_at = ?, outcome = 'gateway_disabled'"
            " WHERE gateway_id = ? AND processed_at IS NULL", (now, gateway_id)).rowcount
        waiting = self.store.all(
            "SELECT c.id, c.reasons, c.parts_sent FROM dispatch_candidates c"
            " JOIN source_warnings s ON s.id = c.source_warning_id"
            " WHERE s.transport = ? AND s.gateway_id = ? AND c.approved_by IS NOT NULL"
            " AND c.state IN ('approved', 'failed', 'sending')", (TRANSPORT_DAB, gateway_id))
        for candidate in waiting:
            reasons = json.loads(candidate["reasons"] or "[]")
            if "gateway_disabled" not in reasons:
                reasons.append("gateway_disabled")
            if candidate["parts_sent"]:
                # Ein Teil ist schon raus: abgebrochen; eine neue Freigabe gibt es dafür nicht.
                self.store.execute(
                    "UPDATE dispatch_candidates SET state = 'aborted', reasons = ?, updated_at = ? WHERE id = ?",
                    (canonical_json(reasons), now, candidate["id"]))
                continue
            self.store.execute(
                "UPDATE dispatch_candidates SET state = 'held', approved_by = NULL, approved_at = NULL,"
                " reasons = ?, updated_at = ? WHERE id = ?", (canonical_json(reasons), now, candidate["id"]))
        return {"events_stopped": events, "candidates_held": len(waiting)}

    def _gateway_for(self, token: Optional[str]) -> Optional[str]:
        if not token:
            return None
        digest = sha256_hex(token)
        found = None
        # Alle Einträge vergleichen, damit die Laufzeit nichts über Treffer verrät.
        for row in self.store.all("SELECT gateway_id, token_sha256, enabled FROM gateways"):
            if hmac.compare_digest(row["token_sha256"], digest) and row["enabled"]:
                found = row["gateway_id"]
        return found

    # ------------------------------------------------------------ gemeinsame Vorprüfung

    def _precheck(self, token: Optional[str], raw: Body, remote: str,
                  stores: bool = False) -> Tuple[Optional[Response], str, bytes]:
        """Token, Limits und Größe prüfen. Gibt (Ablehnung oder None, gateway_id, Inhalt) zurück.

        raw ist der Inhalt oder eine Funktion, die ihn liest. Gelesen wird erst nach Token und
        Limits: Eine Anfrage ohne gültigen Token kostet so weder das Einlesen noch einen
        Schreibvorgang. stores: Die Anfrage legt etwas ab; dann gilt zusätzlich das
        Tageskontingent des Gateways.
        """
        gateway_id = self._gateway_for(token)
        if gateway_id is None:
            wait = self.limiter.check(f"unauth:{remote}", self.config.unauth_limit_per_min)
            if wait is not None:
                return (429, {"error": "too many requests"}, {"Retry-After": str(wait)}), "", b""
            self._note("ingest_unauthorized")
            return (401, {"error": "unauthorized"}, {}), "", b""
        wait = self.limiter.check(f"gw:{gateway_id}", self.config.rate_limit_per_min)
        if wait is not None:
            self._note("ingest_rate_limited")
            return (429, {"error": "too many requests"}, {"Retry-After": str(wait)}), gateway_id, b""
        if stores:
            over = self._over_budget(gateway_id)
            if over is not None:
                return over, gateway_id, b""
        body = raw() if callable(raw) else raw
        if len(body) > self.config.max_request_bytes:
            self._note("ingest_oversize")
            return ((413, {"error": "request too large", "limit": self.config.max_request_bytes}, {}),
                    gateway_id, b"")
        return None, gateway_id, body

    @staticmethod
    def _parse(raw: bytes) -> Optional[Any]:
        """JSON-Objekt oder None. NaN und Infinity sind kein JSON und werden nicht angenommen:

        Das Schema ließe sie als Zahl durch, und sie brächten spätere Rechnungen zum Scheitern.
        """
        try:
            value = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None
        return value if isinstance(value, dict) else None

    # ------------------------------------------------------------ Endpunkte

    def health(self, token: Optional[str], remote: str = "") -> Response:
        """GET /api/v1/warnings/health"""
        if self._gateway_for(token) is None:
            wait = self.limiter.check(f"unauth:{remote}", self.config.unauth_limit_per_min)
            if wait is not None:
                return 429, {"error": "too many requests"}, {"Retry-After": str(wait)}
            return 401, {"error": "unauthorized"}, {}
        return 200, {"status": "ok", "api": "v1"}, {}

    def ingest(self, token: Optional[str], raw: Body, remote: str = "") -> Response:
        """POST /api/v1/warnings/ingest. raw: der Inhalt oder eine Funktion, die ihn liest."""
        early, gateway_id, raw = self._precheck(token, raw, remote, stores=True)
        if early is not None:
            return early
        envelope = self._parse(raw)
        if envelope is None:
            self.store.count("ingest_invalid_json")
            return 400, {"error": "body is not a UTF-8 JSON object"}, {}
        errors = self.contracts.errors(ENVELOPE, envelope)
        if errors:
            self.store.count("ingest_schema_errors")
            return 422, {"error": "schema violation", "details": errors}, {}
        # Uhr des Gateways nicht gestellt und als unsicher gemeldet: annehmen (wartet auf Freigabe)
        unsynced = envelope.get("time_quality") != "synced"
        implausible = timestamp_problem(envelope, earliest_year=EARLIEST_YEAR_UNSYNCED if unsynced else None)
        if implausible:
            self.store.count("ingest_schema_errors")
            return 422, {"error": "implausible timestamp", "details": [implausible]}, {}
        event_id = envelope["event_id"]
        if envelope["gateway_id"] != gateway_id:
            with self.store.tx():
                self._add_stored_bytes(gateway_id, self.store.conflict(
                    gateway_id, event_id, "gateway_id gehört nicht zum Token"))
            return 403, {"error": "gateway_id does not match the token"}, {}

        payload = canonical_json(envelope)
        digest = sha256_hex(payload)
        alert_id, revision = envelope["alert_id"], envelope["revision"]
        original = envelope["event_type"] in ORIGINAL_EVENTS
        with self.store.tx():
            known = self.store.one("SELECT payload_sha256 FROM events WHERE event_id = ?", (event_id,))
            if known is not None:
                if known["payload_sha256"] == digest:
                    self.store.count("ingest_duplicates")
                    return 200, _ack(event_id, duplicate=True), {}
                self._add_stored_bytes(gateway_id, self.store.conflict(
                    gateway_id, event_id, "event_id mit anderem Inhalt erneut gesendet", payload))
                return 409, {"error": "event_id already stored with different content", "event_id": event_id}, {}
            if original:
                if self.store.one(
                    "SELECT 1 FROM revisions WHERE gateway_id = ? AND alert_id = ? AND revision = ?",
                    (gateway_id, alert_id, revision),
                ):
                    self._add_stored_bytes(gateway_id, self.store.conflict(
                        gateway_id, event_id, "Revision liegt unter anderer event_id vor", payload))
                    return 409, {"error": "revision conflict", "alert_id": alert_id, "revision": revision}, {}
                self.store.execute(
                    "INSERT INTO revisions (gateway_id, alert_id, revision, event_id, content_sha256)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (gateway_id, alert_id, revision, event_id,
                     sha256_hex(canonical_json([envelope["source"], envelope["warning"]]))),
                )
            self.store.execute(
                "INSERT INTO events (event_id, gateway_id, alert_id, revision, event_type, mode,"
                " payload_sha256, payload, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, gateway_id, alert_id, revision, envelope["event_type"], envelope["mode"],
                 digest, payload, now_iso()),
            )
            self.store.execute("UPDATE gateways SET last_seen_at = ? WHERE gateway_id = ?", (now_iso(), gateway_id))
            self._add_stored_bytes(gateway_id, len(payload.encode("utf-8")))
            self.store.count("ingest_accepted")
            self.flush_counts()
        # Ab hier ist das Ereignis dauerhaft gespeichert; die Verarbeitung läuft getrennt.
        try:
            self.on_stored()
        except Exception:
            pass
        return 201, _ack(event_id, duplicate=False), {}

    def receiver_status(self, token: Optional[str], raw: Body, remote: str = "") -> Response:
        """POST /api/v1/warnings/receivers/status — nie eine Warnung."""
        early, gateway_id, raw = self._precheck(token, raw, remote)
        if early is not None:
            return early
        report = self._parse(raw)
        if report is None:
            return 400, {"error": "body is not a UTF-8 JSON object"}, {}
        errors = self.contracts.errors(RECEIVER_STATUS, report)
        if errors:
            return 422, {"error": "schema violation", "details": errors}, {}
        # Der Status eines Gateways ohne gestellte Uhr soll ankommen: Sein Alter misst der Bot selbst.
        implausible = timestamp_problem(report, earliest_year=EARLIEST_YEAR_UNSYNCED)
        if implausible:
            return 422, {"error": "implausible timestamp", "details": [implausible]}, {}
        if report["gateway_id"] != gateway_id:
            return 403, {"error": "gateway_id does not match the token"}, {}
        with self.store.tx():
            self.store.execute(
                "INSERT INTO gateway_status (gateway_id, received_at, payload) VALUES (?, ?, ?)"
                " ON CONFLICT(gateway_id) DO UPDATE SET received_at = excluded.received_at,"
                " payload = excluded.payload",
                (gateway_id, now_iso(), canonical_json(report)),
            )
            self.store.execute("UPDATE gateways SET last_seen_at = ? WHERE gateway_id = ?", (now_iso(), gateway_id))
        return 200, {"status": "accepted"}, {}


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _ack(event_id: str, duplicate: bool) -> Dict[str, Any]:
    return {"event_id": event_id, "status": "accepted", "stored": True, "duplicate": duplicate}


def _valid_gateway_id(value: str) -> bool:
    import re

    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,62}", value or ""))
