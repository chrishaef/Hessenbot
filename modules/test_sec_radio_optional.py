"""M19 / M20 / L14: E-Mail-Gateway, Inventar und Umfragen.

Run: python -m unittest modules.test_sec_radio_optional
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from modules.test_sec_radio_helpers import load_bot, load_system

sysmod = load_system()
bot = load_bot()
import modules.inventory as inv  # noqa: E402
import modules.polls as polls  # noqa: E402
import modules.smtp as smtp  # noqa: E402

NODE = 0x0A0B0C0D
ADMIN = 305419896
REFUSED = "Admin-Befehl nur per verschlüsselter DM (PKI)."


class SmtpTests(unittest.TestCase):
    def setUp(self):
        self.server = MagicMock()
        self._bans = list(sysmod.bbs_ban_list)
        self._patches = [
            patch.object(smtp.smtplib, "SMTP", return_value=self.server),
            patch.object(smtp, "sysopEmails", ["sysop@example.org"]),
            patch.object(bot.my_settings, "smtp_max_per_node_per_day", 10, create=True),
            patch.object(bot.my_settings, "smtp_max_per_day", 50, create=True),
        ]
        for p in self._patches:
            p.start()
        smtp.smtpThrottle.clear()
        smtp._mail_day = ""
        smtp._mail_count_node.clear()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        sysmod.bbs_ban_list[:] = self._bans
        smtp.smtpThrottle.clear()
        smtp._mail_day = ""
        smtp._mail_count_node.clear()

    def sent(self):
        return self.server.send_message.call_count

    def test_single_recipient_only(self):
        self.assertEqual(
            smtp.handle_email(NODE, "email: a@example.org, b@example.net #Hallo"),
            "⛔️Nur eine E-Mail-Adresse je Nachricht",
        )
        self.assertFalse(smtp.send_email("a@example.org,b@example.net", "x", NODE))
        self.assertFalse(smtp.send_email("a@example.org b@example.net", "x", NODE))
        self.assertFalse(smtp.send_email("a@example.org;b@example.net", "x", NODE))
        self.assertEqual(self.sent(), 0)
        self.assertEqual(smtp.handle_email(NODE, "email: a@example.org #Hallo"), "📧Email-sent 📤")
        self.assertEqual(self.sent(), 1)

    def test_stored_address_must_be_single_too(self):
        with patch.object(smtp, "store_email") as store:
            self.assertIn("valid", smtp.handle_email(NODE, "setemail a@example.org, b@example.net"))
            store.assert_not_called()

    def test_banned_node_cannot_send(self):
        sysmod.bbs_ban_list.append(str(NODE))
        with patch.object(smtp, "bbs_ban_list", sysmod.bbs_ban_list):
            result = smtp.send_email("a@example.org", "x", NODE)
        self.assertNotEqual(result, True)
        self.assertEqual(self.sent(), 0)

    def test_per_node_daily_cap(self):
        bot.my_settings.smtp_max_per_node_per_day = 2
        results = [smtp.send_email(f"u{i}@example.org", "x", NODE) for i in range(4)]
        self.assertEqual(results[:2], [True, True])
        self.assertEqual(results[2:], ["⛔️Tageslimit für E-Mails erreicht"] * 2)
        self.assertEqual(self.sent(), 2)
        # andere Node hat ihr eigenes Kontingent
        self.assertTrue(smtp.send_email("z@example.org", "x", NODE + 1))

    def test_global_daily_cap(self):
        bot.my_settings.smtp_max_per_day = 3
        results = [smtp.send_email(f"g{i}@example.org", "x", NODE + i) for i in range(6)]
        self.assertEqual(results.count(True), 3)
        self.assertEqual(self.sent(), 3)

    def test_caps_reset_on_a_new_day(self):
        bot.my_settings.smtp_max_per_day = 1
        self.assertTrue(smtp.send_email("d1@example.org", "x", NODE))
        self.assertNotEqual(smtp.send_email("d2@example.org", "x", NODE), True)
        smtp._mail_day = "1999-01-01"
        self.assertTrue(smtp.send_email("d3@example.org", "x", NODE))

    def test_operator_mail_is_not_capped(self):
        bot.my_settings.smtp_max_per_day = 1
        self.assertTrue(smtp.send_email("d1@example.org", "x", NODE))
        # Notruf-Mail an den Betreiber und Sentry-Mail (nodeID 0) gehen weiter raus
        self.assertTrue(smtp.send_email("sysop@example.org", "Notruf", NODE))
        smtp.smtpThrottle.clear()
        self.assertTrue(smtp.send_email("sysop@example.org", "Sentry"))

    def test_throttle_table_is_bounded(self):
        bot.my_settings.smtp_max_per_day = 0
        bot.my_settings.smtp_max_per_node_per_day = 0
        with patch.object(smtp, "SMTP_THROTTLE_MAX_ENTRIES", 20):
            for i in range(60):
                smtp.send_email(f"t{i}@example.org", "x", NODE)
            self.assertLessEqual(len(smtp.smtpThrottle), 20)

    def test_throttled_mail_is_not_reported_as_sent(self):
        self.assertEqual(smtp.handle_email(NODE, "email: a@example.org #eins"), "📧Email-sent 📤")
        self.assertIn("throttled", smtp.handle_email(NODE, "email: a@example.org #zwei"))
        self.assertEqual(self.sent(), 1)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self._admins = list(sysmod.bbs_admin_list)
        sysmod.bbs_admin_list[:] = [str(ADMIN)]
        self._require = getattr(bot.my_settings, "bbs_admin_require_pki", True)
        bot.my_settings.bbs_admin_require_pki = True
        self.reset = patch.object(inv, "reset_item", return_value="reset ok").start()
        self.remove = patch.object(inv, "remove_item", return_value="removed").start()
        self.add = patch.object(inv, "add_item", return_value="added").start()

    def tearDown(self):
        patch.stopall()
        sysmod.bbs_admin_list[:] = self._admins
        bot.my_settings.bbs_admin_require_pki = self._require
        sysmod.clear_rx_context()

    def test_ordinary_user_cannot_reset_or_remove(self):
        sysmod.set_rx_context(node_id=NODE, is_dm=True, pki=True)
        self.assertEqual(inv.process_inventory_command(NODE, "itemreset Wasser price=0 qty=999"), "Nur für Admins.")
        self.assertEqual(inv.process_inventory_command(NODE, "itemremove Wasser"), "Nur für Admins.")
        self.reset.assert_not_called()
        self.remove.assert_not_called()

    def test_forged_admin_number_is_refused(self):
        sysmod.set_rx_context(node_id=ADMIN, is_dm=True, pki=False)
        self.assertEqual(inv.process_inventory_command(ADMIN, "itemremove Wasser"), REFUSED)
        self.remove.assert_not_called()

    def test_authenticated_admin_can_reset_and_remove(self):
        sysmod.set_rx_context(node_id=ADMIN, is_dm=True, pki=True)
        self.assertEqual(inv.process_inventory_command(ADMIN, "itemreset Wasser price=2"), "reset ok")
        self.assertEqual(inv.process_inventory_command(ADMIN, "itemremove Wasser"), "removed")

    def test_other_inventory_commands_unchanged(self):
        sysmod.set_rx_context(node_id=NODE, is_dm=True, pki=False)
        self.assertEqual(inv.process_inventory_command(NODE, "itemadd Wasser 5"), "added")


class PollTests(unittest.TestCase):
    def setUp(self):
        self.store = {
            "next_id": 2,
            "polls": {"1": {"id": 1, "question": "?", "options": ["a", "b"], "active": True,
                            "votes": {}, "node_choice": {}}},
        }
        self._patches = [
            patch.object(polls, "_poll_store", self.store),
            patch.object(polls, "save_polls", return_value=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()

    def test_refused_revote_keeps_the_first_vote(self):
        with patch.object(bot.my_settings, "polls_allow_revote", False):
            self.assertIn("Stimme", polls.cast_vote(1, 1, NODE))
            reply = polls.cast_vote(1, 2, NODE)
        self.assertIn("bereits abgestimmt", reply)
        poll = self.store["polls"]["1"]
        self.assertEqual(poll["votes"]["0"], [str(NODE)], "die erste Stimme bleibt gezählt")
        self.assertEqual(poll["votes"].get("1", []), [])

    def test_revote_still_moves_the_vote_when_allowed(self):
        with patch.object(bot.my_settings, "polls_allow_revote", True):
            polls.cast_vote(1, 1, NODE)
            polls.cast_vote(1, 2, NODE)
        poll = self.store["polls"]["1"]
        self.assertEqual(poll["votes"]["0"], [])
        self.assertEqual(poll["votes"]["1"], [str(NODE)])


if __name__ == "__main__":
    unittest.main()
