#!/usr/bin/env python3
# Sicherheit (M22): öffentliche Seiten haben ein Limit je Adresse und werten das Log
# nicht bei jedem Aufruf neu aus.
# Run: python -m pytest modules/test_sec_web_public_dos.py -q

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import modules.settings as st
from modules import dm_delivery_stats as dds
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


def _write_logs(td: str) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path = os.path.join(td, "logs", "meshbot.log")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(
            f"{ts},000 | INFO | System: DM delivery confirmed Device:1 To:x Node:111 RequestId:1\n"
        )
    with open(os.path.join(td, "logs", "messages.log"), "w", encoding="utf-8") as fh:
        fh.write(f"{ts},000 | Device:1 Channel:1 | Alice | hallo\n")
    return path


class _Case(unittest.TestCase):
    def setUp(self):
        self._ack = getattr(st, "wantAckOnDm", True)
        st.wantAckOnDm = True
        wd.reset_caches_for_tests()

    def tearDown(self):
        st.wantAckOnDm = self._ack
        wd.reset_caches_for_tests()


class CacheTests(_Case):
    def test_two_page_requests_in_the_window_parse_the_log_once(self):
        from modules import admin_mesh_chat as chat

        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            _write_logs(td)
            client = app.test_client()
            with mock.patch.object(
                wd, "_parse_meshbot_log_uncached", wraps=wd._parse_meshbot_log_uncached
            ) as parse, mock.patch.object(
                chat, "load_public_channel_toplist", wraps=chat.load_public_channel_toplist
            ) as toplist, mock.patch.object(
                dds,
                "_parse_dm_delivery_stats_24h_uncached",
                wraps=dds._parse_dm_delivery_stats_24h_uncached,
            ) as dm_stats, mock.patch.object(
                wd, "collect_dashboard", wraps=wd.collect_dashboard
            ) as collect:
                first = client.get("/")
                second = client.get("/")
                # Auch die Live-Daten derselben Sicht werten das Log nicht noch einmal aus.
                live = client.get("/api/public/dashboard-live?view=stats")
            self.assertEqual((first.status_code, second.status_code, live.status_code), (200, 200, 200))
            self.assertEqual(first.get_data(), second.get_data())
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(toplist.call_count, 1)
            self.assertEqual(dm_stats.call_count, 1)
            # Seite einmal aufgebaut, Live-Daten einmal.
            self.assertEqual(collect.call_count, 2)

    def test_changed_log_is_not_parsed_again_within_the_minimum_interval(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "logs"))
            path = _write_logs(td)
            with mock.patch.object(
                wd, "_parse_meshbot_log_uncached", wraps=wd._parse_meshbot_log_uncached
            ) as parse:
                wd.parse_meshbot_log(path)
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write("x" * 4096 + "\n")
                wd.parse_meshbot_log(path)
                self.assertEqual(parse.call_count, 1)
                # Nach Ablauf der Mindestzeit zählt der geänderte Stand wieder.
                later = wd.time.time() + wd._LOG_PARSE_MIN_INTERVAL + 1
                with mock.patch.object(wd.time, "time", return_value=later):
                    wd.parse_meshbot_log(path)
                self.assertEqual(parse.call_count, 2)

    def test_dm_delivery_stats_and_toplist_are_cached(self):
        from modules import admin_mesh_chat as chat

        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "logs"))
            _write_logs(td)
            log_dir = os.path.join(td, "logs")
            with mock.patch.object(
                dds,
                "_parse_dm_delivery_stats_24h_uncached",
                wraps=dds._parse_dm_delivery_stats_24h_uncached,
            ) as dm_stats:
                a = dds.parse_dm_delivery_stats_24h(log_dir)
                b = dds.parse_dm_delivery_stats_24h(log_dir)
            self.assertEqual(a["confirmed"], 1)
            self.assertIs(a, b)
            self.assertEqual(dm_stats.call_count, 1)
            with mock.patch.object(
                chat, "load_public_channel_toplist", wraps=chat.load_public_channel_toplist
            ) as toplist:
                wd._cached_public_channel_toplist(log_dir, 1)
                wd._cached_public_channel_toplist(log_dir, 1)
                self.assertEqual(toplist.call_count, 1)
                wd._cached_public_channel_toplist(log_dir, 2)
                self.assertEqual(toplist.call_count, 2)


class RateLimitTests(_Case):
    def test_public_pages_answer_429_after_60_requests_per_minute(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            _write_logs(td)
            client = app.test_client()
            with mock.patch.object(wd, "render_public_dashboard", return_value="<p>ok</p>"):
                for path in ("/", "/bbs", "/nodedb"):
                    codes = [client.get(path).status_code for _ in range(61)]
                    self.assertEqual(codes[:60], [200] * 60, path)
                    self.assertEqual(codes[60], 429, path)


if __name__ == "__main__":
    unittest.main()
