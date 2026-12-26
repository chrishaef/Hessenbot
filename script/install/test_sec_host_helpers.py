#!/usr/bin/env python3
"""Security regressions for the root request-file helpers (hostupdate / hostpower / fullpower).

The helpers run as root and take requests from a directory the bot user owns. These tests drive the shell
scripts the way test_host_update.py does (environment overrides, HB_ALLOW_NONROOT=1) and check that nothing
but the request file is trusted there and that update.sh only runs when the bot user cannot rewrite it.

Unix ownership, modes and symlinks carry the checks, so the whole file is skipped on Windows.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_HOSTUPDATE = _HERE / "hostupdate.sh"
_HOSTPOWER = _HERE / "hostpower.sh"
_FULLPOWER = _HERE / "fullpower.sh"

_POSIX = os.name != "nt"
_SKIP_REASON = "braucht Unix-Besitzer, -Modi und -Symlinks (läuft im Container/CI)"


def _is_root() -> bool:
    return _POSIX and os.geteuid() == 0


def _other_user() -> str | None:
    """A non-root account that exists on every Debian/Ubuntu image (no user is created for the tests)."""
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


def _run(script: Path, *args: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(script), *args], env=env, capture_output=True, text=True, check=False, timeout=60
    )


@unittest.skipUnless(_POSIX and shutil.which("flock"), _SKIP_REASON)
class HostUpdateTrustTests(unittest.TestCase):
    def setUp(self):
        # modes decide the outcome: do not depend on the umask of the caller
        self.addCleanup(os.umask, os.umask(0o022))
        self._td = tempfile.TemporaryDirectory()
        self.tmp = self._td.name
        os.chmod(self.tmp, 0o755)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.marker = os.path.join(self.tmp, "ran")
        self._write_update(self.repo, "good-update")
        self.env = {
            "HB_ALLOW_NONROOT": "1",
            "HB_SKIP_USER_CHECK": "1",
            "HB_SKIP_SYSTEMCTL": "1",
            "SYSTEMD_DIR": os.path.join(self.tmp, "systemd"),
            "HB_HOSTUPDATE_HELPER": os.path.join(self.tmp, "sbin", "hessenbot-hostupdate"),
            "HB_HOSTUPDATE_REQUEST_DIR": os.path.join(self.tmp, "request"),
            "HB_HOSTUPDATE_RESULT_DIR": os.path.join(self.tmp, "run"),
            "HB_HOSTUPDATE_REPO_FILE": os.path.join(self.tmp, "etc", "hostupdate.repo"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self.tmp,
        }
        self.req_dir = self.env["HB_HOSTUPDATE_REQUEST_DIR"]

    def tearDown(self):
        self._td.cleanup()

    # --- helpers ---------------------------------------------------------------------------------------------
    def _write_update(self, repo: str, word: str) -> str:
        path = os.path.join(repo, "update.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"#!/bin/bash\necho {word}\necho {word} >> '{self.marker}'\nexit 0\n")
        os.chmod(path, 0o755)
        return path

    def _install(self, repo: str | None = None) -> subprocess.CompletedProcess:
        r = _run(_HOSTUPDATE, "install-helper", "--user", "meshbot", "--repo", repo or self.repo, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def _request(self, nonce: str = "abcdef12") -> None:
        with open(os.path.join(self.req_dir, "request"), "w", encoding="utf-8") as fh:
            fh.write(f"update {nonce}\n")

    def _apply(self) -> dict:
        r = _run(_HOSTUPDATE, "apply-request", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(os.path.join(self.env["HB_HOSTUPDATE_RESULT_DIR"], "status"), encoding="utf-8") as fh:
            return json.load(fh)

    def _ran(self) -> str:
        try:
            with open(self.marker, encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def _assert_refused(self, status: dict, *needles: str) -> None:
        self.assertEqual(status.get("state"), "fail", status)
        self.assertFalse(status.get("ok"), status)
        self.assertIn("Update abgelehnt", status.get("message", ""))
        for needle in needles:
            self.assertIn(needle, status.get("message", ""))
        self.assertEqual(self._ran(), "", "update.sh darf nach einer Ablehnung nicht gelaufen sein")

    # --- pointer and lock live outside the bot-owned request dir ------------------------------------------------
    def test_defaults_keep_pointer_and_lock_out_of_the_request_dir(self):
        text = _HOSTUPDATE.read_text(encoding="utf-8")
        self.assertRegex(text, r'REPO_FILE="\$\{HB_HOSTUPDATE_REPO_FILE:-/etc/hessenbot/hostupdate\.repo\}"')
        self.assertRegex(text, r'LOCK_FILE="\$\{HB_HOSTUPDATE_LOCK_FILE:-\$RESULT_DIR/lock\}"')
        self.assertNotRegex(text, r'(REPO|LOCK)_FILE="\$\{[A-Z_]+:-\$REQUEST_DIR')

    def test_trusted_setup_runs_update(self):
        self._install()
        self._request()
        status = self._apply()
        self.assertEqual(status["state"], "ok", status)
        self.assertEqual(self._ran().strip(), "good-update")

    def test_install_helper_migrates_pointer_and_lock_out_of_request_dir(self):
        os.makedirs(self.req_dir)
        for name in ("repo", "lock"):
            with open(os.path.join(self.req_dir, name), "w", encoding="utf-8") as fh:
                fh.write("/somewhere/else\n")
        self._install()
        self.assertFalse(os.path.lexists(os.path.join(self.req_dir, "repo")))
        self.assertFalse(os.path.lexists(os.path.join(self.req_dir, "lock")))
        with open(self.env["HB_HOSTUPDATE_REPO_FILE"], encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), os.path.realpath(self.repo))
        mode = stat.S_IMODE(os.stat(self.env["HB_HOSTUPDATE_REPO_FILE"]).st_mode)
        self.assertEqual(mode, 0o644)

    def test_pointer_planted_in_request_dir_is_ignored(self):
        self._install()
        evil = os.path.join(self.tmp, "evil")
        os.makedirs(evil)
        self._write_update(evil, "evil-update")
        with open(os.path.join(self.req_dir, "repo"), "w", encoding="utf-8") as fh:
            fh.write(evil + "\n")
        self._request()
        status = self._apply()
        self.assertEqual(status["state"], "ok", status)
        self.assertEqual(self._ran().strip(), "good-update")

    def test_pointer_in_a_directory_others_can_write_is_refused(self):
        # Old layout: pointer inside the request dir. Simulate "somebody else can write there" with the mode.
        self._install()
        self.env["HB_HOSTUPDATE_REPO_FILE"] = os.path.join(self.req_dir, "repo")
        with open(self.env["HB_HOSTUPDATE_REPO_FILE"], "w", encoding="utf-8") as fh:
            fh.write(self.repo + "\n")
        os.chmod(self.req_dir, 0o777)
        self._request()
        self._assert_refused(self._apply(), self.req_dir, "chmod go-w")

    def test_lock_symlink_in_request_dir_is_not_followed(self):
        self._install()
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w", encoding="utf-8") as fh:
            fh.write("root:secret\n")
        os.symlink(victim, os.path.join(self.req_dir, "lock"))
        self._request()
        status = self._apply()
        self.assertEqual(status["state"], "ok", status)
        with open(victim, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "root:secret\n")
        self.assertTrue(os.path.isfile(os.path.join(self.env["HB_HOSTUPDATE_RESULT_DIR"], "lock")))

    def test_lock_symlink_in_result_dir_is_refused(self):
        self._install()
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w", encoding="utf-8") as fh:
            fh.write("keep\n")
        os.makedirs(self.env["HB_HOSTUPDATE_RESULT_DIR"], exist_ok=True)
        os.symlink(victim, os.path.join(self.env["HB_HOSTUPDATE_RESULT_DIR"], "lock"))
        self._request()
        self._assert_refused(self._apply(), "symbolischer Link")
        with open(victim, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "keep\n")

    # --- update.sh only runs when nobody but root can change it ------------------------------------------------
    def test_refuses_update_sh_writable_by_others(self):
        self._install()
        script = os.path.join(self.repo, "update.sh")
        os.chmod(script, 0o777)
        self._request()
        self._assert_refused(self._apply(), script, "chmod go-w")
        os.chmod(script, 0o755)
        self._request("second01")
        status = self._apply()
        self.assertEqual(status["state"], "ok", status)
        self.assertEqual(self._ran().strip(), "good-update")

    def test_refuses_group_writable_repo_directory(self):
        self._install()
        os.chmod(self.repo, 0o775)
        self._request()
        self._assert_refused(self._apply(), self.repo, "chmod go-w")

    def test_refuses_writable_directory_above_the_repo(self):
        parent = os.path.join(self.tmp, "srv")
        repo = os.path.join(parent, "Hessenbot")
        os.makedirs(repo)
        self._write_update(repo, "nested-update")
        self._install(repo)
        os.chmod(parent, 0o777)
        self._request()
        self._assert_refused(self._apply(), parent)

    def test_refuses_symlinked_update_sh(self):
        self._install()
        real = os.path.join(self.tmp, "elsewhere.sh")
        os.replace(os.path.join(self.repo, "update.sh"), real)
        os.symlink(real, os.path.join(self.repo, "update.sh"))
        self._request()
        self._assert_refused(self._apply(), "symbolischer Link")

    def test_refuses_repo_path_through_a_symlink(self):
        self._install()
        link = os.path.join(self.tmp, "link")
        os.symlink(self.repo, link)
        with open(self.env["HB_HOSTUPDATE_REPO_FILE"], "w", encoding="utf-8") as fh:
            fh.write(link + "\n")
        self._request()
        self._assert_refused(self._apply(), "symbolische Links")

    def test_refuses_writable_git_hooks(self):
        self._install()
        hooks = os.path.join(self.repo, ".git", "hooks")
        os.makedirs(hooks)
        os.chmod(hooks, 0o777)
        self._request()
        self._assert_refused(self._apply(), hooks, f"chmod -R go-w {self.repo}/.git")

    def test_refuses_writable_file_deep_in_the_code_tree(self):
        self._install()
        for rel in ("modules/warnhub/x.py", "venv/bin/pip", "script/install/lib/common.sh", "etc/set-permissions.sh"):
            with self.subTest(rel=rel):
                path = os.path.join(self.repo, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("x\n")
                os.chmod(path, 0o666)
                self._request()
                self._assert_refused(self._apply(), path, "chmod -R go-w")
                os.chmod(path, 0o644)
        self._request("allfixed1")
        self.assertEqual(self._apply()["state"], "ok")

    @unittest.skipUnless(_is_root() and _other_user(), "braucht root und einen zweiten Benutzer")
    def test_directory_above_the_repo_owned_by_somebody_else_gets_its_own_fix(self):
        parent = os.path.join(self.tmp, "srv")
        repo = os.path.join(parent, "Hessenbot")
        os.makedirs(repo)
        self._write_update(repo, "nested-update")
        self._install(repo)
        shutil.chown(parent, _other_user())
        self._request()
        status = self._apply()
        self._assert_refused(status, parent, f"chown root:root {parent}")
        self.assertNotIn("chown -R", status["message"])

    @unittest.skipUnless(_is_root() and _other_user(), "braucht root und einen zweiten Benutzer")
    def test_refuses_bot_owned_link_in_the_code_tree(self):
        self._install()
        os.makedirs(os.path.join(self.repo, "script"))
        link = os.path.join(self.repo, "script", "ensure_sqlite3_cli.sh")
        os.symlink("/bin/true", link)
        os.lchown(link, 1, 1)
        self._request()
        self._assert_refused(self._apply(), link, f"chown -R root:root {self.repo}")

    def test_refuses_code_directory_that_is_a_link(self):
        self._install()
        elsewhere = os.path.join(self.tmp, "elsewhere-venv")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.repo, "venv"))
        self._request()
        self._assert_refused(self._apply(), "symbolischer Link")

    def test_bot_owned_runtime_files_do_not_block_the_update(self):
        self._install()
        for rel in ("data/sub", "logs"):
            os.makedirs(os.path.join(self.repo, rel))
            os.chmod(os.path.join(self.repo, rel), 0o777)
        for rel in ("config.ini", "data/news.txt", "logs/meshbot.log", "alert.txt"):
            with open(os.path.join(self.repo, rel), "w", encoding="utf-8") as fh:
                fh.write("x\n")
            os.chmod(os.path.join(self.repo, rel), 0o666)
        self._request()
        self.assertEqual(self._apply()["state"], "ok")

    @unittest.skipUnless(_is_root() and _other_user(), "braucht root und einen zweiten Benutzer")
    def test_refuses_bot_owned_file_deep_in_the_code_tree(self):
        self._install()
        path = os.path.join(self.repo, "modules", "paths.py")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x\n")
        shutil.chown(path, _other_user())
        self._request()
        self._assert_refused(self._apply(), path, f"chown -R root:root {self.repo}")

    def test_sticky_tmp_like_parent_is_accepted(self):
        parent = os.path.join(self.tmp, "sticky")
        repo = os.path.join(parent, "Hessenbot")
        os.makedirs(repo)
        self._write_update(repo, "sticky-update")
        os.chmod(parent, 0o1777)
        self._install(repo)
        self._request()
        status = self._apply()
        self.assertEqual(status["state"], "ok", status)

    @unittest.skipUnless(_is_root() and _other_user(), "braucht root und einen zweiten Benutzer")
    def test_refuses_update_sh_owned_by_the_bot_user(self):
        self._install()
        script = os.path.join(self.repo, "update.sh")
        shutil.chown(script, _other_user())
        self._request()
        self._assert_refused(self._apply(), script, "nicht root", f"chown -R root:root {self.repo}")

    @unittest.skipUnless(_is_root() and _other_user(), "braucht root und einen zweiten Benutzer")
    def test_refuses_repo_owned_by_the_bot_user_and_names_the_fix(self):
        user = _other_user()
        for base, _dirs, files in os.walk(self.repo):
            shutil.chown(base, user)
            for name in files:
                shutil.chown(os.path.join(base, name), user)
        self.env["HB_SKIP_USER_CHECK"] = "0"
        r = _run(_HOSTUPDATE, "install-helper", "--user", user, "--repo", self.repo, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # install-helper warns, names the commands and leaves the ownership of the code tree alone
        self.assertIn("WARNUNG", r.stderr)
        self.assertIn(f"chown -R root:root {self.repo}", r.stderr)
        self.assertIn(f"etc/set-permissions.sh {user} {self.repo}", r.stderr)
        import pwd

        self.assertEqual(os.stat(self.repo).st_uid, pwd.getpwnam(user).pw_uid)
        self._request()
        self._assert_refused(self._apply(), f"chown -R root:root {self.repo}", f"set-permissions.sh {user}")

    @unittest.skipUnless(_is_root() and _other_user(), "braucht root und einen zweiten Benutzer")
    def test_pointer_in_bot_owned_request_dir_is_refused(self):
        self._install()
        shutil.chown(self.req_dir, _other_user())
        self.env["HB_HOSTUPDATE_REPO_FILE"] = os.path.join(self.req_dir, "repo")
        with open(self.env["HB_HOSTUPDATE_REPO_FILE"], "w", encoding="utf-8") as fh:
            fh.write(self.repo + "\n")
        self._request()
        self._assert_refused(self._apply(), self.req_dir)

    def test_install_helper_warns_when_tree_is_writable_by_others(self):
        os.chmod(self.repo, 0o777)
        r = self._install()
        self.assertIn("WARNUNG", r.stderr)
        self.assertIn("Update-Knopf", r.stderr)
        self.assertIn(f"chmod go-w {self.repo}", r.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(self.repo).st_mode), 0o777)

    def test_install_helper_is_quiet_for_a_trusted_tree(self):
        r = self._install()
        self.assertNotIn("WARNUNG", r.stderr)

    # --- the request itself ------------------------------------------------------------------------------------
    def test_request_symlink_is_removed_and_target_untouched(self):
        self._install()
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w", encoding="utf-8") as fh:
            fh.write("update abcdef12\n")
        os.symlink(victim, os.path.join(self.req_dir, "request"))
        status = self._apply()
        self.assertEqual(status["state"], "fail")
        self.assertFalse(os.path.lexists(os.path.join(self.req_dir, "request")))
        self.assertTrue(os.path.isfile(victim))
        self.assertEqual(self._ran(), "")


@unittest.skipUnless(_POSIX, _SKIP_REASON)
class RequestThatIsNoFileTests(unittest.TestCase):
    """A directory or FIFO named "request" must go away: PathExists= would restart the unit forever."""

    def _env(self, tmp: str) -> dict:
        return {
            "HB_ALLOW_NONROOT": "1",
            "HB_SKIP_USER_CHECK": "1",
            "HB_SKIP_SYSTEMCTL": "1",
            "SYSTEMD_DIR": os.path.join(tmp, "systemd"),
            "HB_STATE_DIR": os.path.join(tmp, "state"),
            "MESHTASTICD_ETC": os.path.join(tmp, "meshtasticd"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": tmp,
        }

    def _cases(self):
        return (
            (_HOSTUPDATE, "HB_HOSTUPDATE", "status"),
            (_HOSTPOWER, "HB_HOSTPOWER", "result"),
            (_FULLPOWER, "HB_FULLPOWER", "result"),
        )

    def _check(self, make) -> None:
        for script, prefix, result_name in self._cases():
            with self.subTest(script=script.name), tempfile.TemporaryDirectory() as tmp:
                env = self._env(tmp)
                req_dir = os.path.join(tmp, "request")
                res_dir = os.path.join(tmp, "run")
                os.makedirs(req_dir)
                env[f"{prefix}_REQUEST_DIR"] = req_dir
                env[f"{prefix}_RESULT_DIR"] = res_dir
                env["HB_HOSTUPDATE_REPO_FILE"] = os.path.join(tmp, "etc", "hostupdate.repo")
                req = os.path.join(req_dir, "request")
                make(req)
                r = _run(script, "apply-request", env=env)
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                self.assertFalse(os.path.lexists(req), "request muss entfernt sein, sonst startet die Path-Unit endlos")
                with open(os.path.join(res_dir, result_name), encoding="utf-8") as fh:
                    result = json.load(fh)
                self.assertFalse(result.get("ok"))
                self.assertEqual(result.get("action"), "invalid")

    def test_request_directory_is_removed(self):
        def make(req: str) -> None:
            os.makedirs(os.path.join(req, "sub"))
            with open(os.path.join(req, "sub", "x"), "w", encoding="utf-8") as fh:
                fh.write("poweroff abc\n")

        self._check(make)

    def test_request_fifo_is_removed_without_blocking(self):
        self._check(os.mkfifo)

    def test_request_directory_with_symlink_inside_leaves_target_alone(self):
        with tempfile.TemporaryDirectory() as outside:
            keep = os.path.join(outside, "keep")
            with open(keep, "w", encoding="utf-8") as fh:
                fh.write("x\n")

            def make(req: str) -> None:
                os.makedirs(req)
                os.symlink(outside, os.path.join(req, "link"))

            self._check(make)
            self.assertTrue(os.path.isfile(keep))


class HelperScriptTextTests(unittest.TestCase):
    """Cheap checks that also run on Windows."""

    def test_helpers_read_only_the_request_file_from_the_request_dir(self):
        for script in (_HOSTUPDATE, _HOSTPOWER, _FULLPOWER):
            text = script.read_text(encoding="utf-8")
            used = set(re.findall(r"\$REQUEST_DIR/([A-Za-z_.]+)", text))
            # "repo" and "lock" appear in hostupdate.sh only to delete leftovers of older versions
            self.assertLessEqual(used, {"request", "repo", "lock"}, script.name)
            for line in text.splitlines():
                if "$REQUEST_DIR/repo" in line or "$REQUEST_DIR/lock" in line:
                    self.assertIn("rm -rf --", line, script.name)


if __name__ == "__main__":
    unittest.main()
