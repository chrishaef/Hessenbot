# Unit tests for !trace formatting (no radio).
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

parent_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, parent_path)


class TestTraceFormat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # settings.py may create an empty config.ini on first import; seed from template.
        cfg = os.path.join(parent_path, "config.ini")
        tpl = os.path.join(parent_path, "config.template")
        cls._had_cfg = None
        if os.path.isfile(cfg):
            with open(cfg, "rb") as f:
                cls._had_cfg = f.read()
        if os.path.isfile(tpl):
            with open(tpl, "rb") as src, open(cfg, "wb") as dst:
                dst.write(src.read())
        # Import after config exists so modules.system side effects succeed.
        import modules.trace as trace  # noqa: F401

        cls.trace = trace

    @classmethod
    def tearDownClass(cls):
        cfg = os.path.join(parent_path, "config.ini")
        if cls._had_cfg is None:
            try:
                os.remove(cfg)
            except OSError:
                pass
        else:
            with open(cfg, "wb") as f:
                f.write(cls._had_cfg)

    def setUp(self):
        self._label = patch.object(
            self.trace,
            "_node_label",
            side_effect=lambda n, _i: f"N{int(n):08x}" if n is not None else "N?",
        )
        self._local = patch.object(self.trace, "_local_node_num", return_value=0x100)
        self._hops = patch.object(self.trace, "record_mesh_hops_from_trace")
        self._label.start()
        self._local.start()
        self._hops.start()
        self.addCleanup(self._label.stop)
        self.addCleanup(self._local.stop)
        self.addCleanup(self._hops.stop)

    def test_format_valid_route_discovery_payload(self):
        from meshtastic import mesh_pb2

        rd = mesh_pb2.RouteDiscovery()
        rd.route.extend([0x22222222])
        rd.snr_towards.extend([8, 12])  # hop + final
        payload = rd.SerializeToString()
        packet = {
            "from": 0x22222222,
            "to": 0x100,
            "hopStart": 3,
            "decoded": {"portnum": "TRACEROUTE_APP", "payload": payload},
        }
        text = self.trace.format_traceroute_packet(packet, node_int=1, dest_id=0x22222222)
        self.assertIn("Trace →", text)
        self.assertIn("Hin:", text)
        self.assertNotIn("fehlgeschlagen", text)
        self.assertNotIn("unlesbar", text)

    def test_format_prefers_predecoded_traceroute_dict(self):
        packet = {
            "from": 0xABCDEF01,
            "to": 0x100,
            "hopStart": 2,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                # Corrupt payload must be ignored when traceroute dict is present.
                "payload": b"\xff\xff\xff\xff",
                "traceroute": {
                    "route": [],
                    "snrTowards": [16],
                    "raw": object(),
                },
            },
        }
        text = self.trace.format_traceroute_packet(packet, node_int=1, dest_id=0xABCDEF01)
        self.assertIn("Direktverbindung", text)

    def test_routing_app_max_retransmit_not_parsed_as_route_discovery(self):
        from meshtastic import mesh_pb2

        routing = mesh_pb2.Routing()
        routing.error_reason = mesh_pb2.Routing.Error.MAX_RETRANSMIT
        # Nested route_request is what historically DecodeError'd as RouteDiscovery.
        routing.route_request.route.extend([0x11111111])

        packet = {
            "from": 0x1,
            "to": 0x100,
            "decoded": {
                "portnum": "ROUTING_APP",
                "payload": routing.SerializeToString(),
                "routing": {"errorReason": "MAX_RETRANSMIT"},
            },
        }
        text = self.trace.format_traceroute_packet(packet, node_int=1, dest_id=0xABCDEF01)
        self.assertIn("Routing-Fehler", text)
        self.assertIn("MAX_RETRANSMIT", text)
        self.assertNotIn("Error parsing message", text)
        self.assertNotIn("Wire format", text)

    def test_corrupt_payload_returns_german_unreadable_message(self):
        packet = {
            "from": 0x1,
            "to": 0x100,
            "decoded": {
                "portnum": "TRACEROUTE_APP",
                "payload": b"\xff\xff\xff\xff",
            },
        }
        text = self.trace.format_traceroute_packet(packet, node_int=1, dest_id=0xABCDEF01)
        self.assertIn("Antwort unlesbar", text)
        self.assertNotIn("Error parsing message", text)

    def test_routing_route_request_bytes_alone_would_decodeerror(self):
        """Document root cause: Routing.route_request ≠ RouteDiscovery wire layout."""
        from meshtastic import mesh_pb2
        from google.protobuf.message import DecodeError

        routing = mesh_pb2.Routing()
        routing.route_request.route.extend([0x11111111])
        payload = routing.SerializeToString()
        with self.assertRaises(DecodeError) as ctx:
            mesh_pb2.RouteDiscovery().ParseFromString(payload)
        self.assertIn("RouteDiscovery", str(ctx.exception))


class TestTraceQueueAndTimeout(unittest.TestCase):
    """Hard timeout, honest queue ack, stuck-queue recovery (#134 Phase A)."""

    @classmethod
    def setUpClass(cls):
        import modules.trace as trace

        cls.trace = trace

    def setUp(self):
        # Let a previous test's dispatcher finish before bumping _JOB_EPOCH.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st = self.trace.get_trace_runtime_stats()
            if not st["running"] and int(st["queue_depth"] or 0) == 0:
                break
            time.sleep(0.02)
        self.trace._reset_trace_runtime_for_tests()
        self._dms: list = []
        self._label = patch.object(
            self.trace,
            "_node_label",
            side_effect=lambda n, _i: f"N{int(n):08x}",
        )
        self._throttle = patch.object(self.trace, "api_throttle", return_value=False)
        self._send = patch.object(
            self.trace,
            "send_message",
            side_effect=lambda *a, **k: self._dms.append((a, k)),
        )
        self._cooldown = patch.object(self.trace, "_wait_interface_cooldown")
        self._mark = patch.object(self.trace, "_mark_interface_trace_started")
        self._gap = patch.object(self.trace, "_TRACE_RESULT_MIN_GAP_S", 0.0)
        # Fast radio drain between tests; production uses ~40s.
        self._drain = patch.object(self.trace, "_TRACE_RADIO_DRAIN_S", 0.05)
        # Skip short result-gap sleeps; keep long sleeps (hang simulations) real.
        # Patching time.sleep affects the shared time module — be selective.
        _real_sleep = time.sleep

        def _selective_sleep(seconds=0):
            try:
                sec = float(seconds or 0)
            except (TypeError, ValueError):
                sec = 0.0
            # Skip ~3s result-gap; keep hang_forever(30) real for timeout tests.
            if sec >= 10.0:
                _real_sleep(sec)
            return None

        self._sleep = patch("modules.trace.time.sleep", side_effect=_selective_sleep)
        # Avoid starting the background watchdog during unit tests.
        self._watchdog = patch.object(self.trace, "_ensure_trace_watchdog")
        self._label.start()
        self._throttle.start()
        self._send.start()
        self._cooldown.start()
        self._mark.start()
        self._gap.start()
        self._drain.start()
        self._sleep.start()
        self._watchdog.start()
        self.addCleanup(self._label.stop)
        self.addCleanup(self._throttle.stop)
        self.addCleanup(self._send.stop)
        self.addCleanup(self._cooldown.stop)
        self.addCleanup(self._mark.stop)
        self.addCleanup(self._gap.stop)
        self.addCleanup(self._drain.stop)
        self.addCleanup(self._sleep.stop)
        self.addCleanup(self._watchdog.stop)
        self.addCleanup(self.trace._reset_trace_runtime_for_tests)

    def _wait_for(self, pred, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def test_idle_ack_is_gestartet_not_warteschlange(self):
        with patch.object(
            self.trace,
            "run_traceroute",
            return_value="🔍 Trace → N00000002\nDirektverbindung (0 Hops)",
        ):
            ack = self.trace.start_traceroute_to_requester(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.assertIn("gestartet", ack)
            self.assertIn("~45s", ack)
            self.assertNotIn("Warteschlange", ack)
            self.assertTrue(
                self._wait_for(
                    lambda: any("Direktverbindung" in str(x) for x in self._dms)
                ),
                f"DMs={self._dms!r}",
            )

    def test_busy_ack_uses_warteschlange_wording(self):
        release = threading.Event()

        def blocking_trace(*_a, **_k):
            release.wait(timeout=2.0)
            return "🔍 Trace → N00000002\nDirektverbindung (0 Hops)"

        with patch.object(self.trace, "run_traceroute", side_effect=blocking_trace):
            ack1 = self.trace.start_traceroute_to_requester(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.assertTrue(
                self._wait_for(lambda: self.trace.get_trace_runtime_stats()["running"])
            )
            ack2 = self.trace.start_traceroute_to_requester(
                dest_id=0x3, requester_id=0xB, node_int=1, channel=0
            )
            self.assertIn("gestartet", ack1)
            self.assertIn("Warteschlange", ack2)
            self.assertIn("~60s", ack2)
            release.set()
            self.assertTrue(
                self._wait_for(
                    lambda: (
                        not self.trace.get_trace_runtime_stats()["running"]
                        and self.trace.get_trace_runtime_stats()["queue_depth"] == 0
                        and self.trace.get_trace_runtime_stats()["pending_requesters"]
                        == 0
                    )
                ),
                f"stats={self.trace.get_trace_runtime_stats()!r}",
            )

    def test_hard_timeout_sends_error_dm(self):
        started = threading.Event()
        # Hang without holding the test for 30s: unblock path ends the worker.
        stop = threading.Event()

        def hang_forever(*_a, **_k):
            started.set()
            while not stop.wait(0.05):
                pass
            return "should-not-appear"

        def unblock(_node_int):
            stop.set()

        with patch.object(self.trace, "_TRACE_HARD_TIMEOUT_S", 0.15), patch.object(
            self.trace, "run_traceroute", side_effect=hang_forever
        ), patch.object(
            self.trace, "_try_unblock_wait_for_traceroute", side_effect=unblock
        ):
            ack = self.trace.start_traceroute_to_requester(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.assertIn("gestartet", ack)
            self.assertTrue(self._wait_for(started.is_set, timeout=2.0))
            self.assertTrue(
                self._wait_for(
                    lambda: any("Zeitüberschreitung" in str(x) for x in self._dms),
                    timeout=3.0,
                ),
                f"DMs={self._dms!r}",
            )
            stats = self.trace.get_trace_runtime_stats()
            self.assertGreaterEqual(int(stats["timeouts"] or 0), 1)
            self.assertTrue(
                self._wait_for(
                    lambda: not self.trace.get_trace_runtime_stats()["running"]
                )
            )

    def test_timeout_45s_and_cooldown_60s_covers_wait(self):
        """Cooldown outlasts the wait so a second send cannot start before timeout."""
        self.assertEqual(self.trace._TRACE_HARD_TIMEOUT_S, 45.0)
        self.assertEqual(self.trace._TRACE_INTERFACE_COOLDOWN_S, 60.0)
        self.assertGreater(
            self.trace._TRACE_INTERFACE_COOLDOWN_S,
            self.trace._TRACE_HARD_TIMEOUT_S,
        )
        self.assertGreaterEqual(
            self.trace._TRACE_INTERFACE_COOLDOWN_S, 30.0
        )  # ≥ firmware cooldownMs

    def test_cooldown_wait_enforces_gap_between_sends(self):
        """Measured pause between two marks ≥ cooldown (uses short patched value)."""
        with patch.object(self.trace, "_TRACE_INTERFACE_COOLDOWN_S", 0.2):
            # Real mark/sleep/cooldown for this measurement (setUp mocks them).
            self._cooldown.stop()
            self._sleep.stop()
            self._mark.stop()
            try:
                self.trace._mark_interface_trace_started(1)
                t0 = time.monotonic()
                self.trace._wait_interface_cooldown(1)
                elapsed = time.monotonic() - t0
                self.assertGreaterEqual(elapsed, 0.15)
            finally:
                self._mark.start()
                self._sleep.start()
                self._cooldown.start()

    def test_per_user_single_queue_slot_rejects_second(self):
        release = threading.Event()

        def blocking_trace(*_a, **_k):
            release.wait(timeout=2.0)
            return "🔍 Trace → N00000002\nDirektverbindung (0 Hops)"

        with patch.object(self.trace, "run_traceroute", side_effect=blocking_trace):
            ack1 = self.trace.start_traceroute_to_requester(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.assertTrue(
                self._wait_for(lambda: self.trace.get_trace_runtime_stats()["running"])
            )
            ack2 = self.trace.start_traceroute_to_requester(
                dest_id=0x9, requester_id=0xA, node_int=1, channel=0
            )
            self.assertIn("gestartet", ack1)
            self.assertIn("läuft noch", ack2)
            self.assertNotIn("Warteschlange", ack2)
            # Other user can still queue.
            ack3 = self.trace.start_traceroute_to_requester(
                dest_id=0x3, requester_id=0xB, node_int=1, channel=0
            )
            self.assertIn("Warteschlange", ack3)
            self.assertNotIn("läuft noch", ack3)
            # That queued request is not running — say queue, not "läuft".
            ack4 = self.trace.start_traceroute_to_requester(
                dest_id=0x4, requester_id=0xB, node_int=1, channel=0
            )
            self.assertIn("bereits in der Warteschlange", ack4)
            self.assertNotIn("läuft noch", ack4)
            release.set()
            self.assertTrue(
                self._wait_for(
                    lambda: self.trace.get_trace_runtime_stats()["pending_requesters"]
                    == 0
                )
            )

    def test_enqueue_put_holds_state_lock_m1(self):
        """M1: Queue.put runs while _STATE_LOCK is held (atomic with depth/pending)."""
        put_held_lock = []

        real_put = self.trace._TRACE_QUEUE.put

        def tracking_put(item):
            put_held_lock.append(self.trace._STATE_LOCK.locked())
            return real_put(item)

        with patch.object(
            self.trace,
            "run_traceroute",
            return_value="🔍 Trace → N00000002\nDirektverbindung (0 Hops)",
        ), patch.object(self.trace._TRACE_QUEUE, "put", side_effect=tracking_put):
            self.trace.start_traceroute_to_requester(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.assertTrue(
                self._wait_for(
                    lambda: any("Direktverbindung" in str(x) for x in self._dms)
                )
            )
        self.assertTrue(put_held_lock)
        self.assertTrue(all(put_held_lock), f"put lock held? {put_held_lock}")

    def test_recover_abort_dms_are_off_command_thread_m3(self):
        """M3: _recover_stuck_queue must not call send_message on the caller thread."""
        caller = threading.current_thread().ident
        send_threads: list[int] = []

        def tracking_send(*_a, **_k):
            send_threads.append(threading.current_thread().ident)
            self._dms.append((_a, _k))

        self._send.stop()
        send_patch = patch.object(self.trace, "send_message", side_effect=tracking_send)
        send_patch.start()
        self.addCleanup(send_patch.stop)

        dead = threading.Thread(target=lambda: None)
        with self.trace._STATE_LOCK:
            self.trace._TRACE_RUNNING = True
            self.trace._JOB_STARTED_MONO = time.monotonic() - (
                self.trace._TRACE_STUCK_AFTER_S + 5.0
            )
            self.trace._CURRENT_JOB = self.trace._TraceJob(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.trace._PENDING_REQUESTERS.add(0xA)
            self.trace._DISPATCHER_STARTED = True
            self.trace._DISPATCHER_THREAD = dead
            self.trace._DISPATCHER_GEN += 1

        # recover returns without waiting for DMs
        t0 = time.monotonic()
        recovered = self.trace._recover_stuck_queue()
        elapsed = time.monotonic() - t0
        self.assertTrue(recovered)
        self.assertLess(elapsed, 0.5)
        self.assertTrue(
            self._wait_for(lambda: any("Queue zurückgesetzt" in str(x) for x in self._dms))
        )
        self.assertTrue(send_threads)
        self.assertTrue(
            all(tid != caller for tid in send_threads),
            f"abort DM ran on caller thread: {send_threads}",
        )

    def test_traces_run_serially_never_concurrent(self):
        """Next radio traceroute starts only after the previous one returns.

        Cooldown is patched away in setUp (already elapsed). A second station
        may queue, but run_traceroute must not overlap.
        """
        active = 0
        max_active = 0
        lock = threading.Lock()
        release_first = threading.Event()
        entered_first = threading.Event()

        def serial_trace(dest_id, *_a, **_k):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            try:
                if int(dest_id) == 0x2:
                    entered_first.set()
                    release_first.wait(timeout=2.0)
                return f"🔍 Trace → N{int(dest_id):08x}\nDirektverbindung (0 Hops)"
            finally:
                with lock:
                    active -= 1

        with patch.object(self.trace, "_TRACE_HARD_TIMEOUT_S", 30.0), patch(
            "modules.trace.run_traceroute", side_effect=serial_trace
        ):
            self.trace.start_traceroute_to_requester(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.assertTrue(self._wait_for(entered_first.is_set, timeout=2.0))
            with lock:
                self.assertEqual(active, 1)
            self.trace.start_traceroute_to_requester(
                dest_id=0x3, requester_id=0xB, node_int=1, channel=0
            )
            # First still blocked: second must be queued, not overlapping.
            time.sleep(0.15)
            with lock:
                self.assertEqual(active, 1)
                self.assertEqual(max_active, 1)
            release_first.set()
            self.assertTrue(
                self._wait_for(
                    lambda: (
                        not self.trace.get_trace_runtime_stats()["running"]
                        and self.trace.get_trace_runtime_stats()["pending_requesters"]
                        == 0
                    )
                )
            )
        self.assertEqual(max_active, 1)
        self.assertGreaterEqual(
            int(self.trace.get_trace_runtime_stats()["queued_total"] or 0), 2
        )

    def test_radio_lock_blocks_concurrent_run_traceroute(self):
        held = threading.Event()
        release = threading.Event()

        def hold_lock():
            self.assertTrue(self.trace._RADIO_LOCK.acquire(blocking=False))
            held.set()
            release.wait(timeout=2.0)
            self.trace._RADIO_LOCK.release()

        t = threading.Thread(target=hold_lock, daemon=True)
        t.start()
        self.assertTrue(self._wait_for(held.is_set))
        try:
            msg = self.trace.run_traceroute(0x2, 1, 0)
            self.assertIn("gleichzeitiger Trace blockiert", msg)
        finally:
            release.set()
            t.join(timeout=2.0)

    def test_stuck_queue_watchdog_recovers_and_replies(self):
        # Simulate stuck running + dead dispatcher bookkeeping (never-started thread).
        dead = threading.Thread(target=lambda: None, name="trace-dispatcher-dead")
        with self.trace._STATE_LOCK:
            self.trace._TRACE_RUNNING = True
            self.trace._JOB_STARTED_MONO = time.monotonic() - (
                self.trace._TRACE_STUCK_AFTER_S + 5.0
            )
            self.trace._CURRENT_JOB = self.trace._TraceJob(
                dest_id=0x2, requester_id=0xA, node_int=1, channel=0
            )
            self.trace._PENDING_REQUESTERS.add(0xA)
            # Bookkeeping points at a non-alive thread; bump gen so real orphans exit.
            self.trace._DISPATCHER_STARTED = True
            self.trace._DISPATCHER_THREAD = dead
            self.trace._DISPATCHER_GEN += 1

        recovered = self.trace._recover_stuck_queue()
        self.assertTrue(recovered)
        self.assertTrue(
            self._wait_for(
                lambda: any("Queue zurückgesetzt" in str(x) for x in self._dms)
            ),
            f"DMs={self._dms!r}",
        )
        stats = self.trace.get_trace_runtime_stats()
        self.assertFalse(stats["running"])
        self.assertEqual(stats["pending_requesters"], 0)
        self.assertGreaterEqual(int(stats["watchdog_recoveries"] or 0), 1)
        # Fresh request after recovery must not claim Warteschlange falsely.
        with patch.object(
            self.trace,
            "run_traceroute",
            return_value="🔍 Trace → N00000009\nDirektverbindung (0 Hops)",
        ):
            ack = self.trace.start_traceroute_to_requester(
                dest_id=0x9, requester_id=0xC, node_int=1, channel=0
            )
            self.assertIn("gestartet", ack)
            self.assertNotIn("Warteschlange", ack)
            self.assertTrue(
                self._wait_for(
                    lambda: any("Direktverbindung" in str(x) for x in self._dms)
                ),
                f"DMs={self._dms!r}",
            )


class TestTraceAdminStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = os.path.join(parent_path, "config.ini")
        tpl = os.path.join(parent_path, "config.template")
        cls._had_cfg = None
        if os.path.isfile(cfg):
            with open(cfg, "rb") as f:
                cls._had_cfg = f.read()
        if os.path.isfile(tpl):
            with open(tpl, "rb") as src, open(cfg, "wb") as dst:
                dst.write(src.read())
        import modules.trace as trace

        cls.trace = trace

    @classmethod
    def tearDownClass(cls):
        cfg = os.path.join(parent_path, "config.ini")
        if cls._had_cfg is None:
            try:
                os.remove(cfg)
            except OSError:
                pass
        else:
            with open(cfg, "wb") as f:
                f.write(cls._had_cfg)

    def setUp(self):
        self.trace._reset_trace_runtime_for_tests()
        self._label = patch.object(
            self.trace,
            "_node_label",
            side_effect=lambda n, _i: f"N{int(n):08x}",
        )
        self._label.start()
        self.addCleanup(self._label.stop)
        self.addCleanup(self.trace._reset_trace_runtime_for_tests)

    def test_status_text_idle(self):
        with patch.object(self.trace, "_mesh_store_for_jobs", return_value=None):
            text = self.trace.format_trace_admin_status(1)
        self.assertIn("Trace:", text)
        self.assertIn("idle", text)
        self.assertIn("Q=0", text)
        self.assertIn("24h:", text)
        self.assertLessEqual(len(text), 200)

    def test_bbs_admin_check(self):
        with patch("modules.settings.bbs_admin_list", ["111", "222"], create=True):
            self.assertTrue(self.trace.is_bbs_trace_admin(111))
            self.assertFalse(self.trace.is_bbs_trace_admin(999))

    def test_acp_enqueue_skips_dm(self):
        # Patch send_message (not _send_trace_result_dm) so notify_dm=False is exercised.
        dms = []

        def capture_send(text, *_a, **_k):
            dms.append(text)

        with patch.object(self.trace, "api_throttle", return_value=None), patch.object(
            self.trace,
            "run_traceroute",
            return_value="🔍 Trace → N00000002\nDirektverbindung (0 Hops)",
        ), patch.object(
            self.trace, "send_message", side_effect=capture_send
        ), patch.object(
            self.trace, "_wait_interface_cooldown"
        ), patch.object(
            self.trace, "_ensure_trace_watchdog"
        ), patch.object(
            self.trace, "_persist_job_create", return_value=None
        ), patch.object(
            self.trace, "_persist_job_update"
        ), patch.object(
            self.trace, "_lookup_recent_path_id", return_value=None
        ), patch.object(
            self.trace, "_drain_radio_worker"
        ), patch(
            "modules.trace.time.sleep", return_value=None
        ):
            ack = self.trace.start_traceroute_from_acp(
                0x2,
                requester_id=self.trace.acp_requester_id_for_user(
                    db_id=1, username="u"
                ),
                node_int=1,
                channel=0,
            )
            self.assertIn("gestartet", ack)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                stats = self.trace.get_trace_runtime_stats()
                if not stats["running"] and int(stats.get("completed_ok") or 0) >= 1:
                    break
                time.sleep(0.02)
            time.sleep(0.05)
            self.assertGreaterEqual(
                int(self.trace.get_trace_runtime_stats().get("completed_ok") or 0), 1
            )
            self.assertEqual(dms, [])

    def test_fail_reason_whitelist(self):
        self.assertEqual(
            self.trace._fail_reason_code("x", timed_out=True), "timeout"
        )
        self.assertEqual(
            self.trace._fail_reason_code("x", aborted=True), "aborted"
        )
        self.assertEqual(
            self.trace._fail_reason_code(
                "Trace zu N1: Routing-Fehler (keine Route)."
            ),
            "routing",
        )
        self.assertIsNone(
            self.trace._fail_reason_code(
                "🔍 Trace → N1\nDirektverbindung (0 Hops)"
            )
        )

    def test_acp_route_summary_mixed_transport(self):
        import json

        bot, dest = 0x066DB290, 0xC24C2BA4
        hop_a, hop_b = 0xE1DC4EC9, 0xA24ADDBE
        back_x, back_y = 0x33C55370, 0x958DD8A6
        path = {
            "from_id": dest,
            "to_id": bot,
            "route_json": json.dumps([hop_a, hop_b]),
            "route_back_json": json.dumps([back_x, back_y]),
            "snr_towards_json": json.dumps([0, -32, 40]),
            "snr_back_json": json.dumps([48, -48, 0]),
        }
        with patch.object(self.trace, "_local_node_num", return_value=bot), patch.object(
            self.trace,
            "get_name_from_number",
            side_effect=lambda n, *_a, **_k: f"N{int(n) & 0xFFFFFFFF:08X}"[:4],
        ):
            summary = self.trace.build_acp_route_summary(path, node_int=1)
        self.assertEqual(summary["hop_count"], 2)
        self.assertEqual(summary["transport"], "both")
        self.assertEqual(len(summary["forward"]["nodes"]), 4)
        self.assertEqual(len(summary["forward"]["edges"]), 3)
        self.assertEqual(summary["forward"]["edges"][0]["transport"], "mqtt")
        self.assertEqual(summary["forward"]["edges"][1]["transport"], "lora")
        self.assertIsNotNone(summary["back"])
        self.assertEqual(summary["back"]["edges"][-1]["transport"], "mqtt")

    def test_acp_route_summary_lora_only_direct(self):
        import json

        bot, dest = 0x11111111, 0x22222222
        path = {
            "from_id": dest,
            "to_id": bot,
            "route_json": json.dumps([]),
            "route_back_json": None,
            "snr_towards_json": json.dumps([-40]),
            "snr_back_json": None,
        }
        with patch.object(self.trace, "_local_node_num", return_value=bot):
            summary = self.trace.build_acp_route_summary(path, node_int=1)
        self.assertEqual(summary["hop_count"], 0)
        self.assertEqual(summary["transport"], "lora")
        self.assertEqual(len(summary["forward"]["nodes"]), 2)
        self.assertEqual(summary["forward"]["edges"][0]["transport"], "lora")
        self.assertIsNone(summary["back"])

    def test_enrich_jobs_without_store(self):
        with patch.object(self.trace, "_mesh_store_for_jobs", return_value=None):
            out = self.trace.enrich_trace_jobs_for_acp(
                [{"id": 1, "path_id": None, "node_int": 1}]
            )
        self.assertIsNone(out[0]["route"])
        self.assertIsNone(out[0]["hop_count"])
        self.assertIsNone(out[0]["transport"])

    def test_hop_count_from_result_text(self):
        self.assertEqual(
            self.trace._hop_count_from_result_text(
                "🔍 Trace → N1\nHin: a → b\n3 Hops"
            ),
            3,
        )
        self.assertEqual(
            self.trace._hop_count_from_result_text(
                "🔍 Trace → N1\nDirektverbindung (0 Hops)"
            ),
            0,
        )
        self.assertEqual(
            self.trace._hop_count_from_result_text("🔍 Trace → N1\n1 Hop"),
            1,
        )
        self.assertIsNone(self.trace._hop_count_from_result_text("no hops here"))

    def test_requester_label_mesh_and_acp(self):
        with patch.object(
            self.trace,
            "get_name_from_number",
            return_value="ABC",
        ), patch.object(self.trace, "decimal_to_hex", return_value="!deadbeef"):
            self.assertEqual(
                self.trace.requester_label_for_job(
                    requester_id=0xDEADBEEF,
                    source="mesh",
                    node_int=1,
                ),
                "ABC !deadbeef",
            )
        rid = self.trace.acp_requester_id_for_user(db_id=7, username="ops")
        self.assertEqual(
            self.trace.requester_label_for_job(
                requester_id=rid,
                source="acp",
                acp_username="ops",
            ),
            "ACP · ops",
        )
        self.assertEqual(self.trace.acp_db_id_from_requester(rid), 7)

    def test_lookup_path_prefers_reply_over_empty_tx(self):
        """TX request (bot→dest, empty route) must lose to hop-rich reply."""
        import json
        import sqlite3
        import tempfile

        bot, dest = 0x11111111, 0x22222222
        hop = 0x33333333
        now = time.time()
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        self.addCleanup(lambda: os.unlink(tmp.name))
        conn = sqlite3.connect(tmp.name)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE traceroute_paths (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts REAL NOT NULL,
              from_id INTEGER NOT NULL,
              to_id INTEGER NOT NULL,
              route_json TEXT,
              route_back_json TEXT,
              snr_towards_json TEXT,
              snr_back_json TEXT
            )
            """
        )
        # Empty TX request (old buggy link target): from=bot to=dest
        conn.execute(
            "INSERT INTO traceroute_paths(ts, from_id, to_id, route_json, route_back_json, "
            "snr_towards_json, snr_back_json) VALUES (?,?,?,?,?,?,?)",
            (now - 2, bot, dest, "[]", None, None, None),
        )
        # Hop-rich reply: from=dest to=bot
        conn.execute(
            "INSERT INTO traceroute_paths(ts, from_id, to_id, route_json, route_back_json, "
            "snr_towards_json, snr_back_json) VALUES (?,?,?,?,?,?,?)",
            (
                now - 1,
                dest,
                bot,
                json.dumps([hop]),
                "[]",
                json.dumps([-40, -32]),
                None,
            ),
        )
        conn.commit()
        conn.close()

        class _Store:
            def connect_readonly(self_inner):
                c = sqlite3.connect(tmp.name)
                c.row_factory = sqlite3.Row
                return c

            def get_traceroute_paths_by_ids(self_inner, path_ids):
                c = sqlite3.connect(tmp.name)
                c.row_factory = sqlite3.Row
                try:
                    out = {}
                    for pid in path_ids:
                        r = c.execute(
                            "SELECT id, ts, from_id, to_id, route_json, route_back_json, "
                            "snr_towards_json, snr_back_json FROM traceroute_paths WHERE id=?",
                            (int(pid),),
                        ).fetchone()
                        if r:
                            out[int(r["id"])] = dict(r)
                    return out
                finally:
                    c.close()

        store = _Store()
        with patch.object(self.trace, "_mesh_store_for_jobs", return_value=store):
            pid = self.trace._lookup_recent_path_id(dest, bot, around_ts=now)
        self.assertEqual(pid, 2)

        # Enrichment must re-resolve legacy empty path_id=1 → reply path_id=2
        with patch.object(self.trace, "_mesh_store_for_jobs", return_value=store), patch.object(
            self.trace, "_local_node_num", return_value=bot
        ), patch.object(
            self.trace,
            "get_name_from_number",
            side_effect=lambda n, *_a, **_k: "N",
        ):
            out = self.trace.enrich_trace_jobs_for_acp(
                [
                    {
                        "id": 9,
                        "path_id": 1,
                        "dest_id": dest,
                        "node_int": 1,
                        "ts_finished": now,
                        "result_text": "🔍 Trace → N\nHin: x → y\n1 Hop",
                    }
                ]
            )
        self.assertEqual(out[0]["path_id"], 2)
        self.assertEqual(out[0]["hop_count"], 1)
        self.assertEqual(out[0]["transport"], "lora")
        self.assertIsNotNone(out[0]["route"])
        self.assertEqual(out[0]["route"]["forward"]["edges"][0]["transport"], "lora")


if __name__ == "__main__":
    unittest.main()
