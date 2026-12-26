"""M17: BBS – DMs aus dem Mesh sind nicht öffentlich, Sperre vor Zustellung, Ablauf wartender Post.

Run: python -m unittest modules.test_sec_radio_bbs
"""

from __future__ import annotations

import time
import unittest
from unittest.mock import MagicMock, patch

from modules.test_sec_radio_helpers import FakeRadio, RxHarness, load_bot, load_system

sysmod = load_system()
bot = load_bot()
import modules.bbstools as bbs  # noqa: E402

SENDER = 0x0A0B0C0D
TARGET = 0x0A0B0C0E


class _BbsDmCase(unittest.TestCase):
    def setUp(self):
        self.queue = [bbs.make_placeholder_dm()]
        self._patches = [
            patch.object(bbs, "bbs_dm", self.queue),
            patch.object(bbs, "save_bbsdm"),
            patch.object(bbs, "_notify_sender"),
            patch.object(bbs, "bbs_dm_record_ui_status"),
            patch.object(bbs, "bbs_dm_record_ui_message"),
            patch.object(bbs, "node_known_in_nodedb", return_value=False),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()


class RadioDmPrivacyTests(_BbsDmCase):
    def test_bbspost_dm_from_radio_is_not_public(self):
        reply = bot.handle_bbspost(f"bbspost @!{TARGET:08x} #vertraulich", SENDER, 1)
        self.assertIn("gespeichert", reply)
        entry = self.queue[1]
        self.assertEqual(bbs.dm_to(entry), TARGET)
        self.assertFalse(bbs.dm_is_public(entry))

    def test_ping_to_node_as_bbs_dm_is_not_public(self):
        with FakeRadio(sysmod), patch.object(bot, "get_num_from_short_name", return_value=TARGET), patch.object(
            bot.my_settings, "bbs_enabled", True
        ):
            bot.handle_ping(SENDER, 1, "ping @Anna", "", 0, 0, True, 0)
        self.assertEqual(len(self.queue), 2)
        self.assertFalse(bbs.dm_is_public(self.queue[1]))

    def test_portal_can_still_post_public(self):
        bbs.bbs_post_dm(TARGET, "öffentlich", 0, public=True)
        self.assertTrue(bbs.dm_is_public(self.queue[1]))


class QueueExpiryTests(_BbsDmCase):
    def _queued(self, age_days, state=None):
        bbs.bbs_post_dm(TARGET + len(self.queue), f"Post {len(self.queue)}", SENDER)
        entry = self.queue[-1]
        entry["created_at"] = time.time() - age_days * 86400
        if state:
            entry["state"] = state
        return entry

    def test_default_never_deletes_queued_mail(self):
        self._queued(400)
        with patch.object(bot.my_settings, "bbs_dm_queue_max_days", 0):
            self.assertEqual(bbs.bbs_expire_queued_dms(), 0)
            bbs.bbs_ack_maintenance_tick(1)
        self.assertEqual(len(self.queue), 2)

    def test_old_undelivered_mail_expires_when_configured(self):
        old = self._queued(31)
        fresh = self._queued(2)
        delivered = self._queued(90, state=bbs.DM_STATE_DELIVERED)
        with patch.object(bot.my_settings, "bbs_dm_queue_max_days", 30):
            removed = bbs.bbs_expire_queued_dms()
        self.assertEqual(removed, 1)
        self.assertNotIn(old, self.queue)
        self.assertIn(fresh, self.queue)
        self.assertIn(delivered, self.queue)
        bbs._notify_sender.assert_called()

    def test_maintenance_tick_runs_the_expiry(self):
        self._queued(10)
        with patch.object(bot.my_settings, "bbs_dm_queue_max_days", 7), patch.object(
            bbs, "_bbs_ack_settings", return_value=(False, 900, 5, 7200, True)
        ):
            bbs.bbs_ack_maintenance_tick(1)
        self.assertEqual(len(self.queue), 1)


class BanBeforeDeliveryTests(unittest.TestCase):
    def test_banned_node_gets_no_stored_mail(self):
        deliver = MagicMock(return_value=None)
        bans = list(sysmod.bbs_ban_list)
        try:
            with RxHarness() as rx, patch.object(bot, "bbs_enabled", True), patch(
                "modules.bbstools.bbs_try_deliver_for_node", deliver
            ), patch("modules.bbs_group_dm.group_dm_try_deliver_for_node", MagicMock(return_value=None)):
                rx.receive(SENDER, "hallo", dm=False)
                self.assertEqual(deliver.call_count, 1, "nicht gesperrt: Zustellung wird versucht")
                sysmod.bbs_ban_list.append(str(SENDER))
                replies = rx.receive(SENDER, "hallo nochmal", dm=False)
                self.assertEqual(deliver.call_count, 1, "gesperrt: keine Zustellung gespeicherter Post")
                self.assertEqual(replies, [])
        finally:
            sysmod.bbs_ban_list[:] = bans


if __name__ == "__main__":
    unittest.main()
