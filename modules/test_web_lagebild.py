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
from modules.lagebild_lines import extra_return_edges, undirected_hop_edges
from modules.mesh_store import ingest as ms_ingest
from modules import web_lagebild as lb

_PREV_VIEW_CENTER = None


def setUpModule() -> None:
    # Bestandstests gehen von "Radar um den Bot" aus; das Regionszentrum
    # (Default) wird in LagebildViewCenterTests explizit geprüft.
    global _PREV_VIEW_CENTER
    import modules.settings as st

    _PREV_VIEW_CENTER = getattr(st, "lagebild_view_center", "region")
    st.lagebild_view_center = "bot"


def tearDownModule() -> None:
    import modules.settings as st

    st.lagebild_view_center = _PREV_VIEW_CENTER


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
        # Known position in nodes only — observation rows may lack from_lat at ingest time.
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=9,
                short_name="DBXY",
                lat=50.115,
                lon=8.685,
                via_mqtt=0,
                last_heard=now,
                role=0,
                position_src="nodedb",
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

    def test_window_clamp_minutes(self) -> None:
        from modules.lagebild_radar_geo import parse_window_seconds

        self.assertEqual(lb._parse_window_seconds(window_min=0), 60)
        self.assertEqual(lb._parse_window_seconds(window_min=60), 3600)
        self.assertEqual(lb._parse_window_seconds(window_min=120), 5400)
        self.assertEqual(parse_window_seconds(window_min=90), 90 * 60)
        self.assertEqual(lb._parse_window_seconds(window_s=120), 120)
        self.assertEqual(lb._parse_window_seconds(window_s=86400), 5400)

    def test_payload_includes_window_min(self) -> None:
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            payload = lb.collect_lagebild_payload(
                window_min=45,
                radius_km=30,
                include_mqtt=False,
                detail=50,
            )
        self.assertTrue(payload["live"])
        self.assertEqual(payload["window_s"], 45 * 60)
        self.assertEqual(payload["window_min"], 45)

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

    def test_observation_without_coords_uses_nodes_position(self) -> None:
        """Query-time JOIN: packet without coords, sender position known in mesh_store.nodes."""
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
        node9_events = [e for e in payload["events"] if e["from_id"] == 9]
        self.assertTrue(node9_events, "NODEINFO from id=9 should appear via nodes.lat/lon")
        ev = node9_events[0]
        self.assertAlmostEqual(ev["from_lat"], 50.115, places=4)
        self.assertAlmostEqual(ev["from_lon"], 8.685, places=4)

        conn = self.store.connect_readonly()
        try:
            row = conn.execute(
                "SELECT o.id FROM packet_observations o "
                "LEFT JOIN nodes n ON n.node_id = o.from_id "
                "WHERE o.from_id=9 AND o.ts >= ? "
                "AND o.from_lat IS NULL AND n.lat IS NOT NULL",
                (time.time() - 120,),
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)

    def test_packets_without_position_only_unknown_senders(self) -> None:
        now = time.time()
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=424242,
                port="TEXT_MESSAGE",
                via_mqtt=0,
            )
        )
        time.sleep(0.15)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            before = lb.collect_lagebild_payload(
                window_s=120,
                radius_km=30,
                include_mqtt=False,
                live=True,
            )["stats"]["packets_without_position"]
        self.assertGreaterEqual(before, 1)
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=424242,
                short_name="LATE",
                lat=50.12,
                lon=8.68,
                via_mqtt=0,
                last_heard=now,
                role=0,
                position_src="nodedb",
                position_ts=now,
            )
        )
        time.sleep(0.15)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            after = lb.collect_lagebild_payload(
                window_s=120,
                radius_km=30,
                include_mqtt=False,
                live=True,
            )
        self.assertEqual(after["stats"]["packets_without_position"], before - 1)
        self.assertTrue(any(e["from_id"] == 424242 for e in after["events"]))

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

    def test_coords_rounded_to_5_decimals_for_logged_in_viewers(self) -> None:
        """API output rounds coords; BBox/Haversine still use full precision.

        Five decimals are for logged-in viewers (``precise=True``); the public
        default is coarser, see test_sec_web_public_privacy.py.
        """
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
                precise=True,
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


class LagebildDualPathDisplayTests(unittest.TestCase):
    """Dual-node color/filter: green if RF in window; MQTT-off keeps Funk duals."""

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
            )
        )
        self.assertTrue(self.store.start())
        ms_ingest.bind_store(self.store)
        self.now = time.time()

    def tearDown(self) -> None:
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()

    def _wait_node(self, node_id: int) -> None:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT node_id FROM nodes WHERE node_id=?", (node_id,)
                ).fetchone()
            finally:
                conn.close()
            if row is not None:
                return
            time.sleep(0.05)
        self.fail(f"node {node_id} not flushed")

    def _wait_rows(self, sql: str, min_count: int = 1, timeout: float = 3.0) -> int:
        """Deterministic writer flush — avoid sleep races under CI load (B1)."""
        deadline = time.time() + timeout
        last = 0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                last = int(conn.execute(sql).fetchone()[0])
            finally:
                conn.close()
            if last >= min_count:
                return last
            time.sleep(0.05)
        self.fail(f"writer flush timeout sql={sql!r} last={last} want>={min_count}")
        return last

    def test_rf_then_mqtt_green_and_visible_mqtt_off(self) -> None:
        t_rf = self.now - 20
        t_mqtt = self.now - 5
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=701,
                short_name="D1",
                lat=50.12,
                lon=8.68,
                via_mqtt=0,
                last_heard=t_rf,
                role=0,
                position_src="position_app",
                position_ts=t_rf,
            )
        )
        self._wait_node(701)
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=701,
                short_name="D1",
                lat=50.12,
                lon=8.68,
                via_mqtt=1,
                last_heard=t_mqtt,
                role=0,
            )
        )
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT via_mqtt, last_heard_rf, last_heard_mqtt "
                    "FROM nodes WHERE node_id=701"
                ).fetchone()
            finally:
                conn.close()
            if (
                row
                and int(row["via_mqtt"]) == 0
                and row["last_heard_rf"] is not None
                and row["last_heard_mqtt"] is not None
            ):
                break
            time.sleep(0.05)
        else:
            self.fail("expected dual timestamps for node 701")

        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            off = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, live=True
            )
            on = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=True, live=True
            )
        node_off = next(n for n in off["nodes"] if n["id"] == 701)
        self.assertEqual(node_off["via_mqtt"], 0)  # green / Funk
        node_on = next(n for n in on["nodes"] if n["id"] == 701)
        self.assertEqual(node_on["via_mqtt"], 0)

    def test_mqtt_then_rf_green_in_window(self) -> None:
        t_mqtt = self.now - 30
        t_rf = self.now - 3
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=702,
                short_name="D2",
                lat=50.12,
                lon=8.68,
                via_mqtt=1,
                last_heard=t_mqtt,
                role=0,
                position_src="position_app",
                position_ts=t_mqtt,
            )
        )
        self._wait_node(702)
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=702,
                short_name="D2",
                lat=50.12,
                lon=8.68,
                via_mqtt=0,
                last_heard=t_rf,
                role=0,
            )
        )
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT via_mqtt, last_heard_rf, last_heard_mqtt "
                    "FROM nodes WHERE node_id=702"
                ).fetchone()
            finally:
                conn.close()
            if row and int(row["via_mqtt"]) == 0 and row["last_heard_rf"] is not None:
                break
            time.sleep(0.05)
        else:
            self.fail("expected RF timestamp for node 702")

        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=True, live=True
            )
        node = next(n for n in payload["nodes"] if n["id"] == 702)
        self.assertEqual(node["via_mqtt"], 0)
        self.assertAlmostEqual(node["last_heard"], t_rf, places=1)

    def test_window_rf_stale_shows_purple_when_mqtt_recent(self) -> None:
        """RF outside window + MQTT inside → purple; MQTT-off hides non-router."""
        t_rf = self.now - 400  # outside live max window (300s) and our 60s window
        t_mqtt = self.now - 10
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=703,
                short_name="D3",
                lat=50.12,
                lon=8.68,
                via_mqtt=0,
                last_heard=t_rf,
                role=0,
                position_src="position_app",
                position_ts=t_rf,
            )
        )
        self._wait_node(703)
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=703,
                short_name="D3",
                lat=50.12,
                lon=8.68,
                via_mqtt=1,
                last_heard=t_mqtt,
                role=0,
            )
        )
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT last_heard_rf, last_heard_mqtt FROM nodes WHERE node_id=703"
                ).fetchone()
            finally:
                conn.close()
            if row and row["last_heard_mqtt"] is not None:
                break
            time.sleep(0.05)
        else:
            self.fail("expected MQTT timestamp for node 703")

        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            on = lb.collect_lagebild_payload(
                window_s=60, radius_km=30, include_mqtt=True, live=True
            )
            off = lb.collect_lagebild_payload(
                window_s=60, radius_km=30, include_mqtt=False, live=True
            )
        node = next(n for n in on["nodes"] if n["id"] == 703)
        self.assertEqual(node["via_mqtt"], 1)  # purple — no RF in window
        self.assertAlmostEqual(node["last_heard"], t_mqtt, places=1)
        self.assertFalse(any(n["id"] == 703 for n in off["nodes"]))

    def test_position_has_no_directed_line(self) -> None:
        now = time.time()
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=1,
                to_id=99,
                port="POSITION",
                via_mqtt=0,
                from_lat=50.12,
                from_lon=8.68,
                to_lat=50.11,
                to_lon=8.68,
                directed=0,
            )
        )
        time.sleep(0.15)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=80
            )
        pos = [e for e in payload["events"] if e["port"] == "POSITION"]
        self.assertTrue(pos)
        self.assertEqual(pos[0]["line_class"], "heard")
        self.assertFalse(pos[0]["directed"])

    def test_nodeinfo_event_union_marker_without_last_heard_rf(self) -> None:
        """Chris Nodeinfo: Linie/Event ohne last_heard_rf → trotzdem Marker."""
        now = time.time()
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=44,
                short_name="NIFO",
                lat=50.12,
                lon=8.67,
                via_mqtt=1,
                last_heard=now,
                role=0,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=44,
                to_id=99,
                port="NODEINFO",
                via_mqtt=0,
                from_lat=50.12,
                from_lon=8.67,
                to_lat=50.11,
                to_lon=8.68,
                directed=1,
            )
        )
        time.sleep(0.2)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=80
            )
        ids = {n["id"] for n in payload["nodes"]}
        self.assertIn(44, ids)
        evs = [e for e in payload["events"] if e["from_id"] == 44]
        self.assertTrue(evs)
        self.assertEqual(evs[0]["line_class"], "directed")

    def test_traceroute_hops_skip_unknown_and_keep_without_from_lat(self) -> None:
        now = time.time()
        for nid, lat, lon, name in (
            (5, 50.13, 8.69, "HOP"),
            (8, 50.14, 8.70, "DST"),
        ):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=name,
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        # Reply dest→bot (not Bot-TX): unknown hop 999001 skipped; path via node positions.
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=8,
                to_id=99,
                port="TRACEROUTE",
                via_mqtt=0,
                packet_id=9301,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=8,
                to_id=99,
                route_json="[999001,5]",
                route_back_json="[5]",
                snr_towards_json="[12,8,16]",
                snr_back_json="[16,12]",
                packet_id=9301,
                request_id=9300,
            )
        )
        for nid in (5, 8):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=80
            )
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertTrue(tr, "TR without from_lat must still appear via hop positions")
        self.assertEqual(tr[0]["tr_scope"], "bot")
        hop_ids = [h["id"] for h in tr[0]["route"]]
        self.assertNotIn(999001, hop_ids)
        self.assertIn(5, hop_ids)
        self.assertIn(8, hop_ids)
        self.assertIn(99, hop_ids)
        node_ids = {n["id"] for n in payload["nodes"]}
        self.assertIn(5, node_ids)
        self.assertIn(8, node_ids)

    def test_overheard_traceroute_thinner_scope(self) -> None:
        now = time.time()
        for nid, lat, lon in ((21, 50.12, 8.68), (22, 50.13, 8.69)):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=f"N{nid}",
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=23, short_name="H23", lat=50.125, lon=8.685, via_mqtt=0, last_heard=now, role=0
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=21,
                to_id=22,
                port="TRACEROUTE",
                via_mqtt=0,
                from_lat=50.12,
                from_lon=8.68,
                packet_id=9302,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=21,
                to_id=22,
                route_json="[23]",
                route_back_json="[]",
                snr_towards_json="[8,12]",
                packet_id=9302,
                request_id=0,
            )
        )
        time.sleep(0.2)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=80
            )
            low = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=10
            )
        oh = [e for e in payload["events"] if e.get("tr_scope") == "overheard"]
        self.assertTrue(oh)
        self.assertFalse(
            any(e.get("tr_scope") == "overheard" for e in low["events"])
        )

    def test_channel_bot_reply_line_class_directed(self) -> None:
        now = time.time()
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=99,
                to_id=44,
                port="TEXT_MESSAGE",
                via_mqtt=0,
                from_lat=50.11,
                from_lon=8.68,
                to_lat=50.12,
                to_lon=8.67,
                directed=1,
            )
        )
        time.sleep(0.15)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=80
            )
        evs = [e for e in payload["events"] if e["from_id"] == 99 and e["port"] == "TEXT_MESSAGE"]
        self.assertTrue(evs)
        self.assertEqual(evs[0]["line_class"], "directed")
        self.assertEqual(evs[0]["dir"], "out")
        self.assertEqual(evs[0]["to_id"], 44)

    def test_bot_traceroute_survives_newer_overheard_flood(self) -> None:
        now = time.time()
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=8, short_name="DST", lat=50.14, lon=8.70, via_mqtt=0, last_heard=now, role=0
            )
        )
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=5, short_name="HOP", lat=50.13, lon=8.69, via_mqtt=0, last_heard=now, role=0
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now - 200, from_id=8, to_id=99, port="TRACEROUTE", via_mqtt=0, packet_id=9304
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now - 200,
                from_id=8,
                to_id=99,
                route_json="[5]",
                route_back_json="[]",
                snr_towards_json="[8,12]",
                packet_id=9304,
                request_id=9303,
            )
        )
        for i in range(200):
            fid = 3000 + i
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=fid,
                    short_name="X",
                    lat=50.12,
                    lon=8.68,
                    via_mqtt=1,
                    last_heard=now,
                    role=0,
                )
            )
            ts = now - i * 0.001
            self.store.enqueue_observation(
                ObservationRecord(
                    ts=ts,
                    from_id=fid,
                    to_id=fid + 1,
                    port="TRACEROUTE",
                    via_mqtt=1,
                    from_lat=50.12,
                    from_lon=8.68,
                )
            )
            self.store.enqueue_traceroute(
                TracerouteRecord(
                    ts=ts,
                    from_id=fid,
                    to_id=8,
                    route_json="[]",
                    route_back_json="[]",
                    packet_id=9400 + i,
                    request_id=0,
                )
            )
        time.sleep(0.4)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=3600, radius_km=30, include_mqtt=True, detail=80
            )
        bot = [e for e in payload["events"] if e.get("tr_scope") == "bot"]
        self.assertTrue(bot, "Bot !trace must not be displaced by newer overheard TR")
        self.assertTrue(
            any(8 in [h["id"] for h in (e.get("route") or [])] for e in bot)
            or any(e.get("from_id") == 8 for e in bot)
        )
        tr_idx = [i for i, e in enumerate(payload["events"]) if e["port"] == "TRACEROUTE"]
        oh_idx = [
            i
            for i, e in enumerate(payload["events"])
            if e.get("tr_scope") == "overheard"
        ]
        bot_idx = [
            i for i, e in enumerate(payload["events"]) if e.get("tr_scope") == "bot"
        ]
        if oh_idx and bot_idx:
            self.assertLess(max(oh_idx), min(bot_idx), "Bot TR must paint last (on top)")
        _ = tr_idx

    def test_hop_coordinates_rounded_to_5_decimals_for_logged_in_viewers(self) -> None:
        now = time.time()
        raw_lat, raw_lon = 50.123456789, 8.987654321
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=8,
                short_name="DST",
                lat=raw_lat,
                lon=raw_lon,
                via_mqtt=0,
                last_heard=now,
                role=0,
            )
        )
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=5, short_name="HOP", lat=50.13, lon=8.69, via_mqtt=0, last_heard=now, role=0
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now, from_id=8, to_id=99, port="TRACEROUTE", via_mqtt=0, packet_id=9306
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=8,
                to_id=99,
                route_json="[5]",
                route_back_json="[]",
                snr_towards_json="[8,12]",
                packet_id=9306,
                request_id=9305,
            )
        )
        time.sleep(0.15)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={99}
        ):
            payload = lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=80, precise=True
            )
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"][0]
        hop = next(h for h in tr["route"] if h["id"] == 8)
        self.assertEqual(hop["lat"], round(raw_lat, 5))
        self.assertEqual(hop["lon"], round(raw_lon, 5))

    def _chris_trace_ids(self) -> tuple[int, int, int, int]:
        return 0x066DB290, 0xA02A8BFB, 0x958DD8A6, 0x4E76D5EB

    def _seed_chris_nodes(self, now: float, extra: tuple[int, float, float] | None = None) -> None:
        _bot, bs1, mhr7, rhp4 = self._chris_trace_ids()
        for nid, lat, lon, name in (
            (bs1, 50.1163, 8.6800, "BS1"),
            (mhr7, 50.2000, 8.8000, "MHR7"),
            (rhp4, 50.2500, 8.9000, "RhP4"),
        ):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=name,
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        if extra:
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=extra[0],
                    short_name="ALT",
                    lat=extra[1],
                    lon=extra[2],
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )

    def _payload_at_bot(self, bot: int, **kwargs: object) -> dict:
        defaults = dict(window_s=120, radius_km=30, include_mqtt=False, detail=80)
        defaults.update(kwargs)
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": bot},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={bot}
        ):
            return lb.collect_lagebild_payload(**defaults)

    def test_chris_reply_payload_exact_three_chain_edges(self) -> None:
        """Request+Antwort wie Meshtastic: eine Kette Bot–BS1–MHR7–RhP4, keine Sternlinien."""
        now = time.time()
        bot, bs1, mhr7, rhp4 = self._chris_trace_ids()
        expected = {
            tuple(sorted((bot, bs1))),
            tuple(sorted((bs1, mhr7))),
            tuple(sorted((mhr7, rhp4))),
        }
        self._seed_chris_nodes(now)
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now - 1, from_id=bot, to_id=rhp4, port="TRACEROUTE", via_mqtt=0, packet_id=9310
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now - 1,
                from_id=bot,
                to_id=rhp4,
                route_json=f"[{bs1},{mhr7}]",
                route_back_json="[]",
                packet_id=9310,
                request_id=0,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now, from_id=rhp4, to_id=bot, port="TRACEROUTE", via_mqtt=0, packet_id=9311
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=rhp4,
                to_id=bot,
                route_json=f"[{bs1},{mhr7}]",
                route_back_json=f"[{mhr7},{bs1}]",
                snr_towards_json="[12,8,16]",
                snr_back_json="[16,8,12]",
                packet_id=9311,
                request_id=9310,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=bot,
                to_id=rhp4,
                port="TEXT_MESSAGE",
                via_mqtt=0,
                from_lat=50.11,
                from_lon=8.68,
                to_lat=50.25,
                to_lon=8.90,
                directed=1,
            )
        )
        # B1: wait for hop nodes + both TR rows (TX+reply), not sleep — CI race was
        # hop_vertices <2 when nodes/TR not flushed yet → len(tr)==0.
        for nid in (bs1, mhr7, rhp4):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=2)
        self._wait_rows(
            f"SELECT COUNT(*) FROM traceroute_paths WHERE from_id={int(rhp4)}",
            min_count=1,
        )
        payload = self._payload_at_bot(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        hop_ids = [h["id"] for h in tr[0]["route"]]
        self.assertEqual(hop_ids, [bot, bs1, mhr7, rhp4])
        self.assertEqual(tr[0].get("route_back") or [], [])
        self.assertEqual(set(undirected_hop_edges(hop_ids)), expected)
        self.assertEqual(len(undirected_hop_edges(hop_ids)), 3)
        self.assertNotIn(tuple(sorted((bot, mhr7))), set(undirected_hop_edges(hop_ids)))
        self.assertNotIn(tuple(sorted((bot, rhp4))), set(undirected_hop_edges(hop_ids)))
        self.assertNotIn(tuple(sorted((bs1, rhp4))), set(undirected_hop_edges(hop_ids)))
        directed_tr = [
            e
            for e in payload["events"]
            if e["port"] == "TRACEROUTE" and e.get("line_class") == "directed"
        ]
        self.assertFalse(directed_tr)
        dm = [
            e
            for e in payload["events"]
            if e["port"] == "TEXT_MESSAGE" and e.get("line_class") == "directed"
        ]
        self.assertTrue(dm)

    def test_payload_identical_return_no_duplicate_edges(self) -> None:
        now = time.time()
        bot, bs1, mhr7, rhp4 = self._chris_trace_ids()
        self._seed_chris_nodes(now)
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=rhp4,
                to_id=bot,
                route_json=f"[{bs1},{mhr7}]",
                route_back_json=f"[{mhr7},{bs1}]",
                snr_towards_json="[12,8,16]",
                snr_back_json="[16,8,12]",
                packet_id=9313,
                request_id=9312,
            )
        )
        for nid in (bs1, mhr7, rhp4):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        payload = self._payload_at_bot(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        hop_ids = [h["id"] for h in tr[0]["route"]]
        self.assertEqual(hop_ids, [bot, bs1, mhr7, rhp4])
        self.assertEqual(len(undirected_hop_edges(hop_ids)), 3)
        self.assertEqual(tr[0].get("route_back") or [], [])

    def test_payload_divergent_return_only_extra_edges(self) -> None:
        now = time.time()
        bot, bs1, mhr7, rhp4 = self._chris_trace_ids()
        alt = 0x11111111
        self._seed_chris_nodes(now, extra=(alt, 50.18, 8.72))
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=rhp4,
                to_id=bot,
                route_json=f"[{bs1},{mhr7}]",
                route_back_json=f"[{alt}]",
                snr_towards_json="[12,8,16]",
                snr_back_json="[16,12]",
                packet_id=9315,
                request_id=9314,
            )
        )
        for nid in (bs1, mhr7, rhp4, alt):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        payload = self._payload_at_bot(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        fwd_ids = [h["id"] for h in tr[0]["route"]]
        back_ids = [h["id"] for h in tr[0]["route_back"]]
        self.assertEqual(fwd_ids, [bot, bs1, mhr7, rhp4])
        self.assertEqual(back_ids, [rhp4, alt, bot])
        extra = extra_return_edges(fwd_ids, back_ids)
        self.assertEqual(
            set(extra),
            {tuple(sorted((rhp4, alt))), tuple(sorted((alt, bot)))},
        )
        self.assertEqual(len(undirected_hop_edges(fwd_ids)), 3)

    def _seed_vm01_chris_trace(
        self, *, last_hop_mqtt: int = 0, snr_t: str, snr_b: str
    ) -> tuple[int, int, int, int, int, int, int, int]:
        now = time.time()
        bot = 0x066DB290
        vm = 0xC24C2BA4
        fsh1 = int("e1dc4ec9", 16)
        ot06 = int("a24adbbe", 16)
        mn01 = int("ede55588", 16)
        vm02 = int("33c55370", 16)
        mhr7 = int("958dd8a6", 16)
        n3060 = int("6c696c79", 16)
        nodes = (
            (bot, 50.11, 8.68, "MHB"),
            (fsh1, 50.20, 8.70, "fsh1"),
            (ot06, 50.35, 8.72, "Ot06"),
            (mn01, 50.55, 8.75, "MN01"),
            (vm, 50.70, 8.78, "VM01"),
            (vm02, 50.60, 8.90, "VM02"),
            (mhr7, 50.25, 8.95, "MHR7"),
            (n3060, 50.18, 8.80, "3060"),
        )
        for nid, lat, lon, name in nodes:
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=name,
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now - 1,
                from_id=bot,
                to_id=vm,
                port="TRACEROUTE",
                via_mqtt=0,
                last_hop_mqtt=0,
                packet_id=9001,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now - 1,
                from_id=bot,
                to_id=vm,
                route_json="[]",
                route_back_json="[]",
                packet_id=9001,
                request_id=0,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=vm,
                to_id=bot,
                port="TRACEROUTE",
                via_mqtt=1,
                last_hop_mqtt=last_hop_mqtt,
                packet_id=9002,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=vm,
                to_id=bot,
                route_json=f"[{fsh1},{ot06},{mn01}]",
                route_back_json=f"[{vm02},{mhr7},{n3060}]",
                snr_towards_json=snr_t,
                snr_back_json=snr_b,
                packet_id=9002,
                request_id=9001,
            )
        )
        for nid, *_rest in nodes:
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=2)
        self._wait_rows(
            f"SELECT COUNT(*) FROM traceroute_paths WHERE from_id={int(vm)}",
            min_count=1,
        )
        return bot, vm, fsh1, ot06, mn01, vm02, mhr7, n3060

    def test_vm01_mixed_snr_checkbox_on_shows_chain(self) -> None:
        """Chris VM01 + Checkbox an: Kette mit magenta/grün trotz MQTT-Bot-Rändern."""
        bot, vm, fsh1, ot06, mn01, vm02, mhr7, n3060 = self._seed_vm01_chris_trace(
            last_hop_mqtt=1,
            snr_t="[0,-32,0,40]",
            snr_b="[48,-48,32,0]",
        )
        payload = self._payload_at_bot(bot, include_mqtt=True, radius_km=100)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        self.assertEqual(
            [h["id"] for h in tr[0]["route"]], [bot, fsh1, ot06, mn01, vm]
        )
        self.assertEqual(
            [h["id"] for h in tr[0]["route_back"]], [vm, vm02, mhr7, n3060, bot]
        )
        vias = [h.get("edge_via") for h in tr[0]["route"][1:]]
        self.assertEqual(vias, ["mqtt", "rf", "mqtt", "rf"])
        back_vias = [h.get("edge_via") for h in tr[0]["route_back"][1:]]
        self.assertEqual(back_vias, ["rf", "rf", "rf", "mqtt"])

    def test_vm01_mixed_snr_checkbox_off_shows_rf_parts_only(self) -> None:
        """Checkbox aus: MQTT-Abschnitte fehlen, die Funk-Teilstrecken bleiben stehen."""
        bot, vm, fsh1, ot06, mn01, vm02, mhr7, n3060 = self._seed_vm01_chris_trace(
            last_hop_mqtt=0,
            snr_t="[0,-32,0,40]",
            snr_b="[48,-48,32,0]",
        )
        payload = self._payload_at_bot(bot, include_mqtt=False, radius_km=100)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        edges = [(s["dir"], s["a"]["id"], s["b"]["id"], s["via"]) for s in tr[0]["segments"]]
        self.assertEqual(
            edges,
            [
                ("fwd", fsh1, ot06, "rf"),
                ("fwd", mn01, vm, "rf"),
                ("back", vm, vm02, "rf"),
                ("back", vm02, mhr7, "rf"),
                ("back", mhr7, n3060, "rf"),
            ],
        )
        self.assertTrue(tr[0]["tr_mqtt"], "die Traceroute lief über MQTT")
        self.assertFalse(tr[0]["tr_mqtt_shown"], "gezeichnet wird davon nichts")
        # Mit Checkbox kommen die MQTT-Abschnitte dazu
        payload_on = self._payload_at_bot(bot, include_mqtt=True, radius_km=100)
        tr_on = [e for e in payload_on["events"] if e["port"] == "TRACEROUTE"]
        vias_on = [s["via"] for s in tr_on[0]["segments"]]
        self.assertEqual(vias_on.count("mqtt"), 3)
        self.assertTrue(tr_on[0]["tr_mqtt_shown"])

    def test_vm01_rf_bot_edges_visible_mqtt_checkbox_off(self) -> None:
        """Checkbox aus + RF Bot-Ränder: Funk-Kette, nur der MQTT-Abschnitt in der Mitte fehlt."""
        bot, vm, fsh1, ot06, mn01, vm02, mhr7, n3060 = self._seed_vm01_chris_trace(
            last_hop_mqtt=0,
            snr_t="[40,-32,0,40]",
            snr_b="[48,-48,32,12]",
        )
        payload = self._payload_at_bot(bot, include_mqtt=False, radius_km=100)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        self.assertEqual(
            [h["id"] for h in tr[0]["route"]], [bot, fsh1, ot06, mn01, vm]
        )
        self.assertEqual(
            [h["id"] for h in tr[0]["route_back"]], [vm, vm02, mhr7, n3060, bot]
        )
        vias = [h.get("edge_via") for h in tr[0]["route"][1:]]
        # ot06 → mn01 lief über MQTT: ohne Checkbox keine Kante dorthin (Lücke in der Kette)
        self.assertEqual(vias, ["rf", "rf", None, "rf"])
        fwd = [(s["a"]["id"], s["b"]["id"]) for s in tr[0]["segments"] if s["dir"] == "fwd"]
        self.assertEqual(fwd, [(bot, fsh1), (fsh1, ot06), (mn01, vm)])

    def test_bot_tx_request_alone_draws_no_line_or_dest_marker(self) -> None:
        """Unanswered !trace TX must not paint Bot→Ziel chord or invent dest marker."""
        now = time.time()
        bot, dest = 99, 8
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=dest,
                short_name="DST",
                lat=50.14,
                lon=8.70,
                via_mqtt=0,
                last_heard=now - 3600,
                role=0,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=bot,
                to_id=dest,
                port="TRACEROUTE",
                via_mqtt=0,
                last_hop_mqtt=0,
                packet_id=9201,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=bot,
                to_id=dest,
                route_json="[]",
                route_back_json="[]",
                packet_id=9201,
                request_id=0,
            )
        )
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        payload = self._payload_at_bot(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(tr, [])
        # Dest must not appear solely because of TX request (no RF in window).
        self.assertNotIn(dest, {n["id"] for n in payload["nodes"]})

    def test_bot_tx_with_filled_route_no_reply_draws_no_line(self) -> None:
        """W2: Bot-Request mit gefüllter route ohne Antwort → keine Linie."""
        now = time.time()
        bot, hop, dest = 99, 5, 8
        for nid, lat, lon in ((hop, 50.13, 8.69), (dest, 50.14, 8.70)):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=f"N{nid}",
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now, from_id=bot, to_id=dest, port="TRACEROUTE", via_mqtt=0, packet_id=9230
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=bot,
                to_id=dest,
                route_json=f"[{hop}]",
                route_back_json="[]",
                snr_towards_json="[12,8]",
                packet_id=9230,
                request_id=0,
            )
        )
        for nid in (hop, dest):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        for include in (False, True):
            payload = self._payload_at_bot(bot, include_mqtt=include)
            self.assertEqual(
                [e for e in payload["events"] if e["port"] == "TRACEROUTE"],
                [],
                f"include_mqtt={include}",
            )

    def test_bot_request_then_reply_shows_hop_chain(self) -> None:
        now = time.time()
        bot, hop, dest = 99, 5, 8
        for nid, lat, lon, name in (
            (hop, 50.13, 8.69, "HOP"),
            (dest, 50.14, 8.70, "DST"),
        ):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=name,
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now - 2,
                from_id=bot,
                to_id=dest,
                port="TRACEROUTE",
                via_mqtt=0,
                packet_id=9210,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now - 2,
                from_id=bot,
                to_id=dest,
                route_json="[]",
                route_back_json="[]",
                packet_id=9210,
                request_id=0,
            )
        )
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        mid = self._payload_at_bot(bot)
        self.assertEqual([e for e in mid["events"] if e["port"] == "TRACEROUTE"], [])
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=dest,
                to_id=bot,
                port="TRACEROUTE",
                via_mqtt=0,
                last_hop_mqtt=0,
                packet_id=9211,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=dest,
                to_id=bot,
                route_json=f"[{hop}]",
                route_back_json=f"[{hop}]",
                snr_towards_json="[8,12]",
                snr_back_json="[12,8]",
                packet_id=9211,
                request_id=9210,
            )
        )
        for nid in (hop, dest):
            self._wait_node(nid)
        self._wait_rows(
            f"SELECT COUNT(*) FROM traceroute_paths WHERE from_id={int(dest)}",
            min_count=1,
        )
        payload = self._payload_at_bot(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        ids = [h["id"] for h in tr[0]["route"]]
        self.assertEqual(ids, [bot, hop, dest])
        self.assertEqual(tr[0].get("route_back") or [], [])
        self.assertIn(dest, {n["id"] for n in payload["nodes"]})
        self.assertIn(hop, {n["id"] for n in payload["nodes"]})

    def test_bot_tx_timeout_still_no_line(self) -> None:
        """Unanswered TX still in the Lagebild window must never become a chord."""
        now = time.time()
        bot, dest = 99, 8
        # Dest known historically, but not heard in the Lagebild window.
        self.store.enqueue_upsert_node(
            NodeRecord(
                node_id=dest,
                short_name="DST",
                lat=50.14,
                lon=8.70,
                via_mqtt=0,
                last_heard=now - 3600,
                role=0,
            )
        )
        # Fresh TX observation (in window) without hop payload — "timeout" = no reply yet.
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now - 30,
                from_id=bot,
                to_id=dest,
                port="TRACEROUTE",
                via_mqtt=0,
                packet_id=9220,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now - 30,
                from_id=bot,
                to_id=dest,
                route_json="[]",
                route_back_json="[]",
                packet_id=9220,
                request_id=0,
            )
        )
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        payload = self._payload_at_bot(bot, window_s=600)
        self.assertEqual([e for e in payload["events"] if e["port"] == "TRACEROUTE"], [])
        # TX alone must not invent a gehört-marker for the destination.
        self.assertNotIn(dest, {n["id"] for n in payload["nodes"]})

    def test_bot_request_reply_dedup_one_event(self) -> None:
        now = time.time()
        bot, hop, dest = 99, 5, 8
        for nid, lat, lon in ((hop, 50.13, 8.69), (dest, 50.14, 8.70)):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=f"N{nid}",
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now - 1, from_id=bot, to_id=dest, port="TRACEROUTE", via_mqtt=0, packet_id=9240
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now - 1,
                from_id=bot,
                to_id=dest,
                route_json="[]",
                route_back_json="[]",
                packet_id=9240,
                request_id=0,
            )
        )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now, from_id=dest, to_id=bot, port="TRACEROUTE", via_mqtt=0, packet_id=9241
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=dest,
                to_id=bot,
                route_json=f"[{hop}]",
                route_back_json=f"[{hop}]",
                snr_towards_json="[8,12]",
                snr_back_json="[12,8]",
                packet_id=9241,
                request_id=9240,
            )
        )
        for nid in (hop, dest):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=2)
        self._wait_rows(
            f"SELECT COUNT(*) FROM traceroute_paths WHERE from_id={int(dest)}",
            min_count=1,
        )
        payload = self._payload_at_bot(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        # Identical Hin/Zurück → one polyline, empty route_back.
        self.assertEqual([h["id"] for h in tr[0]["route"]], [bot, hop, dest])
        self.assertEqual(tr[0].get("route_back") or [], [])

    def test_traceroute_last_hop_mqtt_hides_only_that_edge(self) -> None:
        now = time.time()
        bot, peer, hop = 99, 8, 5
        for nid, lat, lon in ((peer, 50.14, 8.70), (hop, 50.13, 8.69)):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid,
                    short_name=f"N{nid}",
                    lat=lat,
                    lon=lon,
                    via_mqtt=0,
                    last_heard=now,
                    role=0,
                )
            )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now,
                from_id=peer,
                to_id=bot,
                port="TRACEROUTE",
                via_mqtt=1,
                last_hop_mqtt=1,
                packet_id=9100,
            )
        )
        self.store.enqueue_traceroute(
            TracerouteRecord(
                ts=now,
                from_id=peer,
                to_id=bot,
                route_json=f"[{hop}]",
                route_back_json=f"[{hop}]",
                snr_towards_json="[8,12]",
                snr_back_json="[12,8]",
                packet_id=9100,
                request_id=9099,
            )
        )
        for nid in (peer, hop):
            self._wait_node(nid)
        self._wait_rows("SELECT COUNT(*) FROM traceroute_paths", min_count=1)
        # Checkbox aus: Der Hinweg lief laut SNR über Funk und bleibt sichtbar. Die Antwort
        # kam über MQTT beim Bot an — dieser letzte Abschnitt wird nicht gezeichnet.
        payload_off = self._payload_at_bot(bot, include_mqtt=False)
        tr_off = [e for e in payload_off["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr_off), 1)
        self.assertEqual(
            [(s["dir"], s["a"]["id"], s["b"]["id"], s["via"]) for s in tr_off[0]["segments"]],
            [("fwd", bot, hop, "rf"), ("fwd", hop, peer, "rf")],
        )
        self.assertTrue(tr_off[0]["tr_mqtt"])
        # Checkbox an: gleiche Strecke; der MQTT-Rückweg liegt auf einer Hinweg-Kante
        # und wird deshalb nicht doppelt gezeichnet.
        payload_on = self._payload_at_bot(bot, include_mqtt=True)
        tr_on = [e for e in payload_on["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr_on), 1)
        self.assertEqual([h["id"] for h in tr_on[0]["route"]], [bot, hop, peer])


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


class LagebildPayloadV6Tests(unittest.TestCase):
    """rf/mqtt-Flags, Rand-Radar-Liste, ACK-Status, Radius-Clamp (Rework-Delta)."""

    def setUp(self) -> None:
        ms_ingest.reset_ingest_state_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._td.name, "mesh_store.db")
        self.store = MeshStore(
            MeshStoreConfig(enabled=True, db_path=self.path, flush_interval_s=0.05)
        )
        self.assertTrue(self.store.start())
        ms_ingest.bind_store(self.store)
        now = time.time()
        self.now = now
        # Dual-Node: erst MQTT, dann Funk gehört → beide Fenster-Flags
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=11, short_name="DUAL", lat=50.12, lon=8.68,
                       via_mqtt=1, last_heard=now - 10, role=0)
        )
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=11, short_name="DUAL", lat=50.12, lon=8.68,
                       via_mqtt=0, last_heard=now, role=0)
        )
        # Ohne Position gehört: einmal Funk, einmal nur MQTT
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=12, short_name="NOPO", long_name="Ohne Position",
                       hops_away=3, via_mqtt=0, last_heard=now, role=0)
        )
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=13, short_name="NOPM", via_mqtt=1, last_heard=now, role=0)
        )
        # Eigener TX (Bot 99 → 11) mit packet_id + ACK-Ergebnis
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now, from_id=99, to_id=11, port="TEXT_MESSAGE", via_mqtt=0,
                packet_id=31337, from_lat=50.11, from_lon=8.68,
                to_lat=50.12, to_lon=8.68, directed=1,
            )
        )
        from modules.mesh_store import AckRecord

        self.store.enqueue_ack(AckRecord(packet_id=31337, state="delivered", ts=now))
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                row = conn.execute(
                    "SELECT ack_state FROM packet_observations WHERE packet_id=31337"
                ).fetchone()
            finally:
                conn.close()
            if row is not None and row["ack_state"] == "delivered":
                break
            time.sleep(0.05)

    def tearDown(self) -> None:
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()

    def _payload(self, **kwargs: object) -> dict:
        with mock.patch.object(
            lb,
            "resolve_bot_center",
            return_value={"lat": 50.11, "lon": 8.68, "node_id": 99},
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store):
            return lb.collect_lagebild_payload(**kwargs)

    def test_dual_node_rf_mqtt_flags(self) -> None:
        payload = self._payload(window_s=300, radius_km=30, include_mqtt=True)
        dual = next(n for n in payload["nodes"] if n["id"] == 11)
        self.assertTrue(dual["rf"])
        self.assertTrue(dual["mqtt"])
        self.assertEqual(dual["via_mqtt"], 0)  # Funk im Fenster → grün

    def test_unpositioned_nodes_listed_and_mqtt_filtered(self) -> None:
        payload = self._payload(window_s=300, radius_km=30, include_mqtt=False)
        unpos = {n["id"]: n for n in payload["nodes_unpositioned"]}
        self.assertIn(12, unpos)
        self.assertNotIn(13, unpos)  # nur-MQTT ohne Funk — bei MQTT aus versteckt
        self.assertEqual(unpos[12]["short_name"], "NOPO")
        # Tabellenfelder: Langname und Hops
        self.assertEqual(unpos[12]["long_name"], "Ohne Position")
        self.assertEqual(unpos[12]["hops_away"], 3)
        self.assertEqual(payload["stats"]["nodes_unpositioned"], len(unpos))
        with_mqtt = self._payload(window_s=300, radius_km=30, include_mqtt=True)
        ids = {n["id"] for n in with_mqtt["nodes_unpositioned"]}
        self.assertIn(13, ids)

    def test_ack_state_on_directed_event(self) -> None:
        payload = self._payload(window_s=300, radius_km=30, include_mqtt=True)
        ev = next(
            e for e in payload["events"]
            if e.get("port") == "TEXT_MESSAGE" and e.get("from_id") == 99
        )
        self.assertEqual(ev["ack_state"], "delivered")
        self.assertTrue(ev["directed"])

    def test_radius_clamp_extends_to_hessen(self) -> None:
        self.assertEqual(lb._clamp_radius_km(180), 180)
        self.assertEqual(lb._clamp_radius_km(500), 180)
        self.assertEqual(lb._clamp_radius_km(10), 30)


class LagebildViewCenterTests(unittest.TestCase):
    """Ansicht auf die Region zentriert, Bot an echter Position; Router dauerhaft."""

    BOT = {"lat": 50.11, "lon": 8.68, "node_id": 99}

    def setUp(self) -> None:
        ms_ingest.reset_ingest_state_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._td.name, "mesh_store.db")
        self.store = MeshStore(
            MeshStoreConfig(enabled=True, db_path=self.path, flush_interval_s=0.05)
        )
        self.assertTrue(self.store.start())
        ms_ingest.bind_store(self.store)
        now = time.time()
        old = now - 10 * 86400
        # Kassel (Nordhessen): ~140 km vom Bot, ~85 km von der Hessen-Mitte
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=21, short_name="KS", lat=51.31, lon=9.50,
                       via_mqtt=0, last_heard=now, role=0)
        )
        # Router, seit 10 Tagen nicht gehört → bleibt sichtbar
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=22, short_name="RTR", lat=50.55, lon=9.05,
                       via_mqtt=0, last_heard=old, role=2)
        )
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=23, short_name="LATE", lat=50.60, lon=9.10,
                       via_mqtt=0, last_heard=old, role=11)
        )
        # Normale Node, seit 10 Tagen nicht gehört → fällt raus
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=24, short_name="ALT", lat=50.58, lon=9.02,
                       via_mqtt=0, last_heard=old, role=0)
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

    def tearDown(self) -> None:
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()

    def _payload(self, **kwargs: object) -> dict:
        settings = SimpleNamespace(
            lagebild_view_center="region", lagebild_view_lat=50.6, lagebild_view_lon=9.0
        )
        import modules.settings as st

        with mock.patch.object(
            lb, "resolve_bot_center", return_value=dict(self.BOT)
        ), mock.patch.object(
            lb, "_active_mesh_store", return_value=self.store
        ), mock.patch.object(
            st, "lagebild_view_center", settings.lagebild_view_center
        ), mock.patch.object(
            st, "lagebild_view_lat", settings.lagebild_view_lat, create=True
        ), mock.patch.object(
            st, "lagebild_view_lon", settings.lagebild_view_lon, create=True
        ):
            return lb.collect_lagebild_payload(**kwargs)

    def test_region_center_differs_from_bot(self) -> None:
        payload = self._payload(window_s=300, radius_km=135, center_mode="region")
        self.assertEqual(payload["center_mode"], "region")
        self.assertAlmostEqual(payload["center"]["lat"], 50.6)
        self.assertAlmostEqual(payload["center"]["lon"], 9.0)
        # Bot bleibt an seiner echten Position und ist über node_id erkennbar
        self.assertAlmostEqual(payload["bot"]["lat"], 50.11)
        self.assertAlmostEqual(payload["bot"]["lon"], 8.68)
        self.assertEqual(payload["bot"]["node_id"], 99)
        self.assertEqual(payload["center"]["node_id"], 99)

    def test_region_view_shows_north_hessen_at_135km(self) -> None:
        region = self._payload(window_s=300, radius_km=135, center_mode="region")
        by_id = {n["id"]: n for n in region["nodes"]}
        self.assertIn(21, by_id)
        # Entfernung im Tooltip bezieht sich auf den Bot, nicht auf die Bildmitte
        self.assertGreater(by_id[21]["dist_km"], 130)
        # Um den Bot zentriert reicht derselbe Radius nicht bis Kassel
        bot = self._payload(window_s=300, radius_km=135, center_mode="bot")
        self.assertEqual(bot["center_mode"], "bot")
        self.assertNotIn(21, {n["id"] for n in bot["nodes"]})

    def test_routers_persist_beyond_window(self) -> None:
        payload = self._payload(window_s=300, radius_km=135, center_mode="region")
        by_id = {n["id"]: n for n in payload["nodes"]}
        self.assertIn(22, by_id)
        self.assertIn(23, by_id)
        self.assertNotIn(24, by_id)  # normale Node altert aus
        self.assertTrue(by_id[22]["is_router"])
        self.assertFalse(by_id[22]["in_window"])
        self.assertEqual(by_id[23]["role"], 11)  # ROUTER_LATE → eigene Farbe
        self.assertTrue(by_id[21]["in_window"])

    def test_tile_anchor_accepts_region_tiles_far_from_bot(self) -> None:
        import math

        from modules.lagebild_tiles import tile_in_bot_region

        def tile(lat: float, lon: float, z: int) -> tuple[int, int]:
            n = 1 << z
            x = int((lon + 180.0) / 360.0 * n)
            y = int(
                (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
            )
            return x, y

        far_bot = {"lat": 47.5, "lon": 7.6, "node_id": 99}  # weit südlich von Hessen
        x, y = tile(51.31, 9.50, 9)
        self.assertFalse(
            tile_in_bot_region(9, x, y, lat=far_bot["lat"], lon=far_bot["lon"], radius_km=180.0)
        )
        with mock.patch.object(lb, "resolve_bot_center", return_value=dict(far_bot)):
            anchor = lb.tile_anchor(9, x, y)
        self.assertAlmostEqual(anchor["lat"], 50.53, places=2)
        self.assertTrue(
            tile_in_bot_region(9, x, y, lat=anchor["lat"], lon=anchor["lon"], radius_km=180.0)
        )


if __name__ == "__main__":
    unittest.main()
