"""H4: Admin-Aktionen aus dem Mesh nur für angemeldete Admins (DM an den Bot + PKI).

Run: python -m unittest modules.test_sec_radio_admin_auth
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from modules.test_sec_radio_helpers import FakeRadio, RxHarness, load_bot, load_system

sysmod = load_system()
bot = load_bot()

ADMIN = 305419896
USER = 2271560481
REFUSED = "Admin-Befehl nur per verschlüsselter DM (PKI)."


class _AdminCase(unittest.TestCase):
    def setUp(self):
        self._admins = list(sysmod.bbs_admin_list)
        sysmod.bbs_admin_list[:] = [str(ADMIN)]
        self._require = getattr(bot.my_settings, "bbs_admin_require_pki", True)
        bot.my_settings.bbs_admin_require_pki = True
        sysmod.clear_rx_context()
        sysmod.reset_rate_limit()

    def tearDown(self):
        sysmod.bbs_admin_list[:] = self._admins
        bot.my_settings.bbs_admin_require_pki = self._require
        sysmod.clear_rx_context()
        sysmod.reset_rate_limit()

    def forged(self, node=ADMIN):
        """DM mit Admin-Nummer, aber ohne PKI (Kanal-Schlüssel / gefälschter Absender)."""
        sysmod.set_rx_context(node_id=node, is_dm=True, pki=False)

    def authed(self, node=ADMIN):
        sysmod.set_rx_context(node_id=node, is_dm=True, pki=True)


class HelperTests(_AdminCase):
    def test_refusal_text(self):
        self.assertEqual(sysmod.ADMIN_AUTH_REFUSED, REFUSED)

    def test_no_context_is_never_admin(self):
        self.assertTrue(sysmod.isNodeAdmin(ADMIN))
        self.assertFalse(sysmod.is_authenticated_admin(ADMIN))

    def test_dm_with_pki_is_admin(self):
        self.authed()
        self.assertTrue(sysmod.is_authenticated_admin(ADMIN))
        self.assertTrue(sysmod.is_authenticated_admin(str(ADMIN)))
        self.assertEqual(sysmod.admin_auth_refusal(ADMIN), "")

    def test_dm_without_pki_is_refused(self):
        self.forged()
        self.assertFalse(sysmod.is_authenticated_admin(ADMIN))
        self.assertEqual(sysmod.admin_auth_refusal(ADMIN), REFUSED)

    def test_channel_message_is_refused_even_with_pki(self):
        sysmod.set_rx_context(node_id=ADMIN, is_dm=False, pki=True)
        self.assertFalse(sysmod.is_authenticated_admin(ADMIN))

    def test_context_of_other_sender_does_not_count(self):
        self.authed(node=USER)
        self.assertFalse(sysmod.is_authenticated_admin(ADMIN))
        self.assertFalse(sysmod.is_authenticated_admin(USER))
        self.assertEqual(sysmod.admin_auth_refusal(USER), "")

    def test_switch_off_accepts_plain_dm_but_not_channel(self):
        bot.my_settings.bbs_admin_require_pki = False
        self.forged()
        self.assertTrue(sysmod.is_authenticated_admin(ADMIN))
        sysmod.set_rx_context(node_id=ADMIN, is_dm=False, pki=False)
        self.assertFalse(sysmod.is_authenticated_admin(ADMIN))

    def test_pki_flag_must_be_true(self):
        self.assertTrue(sysmod.packet_is_pki_encrypted({"pkiEncrypted": True}))
        for packet in ({}, {"pkiEncrypted": False}, {"pkiEncrypted": "true"}, {"publicKey": "abc"}, None):
            self.assertFalse(sysmod.packet_is_pki_encrypted(packet))


class AdminActionTests(_AdminCase):
    def test_bannode(self):
        bans = list(sysmod.bbs_ban_list)
        try:
            with patch.object(sysmod, "save_bbsBanList"):
                self.forged()
                self.assertEqual(sysmod.handle_bbsban("bannode add 777", ADMIN, True), REFUSED)
                self.assertNotIn("777", sysmod.bbs_ban_list)
                self.authed()
                self.assertIn("added", sysmod.handle_bbsban("bannode add 777", ADMIN, True))
                self.assertIn("777", sysmod.bbs_ban_list)
        finally:
            sysmod.bbs_ban_list[:] = bans

    def test_motd(self):
        with patch.object(bot.my_settings, "MOTD", "alt"):
            self.forged()
            self.assertEqual(bot.handle_motd("motd $ ACHTUNG", ADMIN, True), REFUSED)
            self.assertEqual(bot.my_settings.MOTD, "alt")
            self.authed()
            self.assertIn("geändert", bot.handle_motd("motd $ neu", ADMIN, True))
            self.assertEqual(bot.my_settings.MOTD.strip(), "neu")

    def test_echo_to_other_channel(self):
        with patch.object(bot.my_settings, "enableEcho", True):
            with FakeRadio(sysmod) as iface:
                self.forged()
                self.assertEqual(bot.handle_echo("echo ACHTUNG Evakuierung c=1", ADMIN, 1, True, 0), REFUSED)
                self.assertEqual(iface.sent, [])
                # ohne c=/d= bleibt es das normale Echo an den Absender
                self.assertEqual(bot.handle_echo("echo hallo", ADMIN, 1, True, 0), "hallo")
                self.assertEqual(iface.sent, [])
                self.authed()
                reply = bot.handle_echo("echo Hinweis c=1", ADMIN, 1, True, 0)
                self.assertIn("Kanal 1", reply)
                self.assertEqual(iface.texts, ["Hinweis"])

    def test_bbsdelete(self):
        import modules.bbstools as bbs

        posts = [[1, "S1", "B1", USER, "", 0, 0], [2, "S2", "B2", USER, "", 0, 0]]
        with patch.object(bbs, "bbs_messages", posts), patch.object(bbs, "save_bbsdb"):
            self.forged()
            self.assertEqual(bbs.bbs_delete_message(1, ADMIN), REFUSED)
            self.assertEqual(len(posts), 2)
            # ein Fremder ohne Admin-Nummer wie bisher
            self.assertIn("nicht löschen", bbs.bbs_delete_message(1, 999))
            # Autor löscht weiterhin ohne Anmeldung
            sysmod.clear_rx_context()
            self.assertIn("gelöscht", bbs.bbs_delete_message(1, USER))
            self.assertEqual(len(posts), 1)
            self.authed()
            self.assertIn("gelöscht", bbs.bbs_delete_message(1, ADMIN))
            self.assertEqual(posts, [])

    def test_leaderboard_reset(self):
        with patch.object(sysmod, "initializeMeshLeaderboard") as init:
            self.forged()
            self.assertEqual(sysmod.get_mesh_leaderboard("leaderboard reset", ADMIN, 1), REFUSED)
            init.assert_not_called()
            self.authed()
            self.assertIn("zurückgesetzt", sysmod.get_mesh_leaderboard("leaderboard reset", ADMIN, 1))
            init.assert_called_once()

    def test_checklist_approve(self):
        import modules.checklist as cl

        with patch.object(cl, "approve_checkin", return_value="approved") as approve:
            self.forged()
            self.assertEqual(cl.process_checklist_command(ADMIN, "approvecl 3"), REFUSED)
            self.assertEqual(cl.process_checklist_command(ADMIN, "denycl 3"), REFUSED)
            approve.assert_not_called()
            self.assertIn("permission", cl.process_checklist_command(USER, "approvecl 3"))
            self.authed()
            self.assertEqual(cl.process_checklist_command(ADMIN, "approvecl 3"), "approved")

    def test_trace_status(self):
        with patch("modules.trace.format_trace_admin_status", return_value="Trace: idle Q=0"):
            self.forged()
            self.assertEqual(bot.handle_trace("trace status", ADMIN, 1, 0), REFUSED)
            self.assertIn("nur für Mesh-Admins", bot.handle_trace("trace status", USER, 1, 0))
            self.authed()
            self.assertEqual(bot.handle_trace("trace status", ADMIN, 1, 0), "Trace: idle Q=0")

    def test_rate_limit_exemption_needs_authentication(self):
        with patch.object(bot.my_settings, "cmdRateLimitEnabled", True), patch.object(
            bot.my_settings, "cmdRateLimitMax", 3
        ), patch.object(bot.my_settings, "cmdExpensiveCooldownSec", 0):
            self.forged()
            results = [sysmod.check_command_throttle(ADMIN, command_token="ping") for _ in range(5)]
            self.assertEqual(results[:3], [None, None, None])
            self.assertIsNotNone(results[3], "gefälschte Admin-Nummer wird gedrosselt wie jede andere")
            sysmod.reset_rate_limit()
            self.authed()
            results = [sysmod.check_command_throttle(ADMIN, command_token="ping") for _ in range(8)]
            self.assertEqual(results, [None] * 8)

    def test_api_throttle_exemption_needs_authentication(self):
        saved = list(sysmod.apiThrottleList)
        try:
            with patch.object(sysmod, "apiThrottleValue", 2), patch.object(sysmod, "autoBanEnabled", False):
                self.forged()
                results = [sysmod.api_throttle(ADMIN, 1, apiName="t") for _ in range(4)]
                self.assertTrue(results[-1])
                sysmod.apiThrottleList[:] = []
                self.authed()
                self.assertEqual([sysmod.api_throttle(ADMIN, 1, apiName="t") for _ in range(6)], [False] * 6)
        finally:
            sysmod.apiThrottleList[:] = saved


class ReceivePathTests(_AdminCase):
    """Ende zu Ende durch onReceive: der PKI-Status des Pakets entscheidet."""

    def test_forged_dm_is_refused_and_pki_dm_is_accepted(self):
        bans = list(sysmod.bbs_ban_list)
        try:
            with RxHarness() as rx, patch.object(sysmod, "save_bbsBanList"):
                replies = rx.receive(ADMIN, "bannode add 4711", dm=True, pki=False)
                self.assertEqual(replies, [REFUSED])
                self.assertNotIn("4711", sysmod.bbs_ban_list)
                replies = rx.receive(ADMIN, "bannode add 4711", dm=True, pki=True)
                self.assertEqual(len(replies), 1)
                self.assertIn("4711", replies[0])
                self.assertIn("4711", sysmod.bbs_ban_list)
                self.assertEqual(sysmod.get_rx_context(), {}, "Kontext nach der Nachricht gelöscht")
        finally:
            sysmod.bbs_ban_list[:] = bans

    def test_admin_command_on_channel_is_refused(self):
        with RxHarness() as rx, patch.object(bot.my_settings, "ignoreChannels", []), patch.object(
            bot.my_settings, "ignoreDefaultChannel", False
        ), patch.object(bot.my_settings, "MOTD", "alt"):
            replies = rx.receive(ADMIN, "!motd $ ACHTUNG Evakuierung", dm=False, pki=True, channel=1)
            self.assertEqual(replies, [REFUSED])
            self.assertEqual(bot.my_settings.MOTD, "alt")

    def test_forged_admin_dm_is_rate_limited(self):
        with RxHarness() as rx, patch.object(bot.my_settings, "cmdRateLimitMax", 3), patch.object(
            bot.my_settings, "cmdRateLimitEnabled", True
        ), patch.object(bot, "handle_ping", return_value="PONG"):
            answers = [rx.receive(ADMIN, "ping", dm=True, pki=False) for _ in range(6)]
            self.assertEqual(answers[:3], [["PONG"]] * 3)
            self.assertNotIn(["PONG"], answers[3:])


if __name__ == "__main__":
    unittest.main()
