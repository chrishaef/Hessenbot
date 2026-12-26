#!/usr/bin/env python3
"""Security regressions for update.sh.

update.sh cannot be run in a test (it stops services, pulls and installs). The pieces that carry the fixes are
shell functions or marked blocks; the tests cut them out of the script text and run them in bash with stubs,
the way modules/test_update_hb_python.py does for the Python lookup.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_UPDATE = _ROOT / "update.sh"
_POSIX = os.name != "nt"
_SKIP = "braucht eine Unix-Shell mit echten Besitzern/Symlinks (läuft im Container/CI)"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _function(script: Path, name: str) -> str:
    m = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?\n\}}\n", _text(script), re.S | re.M)
    assert m, f"Funktion {name} nicht in {script.name} gefunden"
    return m.group(0)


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


def _other_user() -> str | None:
    if not _POSIX:
        return None
    import pwd

    for name in ("daemon", "nobody"):
        try:
            pwd.getpwnam(name)
            return name
        except KeyError:
            continue
    return None


def _write_exe(path: str, body: str) -> None:
    Path(path).write_text(textwrap.dedent(body), encoding="utf-8")
    os.chmod(path, 0o755)


class UpdateShTextTests(unittest.TestCase):
    def test_helpers_get_the_service_user_not_the_repo_owner(self):
        text = _text(_UPDATE)
        lines = [l for l in text.splitlines() if "install-helper" in l or "fail2ban-webadmin.sh install" in l]
        calls = [l for l in lines if l.lstrip().startswith("$SUDO bash")]
        self.assertEqual(len(calls), 4, calls)
        for line in calls:
            self.assertIn('--user "$HELPER_USER"', line)
            self.assertNotIn("stat -c", line)

    def test_pull_is_followed_by_one_hand_over_to_the_new_script(self):
        text = _text(_UPDATE)
        self.assertIn('reexec_if_updated "$OLD_COMMIT" "$NEW_COMMIT" "$@"', text)
        pull = text.index("git pull --ff-only")
        self.assertLess(pull, text.index('reexec_if_updated "$OLD_COMMIT"'))
        # the pulled script must not pull again
        self.assertRegex(text, r'if \[\[ -n "\$\{HB_UPDATE_REEXEC:-\}" \]\]; then\n\s+echo "Already pulled')

    def test_no_root_write_or_recursive_chown_through_links_in_logs(self):
        code = "\n".join(l for l in _text(_UPDATE).splitlines() if not l.lstrip().startswith("#"))
        self.assertNotRegex(code, r"chown -R\b")
        self.assertNotRegex(code, r"find logs\b")
        self.assertIn("pip_install_requirements", code)


@unittest.skipUnless(_POSIX, _SKIP)
class UpdateShFunctionTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        os.chmod(self.td, 0o755)
        self.repo = os.path.join(self.td, "repo")
        os.makedirs(os.path.join(self.repo, "logs"))
        self.bin = os.path.join(self.td, "bin")
        os.makedirs(self.bin)
        self.path = self.bin + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")

    def tearDown(self):
        self._td.cleanup()

    # --- M3: which account the root helpers trust -----------------------------------------------------------
    def _helper_user(self, systemctl_body: str) -> subprocess.CompletedProcess:
        _write_exe(os.path.join(self.bin, "systemctl"), systemctl_body)
        block = _block(_UPDATE, 'BOT_USER="meshbot"\nHELPER_USER=""', "# Append a durable marker")
        body = f'SUDO=""\nREPO_ROOT="{self.repo}"\n{block}\nprintf "BOT=%s HELPER=%s\\n" "$BOT_USER" "$HELPER_USER"\n'
        r = _bash(body, self.repo, {"PATH": self.path})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_helper_user_is_the_unit_user(self):
        r = self._helper_user(
            """\
            #!/bin/sh
            case "$1" in
              cat) exit 0 ;;
              show) echo svcuser ;;
            esac
            """
        )
        self.assertIn("BOT=svcuser HELPER=svcuser", r.stdout)
        self.assertNotIn("NOTE", r.stdout)

    def test_helper_user_is_root_when_the_unit_has_no_user(self):
        r = self._helper_user(
            """\
            #!/bin/sh
            case "$1" in
              cat) exit 0 ;;
              show) echo "" ;;
            esac
            """
        )
        self.assertIn("HELPER=root", r.stdout)

    def test_repo_owner_is_only_the_fallback_without_a_unit_and_is_announced(self):
        import pwd

        r = self._helper_user("#!/bin/sh\nexit 1\n")
        owner = pwd.getpwuid(os.stat(self.repo).st_uid).pw_name
        self.assertIn(f"HELPER={owner}", r.stdout)
        self.assertIn("NOTE: mesh_bot.service not found", r.stdout)
        self.assertIn(owner, r.stdout.split("NOTE:")[1])

    # --- M4: hand-over to the pulled script -----------------------------------------------------------------
    def _reexec(self, old: str, new: str, env: dict | None = None) -> subprocess.CompletedProcess:
        _write_exe(
            os.path.join(self.repo, "update.sh"),
            """\
            #!/bin/bash
            echo "second-run reexec=${HB_UPDATE_REEXEC:-} args=$*"
            """,
        )
        body = (
            f'REPO_ROOT="{self.repo}"\n{_function(_UPDATE, "reexec_if_updated")}\n'
            f'reexec_if_updated "{old}" "{new}" --no-merge extra\necho "first-run-continues"\n'
        )
        return _bash(body, self.repo, {"PATH": self.path, **(env or {})})

    def test_reexec_when_head_moved(self):
        r = self._reexec("aaaaaaa", "bbbbbbb")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("second-run reexec=1 args=--no-merge extra", r.stdout)
        self.assertNotIn("first-run-continues", r.stdout)

    def test_no_reexec_without_new_commits(self):
        r = self._reexec("aaaaaaa", "aaaaaaa")
        self.assertIn("first-run-continues", r.stdout)
        self.assertNotIn("second-run", r.stdout)

    def test_reexec_happens_only_once(self):
        r = self._reexec("aaaaaaa", "bbbbbbb", {"HB_UPDATE_REEXEC": "1"})
        self.assertIn("first-run-continues", r.stdout)
        self.assertNotIn("second-run", r.stdout)

    # --- H2: marker line in logs/meshbot.log ----------------------------------------------------------------
    def _marker(self, bot_user: str) -> subprocess.CompletedProcess:
        body = (
            f'BOT_USER="{bot_user}"\n{_function(_UPDATE, "append_update_marker")}\n'
            'append_update_marker "2026-01-01 00:00:00,000 |     INFO | System: update.sh finished"\n'
        )
        return _bash(body, self.repo, {"PATH": self.path})

    def test_marker_is_appended(self):
        r = self._marker("no-such-user-hb")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = Path(self.repo, "logs", "meshbot.log").read_text(encoding="utf-8")
        self.assertIn("update.sh finished", log)

    def test_marker_is_not_written_through_a_link(self):
        victim = os.path.join(self.td, "victim")
        Path(victim).write_text("keep\n", encoding="utf-8")
        os.symlink(victim, os.path.join(self.repo, "logs", "meshbot.log"))
        r = self._marker("no-such-user-hb")
        self.assertIn("WARN", r.stdout)
        self.assertEqual(Path(victim).read_text(encoding="utf-8"), "keep\n")

    def test_marker_does_not_create_a_file_behind_a_dangling_link(self):
        victim = os.path.join(self.td, "created")
        os.symlink(victim, os.path.join(self.repo, "logs", "meshbot.log"))
        self._marker("no-such-user-hb")
        self.assertFalse(os.path.exists(victim))

    def test_marker_is_not_written_when_logs_is_a_link(self):
        elsewhere = os.path.join(self.td, "elsewhere")
        os.makedirs(elsewhere)
        shutil.rmtree(os.path.join(self.repo, "logs"))
        os.symlink(elsewhere, os.path.join(self.repo, "logs"))
        self._marker("no-such-user-hb")
        self.assertEqual(os.listdir(elsewhere), [])

    @unittest.skipUnless(
        _POSIX and os.geteuid() == 0 and _other_user() and shutil.which("runuser"),
        "braucht root, runuser und ein zweites Konto",
    )
    def test_root_writes_the_marker_as_the_service_user(self):
        import pwd

        user = _other_user()
        r = self._marker(user)
        self.assertEqual(r.returncode, 0, r.stderr)
        st = os.stat(os.path.join(self.repo, "logs", "meshbot.log"))
        self.assertEqual(st.st_uid, pwd.getpwnam(user).pw_uid)

    # --- M4: pip with the rights of the venv owner -----------------------------------------------------------
    def _pip(self) -> str:
        venv_bin = os.path.join(self.repo, "venv", "bin")
        os.makedirs(venv_bin)
        who = os.path.join(self.repo, "venv", "who")
        _write_exe(os.path.join(venv_bin, "pip"), f'#!/bin/sh\nid -un > "{who}"\n')
        Path(venv_bin, "activate").write_text(f'PATH="{venv_bin}:$PATH"\n', encoding="utf-8")
        Path(self.repo, "requirements.txt").write_text("", encoding="utf-8")
        return who

    def _run_pip(self) -> subprocess.CompletedProcess:
        body = f'REPO_ROOT="{self.repo}"\n{_function(_UPDATE, "pip_install_requirements")}\npip_install_requirements\n'
        return _bash(body, self.repo, {"PATH": self.path})

    def test_pip_runs_as_the_invoking_user_for_an_own_venv(self):
        import pwd

        who = self._pip()
        r = self._run_pip()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(who).read_text(encoding="utf-8").strip(), pwd.getpwuid(os.geteuid()).pw_name)

    @unittest.skipUnless(
        _POSIX and os.geteuid() == 0 and _other_user() and shutil.which("runuser"),
        "braucht root, runuser und ein zweites Konto",
    )
    def test_root_runs_pip_as_the_venv_owner(self):
        who = self._pip()
        user = _other_user()
        for base, dirs, files in os.walk(os.path.join(self.repo, "venv")):
            shutil.chown(base, user)
            for name in files:
                shutil.chown(os.path.join(base, name), user)
        r = self._run_pip()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(Path(who).read_text(encoding="utf-8").strip(), user)
        self.assertIn(f"running pip as {user}", r.stdout)


if __name__ == "__main__":
    unittest.main()
