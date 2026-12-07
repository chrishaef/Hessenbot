# Unit tests for activity chart message + ChUtil%/AirTx% series (no radio, no Flask).
# Run: python -m unittest modules.test_dashboard_activity_util -q
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import local_util as lu
from modules import web_dashboard as wd


class ActivityUtilSeriesTests(unittest.TestCase):
    def setUp(self):
        lu.reset_for_tests()

    def tearDown(self):
        lu.reset_for_tests()

    def test_hourly_chart_empfangen_gesendet(self):
        hourly_in = {
            "2026-12-07 10:00:00": 12,
            "2026-12-07 11:00:00": 8,
        }
        hourly_out = {
            "2026-12-07 10:00:00": 3,
            "2026-12-07 12:00:00": 5,
        }
        labels, recv, sent, ch, air = wd._activity_chart_series(hourly_in, hourly_out)
        self.assertEqual(len(labels), 3)
        self.assertEqual(recv, [12, 8, 0])
        self.assertEqual(sent, [3, 0, 5])
        self.assertEqual(ch, [None, None, None])
        self.assertTrue(labels[0].endswith("10:00"))

    def test_minute_chart_aligns_hourly_messages_and_util(self):
        hourly_in = {"2026-12-07 10:00:00": 40, "2026-12-07 11:00:00": 22}
        hourly_out = {"2026-12-07 10:00:00": 4}
        keys = [
            "2026-12-07 10:00:00",
            "2026-12-07 10:01:00",
            "2026-12-07 11:00:00",
        ]
        chutil = [12.5, 13.0, 9.0]
        airtx = [4.0, None, 2.5]
        labels, recv, sent, ch, air = wd._activity_chart_with_util(
            hourly_in, hourly_out, keys, chutil, airtx
        )
        self.assertEqual(labels[0], "07.12 10:00")
        self.assertEqual(recv, [40, None, 22])
        self.assertEqual(sent, [4, None, 0])
        self.assertEqual(ch, [12.5, 13.0, 9.0])
        self.assertEqual(air, [4.0, None, 2.5])

    def test_parse_counts_messages_not_all_log_lines(self):
        meshbot = [
            "2026-12-07 10:05:01,000 |     INFO | Device:1 ReceivedChannel: hi From: Alice\n",
            "2026-12-07 10:05:02,000 |     INFO | some reboot noise line that is not a message\n",
            "2026-12-07 10:06:01,000 |     INFO | Device:1 SendingChannel: reply\n",
            "2026-12-07 10:07:01,000 |     INFO | Device:1 Chunker1 SendingChannel: part\n",
            "2026-12-07 10:08:01,000 |     INFO | Device:1 Sending Multi-Chunk Message: long\n",
            "2026-12-07 10:09:01,000 |     INFO | Device:1 Sending DM: ping To: Bob\n",
        ]
        msglog = [
            "2026-12-07 10:05:01,100 | Device:1 Channel:1|Primary | Alice | hi\n",
            "2026-12-07 10:10:01,100 | Device:1 Channel:2|Secondary | Carol | yo\n",
            "2026-12-07 10:11:01,100 | Device:1 Channel:0|DM | Bob | DM | secret\n",
        ]
        with tempfile.TemporaryDirectory() as td:
            mesh_path = os.path.join(td, "meshbot.log")
            with open(mesh_path, "w", encoding="utf-8") as f:
                f.writelines(meshbot)
            with open(os.path.join(td, "messages.log"), "w", encoding="utf-8") as f:
                f.writelines(msglog)
            stats = wd.parse_meshbot_log(mesh_path)
        self.assertEqual(stats["hourly_msg_in"]["2026-12-07 10:00:00"], 3)
        # SendingChannel + Multi-Chunk + Sending DM; Chunker skipped
        self.assertEqual(stats["hourly_msg_out"]["2026-12-07 10:00:00"], 3)
        payload = wd._chart_payload(
            {
                "log": stats,
                "want_ack_on_dm": False,
                "dm_delivery_24h": {},
            }
        )
        self.assertIn(3, payload["activityInValues"])
        self.assertIn(3, payload["activityOutValues"])


if __name__ == "__main__":
    unittest.main()
