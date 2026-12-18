# Deep-link boot for public dashboard (#bbs / #nodedb) — hash before paint.
from __future__ import annotations

import unittest

from modules.admin_web_theme import DASH_VIEW_BOOT, portal_shell_start


class TestDashViewBoot(unittest.TestCase):
    def test_boot_snippet_sets_data_dash_view(self):
        self.assertIn('setAttribute("data-dash-view"', DASH_VIEW_BOOT)
        self.assertIn('h==="bbs"', DASH_VIEW_BOOT)
        self.assertIn('h==="nodedb"', DASH_VIEW_BOOT)
        self.assertIn('html[data-dash-view="bbs"]', DASH_VIEW_BOOT)
        self.assertIn('html[data-dash-view="nodedb"]', DASH_VIEW_BOOT)

    def test_shell_includes_boot_only_with_dash_tabs(self):
        with_tabs = portal_shell_start(
            title="Statistik",
            dash_view_tabs=True,
            show_lagebild=False,
        )
        without_tabs = portal_shell_start(
            title="FAQ",
            active_nav="faq",
            dash_view_tabs=False,
            show_lagebild=False,
        )
        self.assertIn(DASH_VIEW_BOOT, with_tabs)
        self.assertNotIn(DASH_VIEW_BOOT, without_tabs)


if __name__ == "__main__":
    unittest.main()
