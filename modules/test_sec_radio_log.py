"""M16: Text aus dem Mesh kann keine Logzeilen fälschen – ein Eintrag ist immer eine Zeile.

Run: python -m unittest modules.test_sec_radio_log
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest

from modules.test_sec_radio_helpers import ensure_config

ensure_config()
import modules.log as botlog  # noqa: E402

FORGED = (
    "x #y\n2026-12-26 12:00:00,000 |     INFO | System: BBS DM Delivery: "
    "from=1 to=2 public=True"
)


def _record(msg, level=logging.INFO, exc_info=None):
    return logging.LogRecord("t", level, __file__, 1, msg, None, exc_info)


class FileFormatterTests(unittest.TestCase):
    def setUp(self):
        self.fmt = botlog.plainFormatter(botlog.logFormat)

    def test_newline_in_message_cannot_start_a_new_record(self):
        out = self.fmt.format(_record(f"System: NEW Message Posted, subject: {FORGED}"))
        self.assertNotIn("\n", out)
        self.assertNotIn("\r", out)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("#y\\n2026-12-26 12:00:00,000", out)

    def test_cr_and_unicode_line_separators_are_escaped(self):
        out = self.fmt.format(_record("a\rb c d\x0be\x0cf\x85g"))
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("a\\rb\\u2028c\\u2029d\\x0be\\x0cf\\x85g", out)

    def test_foreign_ansi_is_escaped_and_own_colours_are_removed(self):
        text = botlog.CustomFormatter.green + "Received DM: " + botlog.CustomFormatter.white + "\x1b[2J\x1b]0;x\x07hi"
        out = self.fmt.format(_record(text))
        self.assertNotIn("\x1b", out)
        self.assertIn("Received DM: \\x1b[2J\\x1b]0;x\x07hi", out)

    def test_tab_and_bell_are_kept(self):
        # BEL: Alarm-DMs (modules.mesh_alert); die ACP liest den DM-Text so aus dem Log
        out = self.fmt.format(_record("Sending DM: \x07Alarm\tjetzt To: X"))
        self.assertIn("Sending DM: \x07Alarm\tjetzt To: X", out)

    def test_traceback_stays_on_the_same_line(self):
        try:
            raise ValueError("kaputt\nzweite Zeile")
        except ValueError:
            out = self.fmt.format(_record("System: Error processing packet", logging.ERROR, sys.exc_info()))
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("Traceback (most recent call last):\\n", out)
        self.assertIn("ValueError: kaputt\\nzweite Zeile", out)

    def test_plain_text_is_unchanged(self):
        out = self.fmt.format(_record("Device:1 Channel:0 Received DM: Grüße 🐝 From: Äpfel"))
        self.assertTrue(out.endswith("|     INFO | Device:1 Channel:0 Received DM: Grüße 🐝 From: Äpfel"))

    def test_log_handlers_use_the_escaping_formatter(self):
        from logging.handlers import TimedRotatingFileHandler

        for lg in (botlog.logger, botlog.msgLogger):
            for handler in lg.handlers:
                if isinstance(handler, TimedRotatingFileHandler):
                    self.assertIsInstance(handler.formatter, botlog.plainFormatter)

    def test_written_file_has_one_line_per_record(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "meshbot.log")
        lg = logging.getLogger("sec-radio-log-test")
        lg.propagate = False
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(botlog.plainFormatter(botlog.logFormat))
        lg.addHandler(handler)
        try:
            lg.warning("System: BBS Post %s", FORGED)
            lg.warning("zweiter Eintrag")
        finally:
            lg.removeHandler(handler)
            handler.close()
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertFalse(any(line.startswith("2026-12-26 12:00:00,000") for line in lines))


class ConsoleFormatterTests(unittest.TestCase):
    def setUp(self):
        self.fmt = botlog.CustomFormatter(botlog.logFormat)

    def test_own_colours_survive_foreign_controls_do_not(self):
        text = botlog.CustomFormatter.green + "Received DM: " + botlog.CustomFormatter.white + "a\n\x1b[2Jb"
        out = self.fmt.format(_record(text))
        self.assertIn(botlog.CustomFormatter.green + "Received DM: " + botlog.CustomFormatter.white, out)
        self.assertTrue(out.startswith(botlog.CustomFormatter.white))
        self.assertTrue(out.endswith(botlog.CustomFormatter.reset))
        self.assertIn("a\\n\\x1b[2Jb", out)
        self.assertEqual(len(out.splitlines()), 1)

    def test_level_colours_unchanged(self):
        out = self.fmt.format(_record("Achtung", logging.WARNING))
        self.assertTrue(out.startswith(botlog.CustomFormatter.yellow))
        self.assertIn("|  WARNING | Achtung", out)


class AcpParserCompatibilityTests(unittest.TestCase):
    """Die ACP liest DM-Texte zeilenweise aus meshbot.log (modules/admin_mesh_chat.py)."""

    def test_dm_lines_still_match_the_acp_patterns(self):
        try:
            from modules import admin_mesh_chat as chat
        except SyntaxError:
            self.skipTest("modules.web_dashboard braucht Python 3.12")
        fmt = botlog.plainFormatter(botlog.logFormat)
        cf = botlog.CustomFormatter
        sent = fmt.format(_record(
            f"Device:1 {cf.red}req.ACK Sending DM: {cf.white}Hallo Welt äöü{cf.purple} To: {cf.white}Anna [!0a0b0c0d]"
        ))
        recv = fmt.format(_record(
            "Device:1 Channel:0 " + cf.green + "Received DM: " + cf.white + "ping " + cf.purple
            + "From: " + cf.white + "Anna [!0a0b0c0d]"
        ))
        self.assertEqual(chat._SEND_DM_TEXT_RE.search(sent).group(1), "Hallo Welt äöü")
        self.assertEqual(chat._RECV_DM_TEXT_RE.search(recv).group(1), "ping")
        self.assertIsNotNone(chat._parse_ts(sent))


if __name__ == "__main__":
    unittest.main()
