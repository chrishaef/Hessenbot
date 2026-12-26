#!/usr/bin/env python3
# Sicherheit (M10a): das öffentliche Dashboard zeigt nur freigegebene Funkkanäle.
# Run: python -m pytest modules/test_sec_web_public_channels.py -q

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import modules.settings as st
from modules import web_dashboard as wd


def _make_app(td: str):
    from modules import admin_web as aw

    alert = os.path.join(td, "alert.txt")
    news = os.path.join(td, "news.txt")
    open(alert, "w", encoding="utf-8").write("x")
    open(news, "w", encoding="utf-8").write("y")
    os.makedirs(os.path.join(td, "logs"), exist_ok=True)
    app = aw.create_app(
        alert_path=alert,
        news_path=news,
        log_dir=os.path.join(td, "logs"),
        admin_username="admin",
        admin_password="test-password-xyz",
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


class _PublicChannelsCase(unittest.TestCase):
    def setUp(self):
        self._had = "publicChannels" in st.config["webAdmin"]
        self._old = st.config["webAdmin"].get("publicChannels", "")
        self._old_msg = getattr(st, "messages_channel", 1)
        st.messages_channel = 1
        wd._live_cache.clear()

    def tearDown(self):
        if self._had:
            st.config["webAdmin"]["publicChannels"] = self._old
        else:
            st.config.remove_option("webAdmin", "publicChannels")
        st.messages_channel = self._old_msg
        wd._live_cache.clear()

    def _set(self, value: str) -> None:
        st.config["webAdmin"]["publicChannels"] = value


class AllowListTests(_PublicChannelsCase):
    def test_empty_key_allows_only_the_messages_channel(self):
        self._set("")
        self.assertEqual(wd._public_channel_allowlist(), [1])
        for raw in ("0", "2", "3", "4", "5", "6", "7", "8", "-1", "nope", None):
            self.assertEqual(wd._parse_dashboard_channel(raw), 1, raw)
        self.assertEqual(wd._parse_dashboard_channel("1"), 1)

    def test_missing_key_allows_only_the_messages_channel(self):
        st.config.remove_option("webAdmin", "publicChannels")
        self.assertEqual(wd._public_channel_allowlist(), [1])
        self.assertEqual(wd._parse_dashboard_channel("0"), 1)

    def test_listed_channels_are_accepted_others_fall_back(self):
        self._set("0, 2,x,9, 2")
        self.assertEqual(wd._public_channel_allowlist(), [0, 2])
        self.assertEqual(wd._parse_dashboard_channel("2"), 2)
        self.assertEqual(wd._parse_dashboard_channel("0"), 0)
        # Messages-Kanal 1 ist nicht freigegeben: Rückfall auf den ersten erlaubten.
        self.assertEqual(wd._parse_dashboard_channel("1"), 0)
        self.assertEqual(wd._parse_dashboard_channel("5"), 0)
        self.assertEqual(wd._public_default_channel(), 0)

    def test_dropdown_never_names_a_channel_that_is_not_allowed(self):
        self._set("")
        fake = types.ModuleType("modules.admin_web_ops")
        fake.list_radio_channels = mock.Mock(
            return_value=[
                {"number": 0, "label": "LongFast"},
                {"number": 1, "label": "MeshHessen"},
                {"number": 3, "label": "GeheimerKanal"},
            ]
        )
        with mock.patch.dict(sys.modules, {"modules.admin_web_ops": fake}):
            choices = wd._dashboard_channel_choices(3)
            html = wd._render_messages_channel_select(1, choices)
        self.assertEqual([c["number"] for c in choices], [1])
        self.assertNotIn("GeheimerKanal", html)
        self.assertNotIn("LongFast", html)
        self.assertIn("MeshHessen", html)

    def test_live_payload_ignores_a_channel_that_is_not_allowed(self):
        self._set("")
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(
                wd, "_render_toplist_html", return_value="<ul></ul>"
            ) as toplist:
                payload = wd.collect_live_payload(td, "stats", messages_channel=5)
        self.assertEqual(payload["messages_channel"], 1)
        self.assertEqual(toplist.call_args.kwargs.get("channel"), 1)

    def test_commands_page_lists_only_allowed_channels(self):
        from modules import web_commands_help as wch

        self._set("")
        fake = types.ModuleType("modules.admin_web_ops")
        fake.list_radio_channels = mock.Mock(
            return_value=[
                {"number": 0, "label": "LongFast"},
                {"number": 1, "label": "MeshHessen"},
                {"number": 3, "label": "GeheimerKanal"},
            ]
        )
        with mock.patch.dict(sys.modules, {"modules.admin_web_ops": fake}):
            channels = wch._radio_channels()
            html = wch._render_reply_overview()
        self.assertEqual([c["number"] for c in channels], [1])
        self.assertNotIn("GeheimerKanal", html)


class RouteTests(_PublicChannelsCase):
    def test_api_falls_back_to_the_default_for_a_private_channel(self):
        self._set("")
        from datetime import datetime

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_line = f"{ts},000 | Device:1 Channel:3 | Alice | geheimer text\n"
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            with open(os.path.join(td, "logs", "messages.log"), "w", encoding="utf-8") as fh:
                fh.write(log_line)
            open(os.path.join(td, "logs", "meshbot.log"), "w", encoding="utf-8").close()
            client = app.test_client()
            resp = client.get("/api/public/dashboard-live?view=stats&channel=3")
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
        self.assertEqual(data["messages_channel"], 1)
        self.assertNotIn("geheimer text", data["sections"]["messages"])

    def test_api_serves_a_channel_once_it_is_on_the_list(self):
        self._set("1,3")
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            open(os.path.join(td, "logs", "meshbot.log"), "w", encoding="utf-8").close()
            client = app.test_client()
            data = client.get("/api/public/dashboard-live?view=stats&channel=3").get_json()
        self.assertEqual(data["messages_channel"], 3)


if __name__ == "__main__":
    unittest.main()
