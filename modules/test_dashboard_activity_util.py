# Unit tests for activity chart ChUtil%/AirTx% series (no radio, no Flask).
# Run: python -m unittest modules.test_dashboard_activity_util -q
import os
import sys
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

    def test_hourly_chart_without_util_samples(self):
        hourly = {
            "2026-12-07 10:00:00": 12,
            "2026-12-07 11:00:00": 8,
            "2026-12-07 12:00:00": 20,
        }
        labels, values, ch, air = wd._activity_chart_series(hourly)
        self.assertEqual(len(labels), 3)
        self.assertEqual(values, [12, 8, 20])
        self.assertEqual(ch, [None, None, None])
        self.assertEqual(air, [None, None, None])
        self.assertTrue(labels[0].endswith("10:00"))

    def test_minute_chart_aligns_hourly_log_and_util(self):
        hourly = {"2026-12-07 10:00:00": 40, "2026-12-07 11:00:00": 22}
        keys = [
            "2026-12-07 10:00:00",
            "2026-12-07 10:01:00",
            "2026-12-07 11:00:00",
        ]
        chutil = [12.5, 13.0, 9.0]
        airtx = [4.0, None, 2.5]
        labels, values, ch, air = wd._activity_chart_with_util(
            hourly, keys, chutil, airtx
        )
        self.assertEqual(labels[0], "07.12 10:00")
        self.assertEqual(values, [40, None, 22])
        self.assertEqual(ch, [12.5, 13.0, 9.0])
        self.assertEqual(air, [4.0, None, 2.5])

    def test_chart_payload_uses_live_util_series(self):
        lu.record_sample_for_tests("2026-12-07 10:00:00", 15.0, 5.0)
        lu.record_sample_for_tests("2026-12-07 10:01:00", 16.5, 5.5)
        end = datetime.strptime("2026-12-07 10:01:00", "%Y-%m-%d %H:%M:%S").timestamp()
        # Patch util_series window end via record + direct payload path
        series = lu.util_series(minutes=2, now=end)
        self.assertTrue(series["has_samples"])
        labels, values, ch, air = wd._activity_chart_with_util(
            {"2026-12-07 10:00:00": 7},
            series["keys"],
            series["chutil"],
            series["airtx"],
        )
        self.assertEqual(len(labels), 2)
        self.assertIn(15.0, ch)
        self.assertIn(5.0, air)
        payload = {
            "activityLabels": labels,
            "activityValues": values,
            "activityChUtilValues": ch,
            "activityAirTxValues": air,
        }
        self.assertEqual(
            len(payload["activityLabels"]), len(payload["activityChUtilValues"])
        )


if __name__ == "__main__":
    unittest.main()
