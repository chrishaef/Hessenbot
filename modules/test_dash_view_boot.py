# Legacy /#bbs /#nodedb bookmarks redirect to real routes.
from __future__ import annotations

import unittest

from modules.admin_web_theme import DASH_HASH_REDIRECT, portal_shell_start


class TestDashHashRedirect(unittest.TestCase):
    def test_redirect_snippet_targets_bbs_and_nodedb(self):
        self.assertIn('h==="bbs"', DASH_HASH_REDIRECT)
        self.assertIn('h==="nodedb"', DASH_HASH_REDIRECT)
        self.assertIn("location.replace", DASH_HASH_REDIRECT)
        self.assertIn('"/"+h', DASH_HASH_REDIRECT)

    def test_shell_includes_redirect_only_when_requested(self):
        with_redir = portal_shell_start(
            title="Statistik",
            hash_redirect=True,
            show_lagebild=False,
        )
        without = portal_shell_start(
            title="FAQ",
            active_nav="faq",
            hash_redirect=False,
            show_lagebild=False,
        )
        self.assertIn(DASH_HASH_REDIRECT, with_redir)
        self.assertNotIn(DASH_HASH_REDIRECT, without)
        self.assertIn('href="/bbs"', with_redir)
        self.assertIn('href="/nodedb"', with_redir)


if __name__ == "__main__":
    unittest.main()
