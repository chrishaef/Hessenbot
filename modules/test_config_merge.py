#!/usr/bin/env python3
"""Regression: additive config.template → config.ini never rewrites existing content."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "configMerge", _ROOT / "script" / "configMerge.py"
)
assert _SPEC and _SPEC.loader
cm = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cm)


TEMPLATE = """# header
[general]
# keep me
motd = Hello
# empty default
favoriteNodeList =
# new option docs
brandNewKey = False
secretPassword = hunter2
WeirdCase = from-template

[brandNewSection]
# section comment
alpha = 1
"""

USER = """# header
[general]
# keep me
motd = Custom Motd
# intentional empty (must stay empty)
favoriteNodeList =
# unusual spacing / formatting must stay
respond_by_dm_only=True
# user-only
customOnly = yes
# different casing than template WeirdCase
weirdcase = keep-me

[extra]
mine = 1
"""


class AdditiveMergeTextTests(unittest.TestCase):
    def test_preserves_existing_values_and_custom_keys(self):
        out, _log = cm.additive_merge_text(TEMPLATE, USER)
        cm.assert_user_content_preserved(USER, out)
        self.assertIn("motd = Custom Motd", out)
        self.assertIn("customOnly = yes", out)
        self.assertIn("[extra]", out)
        self.assertIn("mine = 1", out)
        self.assertNotIn("motd = Hello", out)

    def test_preserves_empty_values(self):
        out, log = cm.additive_merge_text(TEMPLATE, USER)
        cm.assert_user_content_preserved(USER, out)
        # Still exactly the empty assignment from the user file (not filled from template)
        self.assertIn("# intentional empty (must stay empty)\nfavoriteNodeList =\n", out)
        self.assertFalse(
            any("favoriteNodeList" in line and "added" in line for line in log)
        )

    def test_preserves_formatting_and_spacing(self):
        out, _log = cm.additive_merge_text(TEMPLATE, USER)
        cm.assert_user_content_preserved(USER, out)
        self.assertIn("respond_by_dm_only=True", out)
        self.assertNotIn("respond_by_dm_only = True", out)

    def test_case_insensitive_key_does_not_overwrite_or_duplicate(self):
        out, log = cm.additive_merge_text(TEMPLATE, USER)
        cm.assert_user_content_preserved(USER, out)
        self.assertIn("weirdcase = keep-me", out)
        self.assertNotIn("WeirdCase = from-template", out)
        self.assertEqual(out.lower().count("weirdcase ="), 1)
        self.assertFalse(any("WeirdCase" in line and "added" in line for line in log))

    def test_case_insensitive_section_reuses_user_header(self):
        template = "[General]\nmotd = Hello\nnewKey = 1\n"
        user = "[general]\nmotd = Mine\n"
        out, log = cm.additive_merge_text(template, user)
        cm.assert_user_content_preserved(user, out)
        self.assertIn("[general]", out)
        self.assertNotIn("[General]", out)
        self.assertIn("motd = Mine", out)
        self.assertIn("newKey = 1", out)
        self.assertTrue(any("newKey" in line for line in log))

    def test_adds_missing_keys_with_default_and_comment(self):
        out, log = cm.additive_merge_text(TEMPLATE, USER)
        self.assertIn("brandNewKey = False", out)
        self.assertIn("# new option docs", out)
        self.assertTrue(any("brandNewKey" in line and "added" in line for line in log))

    def test_adds_missing_section(self):
        out, log = cm.additive_merge_text(TEMPLATE, USER)
        self.assertIn("[brandNewSection]", out)
        self.assertIn("alpha = 1", out)
        self.assertTrue(any("new section" in line for line in log))

    def test_never_deletes_user_only_section_or_comments(self):
        out, _log = cm.additive_merge_text(TEMPLATE, USER)
        cm.assert_user_content_preserved(USER, out)
        self.assertIn("# header", out)
        self.assertIn("# keep me", out)
        self.assertIn("# user-only", out)
        self.assertIn("[extra]", out)

    def test_idempotent(self):
        once, _ = cm.additive_merge_text(TEMPLATE, USER)
        twice, log2 = cm.additive_merge_text(TEMPLATE, once)
        self.assertEqual(once, twice)
        self.assertEqual(log2, [])
        cm.assert_user_content_preserved(USER, once)

    def test_secret_values_redacted_in_log(self):
        _out, log = cm.additive_merge_text(TEMPLATE, USER)
        joined = "\n".join(log)
        self.assertIn("secretPassword", joined)
        self.assertIn("[redacted]", joined)
        self.assertNotIn("hunter2", joined)


class ApplyAdditiveFileTests(unittest.TestCase):
    def test_atomic_apply_backup_and_no_clobber(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tpl = root / "config.template"
            cfg = root / "config.ini"
            tpl.write_text(TEMPLATE, encoding="utf-8")
            cfg.write_text(USER, encoding="utf-8")
            before = cfg.read_text(encoding="utf-8")

            ok, msg, changes = cm.apply_additive_to_config_ini(str(tpl), str(cfg))
            self.assertTrue(ok, msg)
            self.assertTrue(changes)
            after = cfg.read_text(encoding="utf-8")
            cm.assert_user_content_preserved(before, after)
            self.assertIn("brandNewKey = False", after)
            self.assertIn("motd = Custom Motd", after)
            self.assertIn("favoriteNodeList =\n", after)
            self.assertIn("weirdcase = keep-me", after)
            self.assertTrue((root / "config.ini.bak").is_file())
            stamped = list(root.glob("config.ini.bak.*"))
            self.assertTrue(stamped)
            self.assertEqual(stamped[0].read_text(encoding="utf-8"), before)

            ok2, msg2, changes2 = cm.apply_additive_to_config_ini(str(tpl), str(cfg))
            self.assertTrue(ok2, msg2)
            self.assertEqual(changes2, [])
            self.assertEqual(cfg.read_text(encoding="utf-8"), after)

    def test_cli_path_applies_additively_like_update_sh(self):
        """Same helpers update.sh uses (configMerge apply + optional config_new.ini)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tpl = root / "config.template"
            cfg = root / "config.ini"
            ref = root / "config_new.ini"
            tpl.write_text(TEMPLATE, encoding="utf-8")
            cfg.write_text(USER, encoding="utf-8")
            before = cfg.read_text(encoding="utf-8")
            cm.merge_configs(str(tpl), str(cfg), str(ref))
            ok, msg, changes = cm.apply_additive_to_config_ini(str(tpl), str(cfg))
            self.assertTrue(ok, msg)
            after = cfg.read_text(encoding="utf-8")
            cm.assert_user_content_preserved(before, after)
            self.assertTrue(any("brandNewKey" in c for c in changes))
            self.assertTrue(ref.is_file())
            # Reference must keep user override for motd
            self.assertIn("Custom Motd", ref.read_text(encoding="utf-8"))

    def test_error_leaves_config_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.ini"
            cfg.write_text(USER, encoding="utf-8")
            before = cfg.read_text(encoding="utf-8")
            ok, msg, _ = cm.apply_additive_to_config_ini(
                str(root / "missing.template"), str(cfg)
            )
            self.assertFalse(ok)
            self.assertIn("missing", msg.lower())
            self.assertEqual(cfg.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
