#!/usr/bin/env python3
# Unit tests for BBS Group-DM backend (no radio).
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class BbsGroupDmTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)

        import modules.bbs_group_dm as gdm

        self.gdm = gdm
        self.gdm.GROUP_DM_PATH = "data/bbs_group_dm.pkl"
        self.gdm.GROUP_PRESETS_PATH = "data/bbs_group_presets.pkl"
        self.gdm.group_dms = []
        self.gdm.group_presets = []
        self.gdm._last_global_send_at = 0.0

        self._settings = mock.patch.object(
            self.gdm,
            "_group_settings",
            return_value=(20, 5.0),
        )
        self._settings.start()
        self._ack = mock.patch(
            "modules.bbs_group_dm._bbs_ack_settings",
            return_value=(True, 900, 5, 7200, True),
        )
        self._ack.start()
        self._known = mock.patch(
            "modules.bbs_group_dm.node_known_in_nodedb", return_value=True
        )
        self._known.start()
        self._ui_msg = mock.patch("modules.bbs_group_dm.bbs_dm_record_ui_message")
        self._ui_msg.start()
        self._ui_st = mock.patch("modules.bbs_group_dm.bbs_dm_record_ui_status")
        self._ui_st.start()

    def tearDown(self):
        self._ui_st.stop()
        self._ui_msg.stop()
        self._known.stop()
        self._ack.stop()
        self._settings.stop()
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def test_post_and_sequential_deliver(self):
        ok, msg, g = self.gdm.bbs_post_group_dm(
            [101, 102, 103], "hello group", 0, require_user_ack=False, public=True
        )
        self.assertTrue(ok)
        self.assertEqual(len(g["recipients"]), 3)
        self.assertEqual(g["state"], self.gdm.PARENT_OPEN)

        with mock.patch.object(self.gdm, "_send_recipient", return_value=True) as send:
            r1 = self.gdm.deliver_group_recipient(g, g["recipients"][0], device_id=1)
            self.assertEqual(r1, "delivered")
            self.assertEqual(send.call_count, 1)
            self.assertEqual(g["recipients"][0]["state"], self.gdm.RECIPIENT_DELIVERED)

            # Gap blocks maintenance until elapsed
            self.gdm._last_global_send_at = time.time()
            self.gdm.group_dm_maintenance_tick(1)
            self.assertEqual(g["recipients"][1]["state"], "queued")

            self.gdm._last_global_send_at = 0.0
            self.gdm.group_dm_maintenance_tick(1)
            self.assertEqual(g["recipients"][1]["state"], self.gdm.RECIPIENT_DELIVERED)

    def test_ack_per_node(self):
        ok, _msg, g = self.gdm.bbs_post_group_dm(
            [201, 202], "ack me", 0, require_user_ack=True
        )
        self.assertTrue(ok)
        mid0 = g["recipients"][0]["msg_id"]
        mid1 = g["recipients"][1]["msg_id"]
        self.assertTrue(mid0)
        self.assertNotEqual(mid0, mid1)

        with mock.patch.object(self.gdm, "_send_recipient", return_value=True):
            self.assertEqual(
                self.gdm.deliver_group_recipient(g, g["recipients"][0]),
                "awaiting_user_ack",
            )
            self.gdm._last_global_send_at = 0.0
            self.assertEqual(
                self.gdm.deliver_group_recipient(g, g["recipients"][1]),
                "awaiting_user_ack",
            )

        reply = self.gdm.group_dm_handle_user_ack(201, mid0)
        self.assertIn("Danke", reply or "")
        self.assertEqual(g["recipients"][0]["state"], "acked")
        self.assertEqual(g["recipients"][1]["state"], "awaiting_user_ack")
        self.assertEqual(g["state"], self.gdm.PARENT_OPEN)

        reply2 = self.gdm.group_dm_handle_user_ack(202, mid1)
        self.assertIn("Danke", reply2 or "")
        self.assertEqual(g["state"], self.gdm.PARENT_DONE)

    def test_max_recipients_and_cancel(self):
        self._settings.stop()
        with mock.patch.object(self.gdm, "_group_settings", return_value=(2, 5.0)):
            ok, msg, _g = self.gdm.bbs_post_group_dm([1, 2, 3], "too many", 0)
            self.assertFalse(ok)
            self.assertIn("Maximal", msg)

            ok2, _m, g = self.gdm.bbs_post_group_dm([11, 12], "ok", 0)
            self.assertTrue(ok2)
            cok, cmsg = self.gdm.cancel_group_dm(g["id"])
            self.assertTrue(cok)
            self.assertEqual(g["state"], self.gdm.PARENT_CANCELLED)
            self.assertTrue(
                all(r["state"] == self.gdm.RECIPIENT_CANCELLED for r in g["recipients"])
            )
        self._settings = mock.patch.object(
            self.gdm, "_group_settings", return_value=(20, 5.0)
        )
        self._settings.start()

    def test_public_filter_and_alert_wire(self):
        from modules.mesh_alert import MESH_ALERT_BELL

        ok, _m, g = self.gdm.bbs_post_group_dm(
            [9], "secret", 0, public=False, alert_bell=True
        )
        self.assertTrue(ok)
        self.assertFalse(g["public"])
        pubs = self.gdm.list_public_group_dms()
        self.assertEqual(pubs, [])
        wire = self.gdm.format_group_mail_body(g, g["recipients"][0], 1)
        self.assertTrue(wire.startswith(MESH_ALERT_BELL))
        self.assertIn("Mail: secret", wire)

    def test_presets_crud(self):
        ok, _m, p = self.gdm.create_preset("Team Nord", [1, 2, 2, 3])
        self.assertTrue(ok)
        self.assertEqual(p["nodes"], [1, 2, 3])
        self.assertEqual(len(self.gdm.list_presets()), 1)
        rok, _ = self.gdm.rename_preset(p["id"], "Team Nord+")
        self.assertTrue(rok)
        self.assertEqual(self.gdm.get_preset(p["id"])["name"], "Team Nord+")
        uok, _ = self.gdm.update_preset_nodes(p["id"], [5, 6])
        self.assertTrue(uok)
        dok, _ = self.gdm.delete_preset(p["id"])
        self.assertTrue(dok)
        self.assertEqual(self.gdm.list_presets(), [])


if __name__ == "__main__":
    unittest.main()
