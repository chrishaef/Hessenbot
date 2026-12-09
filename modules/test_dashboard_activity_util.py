# Unit tests for activity chart message + ChUtil%/AirTx% series (no radio, no Flask).
# Run: python -m unittest modules.test_dashboard_activity_util -q
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import local_util as lu
from modules import web_dashboard as wd


class ActivityUtilSeriesTests(unittest.TestCase):
    def setUp(self):
        lu.reset_for_tests()

    def tearDown(self):
        lu.reset_for_tests()

    def test_hourly_chart_empfangen_gesendet(self):
        end = datetime(2026, 12, 7, 12, 30, 0)
        hourly_in = {
            "2026-12-07 10:00:00": 12,
            "2026-12-07 11:00:00": 8,
        }
        hourly_out = {
            "2026-12-07 10:00:00": 3,
            "2026-12-07 12:00:00": 5,
        }
        labels, recv, sent, ch, air = wd._activity_chart_series(
            hourly_in, hourly_out, hours=3, end=end
        )
        self.assertEqual(len(labels), 3)
        self.assertEqual(recv, [12, 8, 0])
        self.assertEqual(sent, [3, 0, 5])
        self.assertEqual(ch, [None, None, None])
        self.assertTrue(labels[0].endswith("10:00"))

    def test_hourly_chart_fills_continuous_24h(self):
        end = datetime(2026, 12, 8, 3, 10, 0)
        hourly_in = {"2026-12-08 02:00:00": 4}
        labels, recv, sent, _ch, _air = wd._activity_chart_series(
            hourly_in, {}, hours=24, end=end
        )
        self.assertEqual(len(labels), 24)
        self.assertEqual(labels[0], "07.12 04:00")
        self.assertEqual(labels[-1], "08.12 03:00")
        self.assertEqual(sum(recv), 4)
        self.assertEqual(recv[-2], 4)

    def test_minute_chart_aligns_hourly_messages_and_util(self):
        hourly_in = {"2026-12-07 10:00:00": 40, "2026-12-07 11:00:00": 22}
        hourly_out = {"2026-12-07 10:00:00": 4}
        keys = [
            "2026-12-07 10:00:00",
            "2026-12-07 10:01:00",
            "2026-12-07 10:02:00",
            "2026-12-07 10:03:00",
            "2026-12-07 10:04:00",
            "2026-12-07 11:00:00",
        ]
        chutil = [10.0, 20.0, 30.0, None, 40.0, 9.0]
        airtx = [4.0, None, 2.5, 1.0, 1.5, 2.0]
        labels, recv, sent, ch, air = wd._activity_chart_with_util(
            hourly_in, hourly_out, keys, chutil, airtx
        )
        self.assertEqual(labels[0], "07.12 10:00")
        self.assertEqual(recv, [40, None, None, None, None, 22])
        self.assertEqual(sent, [4, None, None, None, None, 0])
        # 5-minute bucket avg of [10,20,30,None,40] → 25.0 on last slot; lone 9.0 next.
        self.assertEqual(ch, [None, None, None, None, 25.0, 9.0])
        self.assertEqual(air, [4.0, None, 2.5, 1.0, 1.5, 2.0])

    def test_bucket_avg_series(self):
        self.assertEqual(
            wd._bucket_avg_series([1.0, 3.0, 5.0, 7.0], bucket=2),
            [None, 2.0, None, 6.0],
        )
        self.assertEqual(wd._bucket_avg_series([None, None], bucket=2), [None, None])

    def test_parse_counts_messages_not_all_log_lines(self):
        # Pin mid-hour so t(20) stays in the same hour (avoids flake near :00).
        now = datetime.now().replace(minute=40, second=0, microsecond=0)
        hour = now.replace(minute=0, second=0)
        t = lambda m: (now - timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
        meshbot = [
            f"{t(20)},000 |     INFO | Device:1 ReceivedChannel: hi From: Alice\n",
            f"{t(19)},000 |     INFO | some reboot noise line that is not a message\n",
            f"{t(18)},000 |     INFO | Device:1 SendingChannel: reply\n",
            f"{t(17)},000 |     INFO | Device:1 Chunker1 SendingChannel: part\n",
            f"{t(16)},000 |     INFO | Device:1 Sending Multi-Chunk Message: long\n",
            f"{t(15)},000 |     INFO | Device:1 Sending DM: ping To: Bob\n",
        ]
        msglog = [
            f"{t(20)},100 | Device:1 Channel:1|Primary | Alice | hi\n",
            f"{t(10)},100 | Device:1 Channel:2|Secondary | Carol | yo\n",
            f"{t(5)},100 | Device:1 Channel:0|DM | Bob | DM | secret\n",
        ]
        hour_key = hour.strftime("%Y-%m-%d %H:00:00")
        with tempfile.TemporaryDirectory() as td:
            mesh_path = os.path.join(td, "meshbot.log")
            with open(mesh_path, "w", encoding="utf-8") as f:
                f.writelines(meshbot)
            with open(os.path.join(td, "messages.log"), "w", encoding="utf-8") as f:
                f.writelines(msglog)
            stats = wd.parse_meshbot_log(mesh_path)
        self.assertEqual(stats["hourly_msg_in"].get(hour_key), 3)
        # SendingChannel + Multi-Chunk + Sending DM; Chunker skipped
        self.assertEqual(stats["hourly_msg_out"].get(hour_key), 3)
        payload = wd._chart_payload(
            {
                "log": stats,
                "want_ack_on_dm": False,
                "dm_delivery_24h": {},
            }
        )
        self.assertEqual(len(payload["activityLabels"]), 24)
        self.assertIn(3, payload["activityInValues"])
        self.assertIn(3, payload["activityOutValues"])

    def test_parse_drops_stats_older_than_24h(self):
        old = (datetime.now() - timedelta(hours=30)).strftime("%Y-%m-%d %H:%M:%S")
        fresh = (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory() as td:
            mesh_path = os.path.join(td, "meshbot.log")
            with open(mesh_path, "w", encoding="utf-8") as f:
                f.write(
                    f"{old},000 |     INFO | Bot detected Commands "
                    "{'cmd': 'wx', 'from': 1} From: Old\n"
                    f"{fresh},000 |     INFO | Bot detected Commands "
                    "{'cmd': 'ping', 'from': 1} From: New\n"
                )
            open(os.path.join(td, "messages.log"), "w").close()
            stats = wd.parse_meshbot_log(mesh_path)
        self.assertEqual(stats["command_counts"].get("ping"), 1)
        self.assertNotIn("wx", stats["command_counts"])


if __name__ == "__main__":
    unittest.main()
