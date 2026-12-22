# Unit tests for local bot ChUtil%/AirTx% minute sampler (no radio).
# Run: python -m unittest modules.test_local_util -q
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import local_util as lu


class _FakeConnected:
    def is_set(self):
        return True


class LocalUtilSamplerTests(unittest.TestCase):
    def setUp(self):
        lu.reset_for_tests()

    def tearDown(self):
        lu.reset_for_tests()

    def _system(self, ch=12.5, air=4.0, node_num=0xABCDE):
        node_key = f"!{node_num:08x}"
        iface = SimpleNamespace(
            isConnected=_FakeConnected(),
            nodes={
                node_key: {
                    "deviceMetrics": {
                        "channelUtilization": ch,
                        "airUtilTx": air,
                    }
                }
            },
            getMyNodeInfo=lambda: {"num": node_num},
        )
        sm = SimpleNamespace()
        for i in range(1, 10):
            setattr(sm, f"interface{i}_enabled", i == 1)
            setattr(sm, f"interface{i}", iface if i == 1 else None)
            setattr(sm, f"myNodeNum{i}", node_num if i == 1 else None)
        return sm

    def test_read_bot_util_from_device_metrics(self):
        pair = lu.read_bot_util(self._system(18.25, 6.5))
        self.assertEqual(pair, (18.25, 6.5))

    def test_sample_once_per_minute(self):
        sm = self._system()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "local_util.json")
            with patch.object(lu, "_path", return_value=path):
                self.assertTrue(lu.sample_local_util(sm, now=1_000_000.0))
                self.assertFalse(lu.sample_local_util(sm, now=1_000_010.0))
                self.assertTrue(lu.sample_local_util(sm, now=1_000_060.0))

    def test_util_series_dense_with_gaps(self):
        lu.record_sample_for_tests("2026-12-07 10:00:00", 11.0, 2.0)
        lu.record_sample_for_tests("2026-12-07 10:02:00", 14.0, 3.5)
        # end at 10:02
        series = lu.util_series(minutes=3, now=datetime_ts("2026-12-07 10:02:30"))
        self.assertTrue(series["has_samples"])
        self.assertEqual(series["keys"], [
            "2026-12-07 10:00:00",
            "2026-12-07 10:01:00",
            "2026-12-07 10:02:00",
        ])
        self.assertEqual(series["chutil"], [11.0, None, 14.0])
        self.assertEqual(series["airtx"], [2.0, None, 3.5])

    def test_no_interface_returns_none(self):
        sm = SimpleNamespace()
        for i in range(1, 10):
            setattr(sm, f"interface{i}_enabled", False)
            setattr(sm, f"interface{i}", None)
        self.assertIsNone(lu.read_bot_util(sm))
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "local_util.json")
            with patch.object(lu, "_path", return_value=path):
                self.assertFalse(lu.sample_local_util(sm, now=1_000_000.0))

    def test_persist_roundtrip_across_reset(self):
        sm = self._system(21.5, 3.25)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "local_util.json")
            with patch.object(lu, "_path", return_value=path):
                self.assertTrue(lu.sample_local_util(sm, now=1_700_000_000.0))
                self.assertTrue(os.path.isfile(path))
                self.assertFalse(os.path.exists(path + ".tmp"))
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                self.assertIn("chutil", raw)
                self.assertIn("airtx", raw)
                lu.reset_for_tests()
                series = lu.util_series(minutes=3, now=1_700_000_000.0)
                self.assertTrue(series["has_samples"])
                self.assertIn(21.5, series["chutil"])
                self.assertIn(3.25, series["airtx"])

    def test_corrupt_load_does_not_clobber(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "local_util.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not-json")
            with patch.object(lu, "_path", return_value=path):
                lu.ensure_loaded(now=1_700_000_000.0)
                self.assertTrue(lu._load_failed)
                lu._dirty = True
                self.assertFalse(lu.save_local_util())
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(f.read(), "{not-json")

    def test_empty_file_from_touch_is_not_corrupt(self):
        """set-permissions.sh used to `touch` local_util.json → empty file."""
        sm = self._system(15.0, 2.5)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "local_util.json")
            open(path, "w").close()
            with patch.object(lu, "_path", return_value=path):
                lu.ensure_loaded(now=1_700_000_000.0)
                self.assertFalse(lu._load_failed)
                self.assertFalse(lu.util_series(minutes=3, now=1_700_000_000.0)["has_samples"])
                self.assertTrue(lu.sample_local_util(sm, now=1_700_000_000.0))
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                self.assertTrue(raw.get("chutil"))
                lu.reset_for_tests()
                series = lu.util_series(minutes=3, now=1_700_000_000.0)
                self.assertTrue(series["has_samples"])
                self.assertIn(15.0, series["chutil"])

    def test_load_prunes_older_than_24h(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "local_util.json")
            old_key = "2020-01-01 12:00:00"
            fresh_key = "2026-12-09 12:00:00"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "chutil": {old_key: 9.0, fresh_key: 11.0},
                        "airtx": {old_key: 1.0, fresh_key: 2.0},
                    },
                    f,
                )
            with patch.object(lu, "_path", return_value=path):
                series = lu.util_series(
                    minutes=3, now=datetime_ts("2026-12-09 12:00:30")
                )
                self.assertEqual(series["chutil"][-1], 11.0)
                self.assertNotIn(old_key, lu._chutil)


def datetime_ts(s: str) -> float:
    from datetime import datetime

    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


if __name__ == "__main__":
    unittest.main()
