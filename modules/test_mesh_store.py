#!/usr/bin/env python3
# Unit tests: mesh_store schema/migrate, writer queue, retention, mode 600.
# Run: python -m pytest modules/test_mesh_store.py -q

from __future__ import annotations

import os
import stat
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

from modules.mesh_store import (
    SCHEMA_VERSION,
    MeshStore,
    MeshStoreConfig,
    NodeRecord,
    ObservationRecord,
    TelemetryRecord,
    TracerouteRecord,
    config_from_module_settings,
)
from modules.mesh_store.store import connect_db, migrate, read_schema_version, reset_default_store_for_tests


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
                    "telemetry_samples",
                ):
                    self.assertIn(name, tables)
                jm = conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(str(jm).lower(), "wal")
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


class MeshStoreQueueTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_store_for_tests()

    def test_disabled_does_not_create_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(MeshStoreConfig(enabled=False, db_path=path))
            store.start()
            self.assertFalse(os.path.isfile(path))
            self.assertFalse(store.enqueue_observation(
                ObservationRecord(ts=time.time(), from_id=1, port="NODEINFO")
            ))
            store.stop()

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
            store.start()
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
            # Wait for flush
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
            conn = connect_db(path)
            try:
                row = conn.execute(
                    "SELECT short_name, role, lat FROM nodes WHERE node_id=?",
                    (0xABC,),
                ).fetchone()
                self.assertEqual(row["short_name"], "BOT")
                self.assertEqual(int(row["role"]), 2)
                self.assertAlmostEqual(float(row["lat"]), 50.1, places=5)
            finally:
                conn.close()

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
                except BaseException as exc:  # noqa: BLE001 — collect for assert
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
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    packet_retain_days=1,
                    telemetry_retain_days=1,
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
            time.sleep(0.3)
            store.stop()
            stats = store.run_retention_now()
            self.assertGreaterEqual(stats["deleted_observations"], 1)
            self.assertGreaterEqual(stats["deleted_telemetry"], 1)
            conn = connect_db(path)
            try:
                obs = conn.execute(
                    "SELECT from_id FROM packet_observations ORDER BY ts"
                ).fetchall()
                tel = conn.execute(
                    "SELECT value FROM telemetry_samples ORDER BY ts"
                ).fetchall()
            finally:
                conn.close()
            self.assertEqual([int(r["from_id"]) for r in obs], [2])
            self.assertEqual([float(r["value"]) for r in tel], [3.7])

    def test_max_mb_trim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "mesh_store.db")
            # Tiny cap forces trim after many rows.
            store = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    max_mb=16,  # floor; still insert many then force tiny by monkeypatch
                    flush_interval_s=0.05,
                    batch_size=100,
                )
            )
            store.start()
            now = time.time()
            for i in range(300):
                store.enqueue_telemetry(
                    TelemetryRecord(
                        ts=now - i,
                        node_id=1,
                        metric="battery_level",
                        value=float(i % 100),
                    )
                )
            time.sleep(0.5)
            store.stop()
            conn = connect_db(path)
            try:
                before = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM telemetry_samples"
                    ).fetchone()["c"]
                )
            finally:
                conn.close()
            self.assertGreaterEqual(before, 300)
            tiny = MeshStore(
                MeshStoreConfig(
                    enabled=True,
                    db_path=path,
                    max_mb=16,
                    packet_retain_days=3650,
                    telemetry_retain_days=3650,
                )
            )
            calls = {"n": 0}
            real_size = tiny._db_size_bytes

            def fake_size() -> int:
                calls["n"] += 1
                if calls["n"] <= 3:
                    return 20 * 1024 * 1024
                return real_size()

            tiny._db_size_bytes = fake_size  # type: ignore[method-assign]
            stats = tiny.run_retention_now()
            self.assertGreaterEqual(stats["trimmed_rows"], 1)
            conn = connect_db(path)
            try:
                after = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM telemetry_samples"
                    ).fetchone()["c"]
                )
            finally:
                conn.close()
            self.assertLess(after, before)


if __name__ == "__main__":
    unittest.main()
