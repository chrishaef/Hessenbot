#!/usr/bin/env python3
# Unit tests: Lagebild API filters, access, haversine radius.
# Run: python -m pytest modules/test_web_lagebild.py -q

from __future__ import annotations

import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from modules.mesh_store import (
    MeshStore,
    MeshStoreConfig,
    NodeRecord,
    ObservationRecord,
)
from modules.mesh_store import ingest as ms_ingest
from modules import web_lagebild as lb


class LagebildAccessTests(unittest.TestCase):
    def test_public_default(self) -> None:
        settings = SimpleNamespace(lagebild_enabled=True, lagebild_access="public")
        self.assertTrue(lb.lagebild_access_allowed(current_user=None, settings=settings))

    def test_disabled(self) -> None:
        settings = SimpleNamespace(lagebild_enabled=False, lagebild_access="public")
        self.assertFalse(lb.lagebild_access_allowed(settings=settings))

    def test_users_requires_login(self) -> None:
        settings = SimpleNamespace(lagebild_enabled=True, lagebild_access="users")
        anon = SimpleNamespace(is_authenticated=False)
        self.assertFalse(lb.lagebild_access_allowed(current_user=anon, settings=settings))
        admin = SimpleNamespace(
            is_authenticated=True, role="administrator", is_bootstrap_admin=True
        )
        self.assertTrue(lb.lagebild_access_allowed(current_user=admin, settings=settings))
        user_ok = SimpleNamespace(
            is_authenticated=True,
            role="user",
            is_bootstrap_admin=False,
            can_access=lambda area: area == "lagebild",
        )
        self.assertTrue(lb.lagebild_access_allowed(current_user=user_ok, settings=settings))
        user_no = SimpleNamespace(
            is_authenticated=True,
            role="user",
            is_bootstrap_admin=False,
            can_access=lambda area: False,
        )
        self.assertFalse(lb.lagebild_access_allowed(current_user=user_no, settings=settings))


class LagebildApiFilterTests(unittest.TestCase):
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
                node_retain_days=30,
            )
        )
        self.assertTrue(self.store.start())
        ms_ingest.bind_store(self.store)
        now = time.time()
        # Center ~ Frankfurt; near node HF, far node, MQTT node, router
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=1,
                short_name="NEAR",
                lat=50.12,
                lon=8.68,
                via_mqtt=0,
                last_heard=now,
                role=0,
                position_src="position_app",
                position_ts=now,
            )
        )
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=2,
                short_name="FAR",
                lat=52.5,
                lon=13.4,
                via_mqtt=0,
                last_heard=now,
                role=0,
                position_src="position_app",
                position_ts=now,
            )
        )
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=3,
                short_name="MQTT",
                lat=50.11,
                lon=8.69,
                via_mqtt=1,
                last_heard=now,
                role=0,
                position_src="position_app",
                position_ts=now,
            )
        )
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=4,
                short_name="RTR",
                lat=50.13,
                lon=8.67,
                via_mqtt=0,
                last_heard=now,
                role=2,
                position_src="position_app",
                position_ts=now,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=1,
                port="TEXT_MESSAGE",
                via_mqtt=0,
                from_lat=50.12,
                from_lon=8.68,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=3,
                port="TEXT_MESSAGE",
                via_mqtt=1,
                from_lat=50.11,
                from_lon=8.69,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(ts=now, from_id=9, port="NODEINFO", via_mqtt=0)
        )
        # Flood of far / no-pos rows before the in-radius HF event (W2).
        for i in range(120):
            self.store.enqueue_observation(
                ObservationRecord(
                    ts=now - 0.001 * i,
                    from_id=9000 + i,
                    port="TEXT_MESSAGE",
                    via_mqtt=0,
                    from_lat=52.5,
                    from_lon=13.4,
                )
            )
            self.store.enqueue_observation(
                ObservationRecord(
                    ts=now - 0.001 * i - 0.0001,
                    from_id=8000 + i,
                    port="NODEINFO",
                    via_mqtt=0,
                )
            )
        # Production ingest order: observation then traceroute (via ingest_traceroute).
        tr_pkt = {
            "from": 1,
            "to": 4,
            "id": 4242,
            "rxTime": now,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                "traceroute": {"route": [2], "routeBack": []},
            },
        }
        self.assertTrue(ms_ingest.ingest_traceroute(tr_pkt))
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                c = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
                tr = conn.execute(
                    "SELECT obs_id FROM traceroute_paths ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                conn.close()
            if int(c) >= 4 and tr and tr["obs_id"] is not None:
                break
            time.sleep(0.05)
        time.sleep(0.15)

    def tearDown(self) -> None:
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()

    def test_radius_and_mqtt_filter(self) -> None:
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            payload = lb.collect_lagebild_payload(
                window_s=120,
                radius_km=30,
                include_mqtt=False,
                live=True,
                detail=80,
            )
        ids = {n["id"] for n in payload["nodes"]}
        self.assertIn(1, ids)
        self.assertIn(4, ids)
        self.assertNotIn(2, ids)  # Berlin — outside 30 km
        self.assertNotIn(3, ids)  # MQTT filtered
        self.assertGreaterEqual(payload["stats"]["packets_without_position"], 1)
        ports = {e["port"] for e in payload["events"]}
        self.assertIn("TEXT_MESSAGE", ports)
        # MQTT event excluded
        self.assertFalse(any(e["via_mqtt"] == 1 for e in payload["events"]))

        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            with_mqtt = lb.collect_lagebild_payload(
                window_s=120,
                radius_km=30,
                include_mqtt=True,
                live=True,
            )
        ids2 = {n["id"] for n in with_mqtt["nodes"]}
        self.assertIn(3, ids2)

    def test_window_clamp(self) -> None:
        self.assertEqual(lb._clamp_window_s(10, live=True), 30)
        self.assertEqual(lb._clamp_window_s(999, live=True), 300)
        self.assertEqual(lb._clamp_window_s(100, live=False), 3600)
        self.assertEqual(lb._clamp_window_s(99999, live=False), 86400)

    def test_obs_id_linked_on_production_ingest_order(self) -> None:
        """Production path is observation→traceroute; must not link a prior unrelated obs."""
        now = time.time()
        # Intermediate observation in the same batch window.
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=77,
                port="TEXT_MESSAGE",
                via_mqtt=0,
                from_lat=50.12,
                from_lon=8.68,
            )
        )
        pkt = {
            "from": 11,
            "to": 22,
            "id": 777,
            "rxTime": now,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                "traceroute": {"route": [9], "routeBack": [8]},
            },
        }
        self.assertTrue(ms_ingest.ingest_traceroute(pkt))
        deadline = time.time() + 3.0
        row = None
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT t.obs_id, o.port, o.from_id, o.to_id "
                    "FROM traceroute_paths t "
                    "LEFT JOIN packet_observations o ON o.id = t.obs_id "
                    "WHERE t.from_id=11 AND t.to_id=22 "
                    "ORDER BY t.id DESC LIMIT 1"
                ).fetchone()
            finally:
                conn.close()
            if row and row["obs_id"] is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(row)
        self.assertIsNotNone(row["obs_id"])
        self.assertEqual(row["port"], "TRACEROUTE")
        self.assertEqual(int(row["from_id"]), 11)
        self.assertEqual(int(row["to_id"]), 22)

    def test_event_limit_keeps_in_radius_despite_far_flood(self) -> None:
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            payload = lb.collect_lagebild_payload(
                window_s=120,
                radius_km=30,
                include_mqtt=False,
                live=True,
                detail=0,  # smallest event LIMIT
            )
        # Near HF text + traceroute must survive far/null flood before LIMIT.
        ports = {e["port"] for e in payload["events"]}
        self.assertIn("TEXT_MESSAGE", ports)
        self.assertTrue(any(e["from_id"] == 1 for e in payload["events"]))
        self.assertFalse(any(abs(e["from_lat"] - 52.5) < 0.2 for e in payload["events"]))

    def test_public_coords_rounded_to_5_decimals(self) -> None:
        """API output rounds coords; BBox/Haversine still use full precision."""
        now = time.time()
        # Slightly beyond 5-decimal display but clearly inside 30 km of center.
        precise_lat = 50.120001234
        precise_lon = 8.680009876
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=55,
                short_name="RND",
                lat=precise_lat,
                lon=precise_lon,
                via_mqtt=0,
                last_heard=now,
                role=0,
                position_src="position_app",
                position_ts=now,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=55,
                port="TEXT_MESSAGE",
                via_mqtt=0,
                from_lat=precise_lat,
                from_lon=precise_lon,
                to_lat=50.11000999,
                to_lon=8.68000111,
            )
        )
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                node_row = conn.execute(
                    "SELECT lat FROM nodes WHERE node_id=55"
                ).fetchone()
                obs_row = conn.execute(
                    "SELECT from_lat FROM packet_observations "
                    "WHERE from_id=55 AND port='TEXT_MESSAGE' "
                    "ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                conn.close()
            if node_row is not None and obs_row is not None:
                break
            time.sleep(0.05)
        else:
            self.fail("expected node 55 and observation to flush")
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.110001234, "lon": 8.680009876, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            payload = lb.collect_lagebild_payload(
                window_s=120,
                radius_km=30,
                include_mqtt=False,
                live=True,
                detail=50,
            )
        self.assertEqual(payload["center"]["lat"], round(50.110001234, 5))
        self.assertEqual(payload["center"]["lon"], round(8.680009876, 5))
        node = next(n for n in payload["nodes"] if n["id"] == 55)
        self.assertEqual(node["lat"], round(precise_lat, 5))
        self.assertEqual(node["lon"], round(precise_lon, 5))
        ev = next(e for e in payload["events"] if e["from_id"] == 55)
        self.assertEqual(ev["from_lat"], round(precise_lat, 5))
        self.assertEqual(ev["from_lon"], round(precise_lon, 5))
        self.assertEqual(ev["to_lat"], round(50.11000999, 5))
        self.assertEqual(ev["to_lon"], round(8.68000111, 5))
        # String form has at most 5 decimals (no long tails).
        self.assertLessEqual(len(f"{node['lat']:.10f}".rstrip("0").split(".")[-1]), 5)


class LagebildCenterTests(unittest.TestCase):
    def setUp(self) -> None:
        lb.reset_bot_center_cache_for_tests()

    def tearDown(self) -> None:
        lb.reset_bot_center_cache_for_tests()

    def test_resolve_bot_center_unpacks_tuple(self) -> None:
        with mock.patch(
            "modules.admin_web_ops.fetch_local_node_settings",
            return_value=(None, {"latitude": 50.2, "longitude": 8.5, "node_num": 42}),
        ), mock.patch.object(lb, "_CENTER_TTL_S", 45.0):
            # Patch the module-level TTL already used; clear cache first.
            lb.reset_bot_center_cache_for_tests()
            c = lb.resolve_bot_center()
        self.assertAlmostEqual(c["lat"], 50.2, places=4)
        self.assertAlmostEqual(c["lon"], 8.5, places=4)
        self.assertEqual(c["node_id"], 42)

    def test_resolve_bot_center_caches(self) -> None:
        calls = {"n": 0}

        def _fake(_iface: int):
            calls["n"] += 1
            return None, {"latitude": 51.0, "longitude": 9.0, "node_num": 7}

        with mock.patch(
            "modules.admin_web_ops.fetch_local_node_settings", side_effect=_fake
        ):
            lb.reset_bot_center_cache_for_tests()
            a = lb.resolve_bot_center()
            b = lb.resolve_bot_center()
        self.assertEqual(calls["n"], 1)
        self.assertEqual(a, b)


class LagebildHaversineTests(unittest.TestCase):
    def test_near_zero(self) -> None:
        d = lb._haversine_km(50.0, 8.0, 50.0, 8.0)
        self.assertLess(d, 0.01)

    def test_bbox_contains_radius(self) -> None:
        lo_lat, hi_lat, lo_lon, hi_lon = lb._bbox_around(50.11, 8.68, 30)
        self.assertLess(lo_lat, 50.11)
        self.assertGreater(hi_lat, 50.11)
        self.assertLess(lo_lon, 8.68)
        self.assertGreater(hi_lon, 8.68)


if __name__ == "__main__":
    unittest.main()
