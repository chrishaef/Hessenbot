#!/usr/bin/env python3
"""Security regressions for the fail2ban deny list of the web admin.

fail2ban's ban action runs as root. Its list, lock and temp file used to live in logs/, which belongs to the
bot user: a planted link made root write to any file. The list now lives in a root-owned directory the bot can
only read; the installer migrates an existing list and no longer creates or re-modes files in logs/ as root
through a link.

Shell-driven tests are skipped on Windows; the installer tests with fail2ban present need root.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_INSTALLER = _HERE / "fail2ban-webadmin.sh"
_ACTION = _HERE / "fail2ban" / "action.d" / "hessenbot-webadmin-deny.conf"
_POSIX = os.name != "nt"
_SKIP = "braucht Unix-Besitzer, -Modi und -Symlinks (läuft im Container/CI)"


def _service_user() -> str | None:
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


def _action_commands() -> dict[str, str]:
    out = {}
    for line in _ACTION.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(actionban|actionunban)\s*=\s*(.+)$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


class ActionTextTests(unittest.TestCase):
    def test_action_keeps_everything_next_to_the_list_and_uses_mktemp(self):
        cmds = _action_commands()
        self.assertEqual(set(cmds), {"actionban", "actionunban"})
        self.assertIn("mktemp", cmds["actionunban"])
        self.assertNotIn(".tmp", cmds["actionunban"])
        for cmd in cmds.values():
            self.assertNotIn("mkdir", cmd)
            self.assertNotIn("touch", cmd)
            self.assertIn('[ ! -L "$f" ]', cmd)
            # fail2ban reads the file with ConfigParser interpolation: a bare % would break it
            self.assertNotIn("%", cmd)

    def test_installer_puts_the_list_into_a_root_owned_directory(self):
        text = _INSTALLER.read_text(encoding="utf-8")
        self.assertIn('DENY_DIR="${HB_FAIL2BAN_DENY_DIR:-/var/lib/hessenbot-fail2ban}"', text)
        self.assertRegex(text, r"deny_path\(\) \{ printf '%s/web_auth_deny\.list' \"\$DENY_DIR\"; \}")
        self.assertNotIn("touch ", "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#")))


@unittest.skipUnless(_POSIX and os.path.exists("/usr/bin/flock") and os.path.exists("/bin/bash"), _SKIP)
class ActionCommandTests(unittest.TestCase):
    """Runs the ban/unban command lines the way fail2ban does (sh -c, tags substituted)."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self.deny_dir = os.path.join(self.td, "deny")
        os.makedirs(self.deny_dir)
        self.deny = os.path.join(self.deny_dir, "web_auth_deny.list")
        Path(self.deny).write_text("", encoding="utf-8")
        os.chmod(self.deny, 0o640)
        self.cmds = _action_commands()

    def tearDown(self):
        self._td.cleanup()

    def _do(self, which: str, ip: str) -> subprocess.CompletedProcess:
        cmd = self.cmds[which].replace("__DENY_FILE__", self.deny).replace("<ip>", ip)
        return subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, check=False, timeout=30)

    def _list(self) -> list[str]:
        return Path(self.deny).read_text(encoding="utf-8").split()

    def test_ban_and_unban_roundtrip_keeps_mode(self):
        self.assertEqual(self._do("actionban", "203.0.113.5").returncode, 0)
        self.assertEqual(self._do("actionban", "203.0.113.5").returncode, 0)
        self.assertEqual(self._do("actionban", "2001:db8::1").returncode, 0)
        self.assertEqual(self._list(), ["203.0.113.5", "2001:db8::1"])
        r = self._do("actionunban", "203.0.113.5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._list(), ["2001:db8::1"])
        self.assertEqual(stat.S_IMODE(os.stat(self.deny).st_mode), 0o640)
        r = self._do("actionunban", "2001:db8::1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._list(), [])
        left = sorted(os.listdir(self.deny_dir))
        self.assertEqual(left, ["web_auth_deny.list", "web_auth_deny.list.lock"])

    def test_unban_does_not_write_through_a_planted_tmp_link(self):
        victim = os.path.join(self.td, "victim")
        Path(victim).write_text("keep\n", encoding="utf-8")
        Path(self.deny).write_text("203.0.113.5\n* * * * * root evil\n", encoding="utf-8")
        os.symlink(victim, self.deny + ".tmp")
        self._do("actionunban", "203.0.113.5")
        self.assertEqual(Path(victim).read_text(encoding="utf-8"), "keep\n")

    def test_ban_refuses_a_list_that_is_a_link(self):
        victim = os.path.join(self.td, "victim")
        Path(victim).write_text("keep\n", encoding="utf-8")
        os.unlink(self.deny)
        os.symlink(victim, self.deny)
        r = self._do("actionban", "203.0.113.5")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(Path(victim).read_text(encoding="utf-8"), "keep\n")
        self._do("actionunban", "203.0.113.5")
        self.assertEqual(Path(victim).read_text(encoding="utf-8"), "keep\n")

    def test_ban_does_not_create_a_missing_list(self):
        os.unlink(self.deny)
        r = self._do("actionban", "203.0.113.5")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.deny))


@unittest.skipUnless(_POSIX, _SKIP)
class InstallerWithoutFail2banTests(unittest.TestCase):
    def _run(self, repo: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "FAIL2BAN_DIR": os.path.join(repo, "no-fail2ban-dir"), "PATH": "/usr/bin:/bin"}
        return subprocess.run(
            ["bash", str(_INSTALLER), "install", "--repo", repo],
            capture_output=True, text=True, check=False, env=env, timeout=60,
        )

    def test_files_in_logs_are_created_but_links_are_not_followed(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            logs = os.path.join(repo, "logs")
            os.makedirs(logs)
            r = self._run(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.isfile(os.path.join(logs, "web_auth.log")))
            self.assertTrue(os.path.isfile(os.path.join(logs, "web_auth_deny.list")))

            for name in ("web_auth.log", "web_auth_deny.list"):
                os.unlink(os.path.join(logs, name))
                victim = os.path.join(td, "victim-" + name)
                os.symlink(victim, os.path.join(logs, name))
            r = self._run(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            for name in ("web_auth.log", "web_auth_deny.list"):
                self.assertFalse(os.path.exists(os.path.join(td, "victim-" + name)), "über den Link angelegt")

    def test_existing_victim_behind_a_link_keeps_its_mode(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            logs = os.path.join(repo, "logs")
            os.makedirs(logs)
            victim = os.path.join(td, "shadow")
            Path(victim).write_text("root:x\n", encoding="utf-8")
            os.chmod(victim, 0o600)
            os.symlink(victim, os.path.join(logs, "web_auth.log"))
            r = self._run(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o600)


@unittest.skipUnless(
    _POSIX and os.geteuid() == 0 and _service_user() and shutil.which("runuser"),
    "braucht root, runuser und ein zweites Konto (läuft im Container/CI als root)",
)
class InstallerWithFail2banTests(unittest.TestCase):
    """fail2ban-client is a stub on PATH; nothing outside the temp directory is written."""

    def setUp(self):
        import pwd

        self.user = _service_user()
        entry = pwd.getpwnam(self.user)
        self.uid, self.gid = entry.pw_uid, entry.pw_gid
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        os.chmod(self.td, 0o755)
        self.repo = os.path.join(self.td, "repo")
        self.logs = os.path.join(self.repo, "logs")
        os.makedirs(self.logs)
        shutil.chown(self.logs, self.user)
        self.f2b = os.path.join(self.td, "fail2ban")
        os.makedirs(self.f2b)
        bindir = os.path.join(self.td, "bin")
        os.makedirs(bindir)
        for name in ("fail2ban-client", "systemctl"):
            stub = os.path.join(bindir, name)
            Path(stub).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            os.chmod(stub, 0o755)
        self.deny_dir = os.path.join(self.td, "var", "hessenbot-fail2ban")
        self.deny = os.path.join(self.deny_dir, "web_auth_deny.list")
        self.env = {
            **os.environ,
            "FAIL2BAN_DIR": self.f2b,
            "HB_FAIL2BAN_DENY_DIR": self.deny_dir,
            "PATH": bindir + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
        }

    def tearDown(self):
        self._td.cleanup()

    def _install(self, *extra: str) -> subprocess.CompletedProcess:
        r = subprocess.run(
            ["bash", str(_INSTALLER), "install", "--repo", self.repo, "--user", self.user, *extra],
            capture_output=True, text=True, check=False, env=self.env, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_list_is_root_owned_and_readable_by_the_bot_group_only(self):
        self._install()
        d = os.stat(self.deny_dir)
        self.assertEqual((d.st_uid, d.st_gid, stat.S_IMODE(d.st_mode)), (0, self.gid, 0o750))
        f = os.stat(self.deny)
        self.assertEqual((f.st_uid, f.st_gid, stat.S_IMODE(f.st_mode)), (0, self.gid, 0o640))
        action = Path(self.f2b, "action.d", "hessenbot-webadmin-deny.conf").read_text(encoding="utf-8")
        self.assertIn(self.deny, action)
        self.assertNotIn("__DENY_FILE__", action)
        self.assertNotIn(self.logs, action)
        # the bot user can read the list but cannot write it or the directory
        can_read = subprocess.run(["runuser", "-u", self.user, "--", "cat", self.deny], capture_output=True)
        self.assertEqual(can_read.returncode, 0, can_read.stderr)
        can_write = subprocess.run(
            ["runuser", "-u", self.user, "--", "sh", "-c", f': >> "{self.deny}" || : > "{self.deny_dir}/x"'],
            capture_output=True,
        )
        self.assertNotEqual(can_write.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.deny_dir, "x")))

    def test_old_list_is_migrated_and_only_addresses_are_taken_over(self):
        legacy = os.path.join(self.logs, "web_auth_deny.list")
        Path(legacy).write_text(
            "203.0.113.5\n* * * * * root touch /tmp/pwned\n$(id)\n2001:db8::1\n\n203.0.113.5\n# note\n",
            encoding="utf-8",
        )
        Path(legacy + ".lock").write_text("", encoding="utf-8")
        self._install()
        self.assertEqual(Path(self.deny).read_text(encoding="utf-8").split("\n"), ["203.0.113.5", "2001:db8::1", ""])
        self.assertFalse(os.path.lexists(legacy))
        self.assertFalse(os.path.lexists(legacy + ".lock"))
        # second run keeps the list
        self._install()
        self.assertEqual(Path(self.deny).read_text(encoding="utf-8").split(), ["203.0.113.5", "2001:db8::1"])

    def test_links_in_logs_are_removed_or_skipped_not_followed(self):
        victims = {}
        for name in ("web_auth_deny.list", "web_auth_deny.list.tmp", "web_auth_deny.list.lock", "web_auth.log"):
            victim = os.path.join(self.td, "victim-" + name)
            Path(victim).write_text("198.51.100.9\n", encoding="utf-8")
            os.chmod(victim, 0o600)
            os.symlink(victim, os.path.join(self.logs, name))
            victims[name] = victim
        self._install()
        for name, victim in victims.items():
            st = os.stat(victim)
            self.assertEqual((st.st_uid, stat.S_IMODE(st.st_mode)), (0, 0o600), name)
            self.assertEqual(Path(victim).read_text(encoding="utf-8"), "198.51.100.9\n", name)
        self.assertEqual(Path(self.deny).read_text(encoding="utf-8"), "", "Inhalt hinter einem Link übernommen")
        self.assertFalse(os.path.lexists(os.path.join(self.logs, "web_auth_deny.list")))

    def test_auth_log_is_created_by_the_owner_of_logs(self):
        self._install()
        st = os.stat(os.path.join(self.logs, "web_auth.log"))
        self.assertEqual(st.st_uid, self.uid)

    def test_uninstall_removes_the_list(self):
        self._install()
        r = subprocess.run(
            ["bash", str(_INSTALLER), "uninstall"], capture_output=True, text=True, check=False, env=self.env
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.deny_dir))


class BotReadsBothListsTests(unittest.TestCase):
    def setUp(self):
        try:
            from modules import web_security
        except ImportError as exc:  # Flask is not installed in the bare installer CI container
            self.skipTest(f"modules.web_security nicht importierbar: {exc}")
        self.ws = web_security

    def test_default_location_is_the_root_owned_directory(self):
        self.assertEqual(self.ws.SYSTEM_DENY_LIST, "/var/lib/hessenbot-fail2ban/web_auth_deny.list")

    def test_ip_is_denied_from_either_list(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            system = os.path.join(td, "system.list")
            log_dir = os.path.join(td, "logs")
            os.makedirs(log_dir)
            Path(system).write_text("203.0.113.5\n", encoding="utf-8")
            Path(log_dir, "web_auth_deny.list").write_text("198.51.100.7\n", encoding="utf-8")
            with patch.object(self.ws, "SYSTEM_DENY_LIST", system):
                self.assertTrue(self.ws.is_ip_denied("203.0.113.5", log_dir=log_dir))
                self.assertTrue(self.ws.is_ip_denied("198.51.100.7", log_dir=log_dir))
                self.assertFalse(self.ws.is_ip_denied("192.0.2.1", log_dir=log_dir))
            with patch.object(self.ws, "SYSTEM_DENY_LIST", os.path.join(td, "missing")):
                self.assertFalse(self.ws.is_ip_denied("203.0.113.5", log_dir=log_dir))
                self.assertTrue(self.ws.is_ip_denied("198.51.100.7", log_dir=log_dir))


if __name__ == "__main__":
    unittest.main()
