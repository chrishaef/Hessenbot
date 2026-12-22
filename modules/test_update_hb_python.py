#!/usr/bin/env python3
"""Regression: update.sh prefers venv/bin/python; sqlite3 ensure never hangs."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_UPDATE_SH = _ROOT / "update.sh"
_ENSURE_SH = _ROOT / "script" / "ensure_sqlite3_cli.sh"
_BASH = shutil.which("bash") or "/bin/bash"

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


def _chmod_x(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _write_exe(path: Path, body: str) -> None:
    path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    _chmod_x(path)


def _install_path_helpers(fake_bin: Path) -> None:
    """Minimal env/timeout so PATH can exclude /usr/bin (hides system sqlite3)."""
    if not (fake_bin / "env").exists():
        _write_exe(
            fake_bin / "env",
            """\
            #!/bin/bash
            while [[ "${1:-}" == *=* ]]; do
              export "$1"
              shift
            done
            exec "$@"
            """,
        )
    if not (fake_bin / "timeout").exists():
        _write_exe(
            fake_bin / "timeout",
            """\
            #!/bin/bash
            # timeout SECONDS CMD... — ignore duration, exec the rest.
            shift
            exec "$@"
            """,
        )


def _run_ensure(
    fake_bin: Path,
    *,
    sudo: str,
    env_extra: dict[str, str] | None = None,
    timeout_s: float = 8.0,
) -> subprocess.CompletedProcess[str]:
    """Source ensure_sqlite3_cli.sh with PATH limited to fake_bin (no system sqlite3)."""
    _install_path_helpers(fake_bin)
    env = os.environ.copy()
    env["PATH"] = str(fake_bin)
    env["SUDO"] = sudo
    if env_extra:
        env.update(env_extra)
    script = f"""
set -uo pipefail
# shellcheck source=/dev/null
source "{_ENSURE_SH}"
ensure_sqlite3_cli
"""
    return subprocess.run(
        [_BASH, "-c", script],
        text=True,
        capture_output=True,
        env=env,
        timeout=timeout_s,
        check=False,
    )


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

    def test_update_sh_wires_ensure_sqlite3(self):
        text = _UPDATE_SH.read_text(encoding="utf-8")
        self.assertIn("script/ensure_sqlite3_cli.sh", text)
        self.assertIn("ensure_sqlite3_cli", text)
        ensure = _ENSURE_SH.read_text(encoding="utf-8")
        self.assertIn('"$SUDO" -n', ensure)
        self.assertIn("DEBIAN_FRONTEND=noninteractive", ensure)
        self.assertIn("DPkg::Lock::Timeout=60", ensure)
        self.assertIn("WARN: could not install sqlite3 (non-fatal).", ensure)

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


class EnsureSqlite3CliTests(unittest.TestCase):
    """Behavioral checks: present / install ok / sudo denied — never hang."""

    def test_present_skips_apt(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td)
            _write_exe(fake / "sqlite3", "#!/bin/sh\nexit 0\n")
            # apt-get must not be invoked
            _write_exe(
                fake / "apt-get",
                """\
                #!/bin/sh
                echo "apt-get should not run" >&2
                exit 99
                """,
            )
            _write_exe(
                fake / "sudo",
                """\
                #!/bin/sh
                echo "sudo should not run" >&2
                exit 99
                """,
            )
            t0 = time.monotonic()
            proc = _run_ensure(fake, sudo="sudo")
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("sqlite3 present:", proc.stdout)
            self.assertNotIn("WARN:", proc.stdout)
            self.assertLess(elapsed, 5.0)

    def test_missing_install_ok_via_sudo_n(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td)
            marker = fake / "apt-args.txt"
            sqlite_path = fake / "sqlite3"
            _write_exe(
                fake / "sudo",
                """\
                #!/bin/bash
                # Mimic sudo -n: refuse without -n; with -n exec the rest.
                if [[ "${1:-}" != "-n" ]]; then
                  echo "sudo: a password is required" >&2
                  # Would hang without -n if reading a TTY; exit instead.
                  exit 1
                fi
                shift
                exec "$@"
                """,
            )
            _write_exe(
                fake / "apt-get",
                f"""\
                #!/bin/bash
                printf '%s\\n' "$*" > "{marker}"
                printf '%s\\n' '#!/bin/sh' 'exit 0' > "{sqlite_path}"
                chmod +x "{sqlite_path}"
                exit 0
                """,
            )
            t0 = time.monotonic()
            proc = _run_ensure(fake, sudo="sudo")
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("sqlite3 installed.", proc.stdout)
            self.assertNotIn("WARN:", proc.stdout)
            apt_args = marker.read_text(encoding="utf-8")
            self.assertIn("install", apt_args)
            self.assertIn("sqlite3", apt_args)
            self.assertIn("DPkg::Lock::Timeout=60", apt_args)
            self.assertLess(elapsed, 5.0)

    def test_missing_sudo_denied_warns_nonfatal(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td)
            # sudo -n fails immediately (no password / no NOPASSWD) — must not hang.
            _write_exe(
                fake / "sudo",
                """\
                #!/bin/bash
                if [[ "${1:-}" == "-n" ]]; then
                  echo "sudo: a password is required" >&2
                  exit 1
                fi
                # Interactive password path: sleep would hang the update — must not be reached.
                sleep 60
                exit 1
                """,
            )
            _write_exe(
                fake / "apt-get",
                """\
                #!/bin/sh
                echo "apt-get should not run when sudo -n fails" >&2
                exit 99
                """,
            )
            t0 = time.monotonic()
            proc = _run_ensure(fake, sudo="sudo")
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("WARN: could not install sqlite3 (non-fatal).", proc.stdout)
            self.assertLess(elapsed, 5.0)

    def test_missing_as_root_install_ok(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td)
            sqlite_path = fake / "sqlite3"
            _write_exe(
                fake / "apt-get",
                f"""\
                #!/bin/bash
                printf '%s\\n' '#!/bin/sh' 'exit 0' > "{sqlite_path}"
                chmod +x "{sqlite_path}"
                exit 0
                """,
            )
            _write_exe(
                fake / "sudo",
                """\
                #!/bin/sh
                echo "sudo must not run when SUDO is empty" >&2
                exit 99
                """,
            )
            proc = _run_ensure(fake, sudo="")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("sqlite3 installed.", proc.stdout)


if __name__ == "__main__":
    unittest.main()
