"""SQLite-Speicher der Warnungen (Standard: data/warnings.db).

Eine Verbindung, durch eine Sperre geschützt. Jede schreibende Operation läuft
in einer Transaktion (BEGIN IMMEDIATE); mit synchronous=FULL ist ein COMMIT erst
fertig, wenn die Daten auf dem Datenträger liegen. Darauf stützt sich das ACK
des Ingest.

Schemaänderungen kommen als weitere Einträge in MIGRATIONS. Vor einer Migration
einer bestehenden Datei wird eine Kopie <datei>.bak-v<alt> angelegt; zurück geht
es, indem der Bot gestoppt und die Kopie zurückgespielt wird.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, List, Optional

from .util import now_iso

MIGRATIONS: List[str] = [
    # ---- Version 1 -------------------------------------------------------
    """
    CREATE TABLE gateways (
        gateway_id TEXT PRIMARY KEY,
        label TEXT NOT NULL DEFAULT '',
        token_sha256 TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        rotated_at TEXT,
        last_seen_at TEXT,
        last_function_test_at TEXT
    );
    -- Roh-Envelopes, unverändert (kanonisches JSON). processed_at IS NULL ist
    -- zugleich der Verarbeitungsauftrag: Er entsteht in derselben Transaktion.
    CREATE TABLE events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        gateway_id TEXT NOT NULL,
        alert_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        mode TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        payload TEXT NOT NULL,
        received_at TEXT NOT NULL,
        parked_until TEXT,
        processed_at TEXT,
        outcome TEXT
    );
    CREATE INDEX events_pending ON events (seq) WHERE processed_at IS NULL;
    CREATE INDEX events_alert ON events (gateway_id, alert_id, revision);
    CREATE TABLE revisions (
        gateway_id TEXT NOT NULL,
        alert_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        event_id TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        PRIMARY KEY (gateway_id, alert_id, revision)
    );
    CREATE TABLE conflicts (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        gateway_id TEXT,
        event_id TEXT,
        reason TEXT NOT NULL,
        payload TEXT
    );
    CREATE TABLE gateway_status (
        gateway_id TEXT PRIMARY KEY,
        received_at TEXT NOT NULL,
        payload TEXT NOT NULL
    );
    CREATE TABLE incidents (
        id TEXT PRIMARY KEY,
        short_id TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        status TEXT NOT NULL,
        status_note TEXT
    );
    -- Aktueller Stand einer Warninstanz einer Quelle. Die Revisionen selbst
    -- stehen unverändert in events.
    CREATE TABLE source_warnings (
        id INTEGER PRIMARY KEY,
        incident_id TEXT NOT NULL REFERENCES incidents (id),
        transport TEXT NOT NULL,
        gateway_id TEXT NOT NULL,
        alert_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        mode TEXT NOT NULL,
        kind TEXT NOT NULL,
        test_status TEXT NOT NULL,
        status TEXT NOT NULL,
        phase TEXT,
        stage_raw INTEGER,
        channel TEXT,
        ensemble_id TEXT,
        ensemble_label TEXT,
        service_id TEXT,
        incident_iid INTEGER,
        other_ensemble_id TEXT,
        cap_identifier TEXT,
        text TEXT,
        text_sha256 TEXT,
        text_origin TEXT,
        content_status TEXT,
        headline TEXT,
        area_scope TEXT,
        area_status TEXT,
        area_codes TEXT,
        area_description TEXT,
        geometry TEXT,
        relevance TEXT,
        relevance_note TEXT,
        time_quality TEXT,
        first_observed_at TEXT,
        last_observed_at TEXT,
        ended_at TEXT,
        end_observed INTEGER,
        expires_at TEXT,
        notes TEXT,
        function_test INTEGER NOT NULL DEFAULT 0,
        link_reason TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (transport, gateway_id, alert_id)
    );
    CREATE INDEX source_warnings_incident ON source_warnings (incident_id);
    CREATE INDEX source_warnings_iid ON source_warnings (ensemble_id, incident_iid);
    -- Mögliche Dubletten und bestätigte Zuordnungen, die nicht automatisch
    -- zusammengeführt werden.
    CREATE TABLE correlations (
        id INTEGER PRIMARY KEY,
        source_warning_id INTEGER NOT NULL,
        other_kind TEXT NOT NULL,
        other_id TEXT NOT NULL,
        state TEXT NOT NULL,
        score REAL,
        reason TEXT,
        created_at TEXT NOT NULL,
        decided_by TEXT,
        decided_at TEXT,
        UNIQUE (source_warning_id, other_kind, other_id)
    );
    -- Bestehende Onlinequellen (NINA/DWD), gespiegelt für Vergleich und Anzeige.
    CREATE TABLE online_warnings (
        id TEXT PRIMARY KEY,
        provider TEXT,
        title TEXT,
        description TEXT,
        area TEXT,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        broadcast_at TEXT
    );
    CREATE TABLE enrichments (
        event_id TEXT PRIMARY KEY,
        source_warning_id INTEGER,
        gateway_id TEXT NOT NULL,
        alert_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        received_at TEXT NOT NULL,
        status TEXT,
        method TEXT,
        processor_id TEXT,
        ruleset_version TEXT,
        summary TEXT,
        summary_bytes INTEGER,
        state TEXT NOT NULL,
        reasons TEXT
    );
    CREATE TABLE dispatch_candidates (
        id INTEGER PRIMARY KEY,
        dedupe_key TEXT NOT NULL UNIQUE,
        incident_id TEXT NOT NULL,
        source_warning_id INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        kind TEXT NOT NULL,
        origin TEXT NOT NULL,
        text TEXT NOT NULL,
        text_sha256 TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        complete INTEGER NOT NULL,
        facts_sha256 TEXT NOT NULL,
        channel INTEGER NOT NULL,
        interface INTEGER NOT NULL,
        state TEXT NOT NULL,
        reasons TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        approved_by TEXT,
        approved_at TEXT
    );
    CREATE INDEX dispatch_candidates_state ON dispatch_candidates (state);
    CREATE INDEX dispatch_candidates_incident ON dispatch_candidates (incident_id);
    CREATE TABLE dispatch_attempts (
        id INTEGER PRIMARY KEY,
        candidate_id INTEGER NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        result TEXT,
        packet_ids TEXT,
        error TEXT
    );
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        subject TEXT,
        detail TEXT
    );
    CREATE TABLE counters (
        name TEXT PRIMARY KEY,
        value INTEGER NOT NULL
    );
    """,
    # ---- Version 2: Kanal-Übersicht, Onlinequellen im selben Modell ---------
    """
    -- Welche Quelle in welchem Kanal ausgespielt wird (ein Eintrag = Haken gesetzt)
    CREATE TABLE channel_routes (
        channel INTEGER NOT NULL,
        source TEXT NOT NULL,
        PRIMARY KEY (channel, source)
    );
    -- auto = 1: im Modus automatic ohne Freigabe senden
    CREATE TABLE channel_settings (
        channel INTEGER PRIMARY KEY,
        auto INTEGER NOT NULL DEFAULT 0
    );
    -- Hash des Inhalts einer Onlinewarnung: erkennt, ob eine Abfrage etwas Neues bringt
    ALTER TABLE source_warnings ADD COLUMN content_sha256 TEXT;
    -- Zeitpunkt der Herausgabe bzw. des Empfangs dieser Fassung
    ALTER TABLE source_warnings ADD COLUMN issued_at TEXT;
    -- Onlinewarnungen stehen ab jetzt wie DAB+-Warnungen in source_warnings
    DROP TABLE online_warnings;
    DELETE FROM correlations WHERE other_kind = 'online';
    """,
    # ---- Version 3: Warnstufe, Mindeststufe für Wetterwarnungen je Kanal ----
    """
    -- 0 unbekannt, 1 Wetterwarnung, 2 markantes Wetter, 3 Unwetter, 4 extremes Unwetter
    ALTER TABLE source_warnings ADD COLUMN severity INTEGER NOT NULL DEFAULT 0;
    -- Wetterwarnungen des DWD erst ab dieser Stufe in den Kanal (1 = alle)
    ALTER TABLE channel_settings ADD COLUMN dwd_min INTEGER NOT NULL DEFAULT 1;
    """,
    # ---- Version 4: Kurztexte aus mehreren Funknachrichten -------------------
    """
    -- Nachrichten eines AUX-Ergebnisses in Sendereihenfolge (JSON-Liste): parts, sonst summary allein
    ALTER TABLE enrichments ADD COLUMN parts TEXT;
    -- so viele Nachrichten bräuchte das vollständige Ergebnis (NULL: nicht gemeldet)
    ALTER TABLE enrichments ADD COLUMN parts_needed INTEGER;
    ALTER TABLE enrichments ADD COLUMN input_sha256 TEXT;
    ALTER TABLE enrichments ADD COLUMN job_id TEXT;
    ALTER TABLE enrichments ADD COLUMN model_id TEXT;
    -- Ein Kandidat aus mehreren Nachrichten ist ein Sendeauftrag: parts hält die fertigen
    -- Funknachrichten samt Präfix (JSON-Liste), parts_sent den Fortschritt. text ist dann die
    -- Liste zeilenweise; an text_sha256 hängt die Freigabe des ganzen Ergebnisses.
    ALTER TABLE dispatch_candidates ADD COLUMN parts TEXT;
    ALTER TABLE dispatch_candidates ADD COLUMN parts_total INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE dispatch_candidates ADD COLUMN parts_sent INTEGER NOT NULL DEFAULT 0;
    -- Woran ein Kandidat aus einem AUX-Ergebnis gebunden ist: Hash des Originaltextes, Auftrag
    -- des Processors, Ereignis des Ergebnisses, Art und Teststatus der Warnung bei der Bildung
    ALTER TABLE dispatch_candidates ADD COLUMN input_sha256 TEXT;
    ALTER TABLE dispatch_candidates ADD COLUMN job_id TEXT;
    ALTER TABLE dispatch_candidates ADD COLUMN enrichment_event_id TEXT;
    ALTER TABLE dispatch_candidates ADD COLUMN src_kind TEXT;
    ALTER TABLE dispatch_candidates ADD COLUMN src_test_status TEXT;
    -- Jede Übergabe einer Funknachricht für sich: Teil k von N, der gesendete Text samt Präfix,
    -- sein Hash, Bytezahl, Kanal und wozu er gehört. Einträge von vor Version 4 bleiben leer.
    ALTER TABLE dispatch_attempts ADD COLUMN part INTEGER;
    ALTER TABLE dispatch_attempts ADD COLUMN parts_total INTEGER;
    ALTER TABLE dispatch_attempts ADD COLUMN text TEXT;
    ALTER TABLE dispatch_attempts ADD COLUMN text_sha256 TEXT;
    ALTER TABLE dispatch_attempts ADD COLUMN bytes INTEGER;
    ALTER TABLE dispatch_attempts ADD COLUMN channel INTEGER;
    ALTER TABLE dispatch_attempts ADD COLUMN alert_id TEXT;
    ALTER TABLE dispatch_attempts ADD COLUMN revision INTEGER;
    ALTER TABLE dispatch_attempts ADD COLUMN job_id TEXT;
    ALTER TABLE dispatch_attempts ADD COLUMN input_sha256 TEXT;
    -- Sendeschlüssel: Schlüssel des Kandidaten, Hash des Originaltextes, Teil k/N
    ALTER TABLE dispatch_attempts ADD COLUMN send_key TEXT;
    CREATE INDEX dispatch_attempts_candidate ON dispatch_attempts (candidate_id);
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)

# Ein abgelehnter Inhalt wird im Konfliktprotokoll nur mit seinem Anfang festgehalten
CONFLICT_PAYLOAD_BYTES = 2000
CONFLICT_ROW_BYTES = 200   # angesetzter Platz für die übrigen Felder eines Eintrags


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._depth = 0
        try:
            self._migrate()
        except BaseException:
            self._db.close()
            raise

    # ------------------------------------------------------------ Migration

    def _version(self) -> int:
        self._db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = self._db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        return int(row["value"]) if row else 0

    def _migrate(self) -> None:
        with self._lock:
            current = self._version()
            if current > SCHEMA_VERSION:
                raise RuntimeError(
                    f"{self.path}: Schema {current} ist neuer als diese Bot-Version ({SCHEMA_VERSION}). "
                    "Bot aktualisieren oder die Sicherung der Datenbank zurückspielen."
                )
            if current == SCHEMA_VERSION:
                return
            if current > 0 and self.path != ":memory:":
                self.backup(f"{self.path}.bak-v{current}")
            for version in range(current + 1, SCHEMA_VERSION + 1):
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    for statement in _split_statements(MIGRATIONS[version - 1]):
                        self._db.execute(statement)
                    self._db.execute(
                        "INSERT INTO meta (key, value) VALUES ('schema_version', ?)"
                        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (str(version),),
                    )
                    self._db.execute("COMMIT")
                except BaseException:
                    self._db.execute("ROLLBACK")
                    raise

    def backup(self, target: str) -> None:
        with self._lock:
            dest = sqlite3.connect(target)
            try:
                self._db.backup(dest)
            finally:
                dest.close()

    # ------------------------------------------------------------ Zugriff

    @contextmanager
    def tx(self) -> Iterator["Store"]:
        """Schreibende Transaktion; verschachtelte Aufrufe laufen in der äußeren mit."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if outer:
                    self._db.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self._db.execute("COMMIT")

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, tuple(params))

    def one(self, sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
        with self._lock:
            row = self._db.execute(sql, tuple(params)).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql: str, params: Iterable[Any] = ()) -> List[dict]:
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def scalar(self, sql: str, params: Iterable[Any] = ()) -> Any:
        with self._lock:
            row = self._db.execute(sql, tuple(params)).fetchone()
        return row[0] if row is not None else None

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ------------------------------------------------------------ Kleinteile

    def get_meta(self, key: str, default: str = "") -> str:
        value = self.scalar("SELECT value FROM meta WHERE key = ?", (key,))
        return default if value is None else str(value)

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def audit(self, actor: str, action: str, subject: str = "", detail: Any = "") -> None:
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False, sort_keys=True)
        self.execute(
            "INSERT INTO audit (at, actor, action, subject, detail) VALUES (?, ?, ?, ?, ?)",
            (now_iso(), actor, action, subject, detail[:4000]),
        )

    def count(self, name: str, by: int = 1) -> None:
        self.execute(
            "INSERT INTO counters (name, value) VALUES (?, ?)"
            " ON CONFLICT(name) DO UPDATE SET value = value + excluded.value",
            (name, by),
        )

    def counters(self) -> dict:
        return {r["name"]: r["value"] for r in self.all("SELECT name, value FROM counters ORDER BY name")}

    def conflict(self, gateway_id: Optional[str], event_id: Optional[str], reason: str,
                 payload: Optional[str] = None) -> int:
        """Konflikt festhalten. Vom abgelehnten Inhalt bleibt nur der Anfang (CONFLICT_PAYLOAD_BYTES).

        Gibt die Zahl der dafür gespeicherten Byte zurück.
        """
        kept = None
        if payload is not None:
            kept = payload.encode("utf-8")[:CONFLICT_PAYLOAD_BYTES].decode("utf-8", "ignore")
        self.execute(
            "INSERT INTO conflicts (at, gateway_id, event_id, reason, payload) VALUES (?, ?, ?, ?, ?)",
            (now_iso(), gateway_id, event_id, reason, kept),
        )
        self.count("ingest_conflicts")
        return CONFLICT_ROW_BYTES + len((kept or "").encode("utf-8"))


def _split_statements(script: str) -> List[str]:
    """SQL-Skript in Anweisungen teilen (Kommentare enthalten kein Semikolon)."""
    lines = [line for line in script.splitlines() if not line.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
