#!/usr/bin/env python3
"""Security regressions for etc/set-permissions.sh and its path filter in modules/paths.py.

set-permissions.sh runs as root (update.sh, installer) and hands runtime files to the bot user. Paths from
config.ini and anything inside data/ and logs/ are under the control of the web admin or the bot user, so root
must stay below data/ and logs/ and must not follow links.

The filter tests run everywhere. The tests that run the script need root and a second account, so they run in
the container/CI jobs that run as root and are skipped elsewhere (and on Windows).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from modules import paths  # noqa: E402

_SCRIPT = _ROOT / "etc" / "set-permissions.sh"
_POSIX = os.name != "nt"


def _can_symlink() -> bool:
    if _POSIX:
        return True
    with tempfile.TemporaryDirectory() as td:
        try:
            os.symlink(os.path.join(td, "a"), os.path.join(td, "b"))
            return True
        except (OSError, NotImplementedError):
            return False


_SYMLINKS = _can_symlink()


def _service_user() -> str | None:
    """Existing non-root account whose primary group has the same name (the script chowns to USER:USER)."""
    if not _POSIX:
        return None
    import grp
    import pwd

    for name in ("daemon", "bin", "games"):
        try:
            entry = pwd.getpwnam(name)
            if grp.getgrgid(entry.pw_gid).gr_name == name:
                return name
        except KeyError:
            continue
    return None


def _make_repo(td: str) -> str:
    root = os.path.join(td, "repo")
    for sub in ("data", "logs"):
        os.makedirs(os.path.join(root, sub))
    return root


class RuntimePathFilterTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = os.path.realpath(self._td.name)
        self.root = _make_repo(self.td)
        self.outside = os.path.join(self.td, "outside")
        os.makedirs(self.outside)

    def tearDown(self):
        self._td.cleanup()

    def _ok(self, path: str) -> bool:
        return paths.is_runtime_path_allowed(path, self.root)

    def test_paths_below_data_and_logs_are_allowed(self):
        for rel in ("data/news.txt", "data/sub/deeper/x.txt", "logs/meshbot.log", "data/maptiles"):
            with self.subTest(rel=rel):
                self.assertTrue(self._ok(rel))
                self.assertTrue(self._ok(os.path.join(self.root, rel)))

    def test_legacy_alert_txt_in_repo_root_is_allowed(self):
        self.assertTrue(self._ok("alert.txt"))
        self.assertTrue(self._ok(os.path.join(self.root, "alert.txt")))

    def test_everything_else_is_rejected(self):
        victim = os.path.join(self.outside, "victim")
        for value in (
            "",
            "update.sh",
            "config.ini",
            "modules/paths.py",
            "data",
            "logs",
            ".",
            "..",
            "../outside/victim",
            "data/../update.sh",
            "data/../../outside/victim",
            "logs/../etc/set-permissions.sh",
            victim,
            self.outside,
            os.path.join(self.root, "update.sh"),
            "/etc/passwd",
            "/root",
            "/",
            "data\x00/x",
        ):
            with self.subTest(value=value):
                self.assertFalse(self._ok(value))

    def test_sibling_with_same_prefix_is_rejected(self):
        os.makedirs(os.path.join(self.root, "data2"))
        self.assertFalse(self._ok("data2/x.txt"))
        self.assertFalse(self._ok(os.path.join(self.root, "datax")))

    @unittest.skipUnless(_SYMLINKS, "Symlinks nicht verfügbar")
    def test_symlink_as_last_component_is_rejected(self):
        victim = os.path.join(self.outside, "victim")
        Path(victim).write_text("x", encoding="utf-8")
        inside = os.path.join(self.root, "data", "real.txt")
        Path(inside).write_text("x", encoding="utf-8")
        os.symlink(victim, os.path.join(self.root, "data", "news.txt"))
        os.symlink(inside, os.path.join(self.root, "data", "inner-link.txt"))
        os.symlink(os.path.join(self.outside, "missing"), os.path.join(self.root, "data", "dangling.txt"))
        self.assertFalse(self._ok("data/news.txt"))
        self.assertFalse(self._ok("data/inner-link.txt"))
        self.assertFalse(self._ok("data/dangling.txt"))
        self.assertTrue(self._ok("data/real.txt"))

    @unittest.skipUnless(_SYMLINKS, "Symlinks nicht verfügbar")
    def test_directory_link_that_leaves_data_is_rejected(self):
        os.symlink(self.outside, os.path.join(self.root, "data", "sub"))
        self.assertFalse(self._ok("data/sub/victim"))
        self.assertFalse(self._ok("data/sub"))
        os.makedirs(os.path.join(self.root, "data", "real"))
        os.symlink(os.path.join(self.root, "data", "real"), os.path.join(self.root, "data", "alias"))
        self.assertTrue(self._ok("data/alias/x.txt"))

    @unittest.skipUnless(_POSIX, "braucht Unix-Besitzer")
    def test_data_link_counts_only_when_root_made_it(self):
        real = os.path.join(self.td, "moved-data")
        os.makedirs(real)
        shutil.rmtree(os.path.join(self.root, "data"))
        link = os.path.join(self.root, "data")
        os.symlink(real, link)
        if os.geteuid() == 0:
            self.assertTrue(self._ok("data/news.txt"))
            self.assertIn(real, paths.runtime_base_dirs(self.root))
            os.lchown(link, 1, 1)
        self.assertFalse(self._ok("data/news.txt"))
        self.assertNotIn(real, paths.runtime_base_dirs(self.root))
        self.assertTrue(self._ok("logs/x.log"))

    def _write_config(self, text: str) -> str:
        cfg = os.path.join(self.root, "config.ini")
        Path(cfg).write_text(text, encoding="utf-8")
        return cfg

    def test_config_paths_are_filtered(self):
        victim = os.path.join(self.outside, "victim")
        cfg = self._write_config(
            "[fileMon]\n"
            "file_path = data/dm.txt\n"
            f"news_file_path = {victim}\n"
            "[webAdmin]\n"
            "alert_file = update.sh\n"
            "news_file = ../outside/victim2\n"
        )
        allowed = paths.runtime_writable_paths_from_config(cfg, self.root)
        self.assertIn(os.path.join(self.root, "data", "dm.txt"), allowed)
        self.assertIn(os.path.join(self.root, "data", "news.txt"), allowed)
        self.assertIn(os.path.join(self.root, "alert.txt"), allowed)
        for bad in (victim, os.path.join(self.root, "update.sh"), os.path.join(self.outside, "victim2")):
            self.assertNotIn(bad, allowed)
        for path in allowed:
            self.assertTrue(paths.is_runtime_path_allowed(path, self.root), path)
        _allowed, rejected = paths.runtime_paths_report(cfg, self.root)
        self.assertEqual(
            sorted(rejected),
            sorted([victim, os.path.join(self.root, "update.sh"), os.path.join(self.outside, "victim2")]),
        )

    def test_config_runtime_path_for_databases_and_tile_cache(self):
        cfg = self._write_config(
            "[webAdmin]\nusers_db = /etc/shadow\n"
            "[meshStore]\ndb = data/store/mesh.db\n"
            f"[lagebild]\ntileCacheDir = {self.outside}\n"
        )
        self.assertEqual(
            paths.config_runtime_path("webAdmin", "users_db", "data/web_admin_users.db", cfg, self.root), ""
        )
        self.assertEqual(
            paths.config_runtime_path("meshStore", "db", "data/mesh_store.db", cfg, self.root),
            os.path.join(self.root, "data", "store", "mesh.db"),
        )
        self.assertEqual(paths.config_runtime_path("lagebild", "tileCacheDir", "data/maptiles", cfg, self.root), "")
        # missing key: the default below data/
        self.assertEqual(
            paths.config_runtime_path("lagebild", "missing", "data/maptiles", cfg, self.root),
            os.path.join(self.root, "data", "maptiles"),
        )

    def test_percent_sign_in_config_does_not_break_the_helper(self):
        cfg = self._write_config("[webAdmin]\nalert_file = data/100%.txt\nnews_file = /etc/%(x)s\n")
        allowed = paths.runtime_writable_paths_from_config(cfg, self.root)
        self.assertIn(os.path.join(self.root, "data", "100%.txt"), allowed)

    def test_cli_prints_only_allowed_paths(self):
        victim = os.path.join(self.outside, "victim")
        self._write_config(f"[webAdmin]\nalert_file = {victim}\nnews_file = data/n.txt\nusers_db = {victim}\n")
        env = {**os.environ, "PYTHONPATH": str(_ROOT)}
        r = subprocess.run(
            [sys.executable, "-m", "modules.paths", "runtime-files", self.root],
            cwd=str(_ROOT), env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.split("\n")
        self.assertIn(os.path.join(self.root, "data", "n.txt"), lines)
        self.assertNotIn(victim, r.stdout)
        self.assertIn(victim, r.stderr)
        r = subprocess.run(
            [sys.executable, "-m", "modules.paths", "config-path", self.root, "webAdmin", "users_db", "data/u.db"],
            cwd=str(_ROOT), env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "")
        self.assertIn("users_db", r.stderr)


@unittest.skipUnless(
    _POSIX and os.geteuid() == 0 and _service_user() and shutil.which("runuser"),
    "braucht root, runuser und ein zweites Konto (läuft im Container/CI als root)",
)
class SetPermissionsScriptTests(unittest.TestCase):
    """Runs the script as root for an unprivileged account; victims outside data/ and logs/ must stay untouched."""

    def setUp(self):
        import pwd

        self.user = _service_user()
        self.uid = pwd.getpwnam(self.user).pw_uid
        self._td = tempfile.TemporaryDirectory()
        self.td = os.path.realpath(self._td.name)
        self.root = _make_repo(self.td)
        os.makedirs(os.path.join(self.root, "modules"))
        shutil.copy(_ROOT / "modules" / "paths.py", os.path.join(self.root, "modules", "paths.py"))
        self.outside = os.path.join(self.td, "outside")
        os.makedirs(self.outside)

    def tearDown(self):
        self._td.cleanup()

    def _victim(self, name: str, mode: int = 0o600, directory: bool = False) -> str:
        path = os.path.join(self.outside, name)
        if directory:
            os.makedirs(path)
            Path(path, "inner").write_text("secret", encoding="utf-8")
            os.chmod(os.path.join(path, "inner"), 0o600)
        else:
            Path(path).write_text("secret", encoding="utf-8")
        os.chmod(path, mode)
        return path

    def _assert_untouched(self, path: str, mode: int) -> None:
        st = os.lstat(path)
        self.assertEqual(st.st_uid, 0, f"{path} gehört nicht mehr root")
        self.assertEqual(stat.S_IMODE(st.st_mode), mode, f"Modus von {path} geändert")

    def _run(self, traversable: bool = True) -> subprocess.CompletedProcess:
        # traversable: the service user can reach the repository (runuser path). Otherwise root's fallbacks run.
        os.chmod(self.td, 0o755 if traversable else 0o700)
        r = subprocess.run(
            ["bash", str(_SCRIPT), self.user, self.root],
            env={**os.environ, "MESHBOT_NONINTERACTIVE": "1"},
            capture_output=True, text=True, check=False, timeout=120,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_config_paths_outside_data_are_not_touched(self):
        for traversable in (True, False):
            with self.subTest(traversable=traversable):
                update = os.path.join(self.root, "update.sh")
                Path(update).write_text("#!/bin/bash\n", encoding="utf-8")
                os.chmod(update, 0o755)
                news = self._victim(f"news-{traversable}")
                users = self._victim(f"users-{traversable}.db")
                mesh = self._victim(f"mesh-{traversable}.db")
                tiles = self._victim(f"tiles-{traversable}", 0o755, directory=True)
                Path(self.root, "config.ini").write_text(
                    "[webAdmin]\n"
                    "alert_file = update.sh\n"
                    f"news_file = {news}\n"
                    f"users_db = {users}\n"
                    f"[fileMon]\nfile_path = {self.outside}/created-{traversable}.txt\n"
                    f"[meshStore]\ndb = {mesh}\n"
                    f"[lagebild]\ntileCacheDir = {tiles}\n",
                    encoding="utf-8",
                )
                r = self._run(traversable)
                self._assert_untouched(update, 0o755)
                self._assert_untouched(news, 0o600)
                self._assert_untouched(users, 0o600)
                self._assert_untouched(mesh, 0o600)
                self._assert_untouched(tiles, 0o755)
                self._assert_untouched(os.path.join(tiles, "inner"), 0o600)
                self.assertFalse(os.path.exists(os.path.join(self.outside, f"created-{traversable}.txt")))
                self.assertIn("WARN", r.stderr)
                # the normal work is still done
                self.assertEqual(os.stat(os.path.join(self.root, "data")).st_uid, self.uid)
                cfg = os.stat(os.path.join(self.root, "config.ini"))
                self.assertEqual((cfg.st_uid, stat.S_IMODE(cfg.st_mode)), (self.uid, 0o600))

    def test_links_inside_data_and_logs_are_not_followed(self):
        for traversable in (True, False):
            with self.subTest(traversable=traversable):
                victims = {}
                for link in (
                    "data/news.txt",
                    "data/alert.txt",
                    "data/bbs_ban_list.txt",
                    "data/local_util.json",
                    "data/web_admin_users.db",
                    "data/mesh_store.db",
                    "data/mesh_store.db-wal",
                    "logs/meshbot.log",
                    "logs/web_auth.log",
                    "alert.txt",
                ):
                    victim = self._victim(link.replace("/", "_") + f"-{traversable}")
                    target = os.path.join(self.root, link)
                    if os.path.lexists(target):
                        os.unlink(target)
                    os.symlink(victim, target)
                    victims[victim] = 0o600
                tiles = self._victim(f"tiles-{traversable}", 0o755, directory=True)
                for link in ("data/maptiles", "data/sub"):
                    target = os.path.join(self.root, link)
                    if os.path.lexists(target):
                        os.unlink(target)
                    os.symlink(tiles, target)
                self._run(traversable)
                for victim, mode in victims.items():
                    self._assert_untouched(victim, mode)
                self._assert_untouched(tiles, 0o755)
                self._assert_untouched(os.path.join(tiles, "inner"), 0o600)

    def test_config_ini_link_is_skipped(self):
        victim = self._victim("shadow")
        os.symlink(victim, os.path.join(self.root, "config.ini"))
        r = self._run()
        self._assert_untouched(victim, 0o600)
        self.assertIn("config.ini is a symlink", r.stderr)

    def test_data_link_made_by_the_bot_user_is_skipped(self):
        target = self._victim("etc-like", 0o755, directory=True)
        shutil.rmtree(os.path.join(self.root, "data"))
        link = os.path.join(self.root, "data")
        os.symlink(target, link)
        os.lchown(link, self.uid, -1)
        r = self._run()
        self._assert_untouched(target, 0o755)
        self._assert_untouched(os.path.join(target, "inner"), 0o600)
        self.assertEqual(sorted(os.listdir(target)), ["inner"], "root hat hinter dem Link Dateien angelegt")
        self.assertIn("symlink that root did not create", r.stderr)
        self.assertEqual(os.stat(os.path.join(self.root, "logs")).st_uid, self.uid)

    def test_data_link_made_by_root_is_used(self):
        target = os.path.join(self.td, "moved-data")
        os.makedirs(target)
        shutil.rmtree(os.path.join(self.root, "data"))
        os.symlink(target, os.path.join(self.root, "data"))
        self._run()
        self.assertEqual(os.stat(target).st_uid, self.uid)
        self.assertTrue(os.path.isfile(os.path.join(target, "news.txt")))

    def test_missing_files_are_created_for_the_service_user(self):
        for traversable in (True, False):
            with self.subTest(traversable=traversable):
                for name in ("news.txt", "bbs_ban_list.txt", "local_util.json"):
                    path = os.path.join(self.root, "data", name)
                    if os.path.exists(path):
                        os.unlink(path)
                self._run(traversable)
                for name in ("news.txt", "alert.txt", "bbs_ban_list.txt", "local_util.json"):
                    st = os.stat(os.path.join(self.root, "data", name))
                    self.assertEqual((st.st_uid, stat.S_IMODE(st.st_mode)), (self.uid, 0o664), name)
                self.assertEqual(
                    Path(self.root, "data", "local_util.json").read_text(encoding="utf-8").strip(), "{}"
                )
                self.assertFalse(os.path.exists(os.path.join(self.root, "data", "leaderboard.pkl")))
                self.assertEqual(os.stat(os.path.join(self.root, "alert.txt")).st_uid, self.uid)

    def test_databases_and_tiles_below_data_are_hardened(self):
        users = os.path.join(self.root, "data", "web_admin_users.db")
        mesh = os.path.join(self.root, "data", "custom", "mesh.db")
        tiles = os.path.join(self.root, "data", "tiles", "5")
        os.makedirs(os.path.dirname(mesh))
        os.makedirs(tiles)
        for path in (users, mesh, mesh + "-wal", os.path.join(tiles, "1.png")):
            Path(path).write_bytes(b"x")
            os.chmod(path, 0o664)
        Path(self.root, "config.ini").write_text(
            "[meshStore]\ndb = data/custom/mesh.db\n[lagebild]\ntileCacheDir = data/tiles\n", encoding="utf-8"
        )
        self._run()
        for path in (users, mesh, mesh + "-wal", os.path.join(tiles, "1.png")):
            st = os.stat(path)
            self.assertEqual((st.st_uid, stat.S_IMODE(st.st_mode)), (self.uid, 0o600), path)
        self.assertEqual(stat.S_IMODE(os.stat(tiles).st_mode) & 0o777, 0o700)

    def test_fallback_list_without_python_helper_is_guarded_too(self):
        shutil.rmtree(os.path.join(self.root, "modules"))
        victim = self._victim("news-fallback")
        os.symlink(victim, os.path.join(self.root, "data", "news.txt"))
        self._run()
        self._assert_untouched(victim, 0o600)
        st = os.stat(os.path.join(self.root, "data", "bbs_ban_list.txt"))
        self.assertEqual(st.st_uid, self.uid)


class SetPermissionsScriptTextTests(unittest.TestCase):
    def test_no_link_following_commands_left(self):
        text = _SCRIPT.read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(code, r"chown -R\b")
        self.assertNotRegex(code, r"\bchown (?!-h)")
        self.assertNotRegex(code, r"\bfind (?!-P)")
        self.assertNotIn("touch ", code)
        self.assertIn("modules.paths", code)


if __name__ == "__main__":
    unittest.main()
