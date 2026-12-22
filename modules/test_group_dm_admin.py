#!/usr/bin/env python3
# Flask smoke: Group-DM auth, CSRF, length limit.
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class GroupDmAdminTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)
        os.makedirs("logs", exist_ok=True)
        with open("config.ini", "w", encoding="utf-8") as f:
            f.write("[webAdmin]\nenabled = True\nusername = admin\npassword = demopass99\n")

        from modules.admin_web import create_app
        import modules.bbs_group_dm as gdm

        self.gdm = gdm
        self.gdm.GROUP_DM_PATH = "data/bbs_group_dm.pkl"
        self.gdm.GROUP_PRESETS_PATH = "data/bbs_group_presets.pkl"
        self.gdm.group_dms = []
        self.gdm.group_presets = []
        self.gdm._last_global_send_at = 0.0

        self.app = create_app(
            alert_path="alert.txt",
            news_path="news.txt",
            log_dir="logs",
            admin_username="admin",
            admin_password="demopass99",
            secret_key="test-secret-key-group-dm",
            users_db_path="data/web_users.db",
        )
        self.app.config["TESTING"] = True
        self.app.config["WTF_CSRF_ENABLED"] = False
        self.client = self.app.test_client()

        self._targets = mock.patch(
            "modules.admin_mesh_chat.list_send_targets",
            return_value=(None, [{"num": "11", "label": "N1", "search": "n1"}]),
        )
        self._iface = mock.patch(
            "modules.admin_mesh_chat.default_mesh_interface", return_value=1
        )
        self._targets.start()
        self._iface.start()

    def tearDown(self):
        self._iface.stop()
        self._targets.stop()
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def _login(self):
        return self.client.post(
            "/admin",
            data={"username": "admin", "password": "demopass99"},
            follow_redirects=True,
        )

    def _csrf(self):
        with self.client.session_transaction() as sess:
            from modules import admin_web_auth as awa

            return awa.ensure_csrf_token(sess)

    def test_anonymous_redirect(self):
        r = self.client.get("/group-dm")
        self.assertIn(r.status_code, (301, 302))

    def test_send_requires_csrf_and_accepts_valid(self):
        self._login()
        r = self.client.post(
            "/api/admin/group-dm/send",
            data={"text": "hi", "dest_nodes": "[11]", "public": "1"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.get_json().get("ok"))

        token = self._csrf()
        r2 = self.client.post(
            "/api/admin/group-dm/send",
            data={
                "text": "hi",
                "dest_nodes": "[11]",
                "public": "1",
                "csrf_token": token,
            },
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json().get("ok"))

    def test_page_maxlength_480(self):
        self._login()
        page = self.client.get("/group-dm")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('maxlength="480"', html)
        self.assertIn("csrfToken", html)


if __name__ == "__main__":
    unittest.main()
