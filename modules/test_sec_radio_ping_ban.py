"""H6 / M13: Auto-Ping-Obergrenze, ein Auftrag je Node, Puffertest ohne 0-Länge, Auto-Ban nur mit Schalter.

Run: python -m unittest modules.test_sec_radio_ping_ban
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from modules.test_sec_radio_helpers import FakeRadio, load_bot, load_system

sysmod = load_system()
bot = load_bot()

NODE = 0x0A0B0C0D
OTHER = 0x0A0B0C0E


def _dummy_job():
    return {'message_from_id': 0, 'count': 0, 'type': '', 'deviceID': 0, 'channel_number': 0, 'startCount': 0}


class AutoPingTests(unittest.TestCase):
    def setUp(self):
        self._jobs = list(sysmod.multiPingList)
        sysmod.multiPingList[:] = [_dummy_job()]
        self._max = getattr(bot.my_settings, "autoPingMax", None)
        bot.my_settings.autoPingMax = 10

    def tearDown(self):
        sysmod.multiPingList[:] = self._jobs
        bot.my_settings.autoPingMax = self._max

    def _ping(self, text, node=NODE, is_dm=True):
        with FakeRadio(sysmod):
            return bot.handle_ping(node, 1, text, "", 0, 0, is_dm, 0)

    def _jobs_of(self, node=NODE):
        return [j for j in sysmod.multiPingList if j['message_from_id'] == node]

    def test_count_800_is_clamped_to_max(self):
        self._ping("test 800")
        jobs = self._jobs_of()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['startCount'], 10)

    def test_count_above_800_is_clamped_and_never_banned(self):
        with patch.object(bot, "ban_hammer") as hammer:
            reply = self._ping("ping 801")
        hammer.assert_not_called()
        self.assertNotIn("abgelehnt", reply)
        self.assertEqual(self._jobs_of()[0]['startCount'], 10)

    def test_max_is_configurable(self):
        bot.my_settings.autoPingMax = 3
        self._ping("ping 50")
        self.assertEqual(self._jobs_of()[0]['startCount'], 3)

    def test_small_count_is_unchanged(self):
        self._ping("ping 4")
        self.assertEqual(self._jobs_of()[0]['startCount'], 4)

    def test_one_job_per_requesting_node(self):
        self._ping("ping 5")
        reply = self._ping("test 5")
        self.assertIn("läuft bereits", reply)
        self.assertEqual(len(self._jobs_of()), 1)
        self._ping("ping 5", node=OTHER)
        self.assertEqual(len(self._jobs_of(OTHER)), 1)

    def test_stop_removes_job(self):
        self._ping("ping 5")
        reply = self._ping("ping stop")
        self.assertIn("gestoppt", reply)
        self.assertEqual(self._jobs_of(), [])

    def test_buffer_test_sends_bounded_growing_parts_and_ends(self):
        self._ping("test 800")
        with FakeRadio(sysmod) as iface:
            for _ in range(40):
                sysmod.handleMultiPing(0, 1)
            retry = sysmod.retry_int1
        self.assertFalse(retry)
        sizes = [len(payload) for payload, _ in iface.sent]
        self.assertEqual(len(sizes), 10, "ein Paket je Schritt, danach endet der Auftrag")
        self.assertTrue(all(0 < s <= sysmod.maxBuffer for s in sizes), sizes)
        self.assertEqual(sizes, sorted(sizes))
        self.assertEqual(sizes[-1], sysmod.buffer_test_limit())
        self.assertEqual(self._jobs_of(), [], "Auftrag muss nach dem letzten Teil entfernt sein")

    def test_buffer_test_message_never_empty_or_oversized(self):
        for steps in (1, 2, 7, 10, 800):
            for step in (1, steps // 2 or 1, steps):
                text = sysmod.buffer_test_message(step, steps)
                size = len(text.encode("utf-8"))
                self.assertGreaterEqual(size, 12)
                self.assertLessEqual(size, sysmod.buffer_test_limit())
                self.assertIn(f"🔂{size} ", text)


class BanHammerTests(unittest.TestCase):
    def setUp(self):
        self._auto = list(sysmod.autoBanlist)
        self._bbs = list(sysmod.bbs_ban_list)
        self._seen = list(sysmod.seenNodes)
        sysmod._autoBanCounters.clear()
        self._p = [
            patch.object(sysmod, "save_autoBanList"),
            patch.object(sysmod, "save_bbsBanList"),
        ]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()
        sysmod.autoBanlist[:] = self._auto
        sysmod.bbs_ban_list[:] = self._bbs
        sysmod.seenNodes[:] = self._seen
        sysmod._autoBanCounters.clear()

    def test_disabled_autoban_never_ignores_a_node(self):
        with patch.object(sysmod, "autoBanEnabled", False):
            for _ in range(10):
                self.assertFalse(sysmod.ban_hammer(NODE, 1, reason="Test"))
        self.assertNotIn(str(NODE), sysmod.autoBanlist)
        self.assertNotIn(str(NODE), sysmod.bbs_ban_list)

    def test_enabled_autoban_still_bans(self):
        with patch.object(sysmod, "autoBanEnabled", True):
            results = [sysmod.ban_hammer(NODE, 1, reason="Test") for _ in range(3)]
        self.assertEqual(results, [False, False, True])
        self.assertIn(str(NODE), sysmod.autoBanlist)
        self.assertIn(str(NODE), sysmod.bbs_ban_list)

    def test_counters_do_not_pollute_seen_nodes(self):
        with patch.object(sysmod, "autoBanEnabled", False):
            sysmod.ban_hammer(NODE, 1, reason="Test")
        self.assertTrue(all('nodeID' in entry for entry in sysmod.seenNodes))
        # die Pfade Willkommens-DM / whois greifen per ['nodeID'] zu
        self.assertFalse(any(n['nodeID'] == NODE and n['welcome'] for n in sysmod.seenNodes))

    def test_counter_table_is_bounded(self):
        with patch.object(sysmod, "autoBanEnabled", False), patch.object(sysmod, "AUTOBAN_COUNTERS_MAX", 50):
            for nid in range(1, 200):
                sysmod.ban_hammer(nid, 1, reason="Test")
        self.assertLessEqual(len(sysmod._autoBanCounters), 50)


if __name__ == "__main__":
    unittest.main()
