"""M14: Sendebudget – Teile je Antwort, Antwortpakete je Minute, Seiten, Timeouts, Warteschlangen.

Run: python -m unittest modules.test_sec_radio_tx_budget
"""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from modules.test_sec_radio_helpers import FakeRadio, RxHarness, load_bot, load_system

sysmod = load_system()
bot = load_bot()

NODE = 0x0A0B0C0D
ADMIN = 305419896
LONG_REPLY = "\n".join(f"Zeile {i:02d} " + "x" * 140 for i in range(20))


class _BudgetCase(unittest.TestCase):
    def setUp(self):
        self._admins = list(sysmod.bbs_admin_list)
        sysmod.bbs_admin_list[:] = [str(ADMIN)]
        self._saved = {
            name: getattr(bot.my_settings, name, None)
            for name in ("maxReplyChunks", "maxReplyPacketsPerMin", "bbs_admin_require_pki")
        }
        bot.my_settings.maxReplyChunks = 6
        bot.my_settings.maxReplyPacketsPerMin = 40
        bot.my_settings.bbs_admin_require_pki = True
        sysmod.reset_reply_budget()
        sysmod.reset_rate_limit()
        sysmod.clear_rx_context()

    def tearDown(self):
        sysmod.bbs_admin_list[:] = self._admins
        for name, value in self._saved.items():
            setattr(bot.my_settings, name, value)
        sysmod.reset_reply_budget()
        sysmod.reset_rate_limit()
        sysmod.clear_rx_context()

    def reply_ctx(self, node=NODE, pki=False):
        sysmod.set_rx_context(node_id=node, is_dm=True, pki=pki, reply=True)


class ChunkCapTests(_BudgetCase):
    def test_command_reply_is_cut_after_six_parts(self):
        self.reply_ctx()
        with FakeRadio(sysmod) as iface:
            sysmod.send_message(LONG_REPLY, 0, NODE, 1)
        self.assertEqual(len(iface.sent), 6)
        self.assertTrue(iface.texts[-1].endswith("… gekürzt"))
        for payload, _ in iface.sent:
            self.assertLessEqual(len(payload), 200)
        self.assertTrue(iface.texts[0].startswith("Zeile 00"))

    def test_short_reply_is_not_marked(self):
        self.reply_ctx()
        with FakeRadio(sysmod) as iface:
            sysmod.send_message("Zeile A\n" + "y" * 170, 0, NODE, 1)
        self.assertNotIn("gekürzt", "".join(iface.texts))

    def test_broadcast_outside_reply_context_is_complete(self):
        # Scheduler/Watchdog/Warnspeicher senden ohne Empfangskontext: nichts wird gekürzt
        with FakeRadio(sysmod) as iface:
            sysmod.send_message(LONG_REPLY, 2, 0, 1)
        self.assertEqual(len(iface.sent), 20)
        self.assertNotIn("gekürzt", "".join(iface.texts))

    def test_warning_broadcast_is_never_cut_or_budgeted(self):
        warning = "⚠ Warnung " + "ä" * 90  # 191 Byte, ein Stück wie aus modules.warn_bridge._send
        bot.my_settings.maxReplyPacketsPerMin = 1
        self.reply_ctx()
        with FakeRadio(sysmod) as iface:
            sysmod.send_message("erste Antwort", 0, NODE, 1)
            self.assertTrue(sysmod.reply_budget_exhausted())
            ok = sysmod.send_message(warning, 2, 0, 1, bypassChuncking=True)
        self.assertTrue(ok)
        self.assertEqual(iface.texts[-1], warning)

    def test_cap_is_configurable_and_can_be_switched_off(self):
        self.reply_ctx()
        bot.my_settings.maxReplyChunks = 2
        with FakeRadio(sysmod) as iface:
            sysmod.send_message(LONG_REPLY, 0, NODE, 1)
        self.assertEqual(len(iface.sent), 2)
        bot.my_settings.maxReplyChunks = 0
        with FakeRadio(sysmod) as iface:
            sysmod.send_message(LONG_REPLY, 0, NODE, 1)
        self.assertEqual(len(iface.sent), 20)


class GlobalReplyBudgetTests(_BudgetCase):
    def test_bot_goes_silent_when_budget_is_used_up(self):
        bot.my_settings.maxReplyPacketsPerMin = 5
        self.reply_ctx()
        with FakeRadio(sysmod) as iface, patch.object(sysmod.logger, "warning") as warn:
            results = [sysmod.send_message(f"Antwort {i}", 0, NODE + i, 1) for i in range(9)]
            budget_logs = [c for c in warn.call_args_list if "Antwortbudget" in str(c)]
        self.assertEqual(results, [True] * 5 + [False] * 4)
        self.assertEqual(len(iface.sent), 5)
        self.assertEqual(len(budget_logs), 1, "höchstens eine Logzeile je Minute")

    def test_rotating_sender_ids_share_one_budget(self):
        bot.my_settings.maxReplyPacketsPerMin = 4
        with RxHarness() as rx, patch.object(bot, "handle_ping", return_value="PONG") as ping:
            answers = [rx.receive(0x100000 + i, "ping", dm=True) for i in range(10)]
        self.assertEqual(sum(len(a) for a in answers), 4)
        self.assertEqual(ping.call_count, 4, "bei erschöpftem Budget läuft kein Handler mehr")

    def test_budget_recovers_after_a_minute(self):
        bot.my_settings.maxReplyPacketsPerMin = 2
        self.reply_ctx()
        with FakeRadio(sysmod):
            sysmod.send_message("a", 0, NODE, 1)
            sysmod.send_message("b", 0, NODE, 1)
            self.assertTrue(sysmod.reply_budget_exhausted())
            sysmod._reply_tx_times[:] = [t - 61 for t in sysmod._reply_tx_times]
            self.assertFalse(sysmod.reply_budget_exhausted())
            self.assertTrue(sysmod.send_message("c", 0, NODE, 1))

    def test_authenticated_admin_is_exempt(self):
        bot.my_settings.maxReplyPacketsPerMin = 1
        self.reply_ctx()
        with FakeRadio(sysmod) as iface:
            sysmod.send_message("a", 0, NODE, 1)
            self.assertEqual(sysmod.check_command_throttle(NODE, command_token="ping"), "")
            # Admin-Nummer ohne PKI: wie jede andere Node
            self.reply_ctx(node=ADMIN, pki=False)
            self.assertEqual(sysmod.check_command_throttle(ADMIN, command_token="ping"), "")
            self.assertFalse(sysmod.send_message("x", 0, ADMIN, 1))
            self.reply_ctx(node=ADMIN, pki=True)
            self.assertIsNone(sysmod.check_command_throttle(ADMIN, command_token="ping"))
            self.assertTrue(sysmod.send_message("Admin-Antwort", 0, ADMIN, 1))
        self.assertEqual(iface.texts, ["a", "Admin-Antwort"])

    def test_emergency_keywords_are_exempt(self):
        bot.my_settings.maxReplyPacketsPerMin = 1
        traps = tuple(sysmod.trap_list) + ("fire",)
        with RxHarness() as rx, patch.object(sysmod, "trap_list", traps), patch.object(
            sysmod, "trap_list_emergency", ("emergency", "fire"), create=True
        ), patch.object(bot.my_settings, "emergency_responder_enabled", True), patch.object(
            bot.my_settings, "emergency_responder_alert_channel", 2
        ), patch.object(bot.my_settings, "emergency_responder_alert_interface", 1), patch.object(
            bot.my_settings, "enableSMTP", False
        ), patch.object(bot, "handle_ping", return_value="PONG"), patch.object(
            bot, "get_node_location", return_value=[50.1, 8.6]
        ):
            self.assertEqual(rx.receive(NODE, "ping", dm=True), ["PONG"])
            self.assertEqual(rx.receive(NODE + 1, "ping", dm=True), [], "Budget erschöpft")
            replies = rx.receive(NODE + 2, "fire", dm=True)
        self.assertEqual(len(replies), 2, "Notrufmeldung im Kanal und Antwort an den Absender")
        self.assertIn("Möglicher Notruf", replies[0])

    def test_zero_switches_the_budget_off(self):
        bot.my_settings.maxReplyPacketsPerMin = 0
        self.reply_ctx()
        with FakeRadio(sysmod) as iface:
            for i in range(60):
                self.assertTrue(sysmod.send_message(f"n{i}", 0, NODE, 1))
        self.assertEqual(len(iface.sent), 60)


class PaginationTests(unittest.TestCase):
    def test_bbslist_pages(self):
        import modules.bbstools as bbs

        posts = [[i, f"Betreff {i}", "Text", 1, "", 0, 0] for i in range(1, 26)]
        with patch.object(bbs, "bbs_messages", posts):
            page1 = bbs.bbs_list_messages("!bbslist")
            page2 = bbs.bbs_list_messages("bbslist 2")
            page3 = bbs.bbs_list_messages("bbslist 3")
            beyond = bbs.bbs_list_messages("bbslist 99")
        self.assertEqual(page1.count("[#"), 10)
        self.assertIn("[#1] Betreff 1\n", page1)
        self.assertTrue(page1.endswith("Seite 1/3 · weiter: bbslist 2"))
        self.assertIn("[#11] ", page2)
        self.assertTrue(page2.endswith("Seite 2/3 · weiter: bbslist 3"))
        self.assertEqual(page3.count("[#"), 5)
        self.assertTrue(page3.endswith("Seite 3/3"))
        self.assertEqual(beyond, page3)

    def test_bbslist_short_list_unchanged(self):
        import modules.bbstools as bbs

        posts = [[1, "A", "x", 1, "", 0, 0], [2, "B", "y", 1, "", 0, 0]]
        with patch.object(bbs, "bbs_messages", posts):
            self.assertEqual(bbs.bbs_list_messages("bbslist"), "[#1] A\n[#2] B")
        with patch.object(bbs, "bbs_messages", []):
            self.assertEqual(bbs.bbs_list_messages(), "")

    def test_map_list_pages(self):
        import modules.locationdata as loc

        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, "locations.db")
        with patch.object(loc.my_settings, "locations_db", db), patch.object(
            loc.my_settings, "public_location_admin_manage", False
        ):
            loc.initialize_locations_database()
            for i in range(23):
                ok, _msg, _ = loc.save_location_to_db(f"Ort{i:02d}", 50.1, 8.6, "Treffpunkt", "77", True)
                self.assertTrue(ok)
            page1 = loc.list_locations_from_db("77")
            page3 = loc.list_locations_from_db("77", page=3)
            via_cmd = loc._map_handler_body("77", 1, 0, "list 2", 0, 0, "", None, None, None)
        self.assertIn("(23 total)", page1)
        self.assertEqual(page1.count("•"), 10)
        self.assertTrue(page1.endswith("Seite 1/3 · weiter: map list 2"))
        self.assertEqual(page3.count("•"), 3)
        self.assertTrue(page3.endswith("Seite 3/3"))
        self.assertIn("Ort10", via_cmd)
        self.assertEqual(loc.parse_map_list_page("list"), 1)
        self.assertEqual(loc.parse_map_list_page("list 4"), 4)
        self.assertIsNone(loc.parse_map_list_page("listig"))
        self.assertIsNone(loc.parse_map_list_page("save list 2"))


class TimeoutTests(unittest.TestCase):
    def test_open_meteo_call_has_timeout(self):
        import modules.wx_meteo as wx

        response = MagicMock()
        response.json.return_value = {}
        with patch.object(wx.requests, "get", return_value=response) as get:
            wx.get_weather_data("https://example.invalid", {"a": 1})
        self.assertEqual(get.call_args.kwargs.get("timeout"), 10)

    def test_dx_spot_call_has_timeout(self):
        import modules.dxspot as dx

        response = MagicMock()
        response.json.return_value = []
        with patch.object(dx.requests, "get", return_value=response) as get:
            dx.get_spothole_spots()
        self.assertEqual(get.call_args.kwargs.get("timeout"), 10)


class TraceQueueTests(unittest.TestCase):
    def setUp(self):
        import modules.trace as trace

        self.trace = trace
        trace._reset_trace_runtime_for_tests()
        self.create = MagicMock(return_value=None)
        self._patches = [
            patch.object(trace, "api_throttle", return_value=None),
            patch.object(trace, "_ensure_trace_watchdog"),
            patch.object(trace, "_ensure_trace_dispatcher"),
            patch.object(trace, "_recover_stuck_queue"),
            patch.object(trace, "_node_label", side_effect=lambda n, _i: f"N{int(n):x}"),
            patch.object(trace, "_persist_job_create", self.create),
            patch.object(trace, "_persist_job_update"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.trace._reset_trace_runtime_for_tests()

    def test_queue_is_bounded_for_mesh_requests(self):
        acks = [
            self.trace.start_traceroute_to_requester(0x2, 0x1000 + i, 1, 0)
            for i in range(15)
        ]
        self.assertEqual(self.trace.get_trace_runtime_stats()["queue_depth"], 10)
        self.assertEqual(sum("voll" in a for a in acks), 5)
        self.assertEqual(self.create.call_count, 10, "abgelehnte Anfragen bekommen keine DB-Zeile")

    def test_duplicate_requester_gets_no_db_row(self):
        self.trace.start_traceroute_to_requester(0x2, 0xA, 1, 0)
        self.trace.start_traceroute_to_requester(0x3, 0xA, 1, 0)
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(self.trace.get_trace_runtime_stats()["queue_depth"], 1)

    def test_acp_requests_are_not_bounded(self):
        for i in range(12):
            self.trace.start_traceroute_from_acp(0x2, requester_id=-1000 - i, node_int=1, channel=0)
        self.assertEqual(self.trace.get_trace_runtime_stats()["queue_depth"], 12)


class LocationRequestPruneTests(unittest.TestCase):
    def test_last_request_table_is_pruned(self):
        import time as _time

        import modules.location_request as lr

        now = _time.time()
        with lr._lock:
            lr._pending.clear()
            lr._last_request_ts.clear()
            for i in range(400):
                lr._last_request_ts[str(900000 + i)] = now - 3600
        try:
            with patch.object(lr, "lookup_known_node_location", return_value=None), patch.object(
                lr, "_send_ack"
            ), patch.object(lr, "_enabled", return_value=True), patch.object(
                lr.threading, "Thread", return_value=MagicMock()
            ):
                result = lr.resolve_or_request_location(
                    "wx", 4711, 1, command_tokens=("wx",), cmd_key="wx",
                    build_response=lambda *_a: "x", channel=0, is_dm=True,
                )
            self.assertIsNone(result)
            self.assertEqual(list(lr._last_request_ts), ["4711"])
        finally:
            with lr._lock:
                lr._pending.clear()
                lr._last_request_ts.clear()


if __name__ == "__main__":
    unittest.main()
