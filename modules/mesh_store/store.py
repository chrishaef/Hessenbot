# SQLite mesh store: WAL, schema migrations, background writer queue, retention.
from __future__ import annotations

import os
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from modules.log import logger
from modules.paths import ensure_parent_dir, path_in_repo

SCHEMA_VERSION = 8
_REQUIRED_V1_TABLES = (
    "schema_meta",
    "nodes",
    "packet_observations",
    "traceroute_paths",
    "telemetry_samples",
)

_SCHEMA_V2_SQL = """
CREATE INDEX IF NOT EXISTS idx_po_via_mqtt_ts ON packet_observations(via_mqtt, ts);
CREATE INDEX IF NOT EXISTS idx_nodes_last_heard ON nodes(last_heard);
"""

_WRITER_ERROR_BACKOFF_S = 0.5
_WRITER_RECONNECT_AFTER = 3

_SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY NOT NULL,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
  node_id INTEGER PRIMARY KEY NOT NULL,
  short_name TEXT,
  long_name TEXT,
  role INTEGER,
  hw_model INTEGER,
  lat REAL,
  lon REAL,
  alt REAL,
  position_src TEXT,
  position_ts REAL,
  hops_away INTEGER,
  via_mqtt INTEGER NOT NULL DEFAULT 0,
  last_heard REAL NOT NULL,
  first_seen REAL NOT NULL,
  public_key TEXT,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS packet_observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  from_id INTEGER NOT NULL,
  to_id INTEGER,
  port TEXT NOT NULL,
  hops INTEGER,
  via_mqtt INTEGER NOT NULL DEFAULT 0,
  packet_id INTEGER,
  want_response INTEGER,
  is_reply INTEGER,
  from_lat REAL,
  from_lon REAL,
  to_lat REAL,
  to_lon REAL
);
CREATE INDEX IF NOT EXISTS idx_po_ts ON packet_observations(ts);
CREATE INDEX IF NOT EXISTS idx_po_from_ts ON packet_observations(from_id, ts);
CREATE INDEX IF NOT EXISTS idx_po_port_ts ON packet_observations(port, ts);

CREATE TABLE IF NOT EXISTS traceroute_paths (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  obs_id INTEGER REFERENCES packet_observations(id) ON DELETE CASCADE,
  ts REAL NOT NULL,
  from_id INTEGER NOT NULL,
  to_id INTEGER NOT NULL,
  route_json TEXT,
  route_back_json TEXT,
  snr_towards_json TEXT,
  snr_back_json TEXT,
  positions_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_tr_ts ON traceroute_paths(ts);
CREATE INDEX IF NOT EXISTS idx_tr_obs ON traceroute_paths(obs_id);

CREATE TABLE IF NOT EXISTS telemetry_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  node_id INTEGER NOT NULL,
  metric TEXT NOT NULL,
  value REAL NOT NULL,
  unit TEXT
);
CREATE INDEX IF NOT EXISTS idx_tel_node_metric_ts ON telemetry_samples(node_id, metric, ts);
"""


class MeshStoreError(Exception):
    """Base error for mesh_store operations."""


class SchemaTooNewError(MeshStoreError):
    """Database schema_version is newer than this code understands."""


@dataclass(frozen=True)
class MeshStoreConfig:
    """Runtime options for the mesh store (from config / tests)."""

    enabled: bool = False
    db_path: str = "data/mesh_store.db"
    max_mb: int = 512
    packet_retain_days: int = 30
    telemetry_retain_days: int = 90
    telemetry_raw_retain_hours: int = 72
    node_retain_days: int = 30
    retention_interval_seconds: int = 3600
    queue_maxsize: int = 10_000
    batch_size: int = 100
    flush_interval_s: float = 0.5
    busy_timeout_ms: int = 5000


@dataclass(frozen=True)
class NodeRecord:
    node_id: int
    short_name: Optional[str] = None
    long_name: Optional[str] = None
    role: Optional[int] = None
    hw_model: Optional[int] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt: Optional[float] = None
    position_src: Optional[str] = None
    position_ts: Optional[float] = None
    hops_away: Optional[int] = None
    via_mqtt: int = 0
    last_heard: Optional[float] = None
    public_key: Optional[str] = None


@dataclass(frozen=True)
class ObservationRecord:
    ts: float
    from_id: int
    port: str
    to_id: Optional[int] = None
    hops: Optional[int] = None
    via_mqtt: int = 0
    last_hop_mqtt: int = 0
    packet_id: Optional[int] = None
    want_response: Optional[int] = None
    is_reply: Optional[int] = None
    from_lat: Optional[float] = None
    from_lon: Optional[float] = None
    to_lat: Optional[float] = None
    to_lon: Optional[float] = None
    direct_rf: int = 0
    directed: int = 0


@dataclass(frozen=True)
class TracerouteRecord:
    ts: float
    from_id: int
    to_id: int
    route_json: Optional[str] = None
    route_back_json: Optional[str] = None
    snr_towards_json: Optional[str] = None
    snr_back_json: Optional[str] = None
    positions_json: Optional[str] = None
    obs_id: Optional[int] = None
    # v8: Zuordnung zu einer Traceroute (Anfrage-Paket-ID) und Herkunft der Beobachtung.
    # packet_id = ID dieses Pakets, request_id = ID der Anfrage (nur bei Antworten),
    # gateway_id = Node, die das Paket auf MQTT hochgeladen hat (source 'mqtt').
    packet_id: Optional[int] = None
    request_id: Optional[int] = None
    gateway_id: Optional[int] = None
    source: str = "radio"  # radio | mqtt


@dataclass(frozen=True)
class TelemetryRecord:
    ts: float
    node_id: int
    metric: str
    value: float
    unit: Optional[str] = None


@dataclass(frozen=True)
class AckRecord:
    """Mesh delivery outcome for an own send, keyed by the sent packet_id."""

    packet_id: int
    state: str  # 'delivered' | 'failed' | 'pki'
    ts: float


@dataclass(frozen=True)
class TracerouteJobRecord:
    """Admin/mesh traceroute job history (ACP + !trace status)."""

    ts_enqueued: float
    status: str  # queued | running | ok | fail | aborted
    dest_id: int
    requester_id: int
    node_int: int
    channel: int
    source: str = "mesh"  # mesh | acp
    ts_started: Optional[float] = None
    ts_finished: Optional[float] = None
    fail_reason: Optional[str] = None
    result_text: Optional[str] = None
    path_id: Optional[int] = None


@dataclass(frozen=True)
class TracerouteJobUpdate:
    """Partial update for an existing traceroute_jobs row (writer queue)."""

    job_id: int
    status: Optional[str] = None
    ts_started: Optional[float] = None
    ts_finished: Optional[float] = None
    fail_reason: Optional[str] = None
    result_text: Optional[str] = None
    path_id: Optional[int] = None


def config_from_module_settings(settings: Any) -> MeshStoreConfig:
    """Build MeshStoreConfig from modules.settings attributes (fallbacks safe)."""
    return MeshStoreConfig(
        enabled=bool(getattr(settings, "mesh_store_enabled", False)),
        db_path=str(getattr(settings, "mesh_store_db", "data/mesh_store.db") or "data/mesh_store.db"),
        max_mb=max(16, int(getattr(settings, "mesh_store_max_mb", 512) or 512)),
        packet_retain_days=max(1, int(getattr(settings, "mesh_store_packet_retain_days", 30) or 30)),
        telemetry_retain_days=max(1, int(getattr(settings, "mesh_store_telemetry_retain_days", 90) or 90)),
        telemetry_raw_retain_hours=max(
            1, int(getattr(settings, "mesh_store_telemetry_raw_retain_hours", 72) or 72)
        ),
        node_retain_days=max(
            1, int(getattr(settings, "mesh_store_node_retain_days", 30) or 30)
        ),
        retention_interval_seconds=max(
            60,
            min(
                86400 * 7,
                int(getattr(settings, "mesh_store_retention_interval_seconds", 3600) or 3600),
            ),
        ),
    )


def _resolve_db_path(rel_or_abs: str) -> str:
    return path_in_repo(rel_or_abs)


def _chmod_store_files(db_path: str) -> None:
    """Owner-only mode for DB and WAL/SHM sidecars when present."""
    for path in (db_path, f"{db_path}-wal", f"{db_path}-shm"):
        if not os.path.isfile(path):
            continue
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def connect_db(db_path: str, *, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    """Open SQLite with WAL and foreign keys; create parent dir + mode 600."""
    ensure_parent_dir(db_path)
    created = not os.path.isfile(db_path)
    conn = sqlite3.connect(db_path, timeout=max(1.0, busy_timeout_ms / 1000.0), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # auto_vacuum only takes effect on an empty DB before tables exist.
    if created:
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    _chmod_store_files(db_path)
    return conn


def read_schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_meta'"
    ).fetchone()
    if not row:
        return 0
    meta = conn.execute(
        "SELECT value FROM schema_meta WHERE key='schema_version'"
    ).fetchone()
    if not meta:
        return 0
    try:
        return int(meta["value"])
    except (TypeError, ValueError):
        return 0


def _required_tables_present(conn: sqlite3.Connection) -> bool:
    names = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    return all(t in names for t in _REQUIRED_V1_TABLES)


def _set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(int(version)),),
    )
    conn.commit()


def migrate(conn: sqlite3.Connection) -> int:
    """Apply schema migrations up to SCHEMA_VERSION. Returns resulting version.

    Raises SchemaTooNewError if the on-disk version is newer than this code.
    """
    conn.execute("PRAGMA foreign_keys=ON")
    version = read_schema_version(conn)
    if version > SCHEMA_VERSION:
        raise SchemaTooNewError(
            f"mesh_store schema_version={version} newer than code ({SCHEMA_VERSION})"
        )
    if version < 1:
        conn.executescript(_SCHEMA_V1_SQL)
        if not _required_tables_present(conn):
            raise MeshStoreError("mesh_store migration v1 incomplete (tables missing)")
        _set_schema_version(conn, 1)
        version = 1
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 2:
        conn.executescript(_SCHEMA_V2_SQL)
        _set_schema_version(conn, 2)
        version = 2
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 3:
        _migrate_to_v3(conn)
        _set_schema_version(conn, 3)
        version = 3
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 4:
        _migrate_to_v4(conn)
        _set_schema_version(conn, 4)
        version = 4
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 5:
        _migrate_to_v5(conn)
        _set_schema_version(conn, 5)
        version = 5
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 6:
        _migrate_to_v6(conn)
        _set_schema_version(conn, 6)
        version = 6
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 7:
        _migrate_to_v7(conn)
        _set_schema_version(conn, 7)
        version = 7
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    if version < 8:
        _migrate_to_v8(conn)
        _set_schema_version(conn, 8)
        version = 8
        logger.info("System: mesh_store migrated to schema_version=%s", version)
    return version


def _nodes_has_column(conn: sqlite3.Connection, name: str) -> bool:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(nodes)").fetchall()}
    return name in cols


def _obs_has_column(conn: sqlite3.Connection, name: str) -> bool:
    cols = {
        str(r[1])
        for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
    }
    return name in cols


def _migrate_to_v4(conn: sqlite3.Connection) -> None:
    """direct_rf/directed flags + unique packet_id for TX/RX dedup.

    Idempotent: ADD COLUMN only if missing; duplicate packet_id rows collapsed
    before the unique index so a filled v3 DB resumes after a partial run.
    """
    if not _obs_has_column(conn, "direct_rf"):
        conn.execute(
            "ALTER TABLE packet_observations ADD COLUMN direct_rf INTEGER NOT NULL DEFAULT 0"
        )
    if not _obs_has_column(conn, "directed"):
        conn.execute(
            "ALTER TABLE packet_observations ADD COLUMN directed INTEGER NOT NULL DEFAULT 0"
        )
    conn.commit()
    conn.execute(
        """
        DELETE FROM packet_observations
        WHERE packet_id IS NOT NULL
          AND id NOT IN (
            SELECT MIN(id) FROM packet_observations
            WHERE packet_id IS NOT NULL
            GROUP BY packet_id
          )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_po_packet_id "
        "ON packet_observations(packet_id) WHERE packet_id IS NOT NULL"
    )
    conn.commit()


def _migrate_to_v5(conn: sqlite3.Connection) -> None:
    """last_hop_mqtt: MQTT/UDP last hop into this node (≠ sticky via_mqtt path bit)."""
    if not _obs_has_column(conn, "last_hop_mqtt"):
        conn.execute(
            "ALTER TABLE packet_observations ADD COLUMN last_hop_mqtt "
            "INTEGER NOT NULL DEFAULT 0"
        )
    conn.commit()


def _migrate_to_v6(conn: sqlite3.Connection) -> None:
    """ack_state/ack_ts: mesh delivery outcome for an own send with wantAck.

    NULL = no ACK requested/observed, 'delivered', 'failed', 'pki'.
    """
    if not _obs_has_column(conn, "ack_state"):
        conn.execute("ALTER TABLE packet_observations ADD COLUMN ack_state TEXT")
    if not _obs_has_column(conn, "ack_ts"):
        conn.execute("ALTER TABLE packet_observations ADD COLUMN ack_ts REAL")
    conn.commit()


def _migrate_to_v7(conn: sqlite3.Connection) -> None:
    """traceroute_jobs: ACP/mesh job history (queued→running→ok/fail/aborted)."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS traceroute_jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts_enqueued REAL NOT NULL,
          ts_started REAL,
          ts_finished REAL,
          status TEXT NOT NULL,
          dest_id INTEGER NOT NULL,
          requester_id INTEGER NOT NULL,
          node_int INTEGER NOT NULL,
          channel INTEGER NOT NULL,
          source TEXT NOT NULL DEFAULT 'mesh',
          fail_reason TEXT,
          result_text TEXT,
          path_id INTEGER REFERENCES traceroute_paths(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tr_jobs_enqueued ON traceroute_jobs(ts_enqueued);
        CREATE INDEX IF NOT EXISTS idx_tr_jobs_status_ts ON traceroute_jobs(status, ts_enqueued);
        CREATE INDEX IF NOT EXISTS idx_tr_jobs_requester_ts
          ON traceroute_jobs(requester_id, ts_enqueued);
        """
    )
    conn.commit()


def _table_has_column(conn: sqlite3.Connection, table: str, name: str) -> bool:
    cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    return name in cols


def _migrate_to_v8(conn: sqlite3.Connection) -> None:
    """traceroute_paths: Paket-/Anfrage-ID, hochladendes Gateway und Quelle.

    Eine Traceroute besteht aus mehreren Beobachtungen (Anfrage und Antwort, auf MQTT
    zusätzlich je weiterleitendem Gateway ein Zwischenstand). ``packet_id``/``request_id``
    fassen sie zu einer Traceroute zusammen; ``source='mqtt'`` kennzeichnet Zwischenstände
    aus dem bot-eigenen MQTT-Mithörer. Idempotent (ADD COLUMN nur wenn nötig).
    """
    for name, ddl in (
        ("packet_id", "INTEGER"),
        ("request_id", "INTEGER"),
        ("gateway_id", "INTEGER"),
        ("source", "TEXT NOT NULL DEFAULT 'radio'"),
    ):
        if not _table_has_column(conn, "traceroute_paths", name):
            conn.execute(f"ALTER TABLE traceroute_paths ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tr_packet ON traceroute_paths(packet_id) "
        "WHERE packet_id IS NOT NULL"
    )
    conn.commit()


_V3_BACKFILL_BATCH = 5_000


def _migrate_to_v3(conn: sqlite3.Connection) -> None:
    """Add last_heard_rf/mqtt; backfill RF only from pure-RF obs (via_mqtt=0).

    Observation ``via_mqtt`` is the path bit (crossed MQTT), not last-hop transport.
    - ``last_heard_rf``: only MAX(ts) where obs.via_mqtt=0. Never copy ``last_heard``
      (sticky HF Dual-Nodes often have MQTT-fresh ``last_heard`` → false green).
    - ``last_heard_mqtt``: MAX(ts) where obs.via_mqtt=1 (weak path-bit hint), then
      sticky ``via_mqtt=1`` nodes may copy ``last_heard`` when still NULL.
    Aggregates observations once (GROUP BY), then batched UPDATEs against the temp
    table so start/migrate does not run per-node scans on the full obs table.
    """
    t0 = time.time()
    if not _nodes_has_column(conn, "last_heard_rf"):
        conn.execute("ALTER TABLE nodes ADD COLUMN last_heard_rf REAL")
    if not _nodes_has_column(conn, "last_heard_mqtt"):
        conn.execute("ALTER TABLE nodes ADD COLUMN last_heard_mqtt REAL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_nodes_last_heard_rf ON nodes(last_heard_rf)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_nodes_last_heard_mqtt ON nodes(last_heard_mqtt)"
    )
    conn.commit()

    conn.execute("DROP TABLE IF EXISTS _mesh_v3_obs_max")
    conn.execute(
        """
        CREATE TEMP TABLE _mesh_v3_obs_max AS
        SELECT from_id AS node_id,
               MAX(CASE WHEN via_mqtt = 0 THEN ts END) AS max_rf,
               MAX(CASE WHEN via_mqtt = 1 THEN ts END) AS max_mqtt
        FROM packet_observations
        GROUP BY from_id
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_mesh_v3_obs_max_node "
        "ON _mesh_v3_obs_max(node_id)"
    )

    node_ids = [
        int(r[0])
        for r in conn.execute(
            "SELECT node_id FROM nodes WHERE last_heard_rf IS NULL OR last_heard_mqtt IS NULL "
            "ORDER BY node_id"
        ).fetchall()
    ]
    filled_rf = 0
    filled_mqtt = 0
    for i in range(0, len(node_ids), _V3_BACKFILL_BATCH):
        batch = node_ids[i : i + _V3_BACKFILL_BATCH]
        placeholders = ",".join("?" * len(batch))
        cur = conn.execute(
            f"""
            UPDATE nodes SET last_heard_rf = (
              SELECT max_rf FROM _mesh_v3_obs_max
              WHERE _mesh_v3_obs_max.node_id = nodes.node_id
            )
            WHERE last_heard_rf IS NULL
              AND node_id IN ({placeholders})
              AND EXISTS (
                SELECT 1 FROM _mesh_v3_obs_max o
                WHERE o.node_id = nodes.node_id AND o.max_rf IS NOT NULL
              )
            """,
            batch,
        )
        filled_rf += int(cur.rowcount or 0)
        cur = conn.execute(
            f"""
            UPDATE nodes SET last_heard_mqtt = (
              SELECT max_mqtt FROM _mesh_v3_obs_max
              WHERE _mesh_v3_obs_max.node_id = nodes.node_id
            )
            WHERE last_heard_mqtt IS NULL
              AND node_id IN ({placeholders})
              AND EXISTS (
                SELECT 1 FROM _mesh_v3_obs_max o
                WHERE o.node_id = nodes.node_id AND o.max_mqtt IS NOT NULL
              )
            """,
            batch,
        )
        filled_mqtt += int(cur.rowcount or 0)
        # Sticky MQTT-only: last_heard is trustworthy when via_mqtt stayed 1.
        # Never do the same for RF (W1).
        cur = conn.execute(
            f"""
            UPDATE nodes SET last_heard_mqtt = last_heard
            WHERE last_heard_mqtt IS NULL AND via_mqtt = 1
              AND node_id IN ({placeholders})
            """,
            batch,
        )
        filled_mqtt += int(cur.rowcount or 0)
        conn.commit()

    conn.execute("DROP TABLE IF EXISTS _mesh_v3_obs_max")
    conn.commit()
    logger.info(
        "System: mesh_store v3 backfill nodes=%s rf_rows=%s mqtt_rows=%s took=%.2fs",
        len(node_ids),
        filled_rf,
        filled_mqtt,
        time.time() - t0,
    )


class MeshStore:
    """Thread-safe writer queue in front of a WAL SQLite database."""

    def __init__(self, cfg: MeshStoreConfig) -> None:
        self.cfg = cfg
        self.db_path = _resolve_db_path(cfg.db_path)
        self._q: queue.Queue[Optional[tuple[str, Any]]] = queue.Queue(maxsize=max(1, cfg.queue_maxsize))
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._retention_pending = threading.Event()
        self._started = False
        self._lock = threading.Lock()
        self._drop_lock = threading.Lock()
        self._dropped = 0
        self._writer_conn: Optional[sqlite3.Connection] = None

    @property
    def dropped_count(self) -> int:
        with self._drop_lock:
            return self._dropped

    @property
    def is_started(self) -> bool:
        with self._lock:
            return self._started

    def start(self) -> bool:
        """Migrate schema and start the background writer (idempotent).

        Returns True if the writer is running. Failures are logged; the bot must
        not crash — the store simply stays inactive.
        """
        if not self.cfg.enabled:
            return False
        with self._lock:
            if self._started:
                return True
            try:
                conn = connect_db(self.db_path, busy_timeout_ms=self.cfg.busy_timeout_ms)
                try:
                    ver = migrate(conn)
                finally:
                    conn.close()
                _chmod_store_files(self.db_path)
            except SchemaTooNewError as exc:
                logger.error("System: mesh_store start aborted: %s", exc)
                return False
            except Exception:
                logger.exception("System: mesh_store start failed (store disabled)")
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._writer_loop,
                name="mesh-store-writer",
                daemon=True,
            )
            self._thread.start()
            self._started = True
            logger.info(
                "System: mesh_store writer started path=%s schema=%s",
                self.db_path,
                ver,
            )
            return True

    def stop(self, timeout: float = 10.0) -> None:
        """Flush and stop the writer thread."""
        with self._lock:
            if not self._started:
                return
            self._stop.set()
            # Ensure a sentinel can be queued even when the queue is full (K6).
            while True:
                try:
                    self._q.put_nowait(None)
                    break
                except queue.Full:
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        break
            thread = self._thread
            self._thread = None
            self._started = False
        if thread is not None:
            thread.join(timeout=timeout)
        logger.info("System: mesh_store writer stopped path=%s", self.db_path)

    def connect_readonly(self) -> sqlite3.Connection:
        """Open a short-lived connection for reads (caller closes).

        When the writer is already running, skip migrate — ``start()`` owns
        schema upgrades (incl. heavy v3 backfill). Otherwise migrate so a
        standalone read of an older file still upgrades safely.
        """
        if not self.cfg.enabled and not os.path.isfile(self.db_path):
            raise FileNotFoundError(self.db_path)
        conn = connect_db(self.db_path, busy_timeout_ms=self.cfg.busy_timeout_ms)
        if self._started:
            return conn
        try:
            migrate(conn)
        except SchemaTooNewError:
            # Still allow reads of existing tables; caller sees current version.
            pass
        return conn

    def schema_version(self) -> int:
        conn = self.connect_readonly()
        try:
            return read_schema_version(conn)
        finally:
            conn.close()

    def enqueue_upsert_node(self, record: NodeRecord) -> bool:
        return self._enqueue("upsert_node", record)

    def enqueue_observation(self, record: ObservationRecord) -> bool:
        return self._enqueue("observation", record)

    def enqueue_traceroute(self, record: TracerouteRecord) -> bool:
        return self._enqueue("traceroute", record)

    def enqueue_telemetry(self, record: TelemetryRecord) -> bool:
        return self._enqueue("telemetry", record)

    def enqueue_ack(self, record: AckRecord) -> bool:
        return self._enqueue("ack", record)

    def enqueue_traceroute_job_update(self, record: TracerouteJobUpdate) -> bool:
        return self._enqueue("traceroute_job_update", record)

    def create_traceroute_job(self, record: TracerouteJobRecord) -> Optional[int]:
        """Insert a job row synchronously (enqueue path; returns new id)."""
        if not self.cfg.enabled:
            return None
        conn = connect_db(self.db_path, busy_timeout_ms=self.cfg.busy_timeout_ms)
        try:
            migrate(conn)
            cur = conn.execute(
                """
                INSERT INTO traceroute_jobs(
                  ts_enqueued, ts_started, ts_finished, status,
                  dest_id, requester_id, node_int, channel, source,
                  fail_reason, result_text, path_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    float(record.ts_enqueued),
                    record.ts_started,
                    record.ts_finished,
                    str(record.status or "queued"),
                    int(record.dest_id),
                    int(record.requester_id),
                    int(record.node_int),
                    int(record.channel),
                    str(record.source or "mesh"),
                    record.fail_reason,
                    record.result_text,
                    record.path_id,
                ),
            )
            conn.commit()
            try:
                return int(cur.lastrowid) if cur.lastrowid else None
            except (TypeError, ValueError):
                return None
        except sqlite3.Error:
            logger.exception("System: mesh_store create traceroute_job failed")
            return None
        finally:
            conn.close()
            _chmod_store_files(self.db_path)

    def list_traceroute_jobs(
        self,
        *,
        since_ts: Optional[float] = None,
        statuses: Optional[list[str]] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Read job history newest-first (ACP)."""
        if not self.cfg.enabled and not os.path.isfile(self.db_path):
            return []
        try:
            conn = self.connect_readonly()
        except FileNotFoundError:
            return []
        try:
            clauses: list[str] = []
            params: list[Any] = []
            if since_ts is not None:
                clauses.append("ts_enqueued >= ?")
                params.append(float(since_ts))
            if statuses:
                placeholders = ",".join("?" * len(statuses))
                clauses.append(f"status IN ({placeholders})")
                params.extend(str(s) for s in statuses)
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            lim = max(1, min(1000, int(limit)))
            rows = conn.execute(
                f"""
                SELECT id, ts_enqueued, ts_started, ts_finished, status,
                       dest_id, requester_id, node_int, channel, source,
                       fail_reason, result_text, path_id
                FROM traceroute_jobs
                {where}
                ORDER BY ts_enqueued DESC, id DESC
                LIMIT ?
                """,
                (*params, lim),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "id": int(r["id"]),
                        "ts_enqueued": float(r["ts_enqueued"]),
                        "ts_started": (
                            float(r["ts_started"]) if r["ts_started"] is not None else None
                        ),
                        "ts_finished": (
                            float(r["ts_finished"])
                            if r["ts_finished"] is not None
                            else None
                        ),
                        "status": str(r["status"] or ""),
                        "dest_id": int(r["dest_id"]),
                        "requester_id": int(r["requester_id"]),
                        "node_int": int(r["node_int"]),
                        "channel": int(r["channel"]),
                        "source": str(r["source"] or "mesh"),
                        "fail_reason": r["fail_reason"],
                        "result_text": r["result_text"],
                        "path_id": (
                            int(r["path_id"]) if r["path_id"] is not None else None
                        ),
                    }
                )
            return out
        except sqlite3.Error:
            logger.exception("System: mesh_store list traceroute_jobs failed")
            return []
        finally:
            conn.close()

    def get_traceroute_paths_by_ids(
        self, path_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        """Batch-load traceroute_paths rows for ACP history enrichment."""
        ids = sorted({int(i) for i in path_ids if i is not None})
        if not ids:
            return {}
        if not self.cfg.enabled and not os.path.isfile(self.db_path):
            return {}
        try:
            conn = self.connect_readonly()
        except FileNotFoundError:
            return {}
        try:
            placeholders = ",".join("?" * len(ids))
            rows = conn.execute(
                f"""
                SELECT id, ts, from_id, to_id, route_json, route_back_json,
                       snr_towards_json, snr_back_json
                FROM traceroute_paths
                WHERE id IN ({placeholders})
                """,
                ids,
            ).fetchall()
            out: dict[int, dict[str, Any]] = {}
            for r in rows:
                pid = int(r["id"])
                out[pid] = {
                    "id": pid,
                    "ts": float(r["ts"]),
                    "from_id": int(r["from_id"]),
                    "to_id": int(r["to_id"]),
                    "route_json": r["route_json"],
                    "route_back_json": r["route_back_json"],
                    "snr_towards_json": r["snr_towards_json"],
                    "snr_back_json": r["snr_back_json"],
                }
            return out
        except sqlite3.Error:
            logger.exception("System: mesh_store get traceroute_paths by ids failed")
            return {}
        finally:
            conn.close()

    def count_traceroute_jobs_since(self, since_ts: float) -> dict[str, int]:
        """Counts for !trace status (total + by status) since ``since_ts``."""
        empty = {"total": 0, "ok": 0, "fail": 0, "aborted": 0, "queued": 0, "running": 0}
        if not self.cfg.enabled and not os.path.isfile(self.db_path):
            return empty
        try:
            conn = self.connect_readonly()
        except FileNotFoundError:
            return empty
        try:
            rows = conn.execute(
                """
                SELECT status, COUNT(*) AS c
                FROM traceroute_jobs
                WHERE ts_enqueued >= ?
                GROUP BY status
                """,
                (float(since_ts),),
            ).fetchall()
            out = dict(empty)
            for r in rows:
                st = str(r["status"] or "")
                n = int(r["c"] or 0)
                out["total"] += n
                if st in out:
                    out[st] = n
            return out
        except sqlite3.Error:
            logger.exception("System: mesh_store count traceroute_jobs failed")
            return empty
        finally:
            conn.close()

    def top_traceroute_requesters_since(
        self, since_ts: float, *, limit: int = 3
    ) -> list[tuple[int, int]]:
        """Top requesting node ids (requester_id, count) since ``since_ts``."""
        if not self.cfg.enabled and not os.path.isfile(self.db_path):
            return []
        try:
            conn = self.connect_readonly()
        except FileNotFoundError:
            return []
        try:
            lim = max(1, min(20, int(limit)))
            rows = conn.execute(
                """
                SELECT requester_id, COUNT(*) AS c
                FROM traceroute_jobs
                WHERE ts_enqueued >= ?
                GROUP BY requester_id
                ORDER BY c DESC, requester_id ASC
                LIMIT ?
                """,
                (float(since_ts), lim),
            ).fetchall()
            return [(int(r["requester_id"]), int(r["c"])) for r in rows]
        except sqlite3.Error:
            logger.exception("System: mesh_store top traceroute requesters failed")
            return []
        finally:
            conn.close()

    def enqueue_retention(self) -> bool:
        """Mark retention pending outside the RX queue so floods cannot starve it."""
        if not self.cfg.enabled or not self._started:
            return False
        self._retention_pending.set()
        return True

    def run_retention_now(self) -> dict[str, int]:
        """Run retention synchronously (tests / maintenance)."""
        conn = connect_db(self.db_path, busy_timeout_ms=self.cfg.busy_timeout_ms)
        try:
            migrate(conn)
            return self._apply_retention(conn)
        finally:
            conn.close()
            _chmod_store_files(self.db_path)

    def _enqueue(self, kind: str, payload: Any) -> bool:
        if not self.cfg.enabled or not self._started:
            return False
        try:
            self._q.put_nowait((kind, payload))
            return True
        except queue.Full:
            with self._drop_lock:
                self._dropped += 1
                dropped = self._dropped
            if dropped == 1 or dropped % 100 == 0:
                logger.warning(
                    "System: mesh_store queue full — dropped=%s (latest kind=%s)",
                    dropped,
                    kind,
                )
            return False

    def _run_pending_retention(self, conn: sqlite3.Connection) -> None:
        if not self._retention_pending.is_set():
            return
        self._retention_pending.clear()
        self._apply_retention(conn)

    def _open_writer_conn(self) -> sqlite3.Connection:
        conn = connect_db(self.db_path, busy_timeout_ms=self.cfg.busy_timeout_ms)
        migrate(conn)
        return conn

    def _writer_loop(self) -> None:
        consecutive_errors = 0
        conn: Optional[sqlite3.Connection] = None
        try:
            while conn is None and not self._stop.is_set():
                try:
                    conn = self._open_writer_conn()
                    self._writer_conn = conn
                except Exception:
                    logger.exception(
                        "System: mesh_store writer open failed — retrying"
                    )
                    time.sleep(_WRITER_ERROR_BACKOFF_S)
            if conn is None:
                return
            batch: list[tuple[str, Any]] = []
            last_flush = time.monotonic()
            while not self._stop.is_set():
                timeout = self.cfg.flush_interval_s
                try:
                    item = self._q.get(timeout=timeout)
                except queue.Empty:
                    item = None
                try:
                    if item is None:
                        if batch:
                            self._flush_batch(conn, batch)
                            batch.clear()
                            last_flush = time.monotonic()
                            consecutive_errors = 0
                        self._run_pending_retention(conn)
                        if self._stop.is_set():
                            break
                        continue
                    kind, payload = item
                    # Legacy "retention" queue items (pre-pending-flag) still supported.
                    if kind == "retention":
                        if batch:
                            self._flush_batch(conn, batch)
                            batch.clear()
                        self._retention_pending.clear()
                        self._apply_retention(conn)
                        last_flush = time.monotonic()
                        consecutive_errors = 0
                        continue
                    batch.append((kind, payload))
                    if (
                        len(batch) >= self.cfg.batch_size
                        or (time.monotonic() - last_flush) >= self.cfg.flush_interval_s
                    ):
                        self._flush_batch(conn, batch)
                        batch.clear()
                        last_flush = time.monotonic()
                        consecutive_errors = 0
                        self._run_pending_retention(conn)
                except (sqlite3.Error, MeshStoreError):
                    consecutive_errors += 1
                    logger.exception(
                        "System: mesh_store writer error (consecutive=%s) — batch discarded",
                        consecutive_errors,
                    )
                    batch.clear()
                    try:
                        conn.rollback()
                    except sqlite3.Error:
                        pass
                    if consecutive_errors >= _WRITER_RECONNECT_AFTER:
                        try:
                            conn.close()
                        except sqlite3.Error:
                            pass
                        try:
                            conn = self._open_writer_conn()
                            self._writer_conn = conn
                            consecutive_errors = 0
                            logger.info("System: mesh_store writer reconnected")
                        except Exception:
                            logger.exception(
                                "System: mesh_store reconnect failed — backing off"
                            )
                            time.sleep(_WRITER_ERROR_BACKOFF_S)
                    else:
                        time.sleep(_WRITER_ERROR_BACKOFF_S)
            # Drain remaining queue items after stop signal.
            while True:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    continue
                kind, payload = item
                try:
                    if kind == "retention":
                        if batch:
                            self._flush_batch(conn, batch)
                            batch.clear()
                        self._retention_pending.clear()
                        self._apply_retention(conn)
                    else:
                        batch.append((kind, payload))
                except (sqlite3.Error, MeshStoreError):
                    logger.exception("System: mesh_store drain error — discarding")
                    batch.clear()
                    try:
                        conn.rollback()
                    except sqlite3.Error:
                        pass
            if batch:
                try:
                    self._flush_batch(conn, batch)
                except (sqlite3.Error, MeshStoreError):
                    logger.exception("System: mesh_store final flush failed")
                    try:
                        conn.rollback()
                    except sqlite3.Error:
                        pass
            try:
                self._run_pending_retention(conn)
            except (sqlite3.Error, MeshStoreError):
                logger.exception("System: mesh_store retention on stop failed")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._writer_conn = None
            _chmod_store_files(self.db_path)

    def _flush_batch(self, conn: sqlite3.Connection, batch: list[tuple[str, Any]]) -> None:
        from dataclasses import replace

        try:
            last_obs_id: Optional[int] = None
            last_obs_port: Optional[str] = None
            last_obs_from: Optional[int] = None
            last_obs_to: Optional[int] = None
            for kind, payload in batch:
                if kind == "upsert_node":
                    self._write_node(conn, payload)
                elif kind == "observation":
                    last_obs_id = self._write_observation(conn, payload)
                    try:
                        last_obs_id = int(last_obs_id) if last_obs_id is not None else None
                    except (TypeError, ValueError):
                        last_obs_id = None
                    last_obs_port = str(getattr(payload, "port", "") or "")
                    try:
                        last_obs_from = int(payload.from_id) if payload.from_id is not None else None
                    except (TypeError, ValueError):
                        last_obs_from = None
                    try:
                        last_obs_to = int(payload.to_id) if payload.to_id is not None else None
                    except (TypeError, ValueError):
                        last_obs_to = None
                elif kind == "traceroute":
                    tr = payload
                    if (
                        isinstance(tr, TracerouteRecord)
                        and tr.obs_id is None
                        and str(tr.source or "radio") != "mqtt"
                        and last_obs_id is not None
                        and last_obs_port == "TRACEROUTE"
                        and last_obs_from is not None
                        and int(tr.from_id) == last_obs_from
                        and (
                            last_obs_to is None
                            or tr.to_id is None
                            or int(tr.to_id) == last_obs_to
                        )
                    ):
                        tr = replace(tr, obs_id=last_obs_id)
                    self._write_traceroute(conn, tr)
                elif kind == "telemetry":
                    self._write_telemetry(conn, payload)
                elif kind == "ack":
                    self._write_ack(conn, payload)
                elif kind == "traceroute_job_update":
                    self._write_traceroute_job_update(conn, payload)
            conn.commit()
        except sqlite3.Error:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise

    def _write_node(self, conn: sqlite3.Connection, r: NodeRecord) -> None:
        now = time.time()
        last_heard = float(r.last_heard if r.last_heard is not None else now)
        via = 1 if r.via_mqtt else 0
        # Packet last-hop drives path timestamps; sticky via_mqtt column stays separate.
        heard_rf = last_heard if via == 0 else None
        heard_mqtt = last_heard if via == 1 else None
        existing = conn.execute(
            "SELECT first_seen FROM nodes WHERE node_id=?", (int(r.node_id),)
        ).fetchone()
        first_seen = float(existing["first_seen"]) if existing else last_heard
        conn.execute(
            """
            INSERT INTO nodes(
              node_id, short_name, long_name, role, hw_model,
              lat, lon, alt, position_src, position_ts,
              hops_away, via_mqtt, last_heard, last_heard_rf, last_heard_mqtt,
              first_seen, public_key, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(node_id) DO UPDATE SET
              short_name=COALESCE(excluded.short_name, nodes.short_name),
              long_name=COALESCE(excluded.long_name, nodes.long_name),
              role=COALESCE(excluded.role, nodes.role),
              hw_model=COALESCE(excluded.hw_model, nodes.hw_model),
              lat=COALESCE(excluded.lat, nodes.lat),
              lon=COALESCE(excluded.lon, nodes.lon),
              alt=COALESCE(excluded.alt, nodes.alt),
              position_src=COALESCE(excluded.position_src, nodes.position_src),
              position_ts=COALESCE(excluded.position_ts, nodes.position_ts),
              hops_away=COALESCE(excluded.hops_away, nodes.hops_away),
              via_mqtt=CASE WHEN excluded.via_mqtt=0 THEN 0 ELSE nodes.via_mqtt END,
              last_heard=MAX(nodes.last_heard, excluded.last_heard),
              -- SQLite scalar max(NULL, x) is NULL; coalesce path sides first.
              last_heard_rf=CASE
                WHEN excluded.last_heard_rf IS NULL THEN nodes.last_heard_rf
                WHEN nodes.last_heard_rf IS NULL THEN excluded.last_heard_rf
                ELSE MAX(nodes.last_heard_rf, excluded.last_heard_rf)
              END,
              last_heard_mqtt=CASE
                WHEN excluded.last_heard_mqtt IS NULL THEN nodes.last_heard_mqtt
                WHEN nodes.last_heard_mqtt IS NULL THEN excluded.last_heard_mqtt
                ELSE MAX(nodes.last_heard_mqtt, excluded.last_heard_mqtt)
              END,
              public_key=COALESCE(excluded.public_key, nodes.public_key),
              updated_at=excluded.updated_at
            """,
            (
                int(r.node_id),
                r.short_name,
                r.long_name,
                r.role,
                r.hw_model,
                r.lat,
                r.lon,
                r.alt,
                r.position_src,
                r.position_ts,
                r.hops_away,
                via,
                last_heard,
                heard_rf,
                heard_mqtt,
                first_seen,
                r.public_key,
                now,
            ),
        )

    def _write_observation(self, conn: sqlite3.Connection, r: ObservationRecord) -> Optional[int]:
        if r.packet_id is not None:
            existing = conn.execute(
                "SELECT id FROM packet_observations WHERE packet_id=? LIMIT 1",
                (int(r.packet_id),),
            ).fetchone()
            if existing is not None:
                oid = int(existing["id"])
                prev = conn.execute(
                    "SELECT hops, via_mqtt, direct_rf, last_hop_mqtt "
                    "FROM packet_observations WHERE id=?",
                    (oid,),
                ).fetchone()
                old_hops = prev["hops"] if prev else None
                old_via = int(prev["via_mqtt"] or 0) if prev else 0
                old_direct = int(prev["direct_rf"] or 0) if prev else 0
                old_last = int(prev["last_hop_mqtt"] or 0) if prev else 0
                new_hops = r.hops
                new_via = 1 if r.via_mqtt else 0
                new_direct = 1 if r.direct_rf else 0
                new_last = 1 if r.last_hop_mqtt else 0
                hops = old_hops if old_hops is not None else new_hops
                # RF (0) wins; never rewrite a Funk row to MQTT.
                via = 0 if old_via == 0 or new_via == 0 else 1
                last_hop = 0 if old_last == 0 or new_last == 0 else 1
                direct = 1 if (old_direct or new_direct) and via == 0 else 0
                conn.execute(
                    "UPDATE packet_observations SET hops=?, via_mqtt=?, direct_rf=?, "
                    "last_hop_mqtt=? WHERE id=?",
                    (hops, via, direct, last_hop, oid),
                )
                return oid
        conn.execute(
            """
            INSERT INTO packet_observations(
              ts, from_id, to_id, port, hops, via_mqtt, last_hop_mqtt, packet_id,
              want_response, is_reply, from_lat, from_lon, to_lat, to_lon,
              direct_rf, directed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                float(r.ts),
                int(r.from_id),
                r.to_id,
                str(r.port),
                r.hops,
                1 if r.via_mqtt else 0,
                1 if r.last_hop_mqtt else 0,
                r.packet_id,
                r.want_response,
                r.is_reply,
                r.from_lat,
                r.from_lon,
                r.to_lat,
                r.to_lon,
                1 if r.direct_rf else 0,
                1 if r.directed else 0,
            ),
        )
        row = conn.execute("SELECT last_insert_rowid()").fetchone()
        try:
            return int(row[0]) if row is not None else None
        except (TypeError, ValueError):
            return None

    def _write_traceroute(self, conn: sqlite3.Connection, r: TracerouteRecord) -> None:
        if r.obs_id is not None:
            dup = conn.execute(
                "SELECT id FROM traceroute_paths WHERE obs_id=? LIMIT 1",
                (int(r.obs_id),),
            ).fetchone()
            if dup is not None:
                return
        source = "mqtt" if str(r.source or "") == "mqtt" else "radio"
        if source == "mqtt" and r.packet_id is not None:
            # Dasselbe Gateway lädt ein Paket bei Wiederholungen mehrfach hoch: ein
            # Zwischenstand je (Paket, Gateway, Route) reicht.
            dup = conn.execute(
                "SELECT id FROM traceroute_paths WHERE source='mqtt' AND packet_id=? "
                "AND from_id=? AND COALESCE(gateway_id, 0)=? "
                "AND COALESCE(route_json, '')=? AND COALESCE(route_back_json, '')=? LIMIT 1",
                (
                    int(r.packet_id),
                    int(r.from_id),
                    int(r.gateway_id or 0),
                    r.route_json or "",
                    r.route_back_json or "",
                ),
            ).fetchone()
            if dup is not None:
                return
        conn.execute(
            """
            INSERT INTO traceroute_paths(
              obs_id, ts, from_id, to_id, route_json, route_back_json,
              snr_towards_json, snr_back_json, positions_json,
              packet_id, request_id, gateway_id, source
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                r.obs_id,
                float(r.ts),
                int(r.from_id),
                int(r.to_id),
                r.route_json,
                r.route_back_json,
                r.snr_towards_json,
                r.snr_back_json,
                r.positions_json,
                r.packet_id,
                r.request_id,
                r.gateway_id,
                source,
            ),
        )

    def _write_telemetry(self, conn: sqlite3.Connection, r: TelemetryRecord) -> None:
        conn.execute(
            """
            INSERT INTO telemetry_samples(ts, node_id, metric, value, unit)
            VALUES (?,?,?,?,?)
            """,
            (float(r.ts), int(r.node_id), str(r.metric), float(r.value), r.unit),
        )

    def _write_ack(self, conn: sqlite3.Connection, r: AckRecord) -> None:
        # packet_id is unique on observations since v4 — targets the own TX row.
        conn.execute(
            "UPDATE packet_observations SET ack_state=?, ack_ts=? WHERE packet_id=?",
            (str(r.state), float(r.ts), int(r.packet_id)),
        )

    def _write_traceroute_job_update(
        self, conn: sqlite3.Connection, r: TracerouteJobUpdate
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if r.status is not None:
            sets.append("status=?")
            params.append(str(r.status))
        if r.ts_started is not None:
            sets.append("ts_started=?")
            params.append(float(r.ts_started))
        if r.ts_finished is not None:
            sets.append("ts_finished=?")
            params.append(float(r.ts_finished))
        if r.fail_reason is not None:
            sets.append("fail_reason=?")
            params.append(str(r.fail_reason)[:160])
        if r.result_text is not None:
            sets.append("result_text=?")
            params.append(str(r.result_text)[:4000])
        if r.path_id is not None:
            sets.append("path_id=?")
            params.append(int(r.path_id))
        if not sets:
            return
        params.append(int(r.job_id))
        conn.execute(
            f"UPDATE traceroute_jobs SET {', '.join(sets)} WHERE id=?",
            params,
        )

    def _apply_retention(self, conn: sqlite3.Connection) -> dict[str, int]:
        now = time.time()
        packet_cut = now - (self.cfg.packet_retain_days * 86400.0)
        # PR-1: purge telemetry older than telemetry_retain_days.
        # telemetry_raw_retain_hours is reserved for later downsampling stages.
        tel_cut = now - (self.cfg.telemetry_retain_days * 86400.0)

        cur = conn.execute("DELETE FROM packet_observations WHERE ts < ?", (packet_cut,))
        deleted_obs = int(cur.rowcount or 0)
        cur = conn.execute("DELETE FROM traceroute_paths WHERE ts < ?", (packet_cut,))
        deleted_tr = int(cur.rowcount or 0)
        cur = conn.execute(
            "DELETE FROM traceroute_jobs WHERE ts_enqueued < ?", (packet_cut,)
        )
        deleted_tr_jobs = int(cur.rowcount or 0)
        cur = conn.execute("DELETE FROM telemetry_samples WHERE ts < ?", (tel_cut,))
        deleted_tel = int(cur.rowcount or 0)
        node_cut = now - (self.cfg.node_retain_days * 86400.0)
        cur = conn.execute("DELETE FROM nodes WHERE last_heard < ?", (node_cut,))
        deleted_nodes = int(cur.rowcount or 0)
        conn.commit()

        trimmed = self._trim_to_max_mb(conn)
        _chmod_store_files(self.db_path)
        stats = {
            "deleted_observations": deleted_obs,
            "deleted_traceroutes": deleted_tr,
            "deleted_traceroute_jobs": deleted_tr_jobs,
            "deleted_telemetry": deleted_tel,
            "deleted_nodes": deleted_nodes,
            "trimmed_rows": trimmed,
        }
        if any(stats[k] for k in stats):
            logger.info(
                "System: mesh_store retention obs=%s tr=%s tr_jobs=%s tel=%s "
                "nodes=%s trimmed=%s size_mb=%.2f",
                deleted_obs,
                deleted_tr,
                deleted_tr_jobs,
                deleted_tel,
                deleted_nodes,
                trimmed,
                self._db_size_bytes(conn) / (1024 * 1024),
            )
        return stats

    def _db_size_bytes(self, conn: Optional[sqlite3.Connection] = None) -> int:
        """Approximate on-disk usage (logical pages + WAL when a connection is open).

        Under WAL, ``os.path.getsize`` on the main file can lag after
        ``incremental_vacuum`` until connections close; prefer page_count when
        available so trim/reclaim decisions see the real shrink.
        """
        if conn is not None:
            try:
                page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
                page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
                logical = page_count * page_size
                wal = 0
                try:
                    wal = os.path.getsize(f"{self.db_path}-wal")
                except OSError:
                    pass
                return logical + wal
            except (sqlite3.Error, TypeError, ValueError):
                pass
        total = 0
        for path in (self.db_path, f"{self.db_path}-wal", f"{self.db_path}-shm"):
            try:
                total += os.path.getsize(path)
            except OSError:
                pass
        return total

    def _reclaim_space(self, conn: sqlite3.Connection) -> None:
        """Return free pages after deletes (incremental or full VACUUM).

        ``PRAGMA incremental_vacuum`` yields one row per freed page — the cursor
        must be consumed or SQLite may leave freelist pages untouched.
        """
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except sqlite3.Error:
            pass
        try:
            mode_row = conn.execute("PRAGMA auto_vacuum").fetchone()
            mode = int(mode_row[0]) if mode_row else 0
        except (sqlite3.Error, TypeError, ValueError):
            mode = 0
        try:
            if mode == 2:
                # Free all freelist pages (omit N / use negative = all).
                conn.execute("PRAGMA incremental_vacuum").fetchall()
                conn.commit()
            else:
                conn.commit()
                conn.execute("VACUUM")
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            except sqlite3.Error:
                pass
        except sqlite3.Error:
            logger.exception("System: mesh_store space reclaim failed")

    def _trim_to_max_mb(self, conn: sqlite3.Connection) -> int:
        """Delete oldest rows and reclaim file space until under max_mb."""
        limit = max(1, int(self.cfg.max_mb)) * 1024 * 1024
        trimmed = 0
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except sqlite3.Error:
            pass

        stagnant_rounds = 0
        while self._db_size_bytes(conn) > limit:
            size_before = self._db_size_bytes(conn)
            cur = conn.execute(
                "DELETE FROM telemetry_samples WHERE id IN ("
                "SELECT id FROM telemetry_samples ORDER BY ts ASC LIMIT 500)"
            )
            n = int(cur.rowcount or 0)
            if n == 0:
                cur = conn.execute(
                    "DELETE FROM packet_observations WHERE id IN ("
                    "SELECT id FROM packet_observations ORDER BY ts ASC LIMIT 500)"
                )
                n = int(cur.rowcount or 0)
            if n == 0:
                # Nothing left to delete; reclaim once more then stop.
                self._reclaim_space(conn)
                if self._db_size_bytes(conn) > limit:
                    logger.warning(
                        "System: mesh_store over maxMb=%s but no rows left "
                        "(size_mb=%.2f) — stopping trim",
                        self.cfg.max_mb,
                        self._db_size_bytes(conn) / (1024 * 1024),
                    )
                break
            trimmed += n
            conn.commit()
            self._reclaim_space(conn)
            size_after = self._db_size_bytes(conn)
            if size_after >= size_before:
                stagnant_rounds += 1
                if stagnant_rounds >= 2:
                    logger.warning(
                        "System: mesh_store trim deleted rows but file size did not "
                        "shrink (size_mb=%.2f) — stopping to avoid wiping data",
                        size_after / (1024 * 1024),
                    )
                    break
            else:
                stagnant_rounds = 0
        return trimmed


# Optional process-wide store (PR-2+ may wire start from mesh_bot).
# First config wins until reset_default_store_for_tests() (tests) or process restart.
_default_store: Optional[MeshStore] = None
_default_lock = threading.Lock()


def get_or_create_store(cfg: MeshStoreConfig) -> MeshStore:
    """Return a started singleton when enabled; always returns a MeshStore instance.

    The first successful construction wins; later configs are ignored until
    ``reset_default_store_for_tests`` (or process restart).
    """
    global _default_store
    with _default_lock:
        if _default_store is None:
            _default_store = MeshStore(cfg)
            if cfg.enabled:
                _default_store.start()
        return _default_store


def reset_default_store_for_tests() -> None:
    """Stop and clear the singleton (unit tests only)."""
    global _default_store
    with _default_lock:
        if _default_store is not None:
            _default_store.stop()
        _default_store = None
