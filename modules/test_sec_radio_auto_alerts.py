"""M15: gefälschte Positions-/NodeInfo-Pakete lösen nicht beliebig viele Rundsendungen aus.

Run: python -m unittest modules.test_sec_radio_auto_alerts
"""

from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import AsyncMock, patch

from modules.test_sec_radio_helpers import FakeRadio, load_system

sysmod = load_system()


class _InlineThread:
    """Ersetzt threading.Thread: führt das Ziel sofort aus."""

    def __init__(self, target=None, args=(), kwargs=None, **_ignored):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


def _position_packet(node_id, altitude=1500):
    return {
        "from": node_id,
        "to": 0xFFFFFFFF,
        "decoded": {
            "portnum": "POSITION_APP",
            "position": {"altitude": altitude, "latitude": 50.11, "longitude": 8.68},
        },
    }


class HighFlyLimitTests(unittest.TestCase):
    def setUp(self):
        sysmod._auto_alert_times.clear()
        self._meta = dict(sysmod.positionMetadata)
        sysmod.positionMetadata.clear()
        self._patches = [
            patch.object(sysmod, "highfly_enabled", True),
            patch.object(sysmod, "highfly_altitude", 1000),
            patch.object(sysmod, "highfly_ignoreList", [""]),
            patch.object(sysmod, "highfly_check_openskynetwork", False),
            patch.object(sysmod, "highfly_channel", 1),
            patch.object(sysmod, "highfly_interface", 1),
            patch.object(sysmod.threading, "Thread", _InlineThread),
            patch.object(sysmod, "apply_leaderboard_altitude_speed_from_position"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        sysmod.positionMetadata.clear()
        sysmod.positionMetadata.update(self._meta)
        sysmod._auto_alert_times.clear()

    def test_rotating_forged_nodes_trigger_at_most_four_alerts(self):
        with FakeRadio(sysmod) as iface:
            for i in range(12):
                sysmod.consumeMetadata(_position_packet(0x7000000 + i), 1, 0)
        self.assertEqual(len(iface.sent), 4)
        self.assertTrue(all("High Altitude" in t for t in iface.texts))

    def test_limit_window_expires(self):
        with FakeRadio(sysmod) as iface:
            for i in range(6):
                sysmod.consumeMetadata(_position_packet(0x7100000 + i), 1, 0)
            self.assertEqual(len(iface.sent), 4)
            sysmod._auto_alert_times["highfly"] = [t - 1801 for t in sysmod._auto_alert_times["highfly"]]
            sysmod.consumeMetadata(_position_packet(0x7100099), 1, 0)
            self.assertEqual(len(iface.sent), 5)

    def test_node_name_in_alert_is_cleaned(self):
        evil = "Bö\nse\x1b[2J\x07" + "x" * 100
        with FakeRadio(sysmod) as iface, patch.object(sysmod, "get_name_from_number", return_value=evil):
            sysmod.consumeMetadata(_position_packet(0x7200001), 1, 0)
        self.assertEqual(len(iface.sent), 1)
        text = iface.texts[0]
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("x" * 41, text)
        self.assertIn("Bö se [2J", text)


class NodeNameTests(unittest.TestCase):
    def test_clean_node_name(self):
        self.assertEqual(sysmod.clean_node_name("Anna 🐝"), "Anna 🐝")
        self.assertEqual(sysmod.clean_node_name("a\r\nb\tc d"), "a b c d")
        self.assertEqual(sysmod.clean_node_name(None), "")
        long_name = sysmod.clean_node_name("ä" * 60)
        self.assertEqual(long_name, "ä" * 20)
        self.assertLessEqual(len(sysmod.clean_node_name("🐝" * 30).encode("utf-8")), 40)


class SentryLimitTests(unittest.TestCase):
    def setUp(self):
        sysmod._auto_alert_times.clear()
        sysmod.handleSentinel_loop = 0
        self._patches = [
            patch.object(sysmod, "sentry_holdoff", 1),
            patch.object(sysmod, "sentry_radius", 1000),
            patch.object(sysmod, "sentryIgnoreList", [""]),
            patch.object(sysmod, "sentryWatchList", [""]),
            patch.object(sysmod, "secure_channel", 1),
            patch.object(sysmod, "secure_interface", 1),
            patch.object(sysmod, "enableSMTP", False),
            patch.object(sysmod, "cmdShellSentryAlerts", False),
            patch.object(sysmod, "get_name_from_number", side_effect=lambda n, *_a, **_k: f"N{n}"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        sysmod._auto_alert_times.clear()
        sysmod.handleSentinel_loop = 0

    def _tick(self, node_id, distance=50.0):
        nodes = [{"id": node_id, "latitude": 50.0, "longitude": 8.0, "distance": distance}]
        with patch.object(sysmod, "get_closest_nodes", AsyncMock(return_value=nodes)):
            asyncio.run(sysmod.handleSentinel(1))

    def test_at_most_four_sentry_broadcasts_per_window(self):
        with FakeRadio(sysmod) as iface, patch.object(sysmod, "node_known_long_enough", return_value=True):
            for i in range(10):
                self._tick(0x8000000 + i)
        self.assertEqual(len(iface.sent), 4)
        self.assertTrue(all(t.startswith("Sentry1: ") for t in iface.texts))

    def test_new_node_must_be_known_for_ten_minutes(self):
        node = 0x8100001
        with FakeRadio(sysmod) as iface, patch.object(sysmod._ndb, "_nodedb", {}), patch.object(
            sysmod._ndb, "_ensure_nodedb_loaded"
        ):
            self._tick(node)
            self._tick(node)
            self.assertEqual(iface.sent, [], "frisch aufgetauchte Node löst nichts aus")
            entry = sysmod._ndb._nodedb[str(node)]
            self.assertIn("firstSeen", entry)
            entry["firstSeen"] = time.time() - 601
            self._tick(node)
            self.assertEqual(len(iface.sent), 1)

    def test_old_entry_without_timestamp_counts_as_known(self):
        with patch.object(sysmod._ndb, "_nodedb", {"42": {"longName": "alt"}}), patch.object(
            sysmod._ndb, "_ensure_nodedb_loaded"
        ):
            self.assertTrue(sysmod.node_known_long_enough(42))
            self.assertFalse(sysmod.node_known_long_enough(43))

    def test_names_in_sentry_broadcast_are_cleaned(self):
        evil = "Zentrale\nSentry1: ALARM" + "y" * 80
        with FakeRadio(sysmod) as iface, patch.object(
            sysmod, "node_known_long_enough", return_value=True
        ), patch.object(sysmod, "get_name_from_number", return_value=evil):
            self._tick(0x8200001)
        self.assertEqual(len(iface.sent), 1)
        self.assertNotIn("\n", iface.texts[0])
        self.assertNotIn("y" * 41, iface.texts[0])


if __name__ == "__main__":
    unittest.main()
