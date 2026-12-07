# Dashboard stats must include the previous meshbot.log after midnight rotation.
# Run: python -m unittest modules.test_dashboard_log_rotation -q
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import web_dashboard as wd


class DashboardLogRotationTests(unittest.TestCase):
    def test_top_commands_survive_midnight_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            # Yesterday's rotated file (TimedRotatingFileHandler naming).
            rotated = os.path.join(td, "meshbot.log.2026-12-07")
            with open(rotated, "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-07 23:50:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'wx', 'from': 1} From: Alice\n"
                    "2026-12-07 23:55:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'wx', 'from': 1} From: Bob\n"
                    "2026-12-07 23:58:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'help', 'from': 1} From: Carol\n"
                )
            # New day — nearly empty current log.
            current = os.path.join(td, "meshbot.log")
            with open(current, "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-08 00:01:01,000 |     INFO | System: Watchdog started\n"
                )
            # Also empty messages.log so inbound activity path does not fail.
            open(os.path.join(td, "messages.log"), "w", encoding="utf-8").close()

            stats = wd.parse_meshbot_log(current)
            counts = stats["command_counts"]
            self.assertEqual(counts.get("wx"), 2)
            self.assertEqual(counts.get("help"), 1)
            self.assertGreater(stats["log_lines"], 1)

    def test_current_only_when_no_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            current = os.path.join(td, "meshbot.log")
            with open(current, "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-08 00:10:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: Dave\n"
                )
            open(os.path.join(td, "messages.log"), "w", encoding="utf-8").close()
            stats = wd.parse_meshbot_log(current)
            self.assertEqual(stats["command_counts"].get("ping"), 1)

    def test_finds_rotation_in_local_backup(self):
        """update.sh parks meshbot.log.* under logs/.local_backup during pull."""
        with tempfile.TemporaryDirectory() as td:
            backup_dir = os.path.join(td, ".local_backup")
            os.makedirs(backup_dir)
            aside = os.path.join(backup_dir, "meshbot.log.2026-12-07.99999")
            with open(aside, "w", encoding="utf-8") as f:
                f.write(
                    "2026-12-07 23:40:01,000 |     INFO | Bot detected Commands "
                    "{'cmd': 'solar', 'from': 1} From: Eve\n"
                )
            current = os.path.join(td, "meshbot.log")
            with open(current, "w", encoding="utf-8") as f:
                f.write("2026-12-08 00:02:01,000 |     INFO | System: boot\n")
            open(os.path.join(td, "messages.log"), "w", encoding="utf-8").close()
            stats = wd.parse_meshbot_log(current)
            self.assertEqual(stats["command_counts"].get("solar"), 1)


if __name__ == "__main__":
    unittest.main()
