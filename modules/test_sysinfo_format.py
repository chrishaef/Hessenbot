"""Unit tests for compact !sysinfo helpers."""

from __future__ import annotations

import unittest
from unittest.mock import patch


class FormatSysinfoPortalLineTests(unittest.TestCase):
    def test_portal_line_from_public_url(self):
        import modules.settings as st
        from modules.system import format_sysinfo_portal_line

        with patch.object(st, "web_admin_public_url", "https://bot.chrishaef.de/"):
            self.assertEqual(
                format_sysinfo_portal_line(),
                "Portal: https://bot.chrishaef.de",
            )

    def test_portal_line_empty_when_unset(self):
        import modules.settings as st
        from modules.system import format_sysinfo_portal_line

        with patch.object(st, "web_admin_public_url", ""):
            self.assertEqual(format_sysinfo_portal_line(), "")


if __name__ == "__main__":
    unittest.main()
