# Unit tests for public dashboard Leaderboard row layout (no radio, no Flask).
# Run: python -m unittest modules.test_dashboard_leaderboard -q
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import web_dashboard as wd


class DashboardLeaderboardTests(unittest.TestCase):
    def test_render_structured_rows(self):
        rows = [
            {"category": "Meiste Nachrichten", "node": "ABC1 · Alpha", "value": "42"},
            {"category": "Bestes SNR", "node": "XYZ9 · Foo", "value": "8.2 dB"},
        ]
        with mock.patch.object(wd, "_leaderboard_web_rows", return_value=rows):
            html = wd._render_mesh_leaderboard_html({})
        self.assertIn("dash-leaderboard dash-list", html)
        self.assertIn("dash-leaderboard-row", html)
        self.assertIn("dash-leaderboard-main", html)
        self.assertIn("dash-leaderboard-cat", html)
        self.assertIn("dash-leaderboard-node", html)
        self.assertIn("dash-leaderboard-val", html)
        self.assertIn("Meiste Nachrichten", html)
        self.assertIn("ABC1 · Alpha", html)
        self.assertIn("8.2 dB", html)
        self.assertNotIn("💬", html)
        self.assertNotIn("<li>Meiste Nachrichten:", html)

    def test_empty_state(self):
        with mock.patch.object(wd, "_leaderboard_web_rows", return_value=[]):
            html = wd._render_mesh_leaderboard_html({})
        self.assertIn("keine Rekorde", html)
        self.assertNotIn("dash-leaderboard-row", html)

    def test_web_rows_shape_and_escape(self):
        now = wd.time.time()
        lb = {
            "highestDBm": {"nodeID": 1, "value": 3.5, "timestamp": now},
        }
        with mock.patch.object(wd, "_leaderboard_24h_message_leader", return_value=None):
            with mock.patch.object(wd, "_cached_nodedb_leaders", return_value={}):
                with mock.patch.object(
                    wd, "_resolve_node_names", return_value=("<b>X", "Y&Z")
                ):
                    rows = wd._leaderboard_web_rows(lb)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "Bestes SNR")
        self.assertEqual(rows[0]["value"], "3.5 dB")
        self.assertEqual(rows[0]["node"], "<b>X · Y&Z")
        with mock.patch.object(wd, "_leaderboard_web_rows", return_value=rows):
            html = wd._render_mesh_leaderboard_html({})
        self.assertIn("&lt;b&gt;X", html)
        self.assertIn("Y&amp;Z", html)


if __name__ == "__main__":
    unittest.main()
