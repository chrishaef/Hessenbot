#!/usr/bin/env python3
# Unit tests: mesh_store RX ingest, via_mqtt, traceroute, retention, queue overflow.
# Run: python -m pytest modules/test_mesh_store_ingest.py -q

from __future__ import annotations

import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from modules.mesh_store import MeshStore, MeshStoreConfig
from modules.mesh_store import ingest as ms_ingest


def _wait_rows(store: MeshStore, sql: str, min_count: int = 1, timeout: float = 3.0) -> int:
    deadline = time.time() + timeout
    last = 0
    while time.time() < deadline:
        conn = store.connect_readonly()
        try:
            last = int(conn.execute(sql).fetchone()[0])
        finally:
            conn.close()
        if last >= min_count:
            return last
        time.sleep(0.05)
    return last


class MeshStoreIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        ms_ingest.reset_ingest_state_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._td.name, "mesh_store.db")
        self.store = MeshStore(
            MeshStoreConfig(
                enabled=True,
                db_path=self.path,
                flush_interval_s=0.05,
                batch_size=20,
                queue_maxsize=50,
                retention_interval_seconds=60,
            )
        )
        self.assertTrue(self.store.start())
        ms_ingest.bind_store(self.store)

    def tearDown(self) -> None:
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()

    def test_disabled_store_noop(self) -> None:
        ms_ingest.bind_store(None)
        pkt = {
            "from": 1,
            "to": 0xFFFFFFFF,
            "id": 9,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"hi"},
        }
        self.assertFalse(ms_ingest.try_ingest_after_dedup(pkt))

    def test_radio_vs_mqtt_via_flag(self) -> None:
        radio = {
            "from": 0x111,
            "to": 0xFFFFFFFF,
            "id": 1,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"a"},
        }
        mqtt = {
            "from": 0x222,
            "to": 0xFFFFFFFF,
            "id": 2,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"b", "viaMqtt": True},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(radio, hop_count=0))
        self.assertTrue(ms_ingest.try_ingest_after_dedup(mqtt, hop_count=1))
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations WHERE via_mqtt=0 AND from_id=273",
            ),
            1,
        )
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations WHERE via_mqtt=1 AND from_id=546",
            ),
            1,
        )

    def test_position_local_only_and_count_without_geo(self) -> None:
        # Packet without position knowledge → observation counted, no lat/lon.
        text = {
            "from": 0xABC,
            "to": 0xFFFFFFFF,
            "id": 3,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"x"},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(text, hop_count=2))
        _wait_rows(self.store, "SELECT COUNT(*) FROM packet_observations")
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT from_lat, from_lon FROM packet_observations WHERE from_id=?",
                (0xABC,),
            ).fetchone()
            self.assertIsNone(row["from_lat"])
            self.assertIsNone(row["from_lon"])
        finally:
            conn.close()

        # POSITION_APP fills local cache + node geo; later TEXT gets coords.
        pos = {
            "from": 0xABC,
            "to": 0xFFFFFFFF,
            "id": 4,
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {"latitude": 50.1, "longitude": 8.7, "altitude": 120},
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pos))
        _wait_rows(self.store, "SELECT COUNT(*) FROM nodes WHERE lat IS NOT NULL")
        text2 = {
            "from": 0xABC,
            "to": 0xFFFFFFFF,
            "id": 5,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"y"},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(text2, hop_count=1))
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT from_lat, from_lon FROM packet_observations "
                    "WHERE packet_id=5"
                ).fetchone()
            finally:
                conn.close()
            if row and row["from_lat"] is not None:
                self.assertAlmostEqual(float(row["from_lat"]), 50.1, places=4)
                self.assertAlmostEqual(float(row["from_lon"]), 8.7, places=4)
                break
            time.sleep(0.05)
        else:
            self.fail("expected geo on observation after local POSITION")

        # Unknown node: still counted, still no geo (no mesh-map fallback).
        other = {
            "from": 0xDEF,
            "id": 6,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"z"},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(other, hop_count=0))
        _wait_rows(
            self.store,
            "SELECT COUNT(*) FROM packet_observations WHERE from_id=3567",
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT from_lat FROM packet_observations WHERE from_id=3567"
            ).fetchone()
            self.assertIsNone(row["from_lat"])
        finally:
            conn.close()

    def test_nodeinfo_upsert(self) -> None:
        pkt = {
            "from": 0x42,
            "to": 0xFFFFFFFF,
            "id": 7,
            "hopsAway": 1,
            "decoded": {
                "portnum": "NODEINFO_APP",
                "user": {
                    "shortName": "BOT",
                    "longName": "Test Bot",
                    "role": 2,
                    "hwModel": 10,
                    "publicKey": "abc",
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM nodes WHERE node_id=66"),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute("SELECT short_name, role FROM nodes WHERE node_id=66").fetchone()
            self.assertEqual(row["short_name"], "BOT")
            self.assertEqual(int(row["role"]), 2)
        finally:
            conn.close()

    def test_traceroute_paths(self) -> None:
        pkt = {
            "from": 0xABCDEF01,
            "to": 0x11111111,
            "id": 8,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                "traceroute": {
                    "route": [0x22222222, 0x33333333],
                    "routeBack": [0x33333333],
                    "snrTowards": [4, 8, 12],
                    "snrBack": [16, 20],
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM traceroute_paths"),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT route_json, route_back_json FROM traceroute_paths"
            ).fetchone()
            self.assertIn(str(0x22222222), row["route_json"])
            self.assertIn(str(0x33333333), row["route_back_json"])
            obs = conn.execute(
                "SELECT port FROM packet_observations WHERE port='TRACEROUTE'"
            ).fetchone()
            self.assertIsNotNone(obs)
        finally:
            conn.close()

    def test_telemetry_samples(self) -> None:
        pkt = {
            "from": 0x99,
            "to": 0xFFFFFFFF,
            "id": 9,
            "decoded": {
                "portnum": "TELEMETRY_APP",
                "telemetry": {
                    "deviceMetrics": {"batteryLevel": 77, "voltage": 3.9},
                    "environmentMetrics": {"temperature": 21.5, "iaq": 40},
                    "localStats": {"numPacketsRx": 1},  # must be ignored as samples
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM telemetry_samples"),
            3,
        )
        conn = self.store.connect_readonly()
        try:
            metrics = {
                r["metric"]
                for r in conn.execute("SELECT metric FROM telemetry_samples").fetchall()
            }
            self.assertIn("battery_level", metrics)
            self.assertIn("temperature", metrics)
            self.assertNotIn("numPacketsRx", metrics)
        finally:
            conn.close()

    def test_queue_overflow_drops(self) -> None:
        # Tiny queue; flood without waiting for flush.
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        small = MeshStore(
            MeshStoreConfig(
                enabled=True,
                db_path=os.path.join(self._td.name, "overflow.db"),
                queue_maxsize=5,
                flush_interval_s=60.0,  # do not drain during flood
                batch_size=1000,
            )
        )
        self.assertTrue(small.start())
        ms_ingest.bind_store(small)
        # Pause writer by filling queue faster than flush (flush_interval high).
        ok = 0
        for i in range(40):
            if ms_ingest.try_ingest_after_dedup(
                {
                    "from": 1000 + i,
                    "id": 1000 + i,
                    "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"z"},
                },
                hop_count=0,
            ):
                ok += 1
        self.assertGreater(small.dropped_count, 0)
        self.assertLess(ok, 40)
        small.stop(timeout=5)
        # Restore primary store binding for tearDown.
        ms_ingest.bind_store(self.store)
        self.store = small  # tearDown stops this

    def test_retention_tick_interval(self) -> None:
        settings = SimpleNamespace(
            mesh_store_enabled=True,
            mesh_store_retention_interval_seconds=100,
        )
        self.assertTrue(ms_ingest.retention_tick(settings, force=True, now=1000.0))
        # Too soon → no second enqueue
        self.assertFalse(ms_ingest.retention_tick(settings, force=False, now=1050.0))
        self.assertTrue(ms_ingest.retention_tick(settings, force=False, now=1110.0))

    def test_start_from_settings_disabled(self) -> None:
        ms_ingest.reset_ingest_state_for_tests()
        store = ms_ingest.start_from_settings(
            SimpleNamespace(
                mesh_store_enabled=False,
                mesh_store_db=self.path,
            )
        )
        self.assertIsNone(store)


if __name__ == "__main__":
    unittest.main()
