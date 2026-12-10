#!/usr/bin/env python3
# Public portal Group-DM filter + XSS escape.
import os
import sys
import tempfile
import time
import unittest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class GroupDmPublicPortalTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)
        import modules.bbs_group_dm as gdm

        self.gdm = gdm
        self.gdm.GROUP_DM_PATH = "data/bbs_group_dm.pkl"
        self.gdm.group_dms = []
        self.gdm._last_global_send_at = 0.0

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def test_public_filter_and_xss_escape(self):
        from modules.web_dashboard import _render_bbs_group_dm_public_html

        now = time.time()
        self.gdm.group_dms = [
            {
                "id": "pub1",
                "body": "<script>alert(1)</script>",
                "public": True,
                "state": self.gdm.PARENT_OPEN,
                "created_at": now,
                "recipients": [
                    {
                        "to": 1,
                        "state": "queued",
                        "status_changed_at": now,
                        "history": [],
                    }
                ],
            },
            {
                "id": "priv1",
                "body": "secret",
                "public": False,
                "state": self.gdm.PARENT_OPEN,
                "created_at": now,
                "recipients": [],
            },
        ]
        pubs = self.gdm.list_public_group_dms()
        self.assertEqual(len(pubs), 1)
        html = _render_bbs_group_dm_public_html(pubs, enabled=True)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("secret", html)


if __name__ == "__main__":
    unittest.main()
