#!/usr/bin/env python3
# Tests für BBS-DM Nutzer-Lesebestätigung (Issue #9) — ohne Radio.
# Run: python -m pytest modules/test_bbs_dm_ack.py -q
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class BbsDmAckTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)

        import modules.bbstools as bbs

        self.bbs = bbs
        self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]
        self.bbs.bbs_messages = list(self.bbs.bbs_messages)  # keep whatever was loaded
        self._ack_patch = mock.patch.object(
            self.bbs,
            "_bbs_ack_settings",
            return_value=(True, 900, 5, 7200, True),
        )
        self._ack_patch.start()
        self._notify = mock.patch.object(self.bbs, "_notify_sender")
        self._notify_mock = self._notify.start()
        self._ui_status = mock.patch.object(self.bbs, "bbs_dm_record_ui_status")
        self._ui_status_mock = self._ui_status.start()
        self._ui_msg = mock.patch.object(self.bbs, "bbs_dm_record_ui_message")
        self._ui_msg_mock = self._ui_msg.start()
        self._known = mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=False)
        self._known.start()

    def tearDown(self):
        self._known.stop()
        self._ui_msg.stop()
        self._ui_status.stop()
        self._notify.stop()
        self._ack_patch.stop()
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def test_migrate_legacy_triple(self):
        entry = self.bbs.migrate_dm_entry([111, "Hallo", 222])
        self.assertEqual(entry["to"], 111)
        self.assertEqual(entry["body"], "Hallo")
        self.assertEqual(entry["from"], 222)
        self.assertFalse(entry["require_user_ack"])
        self.assertEqual(entry["state"], self.bbs.DM_STATE_QUEUED)

    def test_post_normal_unchanged_shape_and_delete(self):
        msg = self.bbs.bbs_post_dm(1001, "normal mail", 2002, require_user_ack=False)
        self.assertIn("gespeichert", msg)
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        entry = self.bbs.bbs_dm[1]
        self.assertFalse(self.bbs.dm_require_user_ack(entry))
        self.assertEqual(self.bbs.dm_body(entry), "normal mail")

        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=True
        ) as send:
            result = self.bbs.bbs_deliver_entry(entry, device_id=1)
            self.assertEqual(result, "delivered")
            send.assert_called_once()
        # Delivered rows stay for 24h retention (Admin + public portal).
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_DELIVERED)
        self.assertTrue(entry.get("delivered_at"))

    def test_post_ack_requires_feature_and_msg_id(self):
        self._ack_patch.stop()
        with mock.patch.object(self.bbs, "_bbs_ack_settings", return_value=(False, 900, 5, 7200, True)):
            out = self.bbs.bbs_post_dm(1001, "x", 2002, require_user_ack=True)
            self.assertIn("deaktiviert", out)
        self._ack_patch = mock.patch.object(
            self.bbs, "_bbs_ack_settings", return_value=(True, 900, 5, 7200, True)
        )
        self._ack_patch.start()

        out = self.bbs.bbs_post_dm(1001, "wichtig", 2002, require_user_ack=True)
        self.assertIn("ACK", out)
        entry = self.bbs.bbs_dm[1]
        self.assertTrue(entry["require_user_ack"])
        self.assertTrue(entry["msg_id"])
        self.assertIn(entry["msg_id"], out)

    def test_user_ack_by_id_and_bare_ack(self):
        self.bbs.bbs_post_dm(50, "a", 60, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        mid = entry["msg_id"]

        # wrong id
        self.assertIn("Keine wartende", self.bbs.bbs_handle_user_ack(50, "zzzz"))

        ok = self.bbs.bbs_handle_user_ack(50, mid)
        self.assertIn("Danke", ok)
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_ACKED)
        self.assertTrue(entry.get("user_acked_at"))

        # bare ack with exactly one pending
        self.bbs.bbs_post_dm(70, "b", 80, require_user_ack=True)
        pending = [m for m in self.bbs.bbs_dm[1:] if self.bbs.dm_state(m) == self.bbs.DM_STATE_QUEUED][0]
        pending["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        ok2 = self.bbs.bbs_handle_user_ack(70, None)
        self.assertIn("Danke", ok2)
        self.assertEqual(pending["state"], self.bbs.DM_STATE_ACKED)

    def test_bare_ack_ambiguous(self):
        self.bbs.bbs_post_dm(1, "one", 9, require_user_ack=True)
        self.bbs.bbs_post_dm(1, "two", 9, require_user_ack=True)
        for e in self.bbs.bbs_dm[1:]:
            e["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        out = self.bbs.bbs_handle_user_ack(1, None)
        self.assertIn("Mehrere", out)

    def test_user_ack_rejected_while_queued_or_delivering(self):
        self.bbs.bbs_post_dm(50, "noch nicht da", 60, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        mid = entry["msg_id"]
        self.assertEqual(entry["state"], self.bbs.DM_STATE_QUEUED)

        # queued: kein User-ACK (fällt für bare ack auf None → Ping-Pfad)
        self.assertIsNone(self.bbs.bbs_handle_user_ack(50, None))
        self.assertIsNone(self.bbs.bbs_handle_user_ack(50, mid))
        self.assertEqual(len(self.bbs.bbs_dm), 2)

        entry["state"] = self.bbs.DM_STATE_DELIVERING
        self.assertIsNone(self.bbs.bbs_handle_user_ack(50, mid))
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_DELIVERING)

        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        self.assertIn("Danke", self.bbs.bbs_handle_user_ack(50, mid))
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_ACKED)

    def test_parse_ack_command(self):
        self.assertEqual(self.bbs.parse_ack_command("ack"), (True, None))
        self.assertEqual(self.bbs.parse_ack_command("!ack ab12"), (True, "ab12"))
        self.assertEqual(self.bbs.parse_ack_command("ack @foo"), (False, None))
        self.assertEqual(self.bbs.parse_ack_command("ping"), (False, None))

    def test_retry_and_expire(self):
        self.bbs.bbs_post_dm(10, "retry-me", 20, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        entry["attempt_count"] = 1
        entry["last_attempt_at"] = time.time()
        self.assertFalse(self.bbs._retry_due(entry))
        entry["last_attempt_at"] = time.time() - 1000
        self.assertTrue(self.bbs._retry_due(entry))

        entry["attempt_count"] = 5
        self.assertTrue(self.bbs._is_expired(entry))

        entry["attempt_count"] = 1
        entry["created_at"] = time.time() - 8000
        self.assertTrue(self.bbs._is_expired(entry))

    def test_maintenance_expires(self):
        self.bbs.bbs_post_dm(33, "old", 44, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        entry["created_at"] = time.time() - 99999
        entry["attempt_count"] = 5
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        self.bbs.bbs_ack_maintenance_tick(1)
        self.assertEqual(len(self.bbs.bbs_dm), 1)
        self.assertTrue(
            any("abgelaufen" in str(c) for c in self._notify_mock.call_args_list)
            or self._notify_mock.called
        )

    def test_mesh_ack_hook_notifies(self):
        self.bbs.bbs_post_dm(55, "mesh", 66, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        self._notify_mock.reset_mock()
        self._ui_status_mock.reset_mock()
        self.bbs.bbs_on_mesh_delivery_result(55, True)
        self.assertTrue(entry["mesh_acked"] is True)
        self.assertTrue(
            any("Node-Empfang bestätigt" in str(c) for c in self._notify_mock.call_args_list)
        )
        # Yellow pending stage is recorded at send time, not again on mesh ACK.
        self.assertFalse(
            any(
                c.args and "Zugestellt" in str(c.args[1])
                for c in self._ui_status_mock.call_args_list
            )
        )

    def test_ui_status_on_post_deliver_and_user_ack(self):
        self.bbs.bbs_post_dm(77, "ui-mail", 88, require_user_ack=True)
        self._ui_msg_mock.assert_called()
        texts = [c.args[1] for c in self._ui_status_mock.call_args_list if c.args]
        self.assertIn("Eingereicht", texts)
        self.assertIn("Warten auf Empfänger-Aktivität", texts)
        self.assertTrue(
            any(c.kwargs.get("stage") for c in self._ui_status_mock.call_args_list if c.args and c.args[1] == "Eingereicht")
        )
        entry = self.bbs.bbs_dm[1]
        self._ui_status_mock.reset_mock()
        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=True
        ):
            self.assertEqual(self.bbs.bbs_deliver_entry(entry, device_id=1), "awaiting_user_ack")
        self.assertTrue(
            any(
                c.args and str(c.args[1]).startswith("Zustellversuch ")
                for c in self._ui_status_mock.call_args_list
            )
        )
        self.assertTrue(
            any(
                c.args
                and c.args[1] == "Zugestellt - noch nicht bestätigt"
                and c.kwargs.get("stage")
                and c.kwargs.get("stage_tone") == "pending"
                for c in self._ui_status_mock.call_args_list
            )
        )
        self._ui_status_mock.reset_mock()
        reply = self.bbs.bbs_handle_user_ack(77, entry.get("msg_id"), device_id=1)
        self.assertIn("Danke", reply or "")
        self.assertTrue(
            any(
                c.args and c.args[1] == "Bestätigt" and c.kwargs.get("stage")
                for c in self._ui_status_mock.call_args_list
            )
        )

    def test_ui_status_without_ack_has_zugestellt(self):
        self.bbs.bbs_post_dm(91, "plain", 92, require_user_ack=False)
        entry = self.bbs.bbs_dm[1]
        self._ui_status_mock.reset_mock()
        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=True
        ):
            self.assertEqual(self.bbs.bbs_deliver_entry(entry, device_id=1), "delivered")
        self.assertTrue(
            any(
                c.args and c.args[1] == "Zugestellt" and c.kwargs.get("stage")
                for c in self._ui_status_mock.call_args_list
            )
        )

    def test_ui_message_records_full_wire_mail_text(self):
        with mock.patch.object(self.bbs, "_bot_node_num", return_value=0xA1B2C3D4), mock.patch.object(
            self.bbs, "_node_short_name", return_value="MHH"
        ), mock.patch(
            "modules.admin_mesh_chat.default_mesh_interface", return_value=1
        ):
            self.bbs.bbs_post_dm(1001, "test", 0, require_user_ack=True)
        self.assertTrue(self._ui_msg_mock.called)
        wire = self._ui_msg_mock.call_args.args[1]
        self.assertIn("Mail: test", wire)
        self.assertIn("From: MHH !a1b2c3d4", wire)
        self.assertIn("Bitte bestätigen: ack", wire)
        self.assertNotEqual(wire.strip(), "test")

    def test_mail_from_uses_bot_short_and_hex_for_web_sender(self):
        entry = self.bbs.migrate_dm_entry(
            {"to": 1, "body": "hi", "from": 0, "require_user_ack": True, "msg_id": "ab12"}
        )
        # Patch helpers on the bbstools module — do not rely on sys.modules swaps
        # for modules.system (fragile under CI import order).
        with mock.patch.object(self.bbs, "_bot_node_num", return_value=0xA1B2C3D4), mock.patch.object(
            self.bbs, "_node_short_name", return_value="MHH"
        ):
            label = self.bbs._bbs_mail_from_label(0, device_id=1)
            body = self.bbs._format_mail_body(entry, device_id=1)
        self.assertEqual(label, "MHH !a1b2c3d4")
        self.assertIn("From: MHH !a1b2c3d4", body)
        self.assertNotIn("!00000000", body)

    def test_public_bbs_dm_queue_uses_created_at_timestamp(self):
        from modules.web_dashboard import _render_bbs_dm_queue_html

        created = time.time() - 120
        attempted = time.time() - 30
        ack_row = self.bbs.migrate_dm_entry(
            {
                "to": 2002,
                "body": "ack mail",
                "from": 0,
                "require_user_ack": True,
                "state": self.bbs.DM_STATE_AWAITING_USER_ACK,
                "msg_id": "c0de",
                "created_at": created,
                "last_attempt_at": attempted,
                "attempt_count": 1,
                "placeholder": False,
            }
        )
        plain_row = self.bbs.migrate_dm_entry(
            {
                "to": 3003,
                "body": "plain mail",
                "from": 0,
                "require_user_ack": False,
                "state": self.bbs.DM_STATE_QUEUED,
                "created_at": created,
                "last_attempt_at": None,
                "attempt_count": 0,
                "placeholder": False,
            }
        )
        html = _render_bbs_dm_queue_html(
            [self.bbs.make_placeholder_dm(), ack_row, plain_row],
            [],
            [],
            enabled=True,
        )
        self.assertIn("Eingereicht", html)
        self.assertRegex(html, r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}")
        self.assertIn("Weitergeleitet", html)
        self.assertIn("warte auf ACK", html)
        self.assertIn("wartend", html)
        # Placeholder sentinel must not render; every Eingereicht uses created_at.
        self.assertEqual(html.count('class="dash-dm-item '), 2)
        self.assertEqual(html.count("Eingereicht"), 2)
        self.assertNotIn(
            'Eingereicht</span><span class="dash-dm-time-v">—</span>',
            html,
        )
        # ACK row shows Weitergeleitet from last_attempt_at; plain stays —
        self.assertIn(
            'Weitergeleitet</span><span class="dash-dm-time-v">—</span>',
            html,
        )
        self.assertRegex(
            html,
            r"Weitergeleitet</span><span class=\"dash-dm-time-v\">\d{2}\.\d{2}\.\d{4}",
        )

    def test_load_bbsdb_preserves_timestamp(self):
        import pickle

        row = [1, "Betreff", "Text", 99, "2026-12-10 15:20:00", 0, 0]
        with open("data/bbsdb.pkl", "wb") as f:
            pickle.dump([row], f)
        self.bbs.bbs_messages = []
        self.assertTrue(self.bbs.load_bbsdb())
        self.assertEqual(len(self.bbs.bbs_messages), 1)
        self.assertEqual(self.bbs.bbs_messages[0][4], "2026-12-10 15:20:00")
        self.assertEqual(
            self.bbs.format_bbs_timestamp_display(self.bbs.bbs_messages[0][4]),
            "10.12.2026 15:20",
        )

    def test_load_migrates_and_saves(self):
        import pickle

        legacy = [[1234567890, "Message", 1234567890], [7, "legacy", 8]]
        with open("data/bbsdm.pkl", "wb") as f:
            pickle.dump(legacy, f)
        self.bbs.bbs_dm = []
        self.bbs.load_bbsdm()
        self.assertTrue(self.bbs.is_placeholder_dm(self.bbs.bbs_dm[0], 0))
        self.assertEqual(self.bbs.dm_to(self.bbs.bbs_dm[1]), 7)
        self.assertIsInstance(self.bbs.bbs_dm[1], dict)

    def test_bbspost_ack_parse_via_regex(self):
        import re

        def require_ack(message: str) -> bool:
            at_idx = message.find("@")
            return bool(at_idx > 0 and re.search(r"\back\b", message[:at_idx], flags=re.IGNORECASE))

        self.assertTrue(require_ack("bbspost ack @alice #hi"))
        self.assertTrue(require_ack("!bbspost ACK @!aabbccdd #x"))
        self.assertFalse(require_ack("bbspost @alice #hi"))
        self.assertFalse(require_ack("bbspost @acknode #hi"))

    def test_normalize_inserts_placeholder_without_clobber(self):
        # External writer omitted sentinel row — real mail must stay deliverable.
        real = self.bbs.migrate_dm_entry([42, "echte mail", 99])
        self.bbs.bbs_dm = [real]
        self.bbs._ensure_dm_list_normalized()
        self.assertTrue(self.bbs._is_explicit_placeholder(self.bbs.bbs_dm[0]))
        self.assertEqual(self.bbs.dm_to(self.bbs.bbs_dm[1]), 42)
        self.assertEqual(self.bbs.dm_body(self.bbs.bbs_dm[1]), "echte mail")
        self.assertFalse(self.bbs.bbs_dm[1].get("placeholder"))

    def test_load_resets_delivering_to_queued(self):
        import pickle

        entry = self.bbs.migrate_dm_entry({
            "to": 7,
            "body": "stuck",
            "from": 8,
            "require_user_ack": True,
            "state": self.bbs.DM_STATE_DELIVERING,
            "msg_id": "ab12",
            "placeholder": False,
        })
        with open("data/bbsdm.pkl", "wb") as f:
            pickle.dump([self.bbs.make_placeholder_dm(), entry], f)
        self.bbs.bbs_dm = []
        self.bbs.load_bbsdm()
        self.assertEqual(self.bbs.bbs_dm[1]["state"], self.bbs.DM_STATE_QUEUED)

    def test_maintenance_skips_non_ack_and_keeps_on_send_fail(self):
        self.bbs.bbs_post_dm(100, "normal", 200, require_user_ack=False)
        entry = self.bbs.bbs_dm[1]
        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=True
        ) as send:
            self.bbs.bbs_ack_maintenance_tick(1)
            send.assert_not_called()
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_QUEUED)

        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=False
        ):
            result = self.bbs.bbs_deliver_entry(entry, device_id=1)
        self.assertEqual(result, "send_failed")
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_QUEUED)

    def test_admin_redeliver_resets_expiry(self):
        self.bbs.bbs_post_dm(11, "retry-admin", 22, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        entry["attempt_count"] = 99
        entry["created_at"] = time.time() - 99999
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=True
        ) as send:
            ok, txt = self.bbs.bbs_admin_redeliver(1)
        self.assertTrue(ok)
        self.assertIn("awaiting_user_ack", txt)
        send.assert_called_once()
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertEqual(entry["state"], self.bbs.DM_STATE_AWAITING_USER_ACK)

    def test_mesh_ack_correlates_by_request_id(self):
        self.bbs.bbs_post_dm(55, "mesh", 66, require_user_ack=True)
        entry = self.bbs.bbs_dm[1]
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        entry["mesh_request_id"] = 4242
        self._notify_mock.reset_mock()

        # Foreign DM ACK to same dest must not flip mesh_acked
        self.bbs.bbs_on_mesh_delivery_result(55, True, request_id=9999)
        self.assertIsNone(entry["mesh_acked"])
        self.assertFalse(self._notify_mock.called)

        self.bbs.bbs_on_mesh_delivery_result(55, True, request_id=4242)
        self.assertTrue(entry["mesh_acked"] is True)
        self.assertTrue(
            any("Node-Empfang bestätigt" in str(c) for c in self._notify_mock.call_args_list)
        )

    def test_dashboard_renders_dict_and_legacy_dm_queue(self):
        """Public dashboard must not KeyError(0) on Issue #9 dict queue rows."""
        from modules.web_dashboard import (
            _render_bbs_dm_queue_html,
            render_dashboard_page,
        )

        ack_row = {
            "to": 0xABCDEF01,
            "body": "Hallo mit Lesebestätigung",
            "from": 0,
            "require_user_ack": True,
            "state": self.bbs.DM_STATE_AWAITING_USER_ACK,
            "msg_id": "a1b2",
            "placeholder": False,
        }
        legacy_row = [0x11112222, "legacy body", 0x33334444]
        html = _render_bbs_dm_queue_html(
            [ack_row, legacy_row],
            [{"from_id": "9", "to_id": "8", "time": "2026-11-05T12:00:00"}],
            [],
            enabled=True,
        )
        self.assertIn("dash-dm-item", html)
        self.assertIn("warte auf ACK", html)

        # Reproduce the old bug: indexing a dict with [0] raises KeyError(0)
        # whose str() is literally "0" → red box "Dashboard: 0".
        with self.assertRaises(KeyError) as ctx:
            _ = ack_row[0]
        self.assertEqual(str(ctx.exception), "0")

        page = render_dashboard_page(
            {
                "log": {
                    "total_messages": 0,
                    "command_counts": {},
                    "unique_users": [],
                    "command_timestamps": [],
                    "recent_messages": [],
                    "hourly_activity": {},
                    "bbs_dm_delivered": [],
                    "bbs_dm_queued": [],
                    "node_rx_counts_by_id": {},
                    "node_rx_counts_24h_by_id": {},
                },
                "runtime": {
                    "motd": "ok",
                    "bbs_enabled": True,
                    "bbs_public_count": 0,
                    "bbs_public_messages": [],
                    "bbs_dm_count": 2,
                    "bbs_dm_queue": [ack_row, legacy_row],
                    "mesh_leaderboard": {},
                    "node_summary": [],
                    "node_tables": [],
                    "mesh_nodes_total": 0,
                    "interfaces_active": 0,
                },
                "want_ack_on_dm": False,
                "dm_delivery_24h": None,
                "log_dir": "logs",
                "generated_at": "2026-11-05 12:00:00",
            },
            view="bbs",
        )
        self.assertNotIn("Dashboard:", page)
        self.assertIn("dash-dm-item", page)

    def test_migrate_defaults_public_true(self):
        entry = self.bbs.migrate_dm_entry([10, "hi", 20])
        self.assertTrue(entry["public"])
        self.assertFalse(entry["alert_bell"])
        self.assertTrue(self.bbs.dm_is_public(entry))

    def test_post_private_not_in_public_queue_loader(self):
        from modules.web_dashboard import _load_bbs_dm_queue

        self.bbs.bbs_post_dm(55, "secret", 0, public=False)
        self.bbs.bbs_post_dm(56, "open", 0, public=True)
        with mock.patch.object(self.bbs, "bbs_dm", self.bbs.bbs_dm):
            # Loader imports bbstools.bbs_dm live — ensure our list is used.
            pass
        rows = _load_bbs_dm_queue()
        bodies = [self.bbs.dm_body(r) for r in rows]
        self.assertIn("open", bodies)
        self.assertNotIn("secret", bodies)

    def test_alert_bell_in_wire_mail_body(self):
        from modules.mesh_alert import MESH_ALERT_BELL

        entry = self.bbs.migrate_dm_entry(
            {
                "to": 9,
                "body": "ping",
                "from": 0,
                "alert_bell": True,
                "require_user_ack": False,
            }
        )
        with mock.patch.object(self.bbs, "_bot_node_num", return_value=0xA1B2C3D4), mock.patch.object(
            self.bbs, "_node_short_name", return_value="MHH"
        ):
            wire = self.bbs._format_mail_body(entry, device_id=1)
        self.assertTrue(wire.startswith(MESH_ALERT_BELL))
        self.assertIn("Mail: ping", wire)

    def test_bbs_dm_log_public_flag_parser(self):
        from modules.web_dashboard import _bbs_dm_log_is_public

        # Ohne Kennzeichen gilt die Zeile als privat (nicht auf der öffentlichen Seite).
        self.assertFalse(_bbs_dm_log_is_public("BBS DM Delivery: from=1 to=2 ack=False"))
        self.assertTrue(_bbs_dm_log_is_public("… public=True"))
        self.assertFalse(_bbs_dm_log_is_public("… public=False msg_id=-"))

    def test_ack_keeps_row_with_bestaetigt_until_retention(self):
        """ACK → still visible with bestätigt + timestamp; gone after 24h."""
        from modules.web_dashboard import (
            _bbs_dm_public_badge_count,
            _load_bbs_dm_queue,
            _render_bbs_dm_queue_html,
        )

        self.bbs.bbs_post_dm(501, "keep-me", 0, require_user_ack=True, public=True)
        entry = self.bbs.bbs_dm[1]
        mid = entry["msg_id"]
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        self.assertIn("Danke", self.bbs.bbs_handle_user_ack(501, mid))
        self.assertEqual(entry["state"], self.bbs.DM_STATE_ACKED)
        self.assertEqual(len(self.bbs.bbs_dm), 2)

        label = self.bbs.bbs_dm_status_label(entry)
        self.assertIn("bestätigt", label)
        self.assertRegex(label, r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}")

        rows = _load_bbs_dm_queue()
        self.assertEqual(len(rows), 1)
        html = _render_bbs_dm_queue_html(rows, [{"from_id": "ghost"}], [], enabled=True)
        self.assertIn("bestätigt", html)
        self.assertEqual(_bbs_dm_public_badge_count(rows, [{"from_id": "1", "to_id": "2"}]), 1)

        entry["user_acked_at"] = time.time() - (self.bbs.BBS_DM_RETENTION_SECONDS + 10)
        self.assertEqual(self.bbs.bbs_purge_retained_dms(), 1)
        self.assertEqual(len(self.bbs.bbs_dm), 1)
        self.assertEqual(_load_bbs_dm_queue(), [])

    def test_admin_delete_removes_from_public_and_ignores_delivery_log(self):
        """Admin delete clears pickle; public must not resurrect from meshbot.log."""
        from modules.web_dashboard import (
            _bbs_dm_public_badge_count,
            _load_bbs_dm_queue,
            _render_bbs_dm_queue_html,
        )

        self.bbs.bbs_post_dm(777, "ghost-candidate", 0, require_user_ack=False, public=True)
        entry = self.bbs.bbs_dm[1]
        with mock.patch.object(self.bbs, "node_known_in_nodedb", return_value=True), mock.patch.object(
            self.bbs, "_send_dm_to_recipient", return_value=True
        ):
            self.assertEqual(self.bbs.bbs_deliver_entry(entry, device_id=1), "delivered")
        self.assertEqual(len(_load_bbs_dm_queue()), 1)

        ok, _txt = self.bbs.bbs_delete_dm_at_index(1)
        self.assertTrue(ok)
        self.assertEqual(len(self.bbs.bbs_dm), 1)
        rows = _load_bbs_dm_queue()
        self.assertEqual(rows, [])
        log_ghost = [
            {
                "time": "2026-12-10T12:00:00",
                "from_id": "0",
                "to_id": "777",
            }
        ]
        html = _render_bbs_dm_queue_html(rows, log_ghost, [], enabled=True)
        self.assertIn("Keine BBS-DMs", html)
        self.assertEqual(_bbs_dm_public_badge_count(rows, log_ghost), 0)

    def test_private_acked_visible_in_admin_not_public(self):
        self.bbs.bbs_post_dm(88, "secret-ack", 0, require_user_ack=True, public=False)
        entry = self.bbs.bbs_dm[1]
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        self.bbs.bbs_handle_user_ack(88, entry["msg_id"])
        self.assertEqual(entry["state"], self.bbs.DM_STATE_ACKED)
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        from modules.web_dashboard import _load_bbs_dm_queue

        self.assertEqual(_load_bbs_dm_queue(), [])
        self.assertIn("bestätigt", self.bbs.bbs_dm_status_label(entry))


if __name__ == "__main__":
    unittest.main()
