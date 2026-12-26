"""M12: abgeschaltete Befehle sind über die „?“-Beinahe-Treffer-Regel nicht mehr erreichbar.

Run: python -m unittest modules.test_sec_radio_dispatch
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from modules.test_sec_radio_helpers import FakeRadio, load_bot, load_system

sysmod = load_system()
bot = load_bot()

NODE = 0x0A0B0C0D
TRAPS = ("cmd", "cmd?", "bannode", "ping", "ack", "test", "motd", "whoami")


class MessageTrapTests(unittest.TestCase):
    def test_question_rule_only_for_first_word(self):
        with patch.object(sysmod, "trap_list", TRAPS), patch.object(sysmod, "explicitCmd", True):
            self.assertFalse(sysmod.messageTrap("!fire ping?", require_bang=True))
            self.assertFalse(sysmod.messageTrap("fire ping?", require_bang=False))
            self.assertFalse(sysmod.messageTrap("!echo hallo ping?", require_bang=True))
            self.assertFalse(sysmod.messageTrap("x: id ping?", require_bang=False))
            # normale Nutzung bleibt
            self.assertTrue(sysmod.messageTrap("!ping", require_bang=True))
            self.assertTrue(sysmod.messageTrap("!ping?", require_bang=True))
            self.assertTrue(sysmod.messageTrap("ping? bitte", require_bang=False))
            self.assertTrue(sysmod.messageTrap("cmd?", require_bang=False))
            self.assertFalse(sysmod.messageTrap("hallo zusammen", require_bang=False))

    def test_non_explicit_mode_keeps_any_word(self):
        with patch.object(sysmod, "trap_list", TRAPS), patch.object(sysmod, "explicitCmd", False):
            self.assertTrue(sysmod.messageTrap("was macht ping?", require_bang=False))


class DispatchTests(unittest.TestCase):
    def _auto(self, text, is_dm=True):
        with FakeRadio(sysmod) as iface:
            reply = bot.auto_response(text, 0, 0, "", (False, "ABC"), NODE, 0, 1, is_dm)
        return reply, iface

    def test_disabled_emergency_not_dispatched(self):
        with patch.object(sysmod, "trap_list", TRAPS), patch.object(
            bot, "handle_emergency"
        ) as emergency, patch.object(bot, "handle_ping", return_value="PONG") as ping:
            reply, iface = self._auto("!fire ping?")
        emergency.assert_not_called()
        ping.assert_called_once()
        self.assertEqual(reply, "PONG")
        self.assertEqual(iface.sent, [])

    def test_disabled_echo_and_shell_not_dispatched(self):
        with patch.object(sysmod, "trap_list", TRAPS), patch.object(
            bot, "handle_echo"
        ) as echo, patch.object(bot, "handle_ping", return_value="PONG"):
            self._auto("echo ACHTUNG Evakuierung c=1 cmd?")
            self._auto("x: id ping?")
        echo.assert_not_called()

    def test_enabled_command_still_dispatched(self):
        with patch.object(sysmod, "trap_list", TRAPS + ("fire",)), patch.object(
            bot, "handle_emergency", return_value="NOTRUF"
        ) as emergency:
            reply, _ = self._auto("fire")
        emergency.assert_called_once()
        self.assertEqual(reply, "NOTRUF")

    def test_handle_emergency_checks_switch(self):
        with patch.object(bot.my_settings, "emergency_responder_enabled", False):
            with FakeRadio(sysmod) as iface:
                reply = bot.handle_emergency(NODE, 1, "fire")
        self.assertEqual(reply, "")
        self.assertEqual(iface.sent, [], "kein Notruf-Broadcast bei abgeschaltetem Handler")

    def test_handle_echo_checks_switch(self):
        with patch.object(bot.my_settings, "enableEcho", False), patch.object(
            bot, "isNodeAdmin", return_value=True
        ):
            with FakeRadio(sysmod) as iface:
                reply = bot.handle_echo("echo ACHTUNG c=1", NODE, 1, True, 0)
        self.assertEqual(reply, "")
        self.assertEqual(iface.sent, [])


if __name__ == "__main__":
    unittest.main()
