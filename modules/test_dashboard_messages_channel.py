# Unit tests for public dashboard Messages channel dropdown (no radio, no Flask).
# Run: python -m unittest modules.test_dashboard_messages_channel -q
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import web_dashboard as wd


class DashboardMessagesChannelTests(unittest.TestCase):
    def test_parse_dashboard_channel_bounds(self):
        with mock.patch.object(wd, "_dashboard_messages_channel", return_value=1), mock.patch.object(
            wd, "_public_channel_allowlist", return_value=list(range(8))
        ):
            self.assertEqual(wd._parse_dashboard_channel("2"), 2)
            self.assertEqual(wd._parse_dashboard_channel("0"), 0)
            self.assertEqual(wd._parse_dashboard_channel("7"), 7)
            self.assertEqual(wd._parse_dashboard_channel("8"), 1)
            self.assertEqual(wd._parse_dashboard_channel("-1"), 1)
            self.assertEqual(wd._parse_dashboard_channel("nope"), 1)
            self.assertEqual(wd._parse_dashboard_channel(None), 1)

    def test_channel_choices_come_from_the_public_allowlist(self):
        import types

        fake = types.ModuleType("modules.admin_web_ops")
        fake.list_radio_channels = mock.Mock(
            return_value=[{"number": 0, "label": "Primary"}, {"number": 1, "label": "MeshHessen"}]
        )
        with mock.patch.dict(sys.modules, {"modules.admin_web_ops": fake}):
            with mock.patch.object(wd, "_dashboard_channel_title", return_value="Kanal 3"), mock.patch.object(
                wd, "_public_channel_allowlist", return_value=[0, 3]
            ):
                choices = wd._dashboard_channel_choices(3)
        nums = [c["number"] for c in choices]
        self.assertEqual(nums, [0, 3])
        self.assertEqual(choices[0]["label"], "Primary")
        self.assertEqual(choices[-1]["label"], "Kanal 3")

    def test_messages_section_renders_select(self):
        data = {
            "log": {
                "recent_messages": [],
                "command_timestamps": [],
                "command_counts": {},
                "hourly_activity": {},
            },
            "runtime": {"motd": "hi", "mesh_leaderboard": {}},
            "want_ack_on_dm": False,
            "log_dir": None,
        }
        with mock.patch.object(
            wd,
            "_dashboard_channel_choices",
            return_value=[{"number": 1, "label": "MeshHessen"}, {"number": 2, "label": "Test"}],
        ):
            with mock.patch.object(wd, "_dashboard_messages_channel", return_value=1), mock.patch.object(
                wd, "_public_channel_allowlist", return_value=[1, 2]
            ):
                sections = wd._stats_sections(data, messages_channel=2)
        html = sections["messages"]
        self.assertIn('data-dash-messages-channel', html)
        self.assertIn('id="dash-messages-channel"', html)
        self.assertIn('value="2" selected', html)
        self.assertIn("MeshHessen (#1)", html)
        self.assertIn("Test (#2)", html)
        self.assertNotIn("— Kanal", html)

    def test_live_payload_honors_channel_and_exposes_it(self):
        wd._live_cache.clear()
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(
                wd,
                "_dashboard_channel_choices",
                return_value=[{"number": 1, "label": "A"}, {"number": 2, "label": "B"}],
            ):
                with mock.patch.object(
                    wd, "_render_toplist_html", return_value="<ul></ul>"
                ) as toplist, mock.patch.object(wd, "_public_channel_allowlist", return_value=[1, 2]):
                    payload = wd.collect_live_payload(td, "stats", messages_channel=2)
        self.assertEqual(payload["messages_channel"], 2)
        self.assertIn("messages", payload["sections"])
        self.assertIn('data-dash-messages-channel', payload["sections"]["messages"])
        toplist.assert_called()
        kwargs = toplist.call_args.kwargs
        self.assertEqual(kwargs.get("channel"), 2)


if __name__ == "__main__":
    unittest.main()
