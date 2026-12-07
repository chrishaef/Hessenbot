# Live log must win over dated rotations when merging tails.
# Run: python -m unittest modules.test_log_rotation_merge -q
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import admin_mesh_chat as amc
from modules import web_dashboard as wd


class LogRotationMergeTests(unittest.TestCase):
    def test_resolve_live_file_first_then_yesterday(self):
        with tempfile.TemporaryDirectory() as td:
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            older_day = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
            live = os.path.join(td, "messages.log")
            older = os.path.join(td, f"messages.log.{older_day}")
            yday = os.path.join(td, f"messages.log.{yesterday}")
            with open(live, "w", encoding="utf-8") as f:
                f.write("x\n")
            with open(older, "w", encoding="utf-8") as f:
                f.write("y\n")
            with open(yday, "w", encoding="utf-8") as f:
                f.write("z\n")
            # Older rotation looks "fresher" on disk — calendar yesterday must win.
            os.utime(older, (2_000_000_000, 2_000_000_000))
            os.utime(yday, (1_000_000_000, 1_000_000_000))
            paths = amc._resolve_rotated_log_paths(td, "messages.log", max_backups=1)
            self.assertEqual(paths[0], live)
            self.assertEqual(paths[1], yday)

    def test_tail_merge_never_drops_live_lines(self):
        now = datetime.now().replace(microsecond=0)
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        today = now.strftime("%Y-%m-%d")
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "meshbot.log")
            rotated = os.path.join(td, f"meshbot.log.{yesterday}")
            with open(rotated, "w", encoding="utf-8") as f:
                for i in range(200):
                    f.write(
                        f"{yesterday} 22:{i % 60:02d}:01,000 |     INFO | OLD {i}\n"
                    )
            with open(live, "w", encoding="utf-8") as f:
                f.write(
                    f"{today} 00:15:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: Now\n"
                    f"{today} 00:16:01,000 |     INFO | Device:1 Sending DM: hi To: Bob\n"
                )
            paths = [live, rotated]
            # Tiny budget: old algorithm split 50/50 and could bury live if ordered wrong.
            merged = amc._tail_merged_log_paths(paths, max_lines=40)
            text = "".join(merged)
            self.assertIn("Sending DM: hi", text)
            self.assertIn("cmd': 'ping'", text)
            self.assertTrue(any(line.startswith(today) for line in merged))

    def test_parse_sees_today_commands_despite_huge_yesterday(self):
        now = datetime.now().replace(microsecond=0)
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        fresh = (now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory() as td:
            rotated = os.path.join(td, f"meshbot.log.{yesterday}")
            with open(rotated, "w", encoding="utf-8") as f:
                for i in range(3000):
                    f.write(
                        f"{yesterday} 23:00:01,000 |     INFO | Bot detected Commands "
                        "{'cmd': 'wx', 'from': 1} From: Old\n"
                    )
            current = os.path.join(td, "meshbot.log")
            with open(current, "w", encoding="utf-8") as f:
                f.write(
                    f"{fresh},000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: New\n"
                )
            open(os.path.join(td, "messages.log"), "w").close()
            stats = wd.parse_meshbot_log(current, max_lines=500)
            self.assertEqual(stats["command_counts"].get("ping"), 1)

    def test_messages_feed_includes_todays_dm(self):
        now = datetime.now().replace(microsecond=0)
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        fresh = (now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, f"messages.log.{yesterday}"), "w", encoding="utf-8") as f:
                for i in range(500):
                    f.write(
                        f"{yesterday} 23:10:{i % 60:02d},100 | Device:1 Channel:1|P | Old | msg{i}\n"
                    )
            with open(os.path.join(td, "messages.log"), "w", encoding="utf-8") as f:
                f.write(
                    f"{fresh},100 | Device:1 Channel:0|DM | Alice | DM | hello-now\n"
                )
            open(os.path.join(td, "meshbot.log"), "w").close()
            feed = amc.build_merged_message_feed(td, limit=50)
            texts = [str(e.get("text", "")) for e in feed]
            self.assertTrue(any("hello-now" in t for t in texts), texts[-5:])

    def test_both_today_and_yesterday_kept_for_24h(self):
        """Huge live file must not starve yesterday — both sides stay in the merge."""
        now = datetime.now().replace(microsecond=0)
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        t_yday = (now - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
        t_noise = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
        t_ping = (now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "meshbot.log")
            rotated = os.path.join(td, f"meshbot.log.{yesterday}")
            with open(rotated, "w", encoding="utf-8") as f:
                f.write(
                    f"{t_yday},000 |     INFO | Bot detected Commands "
                    "{'cmd': 'wx', 'from': 1} From: Yday\n"
                )
            with open(live, "w", encoding="utf-8") as f:
                for i in range(800):
                    f.write(
                        f"{t_noise},000 |     INFO | noise {i}\n"
                    )
                f.write(
                    f"{t_ping},000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: Today\n"
                )
            paths = amc._resolve_rotated_log_paths(td, "meshbot.log", max_backups=1)
            self.assertEqual(len(paths), 2)
            self.assertEqual(paths[0], live)
            self.assertTrue(paths[1].endswith(yesterday))
            merged = amc._tail_merged_log_paths(paths, max_lines=100)
            text = "".join(merged)
            self.assertIn("cmd': 'ping'", text)
            self.assertIn("cmd': 'wx'", text)


if __name__ == "__main__":
    unittest.main()