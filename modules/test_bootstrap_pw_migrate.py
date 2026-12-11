#!/usr/bin/env python3
# Bootstrap password migrate (update.sh): hash plaintext, idempotent, verify, scrub copies.
# Run: python -m pytest modules/test_bootstrap_pw_migrate.py -q

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from modules import admin_web_auth as awa
from modules import bootstrap_pw_migrate as mig


_CFG = """# preamble keep me
[general]
motd = hi

[webAdmin]
enabled = True
username = admin
password = {password}
users_db = data/web_admin_users.db
"""


class BootstrapPwMigrateTests(unittest.TestCase):
    def _write_cfg(self, td: str, password: str, name: str = "config.ini") -> str:
        path = os.path.join(td, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_CFG.format(password=password))
        os.chmod(path, 0o664)
        return path

    def test_migrate_plaintext_and_login_still_works(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "SuperSecret99")
            status, msg = mig.migrate_config_password(cfg)
            self.assertEqual(status, "migrated", msg)
            with open(cfg, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("# preamble keep me", text)
            stored = mig.get_ini_value(text, "webAdmin", "password")
            self.assertTrue(awa.is_password_hash(stored or ""))
            self.assertTrue(awa.passwords_match(stored or "", "SuperSecret99"))
            self.assertEqual(stat.S_IMODE(os.stat(cfg).st_mode), 0o600)
            # No leftover plaintext backup
            baks = [n for n in os.listdir(td) if "bak.pw-migrate" in n]
            self.assertEqual(baks, [])

    def test_idempotent_second_run(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "SuperSecret99")
            self.assertEqual(mig.migrate_config_password(cfg)[0], "migrated")
            with open(cfg, encoding="utf-8") as fh:
                first = fh.read()
            status, msg = mig.migrate_config_password(cfg)
            self.assertEqual(status, "skipped", msg)
            with open(cfg, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), first)

    def test_empty_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "")
            self.assertEqual(mig.migrate_config_password(cfg)[0], "skipped")
            missing = os.path.join(td, "nope.ini")
            self.assertEqual(mig.migrate_config_password(missing)[0], "skipped")

    def test_scrubs_config_new_and_bak(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "PlainCopy42!")
            new = self._write_cfg(td, "PlainCopy42!", "config_new.ini")
            bak = self._write_cfg(td, "PlainCopy42!", "config.ini.bak.old")
            status, msg = mig.migrate_config_password(
                cfg, also_scrub=[new, bak]
            )
            self.assertEqual(status, "migrated", msg)
            for path in (new, bak):
                with open(path, encoding="utf-8") as fh:
                    val = mig.get_ini_value(fh.read(), "webAdmin", "password")
                self.assertTrue(awa.is_password_hash(val or ""), path)
                self.assertNotEqual(val, "PlainCopy42!")

    def test_verify_failure_restores_plaintext(self):
        from werkzeug.security import generate_password_hash

        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "KeepMePlain1")
            calls = {"n": 0}

            def check(_stored: str, _provided: str) -> bool:
                calls["n"] += 1
                # First call: self-check on generated hash (True).
                # Second: post-write verify (False) → restore.
                return calls["n"] == 1

            with patch.object(
                mig,
                "_load_werkzeug_hashing",
                return_value=(generate_password_hash, check, None),
            ):
                status, msg = mig.migrate_config_password(cfg)
            self.assertEqual(status, "error", msg)
            with open(cfg, encoding="utf-8") as fh:
                val = mig.get_ini_value(fh.read(), "webAdmin", "password")
            self.assertEqual(val, "KeepMePlain1")

    def test_empty_password_skips_without_werkzeug(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "")
            with patch.object(
                mig,
                "_load_werkzeug_hashing",
                return_value=(None, None, "werkzeug not installed — test"),
            ) as load_mock:
                status, msg = mig.migrate_config_password(cfg)
            self.assertEqual(status, "skipped", msg)
            self.assertIn("password empty", msg)
            # Lazy loader must not be needed for empty password.
            load_mock.assert_not_called()

    def test_plaintext_without_werkzeug_errors_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "NeedsHashNow1")
            before = open(cfg, encoding="utf-8").read()
            with patch.object(
                mig,
                "_load_werkzeug_hashing",
                return_value=(
                    None,
                    None,
                    "werkzeug not installed — run via venv "
                    "(./venv/bin/python -m modules.bootstrap_pw_migrate); "
                    "ImportError: No module named 'werkzeug'",
                ),
            ):
                status, msg = mig.migrate_config_password(cfg)
            self.assertEqual(status, "error", msg)
            self.assertIn("werkzeug", msg.lower())
            self.assertNotIn("Traceback", msg)
            with open(cfg, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), before)

    def test_cli_never_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "CliSecret88")
            rc = mig.main(["--config", cfg])
            self.assertEqual(rc, 0)
            rc2 = mig.main(["--config", os.path.join(td, "missing.ini")])
            self.assertEqual(rc2, 0)

    def test_flask_login_with_migrated_hash(self):
        from modules import admin_web as aw

        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "LoginAfterHash7")
            self.assertEqual(mig.migrate_config_password(cfg)[0], "migrated")
            stored = mig.get_ini_value(open(cfg, encoding="utf-8").read(), "webAdmin", "password")
            alert = os.path.join(td, "a.txt")
            news = os.path.join(td, "n.txt")
            open(alert, "w").write("a")
            open(news, "w").write("n")
            app = aw.create_app(
                alert_path=alert,
                news_path=news,
                log_dir=td,
                admin_username="admin",
                admin_password=stored or "",
                secret_key="unit-test-secret-key-32bytes!!",
                users_db_path=os.path.join(td, "u.db"),
            )
            client = app.test_client()
            resp = client.post(
                "/admin",
                data={"username": "admin", "password": "LoginAfterHash7"},
            )
            self.assertEqual(resp.status_code, 302)

    def test_admin_form_password_field_has_no_value(self):
        from modules import admin_config as ac

        with tempfile.TemporaryDirectory() as td:
            cfg = self._write_cfg(td, "FormSecret11")
            mig.migrate_config_password(cfg)
            import configparser

            c = configparser.ConfigParser()
            c.optionxform = str
            c.read(cfg, encoding="utf-8")
            html = ac.build_settings_form_html(c)
            self.assertIn('name="cfg__webAdmin__password"', html)
            self.assertIn("leer = unverändert", html)
            # Must not embed the hash (or any password) as input value=
            self.assertNotIn('value="scrypt:', html)
            self.assertNotIn('value="pbkdf2:', html)
            self.assertNotIn("FormSecret11", html)


if __name__ == "__main__":
    unittest.main()
