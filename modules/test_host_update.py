#!/usr/bin/env python3
"""Unit tests for Admin CP host update helper bridge."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules import host_update


class HostUpdateHelperTests(unittest.TestCase):
    def test_helper_unavailable(self):
        with patch.object(host_update, "helper_available", return_value=False):
            ok, msg, nonce = host_update.request_update()
        self.assertFalse(ok)
        self.assertIsNone(nonce)
        self.assertIn("Helper", msg)

    def test_request_update_writes_and_sees_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            req_dir = os.path.join(tmp, "req")
            res_dir = os.path.join(tmp, "res")
            os.makedirs(req_dir)
            os.makedirs(res_dir)
            path_unit = os.path.join(tmp, "hessenbot-hostupdate.path")
            with open(path_unit, "w", encoding="utf-8") as fh:
                fh.write("unit\n")

            def fake_read():
                path = os.path.join(req_dir, "request")
                if not os.path.isfile(path):
                    return None
                with open(path, encoding="utf-8") as rf:
                    line = rf.read().strip()
                _action, _, nonce = line.partition(" ")
                return {
                    "ok": True,
                    "nonce": nonce,
                    "state": "running",
                    "message": "Update gestartet",
                }

            with patch.dict(
                os.environ,
                {
                    "HB_HOSTUPDATE_REQUEST_DIR": req_dir,
                    "HB_HOSTUPDATE_RESULT_DIR": res_dir,
                    "SYSTEMD_DIR": tmp,
                },
                clear=False,
            ):
                with patch.object(host_update, "read_status", side_effect=fake_read):
                    ok, msg, nonce = host_update.request_update(timeout=2.0, poll=0.05)
            self.assertTrue(ok)
            self.assertTrue(nonce)
            self.assertIn("Update", msg)

    def test_read_log_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "log")
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write("ok line\npassword = secret\nmore\n")
            with patch.object(host_update, "_log_path", return_value=log_path):
                chunk = host_update.read_log(offset=0)
            self.assertIn("ok line", chunk["text"])
            self.assertIn("[redacted]", chunk["text"])
            self.assertNotIn("secret", chunk["text"])

    def test_update_available_cache_and_silence(self):
        host_update.reset_update_available_cache()
        with patch.object(host_update, "_check_origin_main_ahead", return_value=True):
            self.assertTrue(host_update.update_available(cache_ttl=3600))
            # second call uses cache even if underlying would fail
            with patch.object(
                host_update, "_check_origin_main_ahead", side_effect=RuntimeError("no")
            ):
                self.assertTrue(host_update.update_available(cache_ttl=3600))
        host_update.reset_update_available_cache()
        with patch.object(host_update, "_check_origin_main_ahead", side_effect=OSError):
            self.assertFalse(host_update.update_available(cache_ttl=15))

    def test_negative_cache_expires_quickly_and_force_bypasses(self):
        host_update.reset_update_available_cache()
        with patch.object(host_update, "_check_origin_main_ahead", return_value=False):
            self.assertFalse(host_update.update_available())
        with patch.object(host_update, "_check_origin_main_ahead", return_value=True) as check:
            # Within negative TTL → still cached False
            self.assertFalse(host_update.update_available())
            check.assert_not_called()
            # force rechecks immediately
            self.assertTrue(host_update.update_available(force=True))
            check.assert_called_once()

    def test_update_running_and_cache_invalidate(self):
        host_update.reset_update_available_cache()
        with patch.object(host_update, "read_status", return_value={"state": "running"}):
            self.assertTrue(host_update.update_running())
        with patch.object(host_update, "read_status", return_value={"state": "ok"}):
            self.assertFalse(host_update.update_running())
        with patch.object(host_update, "_check_origin_main_ahead", return_value=True):
            self.assertTrue(host_update.update_available(cache_ttl=3600))
        host_update.maybe_invalidate_available_cache({"state": "ok"})
        with patch.object(host_update, "_check_origin_main_ahead", return_value=False):
            self.assertFalse(host_update.update_available(cache_ttl=3600))

    def test_github_https_heads_url(self):
        self.assertEqual(
            host_update.github_https_heads_url("git@github.com:chrishaef/Hessenbot.git"),
            "https://github.com/chrishaef/Hessenbot.git",
        )
        self.assertEqual(
            host_update.github_https_heads_url(
                "https://github.com/chrishaef/Hessenbot.git"
            ),
            "https://github.com/chrishaef/Hessenbot.git",
        )
        self.assertEqual(
            host_update.github_https_heads_url(
                "ssh://git@github.com/chrishaef/Hessenbot.git"
            ),
            "https://github.com/chrishaef/Hessenbot.git",
        )
        self.assertEqual(host_update.github_https_heads_url("https://example.com/x.git"), "")

    def test_check_origin_main_ahead_compares_revs(self):
        import types

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(host_update, "repo_root", return_value=tmp):
                self.assertFalse(host_update._check_origin_main_ahead())
            os.makedirs(os.path.join(tmp, ".git"))
            calls: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                calls.append(list(cmd))
                if "ls-remote" in cmd and "origin" in cmd:
                    return types.SimpleNamespace(
                        returncode=0, stdout="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\trefs/heads/main\n"
                    )
                if "rev-parse" in cmd and "HEAD" in cmd:
                    return types.SimpleNamespace(
                        returncode=0, stdout="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n"
                    )
                if "cat-file" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="")
                if "merge-base" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="")
                return types.SimpleNamespace(returncode=1, stdout="")

            with patch.object(host_update, "repo_root", return_value=tmp):
                with patch("modules.host_update.subprocess.run", side_effect=fake_run):
                    self.assertTrue(host_update._check_origin_main_ahead())
            self.assertTrue(any("ls-remote" in c for c in calls))
            self.assertTrue(any("merge-base" in c for c in calls))

    def test_check_falls_back_to_https_ls_remote(self):
        import types

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git"))
            calls: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                calls.append(list(cmd))
                if "ls-remote" in cmd and "origin" in cmd and "https://" not in " ".join(cmd):
                    return types.SimpleNamespace(returncode=1, stdout="")
                if "remote" in cmd and "get-url" in cmd:
                    return types.SimpleNamespace(
                        returncode=0, stdout="git@github.com:chrishaef/Hessenbot.git\n"
                    )
                if "ls-remote" in cmd and "https://github.com/chrishaef/Hessenbot.git" in cmd:
                    return types.SimpleNamespace(
                        returncode=0, stdout="cccccccccccccccccccccccccccccccccccccccc\trefs/heads/main\n"
                    )
                if "rev-parse" in cmd and "HEAD" in cmd:
                    return types.SimpleNamespace(
                        returncode=0, stdout="dddddddddddddddddddddddddddddddddddddddd\n"
                    )
                if "cat-file" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="")
                if "merge-base" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="")
                return types.SimpleNamespace(returncode=1, stdout="")

            with patch.object(host_update, "repo_root", return_value=tmp):
                with patch("modules.host_update.subprocess.run", side_effect=fake_run):
                    self.assertTrue(host_update._check_origin_main_ahead())
            https_calls = [
                c
                for c in calls
                if "ls-remote" in c and "https://github.com/chrishaef/Hessenbot.git" in c
            ]
            self.assertTrue(https_calls)

    def test_check_unknown_remote_tip_counts_as_ahead(self):
        """ls-remote tip not in local object DB must still show Update (no merge-base)."""
        import types

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git"))
            merge_calls = []

            def fake_run(cmd, **kwargs):
                if "ls-remote" in cmd:
                    return types.SimpleNamespace(
                        returncode=0,
                        stdout="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\trefs/heads/main\n",
                    )
                if "rev-parse" in cmd and "HEAD" in cmd:
                    return types.SimpleNamespace(
                        returncode=0,
                        stdout="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n",
                    )
                if "cat-file" in cmd:
                    return types.SimpleNamespace(returncode=1, stdout="", stderr="missing")
                if "merge-base" in cmd:
                    merge_calls.append(cmd)
                    return types.SimpleNamespace(returncode=128, stdout="", stderr="bad")
                return types.SimpleNamespace(returncode=1, stdout="")

            with patch.object(host_update, "repo_root", return_value=tmp):
                with patch("modules.host_update.subprocess.run", side_effect=fake_run):
                    self.assertTrue(host_update._check_origin_main_ahead())
            self.assertEqual(merge_calls, [])


class HostUpdateInstallScriptTests(unittest.TestCase):
    def _env(self, tmp: str, repo: str) -> dict:
        return {
            "HB_ALLOW_NONROOT": "1",
            "HB_SKIP_USER_CHECK": "1",
            "HB_SKIP_SYSTEMCTL": "1",
            "SYSTEMD_DIR": os.path.join(tmp, "systemd"),
            "HB_HOSTUPDATE_HELPER": os.path.join(tmp, "sbin", "hessenbot-hostupdate"),
            "HB_HOSTUPDATE_REQUEST_DIR": os.path.join(tmp, "request"),
            "HB_HOSTUPDATE_RESULT_DIR": os.path.join(tmp, "run"),
            # Pointer lives outside the request dir (default /etc/hessenbot/hostupdate.repo).
            "HB_HOSTUPDATE_REPO_FILE": os.path.join(tmp, "etc", "hostupdate.repo"),
            "HB_HOSTUPDATE_SCRIPT": os.path.join(repo, "fake-update.sh"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": tmp,
        }

    def test_install_and_apply_request(self):
        import subprocess
        from pathlib import Path

        here = Path(__file__).resolve().parents[1]
        script = here / "script" / "install" / "hostupdate.sh"
        # The helper refuses a repo that group/others can write: do not depend on the umask of the caller.
        self.addCleanup(os.umask, os.umask(0o022))
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            os.makedirs(repo)
            fake = os.path.join(repo, "fake-update.sh")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\necho hello-update\nexit 0\n")
            os.chmod(fake, 0o755)
            # install-helper requires update.sh present
            with open(os.path.join(repo, "update.sh"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\n")
            env = self._env(tmp, repo)
            os.makedirs(env["SYSTEMD_DIR"])
            os.makedirs(os.path.dirname(env["HB_HOSTUPDATE_HELPER"]))
            r = subprocess.run(
                [
                    "bash",
                    str(script),
                    "install-helper",
                    "--user",
                    "meshbot",
                    "--repo",
                    repo,
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.isfile(env["HB_HOSTUPDATE_HELPER"]))
            path_unit = os.path.join(env["SYSTEMD_DIR"], "hessenbot-hostupdate.path")
            self.assertTrue(os.path.isfile(path_unit))

            req = os.path.join(env["HB_HOSTUPDATE_REQUEST_DIR"], "request")
            with open(req, "w", encoding="utf-8") as fh:
                fh.write("update abcdef12\n")
            r2 = subprocess.run(
                ["bash", str(script), "apply-request"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
            status_path = os.path.join(env["HB_HOSTUPDATE_RESULT_DIR"], "status")
            with open(status_path, encoding="utf-8") as sf:
                status = json.loads(sf.read())
            self.assertEqual(status["nonce"], "abcdef12")
            self.assertEqual(status["state"], "ok")
            with open(
                os.path.join(env["HB_HOSTUPDATE_RESULT_DIR"], "log"), encoding="utf-8"
            ) as lf:
                log = lf.read()
            self.assertIn("hello-update", log)

            # Invalid request rejected
            with open(req, "w", encoding="utf-8") as fh:
                fh.write("update bad;id\n")
            subprocess.run(
                ["bash", str(script), "apply-request"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            with open(status_path, encoding="utf-8") as sf:
                status2 = json.loads(sf.read())
            self.assertEqual(status2.get("state"), "fail")


class HostUpdateUiPollTests(unittest.TestCase):
    def test_reconnect_poll_helpers(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "modules" / "test_host_update_ui_node.js"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )
        self.assertIn("ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
