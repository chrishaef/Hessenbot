"""Leaderboard pickle: empty/corrupt file recovery + atomic save."""

from __future__ import annotations

import os
import pickle
import tempfile
import unittest
from unittest.mock import patch


class TestLeaderboardPickle(unittest.TestCase):
    def test_load_empty_file_starts_fresh_without_warning(self):
        from modules import system as sysmod

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "leaderboard.pkl")
            open(path, "wb").close()
            with patch.object(sysmod, "_mesh_leaderboard_pkl_path", return_value=path):
                with patch.object(sysmod, "sync_leaderboard_from_nodedb"):
                    with self.assertLogs(sysmod.logger, level="INFO") as cm:
                        sysmod.loadLeaderboard()
            self.assertTrue(any("empty" in r.getMessage().lower() for r in cm.records))
            self.assertFalse(os.path.exists(path))
            self.assertIsInstance(sysmod.meshLeaderboard, dict)

    def test_load_truncated_pickle_starts_fresh(self):
        from modules import system as sysmod

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "leaderboard.pkl")
            with open(path, "wb") as f:
                f.write(b"\x80\x04")  # truncated pickle header
            with patch.object(sysmod, "_mesh_leaderboard_pkl_path", return_value=path):
                with patch.object(sysmod, "sync_leaderboard_from_nodedb"):
                    with self.assertLogs(sysmod.logger, level="INFO") as cm:
                        sysmod.loadLeaderboard()
            self.assertTrue(
                any("unreadable" in r.getMessage().lower() for r in cm.records)
            )
            self.assertFalse(os.path.exists(path))

    def test_save_atomic_roundtrip(self):
        from modules import system as sysmod

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "leaderboard.pkl")
            with patch.object(sysmod, "_mesh_leaderboard_pkl_path", return_value=path):
                with patch.object(sysmod, "sync_leaderboard_from_nodedb"):
                    sysmod.initializeMeshLeaderboard()
                    sysmod.meshLeaderboard["nodeMessageCounts"] = {1: 9}
                    self.assertTrue(sysmod.saveLeaderboard())
                    self.assertTrue(os.path.isfile(path))
                    self.assertFalse(os.path.exists(path + ".tmp"))
                    with open(path, "rb") as f:
                        data = pickle.load(f)
                    self.assertEqual(data["nodeMessageCounts"], {1: 9})


if __name__ == "__main__":
    unittest.main()
