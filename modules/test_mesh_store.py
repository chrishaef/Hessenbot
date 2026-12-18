#!/usr/bin/env python3
# Unit tests: mesh_store schema/migrate, writer queue, retention, resilience.
# Run: python -m pytest modules/test_mesh_store.py -q

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from modules.mesh_store import (
    SCHEMA_VERSION,
    MeshStore,
    MeshStoreConfig,
    NodeRecord,
    ObservationRecord,
    SchemaTooNewError,
    TelemetryRecord,
    TracerouteJobRecord,
    TracerouteJobUpdate,
    TracerouteRecord,
    config_from_module_settings,
)
from modules.mesh_store.store import (
    connect_db,
    migrate,
    read_schema_version,
    reset_default_store_for_tests,
)


class MeshStoreConfigTests(unittest.TestCase):
    def test_config_from_settings_fallbacks(self) -> None:
        cfg = config_from_module_settings(SimpleNamespace())
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.db_path, "data/mesh_store.db")
        self.assertGreaterEqual(cfg.max_mb, 16)

    def test_config_from_settings_values(self) -> None:
        cfg = config_from_module_settings(
            SimpleNamespace(
                mesh_store_enabled=True,
                mesh_store_db="data/custom_mesh.db",
                mesh_store_max_mb=8,  # clamped to 16 by helper
                mesh_store_packet_retain_days=14,
                mesh_store_telemetry_retain_days=60,
                mesh_store_telemetry_raw_retain_hours=24,
            )
        )
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.db_path, "data/custom_mesh.db")
        self.assertEqual(cfg.max_mb, 16)
        self.assertEqual(cfg.packet_retain_days, 14)


class MeshStoreSchemaTests(unittest.TestCase):
    def test_migrate_creates_v1_tables(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                self.assertEqual(read_schema_version(conn), 0)
                ver = migrate(conn)
                self.assertEqual(ver, SCHEMA_VERSION)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                for name in (
                    "schema_meta",
                    "nodes",
                    "packet_observations",
                    "traceroute_paths",
                    "traceroute_jobs",
                    "telemetry_samples",
                ):
                    self.assertIn(name, tables)
                indexes = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertIn("idx_po_via_mqtt_ts", indexes)
                self.assertIn("idx_nodes_last_heard_rf", indexes)
                self.assertIn("idx_nodes_last_heard_mqtt", indexes)
                self.assertIn("idx_po_packet_id", indexes)
                cols = {
                    str(r[1]) for r in conn.execute("PRAGMA table_info(nodes)").fetchall()
                }
                self.assertIn("last_heard_rf", cols)
                self.assertIn("last_heard_mqtt", cols)
                obs_cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
                }
                self.assertIn("direct_rf", obs_cols)
                self.assertIn("directed", obs_cols)
                jm = conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(str(jm).lower(), "wal")
                av = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])
                self.assertEqual(av, 2)  # INCREMENTAL
            finally:
                conn.close()
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)

    def test_migrate_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
            finally:
                conn.close()

    def test_migrate_preserves_existing_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                now = time.time()
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt) "
                    "VALUES (?,?,?,0)",
                    (now, 42, "NODEINFO"),
                )
                conn.commit()
            finally:
                conn.close()
            conn = connect_db(path)
            try:
                migrate(conn)
                row = conn.execute(
                    "SELECT from_id, port FROM packet_observations"
                ).fetchone()
                self.assertEqual(int(row["from_id"]), 42)
                self.assertEqual(row["port"], "NODEINFO")
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
            finally:
                conn.close()

    def _downgrade_nodes_to_v2_shape(self, conn: sqlite3.Connection) -> None:
        """Strip v3 columns so migrate(v2→v3) must ALTER (SQLite-friendly recreate)."""
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(nodes)").fetchall()}
        if "last_heard_rf" not in cols:
            return
        conn.executescript(
            """
            CREATE TABLE nodes_v2 (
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
            INSERT INTO nodes_v2
              SELECT node_id, short_name, long_name, role, hw_model,
                     lat, lon, alt, position_src, position_ts, hops_away,
                     via_mqtt, last_heard, first_seen, public_key, updated_at
              FROM nodes;
            DROP TABLE nodes;
            ALTER TABLE nodes_v2 RENAME TO nodes;
            """
        )

    def test_migrate_v2_to_v3_backfills_dual_heard(self) -> None:
        """Existing v2 DB: RF only from via_mqtt=0 obs; sticky HF alone stays NULL."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                now = time.time()
                self._downgrade_nodes_to_v2_shape(conn)
                # Sticky HF, no RF obs → last_heard_rf must stay NULL (W1).
                conn.execute(
                    "INSERT INTO nodes(node_id, short_name, via_mqtt, last_heard, "
                    "first_seen, updated_at, lat, lon) VALUES (?,?,?,?,?,?,?,?)",
                    (101, "HF0", 0, now - 10, now - 100, now, 50.1, 8.6),
                )
                # Sticky MQTT-only → last_heard_mqtt from last_heard fallback.
                conn.execute(
                    "INSERT INTO nodes(node_id, short_name, via_mqtt, last_heard, "
                    "first_seen, updated_at, lat, lon) VALUES (?,?,?,?,?,?,?,?)",
                    (102, "MQ1", 1, now - 5, now - 90, now, 50.11, 8.61),
                )
                # Dual: sticky HF + pure RF obs + path-bit MQTT obs.
                conn.execute(
                    "INSERT INTO nodes(node_id, short_name, via_mqtt, last_heard, "
                    "first_seen, updated_at, lat, lon) VALUES (?,?,?,?,?,?,?,?)",
                    (103, "DUAL", 0, now - 1, now - 80, now, 50.12, 8.62),
                )
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt) "
                    "VALUES (?,?,?,0)",
                    (now - 40, 103, "POSITION"),
                )
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt) "
                    "VALUES (?,?,?,1)",
                    (now - 2, 103, "TEXT_MESSAGE"),
                )
                # Pure RF with RF obs → last_heard_rf from obs.
                conn.execute(
                    "INSERT INTO nodes(node_id, short_name, via_mqtt, last_heard, "
                    "first_seen, updated_at, lat, lon) VALUES (?,?,?,?,?,?,?,?)",
                    (104, "RF1", 0, now - 15, now - 70, now, 50.13, 8.63),
                )
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt) "
                    "VALUES (?,?,?,0)",
                    (now - 15, 104, "NODEINFO"),
                )
                conn.execute(
                    "UPDATE schema_meta SET value='2' WHERE key='schema_version'"
                )
                conn.commit()
                self.assertEqual(read_schema_version(conn), 2)
                cols = {
                    str(r[1]) for r in conn.execute("PRAGMA table_info(nodes)").fetchall()
                }
                self.assertNotIn("last_heard_rf", cols)

                ver = migrate(conn)
                self.assertEqual(ver, SCHEMA_VERSION)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                hf0 = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt, short_name "
                    "FROM nodes WHERE node_id=101"
                ).fetchone()
                self.assertEqual(hf0["short_name"], "HF0")
                self.assertIsNone(hf0["last_heard_rf"])
                self.assertIsNone(hf0["last_heard_mqtt"])
                mq = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt FROM nodes WHERE node_id=102"
                ).fetchone()
                self.assertIsNone(mq["last_heard_rf"])
                self.assertAlmostEqual(float(mq["last_heard_mqtt"]), now - 5, places=2)
                dual = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt FROM nodes WHERE node_id=103"
                ).fetchone()
                self.assertAlmostEqual(float(dual["last_heard_rf"]), now - 40, places=2)
                self.assertAlmostEqual(float(dual["last_heard_mqtt"]), now - 2, places=2)
                rf1 = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt FROM nodes WHERE node_id=104"
                ).fetchone()
                self.assertAlmostEqual(float(rf1["last_heard_rf"]), now - 15, places=2)
                self.assertIsNone(rf1["last_heard_mqtt"])

                # W3: real idempotency — columns+values kept, version forced back to 2,
                # second migrate must re-enter _migrate_to_v3 and leave values intact.
                dual_rf = float(dual["last_heard_rf"])
                dual_mqtt = float(dual["last_heard_mqtt"])
                conn.execute(
                    "UPDATE schema_meta SET value='2' WHERE key='schema_version'"
                )
                conn.commit()
                self.assertEqual(read_schema_version(conn), 2)
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                dual2 = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt FROM nodes WHERE node_id=103"
                ).fetchone()
                self.assertAlmostEqual(float(dual2["last_heard_rf"]), dual_rf, places=5)
                self.assertAlmostEqual(float(dual2["last_heard_mqtt"]), dual_mqtt, places=5)
                hf0b = conn.execute(
                    "SELECT last_heard_rf FROM nodes WHERE node_id=101"
                ).fetchone()
                self.assertIsNone(hf0b["last_heard_rf"])
            finally:
                conn.close()

    def test_migrate_v3_sticky_hf_mqtt_obs_does_not_fake_rf(self) -> None:
        """W1: sticky via_mqtt=0 + only path-bit MQTT obs → last_heard_rf stays NULL."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                now = time.time()
                self._downgrade_nodes_to_v2_shape(conn)
                # Dual sticky HF; last_heard is MQTT-fresh; only via_mqtt=1 obs.
                conn.execute(
                    "INSERT INTO nodes(node_id, short_name, via_mqtt, last_heard, "
                    "first_seen, updated_at, lat, lon) VALUES (?,?,?,?,?,?,?,?)",
                    (201, "FAKE", 0, now - 1, now - 50, now, 50.2, 8.7),
                )
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt) "
                    "VALUES (?,?,?,1)",
                    (now - 1, 201, "TEXT_MESSAGE"),
                )
                conn.execute(
                    "UPDATE schema_meta SET value='2' WHERE key='schema_version'"
                )
                conn.commit()
                migrate(conn)
                row = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt, last_heard "
                    "FROM nodes WHERE node_id=201"
                ).fetchone()
                self.assertIsNone(row["last_heard_rf"])
                self.assertAlmostEqual(float(row["last_heard_mqtt"]), now - 1, places=2)
                self.assertNotEqual(row["last_heard_rf"], row["last_heard"])
            finally:
                conn.close()

    def test_migrate_rejects_newer_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                conn.execute(
                    "UPDATE schema_meta SET value=? WHERE key='schema_version'",
                    (str(SCHEMA_VERSION + 5),),
                )
                conn.commit()
                with self.assertRaises(SchemaTooNewError):
                    migrate(conn)
            finally:
                conn.close()

    def _downgrade_obs_to_v3_shape(self, conn: sqlite3.Connection) -> None:
        """Strip v4 obs columns/index so migrate(v3→v4) must ALTER."""
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(
            """
            DROP INDEX IF EXISTS idx_po_packet_id;
            CREATE TABLE packet_observations_v3 (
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
            INSERT INTO packet_observations_v3
              SELECT id, ts, from_id, to_id, port, hops, via_mqtt, packet_id,
                     want_response, is_reply, from_lat, from_lon, to_lat, to_lon
              FROM packet_observations;
            DROP TABLE packet_observations;
            ALTER TABLE packet_observations_v3 RENAME TO packet_observations;
            CREATE INDEX IF NOT EXISTS idx_po_ts ON packet_observations(ts);
            CREATE INDEX IF NOT EXISTS idx_po_from_ts ON packet_observations(from_id, ts);
            CREATE INDEX IF NOT EXISTS idx_po_port_ts ON packet_observations(port, ts);
            CREATE INDEX IF NOT EXISTS idx_po_via_mqtt_ts ON packet_observations(via_mqtt, ts);
            """
        )
        conn.execute(
            "UPDATE schema_meta SET value='3' WHERE key='schema_version'"
        )
        conn.commit()

    def test_migrate_v4_adds_last_hop_mqtt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                conn.execute(
                    "ALTER TABLE packet_observations DROP COLUMN last_hop_mqtt"
                )
                conn.execute(
                    "UPDATE schema_meta SET value='4' WHERE key='schema_version'"
                )
                conn.commit()
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
                }
                self.assertNotIn("last_hop_mqtt", cols)
                self.assertEqual(read_schema_version(conn), 4)
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
                }
                self.assertIn("last_hop_mqtt", cols)
            finally:
                conn.close()

    def test_migrate_v3_filled_db_to_v4(self) -> None:
        """Real v3 obs table (no direct_rf) + duplicates → v4 unique; resume-safe."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                now = time.time()
                self._downgrade_obs_to_v3_shape(conn)
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
                }
                self.assertNotIn("direct_rf", cols)
                self.assertEqual(read_schema_version(conn), 3)
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt, packet_id) "
                    "VALUES (?,?,?,0,?)",
                    (now, 7, "TEXT_MESSAGE", 4242),
                )
                conn.execute(
                    "INSERT INTO packet_observations(ts, from_id, port, via_mqtt, packet_id) "
                    "VALUES (?,?,?,0,?)",
                    (now + 1, 7, "TEXT_MESSAGE", 4242),
                )
                conn.commit()
                n_before = conn.execute(
                    "SELECT COUNT(*) FROM packet_observations WHERE packet_id=4242"
                ).fetchone()[0]
                self.assertEqual(int(n_before), 2)
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(packet_observations)").fetchall()
                }
                self.assertIn("direct_rf", cols)
                self.assertIn("directed", cols)
                n_after = conn.execute(
                    "SELECT COUNT(*) FROM packet_observations WHERE packet_id=4242"
                ).fetchone()[0]
                self.assertEqual(int(n_after), 1)
                conn.execute(
                    "UPDATE schema_meta SET value='3' WHERE key='schema_version'"
                )
                conn.commit()
                migrate(conn)
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                indexes = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertIn("idx_po_packet_id", indexes)
            finally:
                conn.close()

    def test_migrate_v6_to_v7_creates_traceroute_jobs(self) -> None:
        """M1: schema_version=6 without traceroute_jobs → migrate adds table+indexes."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                conn.execute("DROP TABLE IF EXISTS traceroute_jobs")
                conn.execute(
                    "UPDATE schema_meta SET value='6' WHERE key='schema_version'"
                )
                conn.commit()
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertNotIn("traceroute_jobs", tables)
                self.assertEqual(read_schema_version(conn), 6)

                ver = migrate(conn)
                self.assertEqual(ver, SCHEMA_VERSION)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("traceroute_jobs", tables)
                cols = {
                    str(r[1])
                    for r in conn.execute("PRAGMA table_info(traceroute_jobs)").fetchall()
                }
                for name in (
                    "id",
                    "ts_enqueued",
                    "ts_started",
                    "ts_finished",
                    "status",
                    "dest_id",
                    "requester_id",
                    "node_int",
                    "channel",
                    "source",
                    "fail_reason",
                    "result_text",
                    "path_id",
                ):
                    self.assertIn(name, cols)
                indexes = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertIn("idx_tr_jobs_enqueued", indexes)
                self.assertIn("idx_tr_jobs_status_ts", indexes)
                self.assertIn("idx_tr_jobs_requester_ts", indexes)

                # Idempotent: force v6 again with table present; migrate must keep DDL.
                conn.execute(
                    "INSERT INTO traceroute_jobs("
                    "ts_enqueued, status, dest_id, requester_id, node_int, channel, source"
                    ") VALUES (?,?,?,?,?,?,?)",
                    (time.time(), "queued", 1, 2, 1, 0, "mesh"),
                )
                conn.execute(
                    "UPDATE schema_meta SET value='6' WHERE key='schema_version'"
                )
                conn.commit()
                migrate(conn)
                self.assertEqual(read_schema_version(conn), SCHEMA_VERSION)
                n = conn.execute("SELECT COUNT(*) FROM traceroute_jobs").fetchone()[0]
                self.assertEqual(int(n), 1)
            finally:
                conn.close()


class MeshStoreQueueTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_store_for_tests()

    def test_disabled_does_not_create_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(MeshStoreConfig(enabled=False, db_path=path))
            self.assertFalse(store.start())
            self.assertFalse(os.path.isfile(path))
            self.assertFalse(
                store.enqueue_observation(
                    ObservationRecord(ts=time.time(), from_id=1, port="NODEINFO")
                )
            )
            store.stop()

    def test_start_fail_soft_on_newer_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                conn.execute(
                    "UPDATE schema_meta SET value=? WHERE key='schema_version'",
                    (str(SCHEMA_VERSION + 9),),
                )
                conn.commit()
            finally:
                conn.close()
            store = MeshStore(MeshStoreConfig(enabled=True, db_path=path))
            self.assertFalse(store.start())
            self.assertFalse(store.is_started)
            self.assertFalse(
                store.enqueue_observation(
                    ObservationRecord(ts=time.time(), from_id=1, port="NODEINFO")
                )
            )

    def test_queue_flush_writes_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    flush_interval_s=0.05,
                    batch_size=10,
                )
            )
            self.assertTrue(store.start())
            now = time.time()
            self.assertTrue(
                store.enqueue_upsert_node(
                    NodeRecord(
                        node_id=0xABC,
                        short_name="BOT",
                        role=2,
                        lat=50.1,
                        lon=8.7,
                        position_src="node",
                        position_ts=now,
                        last_heard=now,
                    )
                )
            )
            self.assertTrue(
                store.enqueue_observation(
                    ObservationRecord(
                        ts=now,
                        from_id=0xABC,
                        to_id=0xFFFFFFFF,
                        port="TEXT_MESSAGE",
                        hops=1,
                        via_mqtt=0,
                        from_lat=50.1,
                        from_lon=8.7,
                    )
                )
            )
            self.assertTrue(
                store.enqueue_traceroute(
                    TracerouteRecord(
                        ts=now,
                        from_id=0xABC,
                        to_id=0xDEF,
                        route_json="[1,2]",
                        route_back_json="[2,1]",
                    )
                )
            )
            self.assertTrue(
                store.enqueue_telemetry(
                    TelemetryRecord(
                        ts=now,
                        node_id=0xABC,
                        metric="battery_level",
                        value=88.0,
                        unit="%",
                    )
                )
            )
            deadline = time.time() + 3.0
            while time.time() < deadline:
                conn = store.connect_readonly()
                try:
                    n_nodes = conn.execute("SELECT COUNT(*) AS c FROM nodes").fetchone()["c"]
                    n_obs = conn.execute(
                        "SELECT COUNT(*) AS c FROM packet_observations"
                    ).fetchone()["c"]
                    n_tr = conn.execute(
                        "SELECT COUNT(*) AS c FROM traceroute_paths"
                    ).fetchone()["c"]
                    n_tel = conn.execute(
                        "SELECT COUNT(*) AS c FROM telemetry_samples"
                    ).fetchone()["c"]
                finally:
                    conn.close()
                if n_nodes >= 1 and n_obs >= 1 and n_tr >= 1 and n_tel >= 1:
                    break
                time.sleep(0.05)
            else:
                self.fail("writer did not flush in time")
            store.stop()

    def test_traceroute_job_update_flush(self) -> None:
        """M2: Create → queued→running→ok/fail via writer; truncate + path_id persist."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    flush_interval_s=0.05,
                    batch_size=10,
                )
            )
            self.assertTrue(store.start())
            now = time.time()
            ok_job = store.create_traceroute_job(
                TracerouteJobRecord(
                    ts_enqueued=now,
                    status="queued",
                    dest_id=0x111,
                    requester_id=0x222,
                    node_int=1,
                    channel=0,
                    source="acp",
                )
            )
            fail_job = store.create_traceroute_job(
                TracerouteJobRecord(
                    ts_enqueued=now + 0.01,
                    status="queued",
                    dest_id=0x333,
                    requester_id=0x444,
                    node_int=1,
                    channel=1,
                    source="mesh",
                )
            )
            self.assertIsNotNone(ok_job)
            self.assertIsNotNone(fail_job)

            self.assertTrue(
                store.enqueue_traceroute(
                    TracerouteRecord(
                        ts=now,
                        from_id=0x111,
                        to_id=0x222,
                        route_json="[1,2]",
                        route_back_json="[2,1]",
                    )
                )
            )
            path_id: Optional[int] = None
            deadline = time.time() + 3.0
            while time.time() < deadline:
                conn = store.connect_readonly()
                try:
                    row = conn.execute(
                        "SELECT id FROM traceroute_paths ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                finally:
                    conn.close()
                if row is not None:
                    path_id = int(row["id"])
                    break
                time.sleep(0.05)
            else:
                self.fail("traceroute_paths row did not flush in time")
            assert path_id is not None

            ts_started = now + 1.0
            ts_finished_ok = now + 2.0
            ts_finished_fail = now + 2.5
            long_result = "R" * 4200
            long_fail = "F" * 200
            self.assertTrue(
                store.enqueue_traceroute_job_update(
                    TracerouteJobUpdate(
                        job_id=int(ok_job),
                        status="running",
                        ts_started=ts_started,
                    )
                )
            )
            self.assertTrue(
                store.enqueue_traceroute_job_update(
                    TracerouteJobUpdate(
                        job_id=int(ok_job),
                        status="ok",
                        ts_finished=ts_finished_ok,
                        result_text=long_result,
                        path_id=path_id,
                    )
                )
            )
            self.assertTrue(
                store.enqueue_traceroute_job_update(
                    TracerouteJobUpdate(
                        job_id=int(fail_job),
                        status="running",
                        ts_started=ts_started,
                    )
                )
            )
            self.assertTrue(
                store.enqueue_traceroute_job_update(
                    TracerouteJobUpdate(
                        job_id=int(fail_job),
                        status="fail",
                        ts_finished=ts_finished_fail,
                        fail_reason=long_fail,
                        result_text="timeout",
                    )
                )
            )

            deadline = time.time() + 3.0
            ok_row = fail_row = None
            while time.time() < deadline:
                conn = store.connect_readonly()
                try:
                    ok_row = conn.execute(
                        "SELECT status, ts_started, ts_finished, result_text, path_id, "
                        "fail_reason, source, dest_id FROM traceroute_jobs WHERE id=?",
                        (int(ok_job),),
                    ).fetchone()
                    fail_row = conn.execute(
                        "SELECT status, ts_started, ts_finished, fail_reason, "
                        "result_text, source FROM traceroute_jobs WHERE id=?",
                        (int(fail_job),),
                    ).fetchone()
                finally:
                    conn.close()
                if (
                    ok_row is not None
                    and fail_row is not None
                    and str(ok_row["status"]) == "ok"
                    and str(fail_row["status"]) == "fail"
                ):
                    break
                time.sleep(0.05)
            else:
                self.fail("traceroute_job_update did not flush in time")
            store.stop()

            assert ok_row is not None and fail_row is not None
            self.assertEqual(str(ok_row["status"]), "ok")
            self.assertEqual(str(ok_row["source"]), "acp")
            self.assertEqual(int(ok_row["dest_id"]), 0x111)
            self.assertAlmostEqual(float(ok_row["ts_started"]), ts_started, places=2)
            self.assertAlmostEqual(float(ok_row["ts_finished"]), ts_finished_ok, places=2)
            self.assertEqual(str(ok_row["result_text"]), "R" * 4000)
            self.assertEqual(int(ok_row["path_id"]), path_id)
            self.assertIsNone(ok_row["fail_reason"])

            self.assertEqual(str(fail_row["status"]), "fail")
            self.assertEqual(str(fail_row["source"]), "mesh")
            self.assertAlmostEqual(float(fail_row["ts_started"]), ts_started, places=2)
            self.assertAlmostEqual(
                float(fail_row["ts_finished"]), ts_finished_fail, places=2
            )
            self.assertEqual(str(fail_row["fail_reason"]), "F" * 160)
            self.assertEqual(str(fail_row["result_text"]), "timeout")

    def test_writer_survives_flush_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    flush_interval_s=0.05,
                    batch_size=1,
                )
            )
            self.assertTrue(store.start())
            thread = store._thread
            assert thread is not None

            calls = {"n": 0}
            real_write = store._write_observation

            def boom(conn: sqlite3.Connection, r: ObservationRecord) -> None:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise sqlite3.OperationalError("simulated disk full")
                return real_write(conn, r)

            with mock.patch.object(store, "_write_observation", side_effect=boom):
                store.enqueue_observation(
                    ObservationRecord(ts=time.time(), from_id=1, port="NODEINFO")
                )
                time.sleep(0.4)
                self.assertTrue(thread.is_alive())
                self.assertTrue(store.is_started)
                store.enqueue_observation(
                    ObservationRecord(ts=time.time(), from_id=2, port="TEXT_MESSAGE")
                )
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    conn = store.connect_readonly()
                    try:
                        c = conn.execute(
                            "SELECT COUNT(*) AS c FROM packet_observations "
                            "WHERE from_id=2"
                        ).fetchone()["c"]
                    finally:
                        conn.close()
                    if int(c) >= 1:
                        break
                    time.sleep(0.05)
                else:
                    self.fail("writer did not recover after error")
            store.stop()

    def test_concurrent_enqueue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    flush_interval_s=0.05,
                    batch_size=50,
                    queue_maxsize=5000,
                )
            )
            store.start()
            n_threads = 4
            per_thread = 40
            errors: list[BaseException] = []

            def worker(base: int) -> None:
                try:
                    for i in range(per_thread):
                        ok = store.enqueue_observation(
                            ObservationRecord(
                                ts=time.time(),
                                from_id=base + i,
                                port="NODEINFO",
                                via_mqtt=i % 2,
                            )
                        )
                        if not ok:
                            errors.append(RuntimeError("enqueue failed"))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [
                threading.Thread(target=worker, args=(1000 * t,)) for t in range(n_threads)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            store.stop(timeout=10)
            self.assertEqual(errors, [])
            conn = connect_db(path)
            try:
                count = conn.execute(
                    "SELECT COUNT(*) AS c FROM packet_observations"
                ).fetchone()["c"]
            finally:
                conn.close()
            self.assertEqual(int(count), n_threads * per_thread)


class MeshStoreRetentionTests(unittest.TestCase):
    def test_retention_deletes_old_rows(self) -> None:
        from modules.mesh_store.store import TracerouteJobRecord

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    packet_retain_days=1,
                    telemetry_retain_days=1,
                    node_retain_days=1,
                    flush_interval_s=0.05,
                )
            )
            store.start()
            old = time.time() - (3 * 86400)
            recent = time.time()
            store.enqueue_observation(
                ObservationRecord(ts=old, from_id=1, port="TEXT_MESSAGE")
            )
            store.enqueue_observation(
                ObservationRecord(ts=recent, from_id=2, port="TEXT_MESSAGE")
            )
            store.enqueue_telemetry(
                TelemetryRecord(ts=old, node_id=1, metric="voltage", value=3.5)
            )
            store.enqueue_telemetry(
                TelemetryRecord(ts=recent, node_id=1, metric="voltage", value=3.7)
            )
            store.enqueue_upsert_node(
                NodeRecord(node_id=9, last_heard=old, short_name="OLD")
            )
            store.enqueue_upsert_node(
                NodeRecord(node_id=10, last_heard=recent, short_name="NEW")
            )
            old_job = store.create_traceroute_job(
                TracerouteJobRecord(
                    ts_enqueued=old,
                    status="ok",
                    dest_id=1,
                    requester_id=2,
                    node_int=1,
                    channel=0,
                    source="mesh",
                    ts_finished=old,
                )
            )
            recent_job = store.create_traceroute_job(
                TracerouteJobRecord(
                    ts_enqueued=recent,
                    status="fail",
                    dest_id=3,
                    requester_id=4,
                    node_int=1,
                    channel=0,
                    source="acp",
                    ts_finished=recent,
                    fail_reason="timeout",
                )
            )
            self.assertIsNotNone(old_job)
            self.assertIsNotNone(recent_job)
            time.sleep(0.3)
            store.stop()
            stats = store.run_retention_now()
            self.assertGreaterEqual(stats["deleted_observations"], 1)
            self.assertGreaterEqual(stats["deleted_telemetry"], 1)
            self.assertGreaterEqual(stats["deleted_nodes"], 1)
            self.assertGreaterEqual(stats.get("deleted_traceroute_jobs", 0), 1)
            conn = connect_db(path)
            try:
                obs = conn.execute(
                    "SELECT from_id FROM packet_observations ORDER BY ts"
                ).fetchall()
                tel = conn.execute(
                    "SELECT value FROM telemetry_samples ORDER BY ts"
                ).fetchall()
                nodes = conn.execute(
                    "SELECT node_id FROM nodes ORDER BY node_id"
                ).fetchall()
                jobs = conn.execute(
                    "SELECT id, status FROM traceroute_jobs ORDER BY id"
                ).fetchall()
            finally:
                conn.close()
            self.assertEqual([int(r["from_id"]) for r in obs], [2])
            self.assertEqual([float(r["value"]) for r in tel], [3.7])
            self.assertEqual([int(r["node_id"]) for r in nodes], [10])
            self.assertEqual([int(r["id"]) for r in jobs], [int(recent_job)])
            self.assertEqual(str(jobs[0]["status"]), "fail")

    def test_max_mb_trim_reclaims_file_space(self) -> None:
        """Real size shrink: no mock of _db_size_bytes (review W2)."""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    max_mb=1,  # 1 MiB — MeshStoreConfig allows; settings clamp separately
                    flush_interval_s=0.05,
                    batch_size=200,
                    packet_retain_days=3650,
                    telemetry_retain_days=3650,
                )
            )
            store.start()
            now = time.time()
            # Large TEXT units force multi-page growth past 1 MiB.
            blob = "x" * 2000
            for i in range(800):
                store.enqueue_telemetry(
                    TelemetryRecord(
                        ts=now - i,
                        node_id=1,
                        metric="battery_level",
                        value=float(i % 100),
                        unit=blob,
                    )
                )
            deadline = time.time() + 8.0
            while time.time() < deadline:
                if os.path.getsize(path) > 1 * 1024 * 1024:
                    break
                time.sleep(0.1)
            store.stop(timeout=15)
            # Include WAL/SHM: writer may have left data in the WAL.
            size_before = sum(
                os.path.getsize(p)
                for p in (path, f"{path}-wal", f"{path}-shm")
                if os.path.isfile(p)
            )
            self.assertGreater(
                size_before,
                1 * 1024 * 1024,
                f"expected >1MiB before trim, got {size_before}",
            )
            stats = store.run_retention_now()
            self.assertGreaterEqual(stats["trimmed_rows"], 1)
            # After retention the connection is closed — OS file should truncate.
            size_after = sum(
                os.path.getsize(p)
                for p in (path, f"{path}-wal", f"{path}-shm")
                if os.path.isfile(p)
            )
            self.assertLess(
                size_after,
                size_before,
                f"file did not shrink ({size_before} -> {size_after})",
            )
            self.assertLessEqual(
                size_after,
                1 * 1024 * 1024 + 64 * 1024,
                f"still far over cap after reclaim: {size_after}",
            )


if __name__ == "__main__":
    unittest.main()
