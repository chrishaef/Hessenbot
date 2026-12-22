#!/usr/bin/env python3
"""Fixture tests for modules.config_backup_prune (retention + harden, safe deletes)."""

from __future__ import annotations

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from modules import config_backup_prune as cbp


def _touch(path: Path, content: str = "x", mode: int = 0o644) -> Path:
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)
    return path


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class ConfigBackupPruneTests(unittest.TestCase):
    def test_keeps_last_two_per_kind_and_hardens(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "config.ini", "[webAdmin]\npassword = x\n", 0o600)
            bak = [
                _touch(root / "config.ini.bak.20240101-010101", "old1"),
                _touch(root / "config.ini.bak.20240201-010101", "old2"),
                _touch(root / "config.ini.bak.20240301-010101", "new1"),
                _touch(root / "config.ini.bak.20240401-010101", "new2"),
            ]
            hb = [
                _touch(root / "config.ini.hessenbot-20240101-020202", "h1"),
                _touch(root / "config.ini.hessenbot-20240201-020202", "h2"),
                _touch(root / "config.ini.hessenbot-20240301-020202", "h3"),
            ]
            legacy = [
                _touch(root / "config.bak", "l0"),
                _touch(root / "config.bak.20240101-030303", "l1"),
                _touch(root / "config.bak.20240201-030303", "l2"),
            ]
            short = _touch(root / "config.ini.bak", "short")
            work_new = _touch(root / "config_new.ini", "ref")
            work_log = _touch(root / "ini_merge_log.txt", "log")

            summary = cbp.prune_repo_config_backups(str(root), keep=2)
            self.assertEqual(summary.get("errors"), [])

            self.assertFalse(bak[0].exists())
            self.assertFalse(bak[1].exists())
            self.assertTrue(bak[2].exists())
            self.assertTrue(bak[3].exists())
            self.assertFalse(hb[0].exists())
            self.assertTrue(hb[1].exists())
            self.assertTrue(hb[2].exists())
            # legacy kind: config.bak + two stamped → keep newest two by stamp/mtime
            remaining_legacy = sorted(p.name for p in root.glob("config.bak*"))
            self.assertEqual(len(remaining_legacy), 2)
            self.assertTrue(short.exists())
            self.assertTrue(work_new.exists())
            self.assertTrue(work_log.exists())
            self.assertTrue((root / "config.ini").exists())

            for p in (
                bak[2],
                bak[3],
                hb[1],
                hb[2],
                short,
                work_new,
                work_log,
            ):
                if p.exists():
                    self.assertEqual(_mode(p), 0o600, msg=p.name)

            deleted = set(summary.get("deleted") or [])
            self.assertIn("config.ini.bak.20240101-010101", deleted)
            self.assertIn("config.ini.bak.20240201-010101", deleted)

    def test_foreign_files_and_protected_paths_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data = root / "data"
            data.mkdir()
            live = _touch(root / "config.ini", "live", 0o600)
            foreign = [
                _touch(root / "config.ini.backup", "nope"),
                _touch(root / "notes.bak.20240401-010101", "nope"),
                _touch(root / "config.template", "tmpl"),
                _touch(root / "users.db", "db"),
                _touch(data / "config.ini.bak.20240401-010101", "in-data"),
                _touch(data / "web_admin_users.db", "udb"),
            ]
            # One real backup to ensure prune still runs
            _touch(root / "config.ini.bak.20240401-010101", "real")
            _touch(root / "config.ini.bak.20240501-010101", "real2")
            _touch(root / "config.ini.bak.20240601-010101", "real3")

            cbp.prune_repo_config_backups(str(root), keep=2)

            self.assertTrue(live.exists())
            self.assertEqual(live.read_text(encoding="utf-8"), "live")
            for p in foreign:
                self.assertTrue(p.exists(), msg=str(p))
            # Third rotating bak removed, foreign untouched
            self.assertFalse((root / "config.ini.bak.20240401-010101").exists())
            self.assertTrue((root / "config.ini.bak.20240501-010101").exists())
            self.assertTrue((root / "config.ini.bak.20240601-010101").exists())

    def test_empty_dir_and_no_matching_patterns(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "README.md", "hi")
            summary = cbp.prune_repo_config_backups(str(root), keep=2)
            self.assertEqual(summary.get("errors"), [])
            self.assertEqual(summary.get("deleted"), [])
            self.assertTrue((root / "README.md").exists())

    def test_refuses_symlinks_and_outside_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = Path(tempfile.mkdtemp())
            try:
                target = _touch(outside / "secret.ini", "secret")
                link = root / "config.ini.bak.20240401-010101"
                os.symlink(target, link)
                self.assertFalse(cbp.is_safe_backup_candidate(str(link), str(root)))
                summary = cbp.prune_repo_config_backups(str(root), keep=0)
                self.assertTrue(link.exists())
                self.assertTrue(target.exists())
                self.assertEqual(summary.get("deleted"), [])
            finally:
                # cleanup outside dir
                try:
                    target.unlink()
                    outside.rmdir()
                except OSError:
                    pass

    def test_mtime_fallback_when_stamps_missing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = _touch(root / "config.ini.bak.old-a", "a")
            time.sleep(0.02)
            b = _touch(root / "config.ini.bak.old-b", "b")
            time.sleep(0.02)
            c = _touch(root / "config.ini.bak.old-c", "c")
            cbp.prune_repo_config_backups(str(root), keep=2)
            self.assertFalse(a.exists())
            self.assertTrue(b.exists())
            self.assertTrue(c.exists())
            self.assertEqual(_mode(b), 0o600)
            self.assertEqual(_mode(c), 0o600)

    def test_main_always_exits_zero(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(cbp.main([td]), 0)
            # Nonexistent root path still exits 0
            missing = str(Path(td) / "no-such-subdir-xyz")
            self.assertEqual(cbp.main([missing]), 0)

    def test_harden_secret_file_mode(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ref = _touch(root / "config.ini", "cfg", 0o600)
            bak = _touch(root / "config.ini.bak.20240401-010101", "b", 0o644)
            cbp.harden_secret_file(str(bak), ref_path=str(ref))
            self.assertEqual(_mode(bak), 0o600)


if __name__ == "__main__":
    unittest.main()
