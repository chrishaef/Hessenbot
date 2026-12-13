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
    TracerouteRecord,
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
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=1,
                to_id=4,
                port="TRACEROUTE",
                via_mqtt=0,
                from_lat=50.12,
                from_lon=8.68,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=1,
                to_id=4,
                route_json="[2]",
                route_back_json="[]",
            )
        )
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                c = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            finally:
                conn.close()
            if int(c) >= 4:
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
                show_routers=True,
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
                show_routers=True,
                live=True,
            )
        ids2 = {n["id"] for n in with_mqtt["nodes"]}
        self.assertIn(3, ids2)

    def test_window_clamp(self) -> None:
        self.assertEqual(lb._clamp_window_s(10, live=True), 30)
        self.assertEqual(lb._clamp_window_s(999, live=True), 300)
        self.assertEqual(lb._clamp_window_s(100, live=False), 3600)
        self.assertEqual(lb._clamp_window_s(99999, live=False), 86400)

    def test_obs_id_linked_on_traceroute(self) -> None:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT obs_id FROM traceroute_paths ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                conn.close()
            if row and row["obs_id"] is not None:
                self.assertIsNotNone(row["obs_id"])
                return
            time.sleep(0.05)
        self.fail("expected traceroute obs_id to be linked")


class LagebildHaversineTests(unittest.TestCase):
    def test_near_zero(self) -> None:
        d = lb._haversine_km(50.0, 8.0, 50.0, 8.0)
        self.assertLess(d, 0.01)


if __name__ == "__main__":
    unittest.main()
