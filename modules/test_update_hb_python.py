#!/usr/bin/env python3
"""Regression: update.sh prefers venv/bin/python over system python3."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_UPDATE_SH = _ROOT / "update.sh"

# Same resolution order as update.sh (keep in sync when changing the script).
_RESOLVE_SNIPPET = r"""
REPO_ROOT="$1"
if [[ -x "$REPO_ROOT/venv/bin/python" ]]; then
    HB_PYTHON="$REPO_ROOT/venv/bin/python"
elif [[ -x "$REPO_ROOT/venv/bin/python3" ]]; then
    HB_PYTHON="$REPO_ROOT/venv/bin/python3"
else
    HB_PYTHON="$(command -v python3 || true)"
fi
printf '%s\n' "$HB_PYTHON"
"""


def _resolve(repo: Path) -> str:
    out = subprocess.check_output(
        ["bash", "-c", _RESOLVE_SNIPPET, "_", str(repo)],
        text=True,
    )
    return out.strip()


class UpdateHbPythonTests(unittest.TestCase):
    def test_update_sh_defines_hb_python_and_uses_it(self):
        text = _UPDATE_SH.read_text(encoding="utf-8")
        self.assertIn('HB_PYTHON="$REPO_ROOT/venv/bin/python"', text)
        self.assertIn('"$HB_PYTHON" script/configMerge.py', text)
        self.assertIn('"$HB_PYTHON" -m modules.config_backup_prune', text)
        self.assertIn('"$HB_PYTHON" -m modules.bootstrap_pw_migrate', text)
        # Must not call bare python3 for those three helpers anymore.
        self.assertNotIn("python3 script/configMerge.py", text)
        self.assertNotIn("python3 -m modules.config_backup_prune", text)
        self.assertNotIn("python3 -m modules.bootstrap_pw_migrate", text)

    def test_update_sh_ensures_sqlite3_nonfatal(self):
        text = _UPDATE_SH.read_text(encoding="utf-8")
        self.assertIn("command -v sqlite3", text)
        self.assertIn("apt-get install -y --no-install-recommends sqlite3", text)
        self.assertIn("WARN: could not install sqlite3 (non-fatal).", text)

    def test_prefers_venv_python_over_system(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            venv_bin = root / "venv" / "bin"
            venv_bin.mkdir(parents=True)
            vpy = venv_bin / "python"
            vpy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            vpy.chmod(vpy.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            chosen = _resolve(root)
            self.assertEqual(os.path.normpath(chosen), os.path.normpath(str(vpy)))

    def test_falls_back_to_python3_without_venv(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            chosen = _resolve(root)
            self.assertTrue(chosen)
            self.assertTrue(os.path.isfile(chosen) or os.path.islink(chosen))
            # Should be the system interpreter, not a missing venv path.
            self.assertNotIn("/venv/bin/", chosen)


if __name__ == "__main__":
    unittest.main()
