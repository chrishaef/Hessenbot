#!/usr/bin/env python3
"""Security regressions for the legacy installer paths: install.sh, etc/install_service.sh, temp files.

install.sh cannot be run in a test. The location lookup is a marked block; the test cuts it out of the script
text and runs it in bash with a stub for curl.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_INSTALL = _ROOT / "install.sh"
_POSIX = os.name != "nt"
_SKIP = "braucht eine Unix-Shell (läuft im Container/CI)"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _block(script: Path, start: str, end: str) -> str:
    text = _text(script)
    a = text.index(start)
    b = text.index(end, a)
    return text[a:b]


def _bash(body: str, cwd: str, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": cwd, **(env or {})}
    return subprocess.run(
        ["bash", "-c", body], cwd=cwd, env=full_env, capture_output=True, text=True, check=False, timeout=60
    )


def _write_exe(path: str, body: str) -> None:
    Path(path).write_text(textwrap.dedent(body), encoding="utf-8")
    os.chmod(path, 0o755)


@unittest.skipUnless(_POSIX, _SKIP)
class InstallShLocationLookupTests(unittest.TestCase):
    """L12: the answer of ipinfo.io must not reach sed unless it is two plain numbers."""

    def _run(self, answer: str) -> tuple[str, str, str]:
        with tempfile.TemporaryDirectory() as td:
            bindir = os.path.join(td, "bin")
            os.makedirs(bindir)
            Path(td, "answer").write_text(answer, encoding="utf-8")
            _write_exe(os.path.join(bindir, "curl"), f'#!/bin/sh\ncat "{td}/answer"\n')
            Path(td, "config.ini").write_text("[location]\nlat = 48.50\nlon = -123.0\n", encoding="utf-8")
            block = _block(_INSTALL, "# update lat,long in config.ini", "# check if running on embedded")
            r = _bash(block, td, {"PATH": bindir + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")})
            self.assertEqual(r.returncode, 0, r.stderr)
            return Path(td, "config.ini").read_text(encoding="utf-8"), r.stdout, td

    def test_plain_coordinates_are_written(self):
        cfg, out, _ = self._run("50.1109,8.6821\n")
        self.assertIn("lat = 50.1109", cfg)
        self.assertIn("lon = 8.6821", cfg)
        cfg, _out, _ = self._run("-33.9,-151.2")
        self.assertIn("lat = -33.9", cfg)
        self.assertIn("lon = -151.2", cfg)

    def test_hostile_answers_never_reach_sed(self):
        for answer in (
            "1|e touch pwned #,2",
            "1,2|e touch pwned #",
            "50.1|g;e touch pwned;s|x|y,8.6",
            "50.1\n8.6",
            "<html>rate limited</html>",
            "50.1,8.6,extra|e touch pwned",
            "$(touch pwned),8.6",
            "50.1 ,8.6",
            "",
        ):
            with self.subTest(answer=answer):
                cfg, out, td = self._run(answer)
                self.assertEqual(cfg, "[location]\nlat = 48.50\nlon = -123.0\n")
                self.assertIn("Could not determine the location", out)


class ConfigModeAndTempFileTests(unittest.TestCase):
    def test_config_ini_is_owner_only_in_the_legacy_install_paths(self):
        service = _text(_ROOT / "etc" / "install_service.sh")
        self.assertIn('chmod 600 "$PROJECT_PATH/config.ini"', service)
        install = _text(_INSTALL)
        self.assertIn('chmod 600 "$program_path/config.ini"', install)
        for text in (service, install):
            self.assertNotRegex(text, r"chmod 66[46] [^\n]*config\.ini")

    def test_obs_key_download_uses_a_private_temp_directory(self):
        text = _text(_ROOT / "script" / "install" / "lib" / "meshtasticd.sh")
        self.assertIn('tmpdir="$(mktemp -d)"', text)
        self.assertNotIn('"$tmpkey.asc"', text)

    def test_bootstrap_does_not_suggest_a_fixed_name_in_tmp(self):
        self.assertNotIn("/tmp/hb-bootstrap.sh", _text(_ROOT / "bootstrap.sh"))


if __name__ == "__main__":
    unittest.main()
