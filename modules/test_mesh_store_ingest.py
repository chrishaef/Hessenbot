#!/usr/bin/env python3
# Unit tests: mesh_store RX ingest, via_mqtt, traceroute, retention, queue overflow.
# Run: python -m pytest modules/test_mesh_store_ingest.py -q

from __future__ import annotations

import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from modules.mesh_store import MeshStore, MeshStoreConfig, ObservationRecord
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

    def test_position_message_to_dict_latitude_i(self) -> None:
        """Production MessageToDict uses latitudeI/longitudeI (not float latitude)."""
        pkt = {
            "from": 0xABC0,
            "to": 0xFFFFFFFF,
            "id": 401,
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {
                    "latitudeI": 501000000,
                    "longitudeI": 87000000,
                    "altitude": 110,
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM nodes WHERE node_id=43968 AND lat IS NOT NULL"),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT from_lat, from_lon FROM packet_observations WHERE packet_id=401"
            ).fetchone()
            self.assertAlmostEqual(float(row["from_lat"]), 50.1, places=4)
            self.assertAlmostEqual(float(row["from_lon"]), 8.7, places=4)
        finally:
            conn.close()

    def test_rf_text_flips_node_via_mqtt_after_mqtt_position(self) -> None:
        """MQTT POSITION paints purple; later RF TEXT must mark node HF (via_mqtt=0)."""
        mqtt_pos = {
            "from": 0xBEEF,
            "to": 0xFFFFFFFF,
            "id": 501,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {"latitude": 50.05, "longitude": 8.65},
                "viaMqtt": True,
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(mqtt_pos))
        _wait_rows(self.store, "SELECT COUNT(*) FROM nodes WHERE node_id=48879 AND via_mqtt=1")
        rf_text = {
            "from": 0xBEEF,
            "to": 0xFFFFFFFF,
            "id": 502,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"hi"},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(rf_text, hop_count=0))
        deadline = time.time() + 3.0
        via = None
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT via_mqtt, short_name, lat FROM nodes WHERE node_id=48879"
                ).fetchone()
            finally:
                conn.close()
            if row and int(row["via_mqtt"]) == 0 and row["lat"] is not None:
                via = 0
                break
            time.sleep(0.05)
        self.assertEqual(via, 0)

    def test_lora_with_via_mqtt_bit_node_stays_hf_sticky(self) -> None:
        """W2: LoRa last-hop + ViaMQTT path bit → node HF; later MQTT does not flip purple."""
        node_id = 0xD00D
        lora_bridged = {
            "from": node_id,
            "to": 0xFFFFFFFF,
            "id": 701,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {"latitude": 50.2, "longitude": 8.8},
                "viaMqtt": True,
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(lora_bridged))
        _wait_rows(
            self.store,
            f"SELECT COUNT(*) FROM nodes WHERE node_id={node_id} AND via_mqtt=0 AND lat IS NOT NULL",
        )
        # Observation still records path bit.
        conn = self.store.connect_readonly()
        try:
            obs = conn.execute(
                "SELECT via_mqtt FROM packet_observations WHERE packet_id=701"
            ).fetchone()
            self.assertEqual(int(obs["via_mqtt"]), 1)
        finally:
            conn.close()
        mqtt_later = {
            "from": node_id,
            "to": 0xFFFFFFFF,
            "id": 702,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"m", "viaMqtt": True},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(mqtt_later, hop_count=1))
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    f"SELECT via_mqtt, last_heard_rf, last_heard_mqtt "
                    f"FROM nodes WHERE node_id={node_id}"
                ).fetchone()
            finally:
                conn.close()
            if (
                row is not None
                and int(row["via_mqtt"]) == 0
                and row["last_heard_rf"] is not None
                and row["last_heard_mqtt"] is not None
            ):
                return
            time.sleep(0.05)
        self.fail("expected sticky HF + both last_heard_rf/mqtt after MQTT follow-up")

    def test_dual_path_rf_then_mqtt_keeps_both_timestamps(self) -> None:
        """Production order RF→MQTT: sticky via=0, both path timestamps set."""
        node_id = 0xA11
        t0 = time.time()
        rf = {
            "from": node_id,
            "to": 0xFFFFFFFF,
            "id": 801,
            "rxTime": t0 - 5,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {"latitude": 50.15, "longitude": 8.70},
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(rf))
        _wait_rows(
            self.store,
            f"SELECT COUNT(*) FROM nodes WHERE node_id={node_id} AND last_heard_rf IS NOT NULL",
        )
        mqtt = {
            "from": node_id,
            "to": 0xFFFFFFFF,
            "id": 802,
            "rxTime": t0,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {
                "portnum": "TEXT_MESSAGE_APP",
                "payload": b"x",
                "viaMqtt": True,
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(mqtt, hop_count=1))
        deadline = time.time() + 3.0
        row = None
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT via_mqtt, last_heard_rf, last_heard_mqtt, last_heard "
                    f"FROM nodes WHERE node_id={node_id}"
                ).fetchone()
            finally:
                conn.close()
            if row and row["last_heard_mqtt"] is not None and int(row["via_mqtt"]) == 0:
                break
            time.sleep(0.05)
        self.assertIsNotNone(row)
        self.assertEqual(int(row["via_mqtt"]), 0)
        self.assertAlmostEqual(float(row["last_heard_rf"]), t0 - 5, places=1)
        self.assertAlmostEqual(float(row["last_heard_mqtt"]), t0, places=1)
        self.assertGreaterEqual(float(row["last_heard"]), float(row["last_heard_mqtt"]))

    def test_dual_path_mqtt_then_rf_keeps_both_timestamps(self) -> None:
        """Production order MQTT→RF: via flips to 0, both path timestamps set."""
        node_id = 0xA22
        t0 = time.time()
        mqtt = {
            "from": node_id,
            "to": 0xFFFFFFFF,
            "id": 811,
            "rxTime": t0 - 8,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {"latitude": 50.16, "longitude": 8.71},
                "viaMqtt": True,
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(mqtt))
        _wait_rows(
            self.store,
            f"SELECT COUNT(*) FROM nodes WHERE node_id={node_id} AND via_mqtt=1 "
            "AND last_heard_mqtt IS NOT NULL",
        )
        rf = {
            "from": node_id,
            "to": 0xFFFFFFFF,
            "id": 812,
            "rxTime": t0,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"y"},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(rf, hop_count=0))
        deadline = time.time() + 3.0
        row = None
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT via_mqtt, last_heard_rf, last_heard_mqtt "
                    f"FROM nodes WHERE node_id={node_id}"
                ).fetchone()
            finally:
                conn.close()
            if row and int(row["via_mqtt"]) == 0 and row["last_heard_rf"] is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(row)
        self.assertEqual(int(row["via_mqtt"]), 0)
        self.assertAlmostEqual(float(row["last_heard_mqtt"]), t0 - 8, places=1)
        self.assertAlmostEqual(float(row["last_heard_rf"]), t0, places=1)

    def test_nodedb_uncached_call_count_below_packet_count(self) -> None:
        """W1: many TEXTs for one node → uncached NodeDB scan ≪ packet count."""
        calls = {"n": 0}

        def _uncached(_nid: int):
            calls["n"] += 1
            return {"lat": 50.01, "lon": 8.01, "short_name": "TTL"}

        with mock.patch.object(
            ms_ingest, "_lookup_radio_nodedb_uncached", side_effect=_uncached
        ):
            for i in range(12):
                self.assertTrue(
                    ms_ingest.try_ingest_after_dedup(
                        {
                            "from": 0xABC1,
                            "to": 0xFFFFFFFF,
                            "id": 800 + i,
                            "transport_mechanism": "TRANSPORT_LORA",
                            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"x"},
                        },
                        hop_count=0,
                    )
                )
        self.assertEqual(calls["n"], 1)
        _wait_rows(
            self.store,
            "SELECT COUNT(*) FROM packet_observations WHERE from_id=43969",
            min_count=12,
        )

    def test_unicast_sets_to_lat_lon(self) -> None:
        """K1: unicast destination with known coords gets to_lat/to_lon."""
        ms_ingest.remember_local_position(0x1110, 50.10, 8.60)
        ms_ingest.remember_local_position(0x2220, 50.20, 8.70)
        pkt = {
            "from": 0x1110,
            "to": 0x2220,
            "id": 901,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"dm"},
        }
        with mock.patch.object(ms_ingest, "lookup_radio_nodedb", return_value={}):
            self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt, hop_count=0))
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT from_lat, to_lat, to_lon FROM packet_observations "
                    "WHERE packet_id=901"
                ).fetchone()
            finally:
                conn.close()
            if row and row["to_lat"] is not None:
                self.assertAlmostEqual(float(row["from_lat"]), 50.10, places=4)
                self.assertAlmostEqual(float(row["to_lat"]), 50.20, places=4)
                self.assertAlmostEqual(float(row["to_lon"]), 8.70, places=4)
                return
            time.sleep(0.05)
        self.fail("expected to_lat/to_lon on unicast observation")

    def test_rf_text_uses_nodedb_position_without_position_app(self) -> None:
        """Funk without POSITION_APP still gets coords from live radio NodeDB."""
        with mock.patch.object(
            ms_ingest,
            "lookup_radio_nodedb",
            return_value={
                "lat": 50.11,
                "lon": 8.71,
                "short_name": "HF1",
                "role": 0,
            },
        ):
            pkt = {
                "from": 0xCAFE,
                "to": 0xFFFFFFFF,
                "id": 601,
                "transport_mechanism": "TRANSPORT_LORA",
                "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"ping"},
            }
            self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt, hop_count=1))
            deadline = time.time() + 3.0
            while time.time() < deadline:
                conn = self.store.connect_readonly()
                try:
                    obs = conn.execute(
                        "SELECT from_lat, from_lon, via_mqtt FROM packet_observations "
                        "WHERE packet_id=601"
                    ).fetchone()
                    node = conn.execute(
                        "SELECT short_name, via_mqtt, lat FROM nodes WHERE node_id=51966"
                    ).fetchone()
                finally:
                    conn.close()
                if obs and obs["from_lat"] is not None and node and node["short_name"] == "HF1":
                    self.assertAlmostEqual(float(obs["from_lat"]), 50.11, places=4)
                    self.assertEqual(int(obs["via_mqtt"]), 0)
                    self.assertEqual(int(node["via_mqtt"]), 0)
                    return
                time.sleep(0.05)
            self.fail("expected NodeDB geo + shortName on RF text observation")

    def test_nodeinfo_role_hw_enum_names(self) -> None:
        """Live Meshtastic MessageToDict uses enum names, not ints (review W1)."""
        self.assertEqual(ms_ingest.parse_node_role("ROUTER"), 2)
        self.assertEqual(ms_ingest.parse_node_role("CLIENT_MUTE"), 1)
        self.assertEqual(ms_ingest.parse_hw_model("TBEAM"), 4)
        pkt = {
            "from": 0x55,
            "to": 0xFFFFFFFF,
            "id": 70,
            "decoded": {
                "portnum": "NODEINFO_APP",
                "user": {
                    "shortName": "RTR",
                    "longName": "Router Node",
                    "role": "ROUTER",
                    "hwModel": "TBEAM",
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM nodes WHERE node_id=85"),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT role, hw_model FROM nodes WHERE node_id=85"
            ).fetchone()
            self.assertEqual(int(row["role"]), 2)
            self.assertEqual(int(row["hw_model"]), 4)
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
                "SELECT obs_id, route_json, route_back_json FROM traceroute_paths"
            ).fetchone()
            self.assertIn(str(0x22222222), row["route_json"])
            self.assertIn(str(0x33333333), row["route_back_json"])
            self.assertIsNotNone(row["obs_id"])
            obs = conn.execute(
                "SELECT id, port, from_id FROM packet_observations WHERE port='TRACEROUTE'"
            ).fetchone()
            self.assertIsNotNone(obs)
            self.assertEqual(int(row["obs_id"]), int(obs["id"]))
            self.assertEqual(int(obs["from_id"]), 0xABCDEF01)
        finally:
            conn.close()

    def test_traceroute_obs_id_not_stolen_by_prior_observation(self) -> None:
        """Writer must not attach traceroute to a previous non-TRACEROUTE observation."""
        now = time.time()
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=1,
                port="TEXT_MESSAGE",
                via_mqtt=0,
            )
        )
        pkt = {
            "from": 55,
            "to": 66,
            "id": 901,
            "rxTime": now,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                "traceroute": {"route": [1], "routeBack": []},
            },
        }
        self.assertTrue(ms_ingest.ingest_traceroute(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM traceroute_paths WHERE from_id=55"),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT t.obs_id, o.port, o.from_id "
                "FROM traceroute_paths t "
                "JOIN packet_observations o ON o.id = t.obs_id "
                "WHERE t.from_id=55 ORDER BY t.id DESC LIMIT 1"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["port"], "TRACEROUTE")
            self.assertEqual(int(row["from_id"]), 55)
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
        # Writer drains into an in-memory batch immediately; pin a full queue so
        # put_nowait raises Full (production backpressure path).
        import queue as queue_mod

        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        small = MeshStore(
            MeshStoreConfig(
                enabled=True,
                db_path=os.path.join(self._td.name, "overflow.db"),
                queue_maxsize=5,
                flush_interval_s=60.0,
                batch_size=1000,
            )
        )
        self.assertTrue(small.start())
        ms_ingest.bind_store(small)
        # Stop writer so it cannot race the stub queue.
        small._stop.set()
        if small._thread is not None:
            small._thread.join(timeout=2.0)

        class _AlwaysFull:
            def put_nowait(self, _item):
                raise queue_mod.Full

            def get(self, timeout=None):
                raise queue_mod.Empty

            def get_nowait(self):
                raise queue_mod.Empty

        small._q = _AlwaysFull()  # type: ignore[assignment]
        with mock.patch.object(ms_ingest, "lookup_radio_nodedb", return_value={}):
            ok = ms_ingest.try_ingest_after_dedup(
                {
                    "from": 1000,
                    "id": 1000,
                    "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"z"},
                },
                hop_count=0,
            )
        self.assertGreater(small.dropped_count, 0)
        self.assertFalse(ok)
        small.stop(timeout=5)
        ms_ingest.bind_store(self.store)
        self.store = small

    def test_retention_tick_interval(self) -> None:
        settings = SimpleNamespace(
            mesh_store_enabled=True,
            mesh_store_retention_interval_seconds=100,
        )
        self.assertTrue(ms_ingest.retention_tick(settings, force=True, now=1000.0))
        # Too soon → no second enqueue
        self.assertFalse(ms_ingest.retention_tick(settings, force=False, now=1050.0))
        self.assertTrue(ms_ingest.retention_tick(settings, force=False, now=1110.0))

    def test_retention_not_starved_when_queue_full(self) -> None:
        """Retention uses a pending flag, not the RX queue (review W3)."""
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        tight = MeshStore(
            MeshStoreConfig(
                enabled=True,
                db_path=os.path.join(self._td.name, "ret_pending.db"),
                queue_maxsize=3,
                flush_interval_s=0.05,
                batch_size=50,
                packet_retain_days=1,
            )
        )
        self.assertTrue(tight.start())
        ms_ingest.bind_store(tight)
        # Seed an old row so retention has work after the flood.
        old = time.time() - (3 * 86400)
        tight.enqueue_observation(
            ObservationRecord(ts=old, from_id=1, port="TEXT_MESSAGE")
        )
        time.sleep(0.2)
        # Fill queue; retention arms via pending flag (not competing for queue slots).
        for i in range(20):
            tight.enqueue_observation(
                ObservationRecord(ts=time.time(), from_id=100 + i, port="TEXT_MESSAGE")
            )
        self.assertTrue(tight.enqueue_retention())
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if not tight._retention_pending.is_set():
                break
            time.sleep(0.05)
        self.assertFalse(
            tight._retention_pending.is_set(),
            "retention pending should clear after writer runs it",
        )
        conn = tight.connect_readonly()
        try:
            old_left = conn.execute(
                "SELECT COUNT(*) AS c FROM packet_observations WHERE ts < ?",
                (time.time() - 86400,),
            ).fetchone()["c"]
        finally:
            conn.close()
        self.assertEqual(int(old_left), 0)
        tight.stop(timeout=5)
        ms_ingest.bind_store(self.store)
        self.store = tight

    def test_stop_bound_store_flushes(self) -> None:
        ms_ingest.try_ingest_after_dedup(
            {
                "from": 0x77,
                "id": 99,
                "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"bye"},
            },
            hop_count=0,
        )
        ms_ingest.stop_bound_store(timeout=5)
        self.assertFalse(self.store.is_started)
        conn = __import__("sqlite3").connect(self.path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM packet_observations").fetchone()[0]
        finally:
            conn.close()
        self.assertGreaterEqual(int(count), 1)

    def test_start_from_settings_disabled(self) -> None:
        ms_ingest.reset_ingest_state_for_tests()
        store = ms_ingest.start_from_settings(
            SimpleNamespace(
                mesh_store_enabled=False,
                mesh_store_db=self.path,
            )
        )
        self.assertIsNone(store)

    def test_direct_rf_zero_hops_radio_not_mqtt(self) -> None:
        radio = {
            "from": 0x10,
            "to": 0x11,
            "id": 501,
            "hopStart": 3,
            "hopLimit": 3,
            "hopsAway": 0,
            "viaMqtt": False,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"hi"},
        }
        mqtt = {
            "from": 0x12,
            "to": 0x11,
            "id": 502,
            "hopStart": 3,
            "hopLimit": 3,
            "hopsAway": 0,
            "viaMqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"hi"},
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(radio, hop_count=0))
        self.assertTrue(ms_ingest.try_ingest_after_dedup(mqtt, hop_count=0))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM packet_observations WHERE packet_id IN (501,502)", 2),
            2,
        )
        conn = self.store.connect_readonly()
        try:
            rf = conn.execute(
                "SELECT direct_rf FROM packet_observations WHERE packet_id=501"
            ).fetchone()
            mq = conn.execute(
                "SELECT direct_rf FROM packet_observations WHERE packet_id=502"
            ).fetchone()
            self.assertEqual(int(rf["direct_rf"]), 1)
            self.assertEqual(int(mq["direct_rf"]), 0)
        finally:
            conn.close()

    def test_tx_then_rx_echo_dedup_same_packet_id(self) -> None:
        self.assertTrue(
            ms_ingest.ingest_own_tx(
                from_id=99,
                to_id=5,
                port="TEXT_MESSAGE",
                packet_id=777001,
                ts=time.time() - 1,
            )
        )
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations WHERE packet_id=777001",
            ),
            1,
        )
        echo = {
            "from": 99,
            "to": 5,
            "id": 777001,
            "hopStart": 3,
            "hopLimit": 3,
            "hopsAway": 0,
            "viaMqtt": False,
            "transport_mechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"echo"},
        }
        ms_ingest.try_ingest_after_dedup(echo, hop_count=0)
        time.sleep(0.25)
        conn = self.store.connect_readonly()
        try:
            n = conn.execute(
                "SELECT COUNT(*) AS c FROM packet_observations WHERE packet_id=777001"
            ).fetchone()["c"]
            self.assertEqual(int(n), 1)
            row = conn.execute(
                "SELECT from_id, directed, hops, direct_rf, via_mqtt "
                "FROM packet_observations WHERE packet_id=777001"
            ).fetchone()
            self.assertEqual(int(row["from_id"]), 99)
            self.assertEqual(int(row["directed"]), 1)
            self.assertEqual(int(row["hops"]), 0)
            self.assertEqual(int(row["direct_rf"]), 1)
            self.assertEqual(int(row["via_mqtt"]), 0)
        finally:
            conn.close()

    def test_channel_reply_tx_directed_to_requester(self) -> None:
        self.assertTrue(
            ms_ingest.ingest_own_tx(
                from_id=99,
                to_id=44,
                port="TEXT_MESSAGE",
                packet_id=888001,
                directed=1,
            )
        )
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations WHERE packet_id=888001 AND directed=1 AND to_id=44",
            ),
            1,
        )

    def test_traceroute_message_to_dict_camel_case(self) -> None:
        pkt = {
            "from": 0xABC,
            "to": 0xDEF,
            "id": 88,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                "traceroute": {
                    "route": [0x1, 0x2],
                    "routeBack": [0x2],
                    "snrTowards": [1, 2, 3],
                    "snrBack": [4, 5],
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(self.store, "SELECT COUNT(*) FROM traceroute_paths WHERE from_id=2748"),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT route_json, route_back_json FROM traceroute_paths WHERE from_id=2748"
            ).fetchone()
            self.assertIn(str(0x1), row["route_json"])
            self.assertIn(str(0x2), row["route_back_json"])
        finally:
            conn.close()


class _IngestHarness(unittest.TestCase):
    """Own store per test, without inheriting MeshStoreIngestTests' test methods."""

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


class MapReportIngestTests(_IngestHarness):
    def test_map_report_position_and_identity(self) -> None:
        pkt = {
            "from": 0xA1,
            "to": 0xFFFFFFFF,
            "id": 77,
            "via_mqtt": True,
            "transport_mechanism": "TRANSPORT_MQTT",
            "decoded": {
                "portnum": "MAP_REPORT_APP",
                "mapreport": {
                    "longName": "Mapper Eins",
                    "shortName": "MP1",
                    "role": "ROUTER",
                    "latitudeI": 501100000,
                    "longitudeI": 87000000,
                },
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations WHERE port='MAP_REPORT' AND from_id=161",
            ),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT short_name, role, lat, lon, position_src, via_mqtt "
                "FROM nodes WHERE node_id=161"
            ).fetchone()
            self.assertEqual(row["short_name"], "MP1")
            self.assertEqual(int(row["role"]), 2)
            self.assertAlmostEqual(float(row["lat"]), 50.11, places=3)
            self.assertAlmostEqual(float(row["lon"]), 8.70, places=3)
            self.assertEqual(row["position_src"], "map_report")
            self.assertEqual(int(row["via_mqtt"]), 1)
        finally:
            conn.close()

    def test_map_report_without_coords_still_observed(self) -> None:
        pkt = {
            "from": 0xA2,
            "to": 0xFFFFFFFF,
            "id": 78,
            "via_mqtt": True,
            "decoded": {
                "portnum": "MAP_REPORT_APP",
                "mapReport": {"shortName": "MP2"},
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(pkt))
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations WHERE port='MAP_REPORT' AND from_id=162",
            ),
            1,
        )
        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT lat, position_src FROM nodes WHERE node_id=162"
            ).fetchone()
            self.assertIsNone(row["lat"])
            self.assertIsNone(row["position_src"])
        finally:
            conn.close()


class AckOutcomeTests(_IngestHarness):
    def _send_own_tx(self, packet_id: int) -> None:
        self.assertTrue(
            ms_ingest.ingest_own_tx(
                from_id=0xB07,
                to_id=0xA1,
                port="TEXT_MESSAGE",
                packet_id=packet_id,
            )
        )
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                f"SELECT COUNT(*) FROM packet_observations WHERE packet_id={packet_id}",
            ),
            1,
        )

    def test_ack_delivered_updates_observation(self) -> None:
        self._send_own_tx(9001)
        self.assertTrue(ms_ingest.record_ack_outcome(9001, ok=True))
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations "
                "WHERE packet_id=9001 AND ack_state='delivered' AND ack_ts IS NOT NULL",
            ),
            1,
        )

    def test_ack_pki_failure_state(self) -> None:
        self._send_own_tx(9002)
        self.assertTrue(ms_ingest.record_ack_outcome(9002, ok=False, pki=True))
        self.assertGreaterEqual(
            _wait_rows(
                self.store,
                "SELECT COUNT(*) FROM packet_observations "
                "WHERE packet_id=9002 AND ack_state='pki'",
            ),
            1,
        )

    def test_ack_without_store_or_id_is_noop(self) -> None:
        self.assertFalse(ms_ingest.record_ack_outcome(None, ok=True))
        ms_ingest.bind_store(None)
        self.assertFalse(ms_ingest.record_ack_outcome(9003, ok=True))
        ms_ingest.bind_store(self.store)


if __name__ == "__main__":
    unittest.main()
