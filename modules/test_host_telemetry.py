# Unit tests for host telemetry helpers (no Flask / no radio).
import os
import tempfile
import unittest
from unittest import mock

from modules import host_telemetry as ht


class FormatTests(unittest.TestCase):
    def test_uptime_compact_from_seconds(self):
        self.assertEqual(
            ht.format_uptime_compact(seconds=6 * 86400 + 4 * 3600 + 30 * 60),
            "6d 4h 30m",
        )
        self.assertEqual(ht.format_uptime_compact(seconds=45 * 60), "45m")

    def test_format_bytes(self):
        self.assertEqual(ht.format_bytes(500), "500 B")
        self.assertEqual(ht.format_bytes(1536), "1.5 KB")

    def test_parse_host_port(self):
        self.assertEqual(ht.parse_host_port("1.1.1.1:443"), ("1.1.1.1", 443))
        self.assertEqual(ht.parse_host_port("example.com"), ("example.com", 443))
        self.assertIsNone(ht.parse_host_port(""))


class ThrottleTests(unittest.TestCase):
    def test_active_and_occurred_split(self):
        # UV+throttle now; freq only since boot
        raw = (1 << 0) | (1 << 2) | (1 << 16) | (1 << 17) | (1 << 18)
        with mock.patch.object(ht, "_read_throttled_raw", return_value=raw):
            st = ht.collect_throttle_status()
        self.assertEqual(st["active"], ["Unterspannung", "Gedrosselt"])
        self.assertEqual(st["occurred"], ["Freq. begrenzt"])

    def test_unavailable_empty(self):
        with mock.patch.object(ht, "_read_throttled_raw", return_value=None):
            st = ht.collect_throttle_status()
        self.assertEqual(st["active"], [])
        self.assertEqual(st["occurred"], [])


class NetStatsTests(unittest.TestCase):
    def setUp(self):
        ht.reset_for_tests()
        self._tmpdir = tempfile.TemporaryDirectory()
        self._path = os.path.join(self._tmpdir.name, "host_net_stats.json")
        self._patch = mock.patch.object(ht, "_net_stats_path", return_value=self._path)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmpdir.cleanup()
        ht.reset_for_tests()

    def test_baseline_then_delta_and_reset_total(self):
        with mock.patch.object(
            ht, "read_iface_counters", return_value={"eth0": {"rx": 1000, "tx": 2000}}
        ):
            first = ht.sample_net_counters()
        self.assertEqual(first["total_rx"], 0)
        self.assertEqual(first["total_tx"], 0)

        with mock.patch.object(
            ht, "read_iface_counters", return_value={"eth0": {"rx": 1500, "tx": 2600}}
        ):
            second = ht.sample_net_counters()
        self.assertEqual(second["total_rx"], 500)
        self.assertEqual(second["total_tx"], 600)
        self.assertEqual(second["month_rx"], 500)

        # Counter reset (reboot): cur < prev → count cur as new traffic
        with mock.patch.object(
            ht, "read_iface_counters", return_value={"eth0": {"rx": 40, "tx": 10}}
        ):
            third = ht.sample_net_counters()
        self.assertEqual(third["total_rx"], 540)
        self.assertEqual(third["total_tx"], 610)

        reset = ht.reset_net_total()
        self.assertEqual(reset["total_rx"], 0)
        self.assertEqual(reset["total_tx"], 0)
        self.assertEqual(reset["month_rx"], 540)


class RenderBadgeTests(unittest.TestCase):
    def test_host_metrics_html_layout(self):
        from modules import web_dashboard as wd

        payload = {
            "uptime": "up 6 days, 4 hours, 30 minutes",
            "uptime_compact": "6d 4h 30m",
            "memory": "412 / 8192 MB frei",
            "disk": "18G frei von 58G",
            "memory_pct": 48.5,
            "disk_pct": 69.0,
            "cpu_pct": 17.2,
            "cpu_temp_c": 51.3,
            "history": [],
            "sample_sec": 5,
            "throttle": {
                "active": ["Unterspannung"],
                "occurred": ["Freq. begrenzt"],
            },
            "net": {
                "online": True,
                "month_label": "↑ 1.0 GB · ↓ 2.0 GB",
                "total_label": "↑ 3.0 GB · ↓ 4.0 GB",
            },
        }
        with mock.patch.object(wd, "ensure_host_metrics_sampler"):
            with mock.patch.object(wd, "get_host_metrics_payload", return_value=payload):
                html = wd.render_host_metrics_html(csrf_token="tok", can_reset_net=True)
        self.assertIn("6d 4h 30m", html)
        self.assertIn("host-metric-net", html)
        self.assertIn("Monat", html)
        self.assertIn("Gesamt", html)
        self.assertIn("↑ 1.0 GB", html)
        self.assertIn("host-net-total--resettable", html)
        self.assertIn("Unterspannung", html)
        self.assertIn("Freq. begrenzt · seit Boot", html)
        self.assertIn("host-metrics.js?v=5", html)
        self.assertIn("host-metrics-top", html)


if __name__ == "__main__":
    unittest.main()
