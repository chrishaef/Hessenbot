# Live log must win over dated rotations when merging tails.
# Run: python -m unittest modules.test_log_rotation_merge -q
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import admin_mesh_chat as amc
from modules import web_dashboard as wd


class LogRotationMergeTests(unittest.TestCase):
    def test_resolve_live_file_first_then_dated(self):
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "messages.log")
            older = os.path.join(td, "messages.log.2026-12-06")
            newer_rot = os.path.join(td, "messages.log.2026-12-07")
            open(live, "w").write("x\n")
            open(older, "w").write("y\n")
            open(newer_rot, "w").write("z\n")
            # Make older rotation look "fresher" on disk — date must still win.
            os.utime(older, (2_000_000_000, 2_000_000_000))
            os.utime(newer_rot, (1_000_000_000, 1_000_000_000))
            paths = amc._resolve_rotated_log_paths(td, "messages.log", max_backups=1)
            self.assertEqual(paths[0], live)
            self.assertEqual(paths[1], newer_rot)

    def test_tail_merge_never_drops_live_lines(self):
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "meshbot.log")
            rotated = os.path.join(td, "meshbot.log.2026-12-07")
            with open(rotated, "w", encoding="utf-8") as f:
                for i in range(200):
                    f.write(
                        f"2026-12-07 22:{i % 60:02d}:01,000 |     INFO | OLD {i}\n"
                    )
            with open(live, "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-08 00:15:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: Now\n"
                    "2026-12-08 00:16:01,000 |     INFO | Device:1 Sending DM: hi To: Bob\n"
                )
            paths = [live, rotated]
            # Tiny budget: old algorithm split 50/50 and could bury live if ordered wrong.
            merged = amc._tail_merged_log_paths(paths, max_lines=40)
            text = "".join(merged)
            self.assertIn("Sending DM: hi", text)
            self.assertIn("cmd': 'ping'", text)
            self.assertTrue(any(line.startswith("2026-12-08") for line in merged))

    def test_parse_sees_today_commands_despite_huge_yesterday(self):
        with tempfile.TemporaryDirectory() as td:
            rotated = os.path.join(td, "meshbot.log.2026-12-07")
            with open(rotated, "w", encoding="utf-8") as f:
                for i in range(3000):
                    f.write(
                        "2026-12-07 23:00:01,000 |     INFO | Bot detected Commands "
                        "{'cmd': 'wx', 'from': 1} From: Old\n"
                    )
            current = os.path.join(td, "meshbot.log")
            with open(current, "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-08 00:20:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: New\n"
                )
            open(os.path.join(td, "messages.log"), "w").close()
            stats = wd.parse_meshbot_log(current, max_lines=500)
            self.assertEqual(stats["command_counts"].get("ping"), 1)

    def test_messages_feed_includes_todays_dm(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "messages.log.2026-12-07"), "w", encoding="utf-8") as f:
                for i in range(500):
                    f.write(
                        f"2026-12-07 23:10:{i % 60:02d},100 | Device:1 Channel:1|P | Old | msg{i}\n"
                    )
            with open(os.path.join(td, "messages.log"), "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-08 00:25:01,100 | Device:1 Channel:0|DM | Alice | DM | hello-now\n"
                )
            open(os.path.join(td, "meshbot.log"), "w").close()
            feed = amc.build_merged_message_feed(td, limit=50)
            texts = [str(e.get("text", "")) for e in feed]
            self.assertTrue(any("hello-now" in t for t in texts), texts[-5:])


if __name__ == "__main__":
    unittest.main()
