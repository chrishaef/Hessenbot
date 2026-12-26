"""M5: x:-Shell nur für angemeldete Admins, Rückfrage mit secrets, ein Versuch, 60 s gültig.

Run: python -m unittest modules.test_sec_radio_xcmd
"""

from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from modules.test_sec_radio_helpers import load_system

sysmod = load_system()
import modules.filemon as fm  # noqa: E402

ADMIN = 305419896
REFUSED = "Admin-Befehl nur per verschlüsselter DM (PKI)."


class XCmdTests(unittest.TestCase):
    def setUp(self):
        self._admins = list(sysmod.bbs_admin_list)
        sysmod.bbs_admin_list[:] = [str(ADMIN)]
        fm.waitingXroom.clear()
        self.run = MagicMock(return_value=MagicMock(stdout="ok\n"))
        self._patches = [
            patch.object(fm, "allowXcmd", True),
            patch.object(fm, "enable_runShellCmd", True),
            patch.object(fm, "xCmd2factorEnabled", True),
            patch.object(fm, "xCmd2factor_timeout", 100),
            patch.object(fm.subprocess, "run", self.run),
        ]
        for p in self._patches:
            p.start()
        sysmod.set_rx_context(node_id=ADMIN, is_dm=True, pki=True)

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        sysmod.bbs_admin_list[:] = self._admins
        fm.waitingXroom.clear()
        sysmod.clear_rx_context()

    def _x(self, text):
        return fm.handleShellCmd(text, ADMIN, 0, True, 1)

    def _challenge(self):
        reply = self._x("x: echo hallo")
        a, b = map(int, re.search(r"What is (\d+) \+ (\d+)", reply).groups())
        return a + b

    def test_forged_admin_dm_is_refused(self):
        sysmod.set_rx_context(node_id=ADMIN, is_dm=True, pki=False)
        self.assertEqual(self._x("x: id"), REFUSED)
        self.assertEqual(fm.waitingXroom, {})
        self.run.assert_not_called()

    def test_forged_message_cannot_answer_a_pending_challenge(self):
        answer = self._challenge()
        sysmod.set_rx_context(node_id=ADMIN, is_dm=True, pki=False)
        self.assertEqual(self._x(f"x: {answer}"), REFUSED)
        self.run.assert_not_called()

    def test_correct_answer_runs_command_once(self):
        answer = self._challenge()
        self.assertEqual(self._x(f"x: {answer}"), "ok")
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args[0][0], "echo hallo")
        self.assertEqual(fm.waitingXroom, {})

    def test_wrong_answer_cancels_pending_command(self):
        answer = self._challenge()
        self.assertIn("cancelled", self._x(f"x: {answer + 1}"))
        self.assertEqual(fm.waitingXroom, {})
        # die richtige Antwort danach ist ein neuer Befehl, keine Bestätigung
        self.assertIn("x2FA required", self._x(f"x: {answer}"))
        self.run.assert_not_called()

    def test_challenge_expires_after_60_seconds(self):
        answer = self._challenge()
        expected, command, ts = fm.waitingXroom[ADMIN]
        fm.waitingXroom[ADMIN] = (expected, command, ts - timedelta(seconds=61))
        self.assertIn("timed out", self._x(f"x: {answer}"))
        self.run.assert_not_called()
        self.assertEqual(fm.waitingXroom, {})

    def test_challenge_is_not_derived_from_time_and_node(self):
        import random as _random

        seen = set()
        for _ in range(40):
            fm.waitingXroom.clear()
            answer = self._challenge()
            now = datetime.utcnow()
            seen.add(answer)
            predicted = set()
            for delta in (-1, 0, 1):
                t = now + timedelta(seconds=delta)
                rnd = _random.Random(t.second + t.minute * 60 + t.hour * 3600 + ADMIN)
                predicted.add(rnd.randint(10, 99) + rnd.randint(10, 99))
            if answer not in predicted:
                break
        else:
            self.fail("Rückfrage ließ sich 40-mal aus Uhrzeit und Node-Nummer vorhersagen")
        fm.waitingXroom.clear()

    def test_two_factor_branch_respects_enable_run_shell_cmd(self):
        with patch.object(fm, "enable_runShellCmd", False):
            self.assertEqual(self._x("x: id"), "command is disabled")
            fm.waitingXroom[ADMIN] = (42, "id", datetime.utcnow())
            self.assertEqual(self._x("x: 42"), "command is disabled")
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
