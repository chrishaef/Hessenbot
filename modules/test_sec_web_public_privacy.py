#!/usr/bin/env python3
# Sicherheit (M10b, M10c, L9): Seiten ohne Anmeldung zeigen keine DM-Zeilen,
# keine genauen Positionen und keine internen Fehlertexte.
# Run: python -m pytest modules/test_sec_web_public_privacy.py -q

from __future__ import annotations

import os
import re
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

import modules.settings as st
from modules import admin_web_ops as ops
from modules import web_dashboard as wd
from modules import web_lagebild as lb

PASSWORD = "test-password-xyz"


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
        admin_password=PASSWORD,
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


def _login(client):
    return client.post("/admin", data={"username": "admin", "password": PASSWORD})


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _write_logs(td: str) -> None:
    ts = _now()
    with open(os.path.join(td, "logs", "meshbot.log"), "w", encoding="utf-8") as fh:
        fh.write(
            f"{ts},000 | INFO | System: Bot detected Commands:[{{'cmd': 'ping', 'index': 0}}] "
            "From: DmSender isDM:True\n"
            f"{ts},000 | INFO | System: Bot detected Commands:[{{'cmd': 'whereami', 'index': 0}}] "
            "From: ChannelSender isDM:False\n"
        )
    with open(os.path.join(td, "logs", "messages.log"), "w", encoding="utf-8") as fh:
        fh.write(
            f"{ts},000 | Device:1 Channel:1 | DmWriter | DM | geheime frage\n"
            f"{ts},000 | Device:1 Channel:1 | OpenWriter | hallo zusammen\n"
            f"{ts},000 | Device:1 Channel:4 | PrivWriter | interner kanal\n"
        )


class _Case(unittest.TestCase):
    def setUp(self):
        self._old_msg = getattr(st, "messages_channel", 1)
        self._had = "publicChannels" in st.config["webAdmin"]
        self._old = st.config["webAdmin"].get("publicChannels", "")
        st.messages_channel = 1
        st.config["webAdmin"]["publicChannels"] = ""
        wd.reset_caches_for_tests()

    def tearDown(self):
        st.messages_channel = self._old_msg
        if self._had:
            st.config["webAdmin"]["publicChannels"] = self._old
        else:
            st.config.remove_option("webAdmin", "publicChannels")
        wd.reset_caches_for_tests()


class DmRowsTests(_Case):
    def test_message_list_hides_dm_rows_and_private_channels_by_default(self):
        entries = [
            {"time": "2026-01-01T10:00:00", "dir": "in", "kind": "dm", "short": "DMX", "long": "DmWriter"},
            {"time": "2026-01-01T10:01:00", "dir": "out", "kind": "dm", "short": "DMY", "long": "DmTarget"},
            {"time": "2026-01-01T10:02:00", "dir": "in", "kind": "channel", "channel": 1,
             "channel_label": "MeshHessen", "short": "OPN", "long": "OpenWriter"},
            {"time": "2026-01-01T10:03:00", "dir": "in", "kind": "channel", "channel": 4,
             "channel_label": "Intern", "short": "PRV", "long": "PrivWriter"},
        ]
        public = wd._message_list_items(entries)
        self.assertIn("OpenWriter", public)
        for hidden in ("DmWriter", "DmTarget", "PrivWriter", "Intern", "· DM"):
            self.assertNotIn(hidden, public)
        full = wd._message_list_items(entries, include_dm=True)
        for shown in ("DmWriter", "DmTarget", "PrivWriter", "OpenWriter", "· DM"):
            self.assertIn(shown, full)

    def test_command_list_hides_dm_commands_by_default(self):
        entries = [
            ("2026-01-01T10:00:00", "ping · DmSender · DM", True),
            ("2026-01-01T10:01:00", "whereami · ChannelSender", False),
            ("2026-01-01T10:02:00", "alt · OhneKennzeichen"),
        ]
        public = wd._command_list_items(entries)
        self.assertNotIn("DmSender", public)
        self.assertIn("ChannelSender", public)
        self.assertIn("OhneKennzeichen", public)
        self.assertIn("DmSender", wd._command_list_items(entries, include_dm=True))
        only_dm = wd._command_list_items(entries[:1])
        self.assertIn("Keine Befehle", only_dm)

    def test_public_page_and_live_api_do_not_list_dms(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            _write_logs(td)
            client = app.test_client()
            page = client.get("/").get_data(as_text=True)
            live = client.get("/api/public/dashboard-live?view=stats").get_json()
            sections = live["sections"]
            for text in (page, sections["recent_msgs"], sections["recent_cmds"]):
                self.assertNotIn("DmWriter", text)
                self.assertNotIn("DmSender", text)
                self.assertNotIn("· DM", text)
                self.assertNotIn("PrivWriter", text)
            self.assertIn("OpenWriter", sections["recent_msgs"])
            self.assertIn("ChannelSender", sections["recent_cmds"])

    def test_logged_in_viewer_still_sees_dm_rows(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            _write_logs(td)
            client = app.test_client()
            # Erst anonym: der Cache der öffentlichen Sicht darf nicht an Angemeldete gehen
            # und umgekehrt.
            client.get("/")
            self.assertEqual(_login(client).status_code, 302)
            page = client.get("/").get_data(as_text=True)
            live = client.get("/api/public/dashboard-live?view=stats").get_json()
            self.assertIn("DmWriter", page)
            self.assertIn("DmSender", live["sections"]["recent_cmds"])
            anon = app.test_client().get("/").get_data(as_text=True)
            self.assertNotIn("DmWriter", anon)


class PublicFlagTests(_Case):
    def test_bbs_dm_rows_without_flag_are_private(self):
        import modules.bbstools as bbs

        rows = [
            bbs.make_placeholder_dm(),
            {"to": 11, "from": 12, "body": "ohne kennzeichen"},
            {"to": 21, "from": 22, "body": "privat", "public": False},
            {"to": 31, "from": 32, "body": "offen", "public": True},
            [41, "alt", 42],
        ]
        with mock.patch.object(bbs, "bbs_dm", rows):
            queue = wd._load_bbs_dm_queue()
        self.assertEqual([r["to"] for r in queue], [31])

    def test_bbs_dm_log_line_without_flag_is_private(self):
        self.assertFalse(wd._bbs_dm_log_is_public("BBS DM Queued: from=1 to=2 ack=False"))
        self.assertFalse(wd._bbs_dm_log_is_public("BBS DM Queued: from=1 to=2 public=False"))
        self.assertTrue(wd._bbs_dm_log_is_public("BBS DM Queued: from=1 to=2 public=True"))

    def test_group_dm_without_flag_is_private(self):
        from modules import bbs_group_dm as gdm

        groups = [
            {"id": "a", "body": "geheim", "recipients": []},
            {"id": "b", "body": "offen", "public": True, "recipients": []},
            {"id": "c", "body": "privat", "public": False, "recipients": []},
        ]
        with mock.patch.object(gdm, "list_public_group_dms", return_value=groups), mock.patch.object(
            wd, "_safe_link_status", return_value=None
        ):
            rt = wd.collect_runtime_stats(view="bbs")
        self.assertEqual([g["id"] for g in rt["bbs_group_dm"]], ["b"])
        self.assertEqual(rt["bbs_group_dm_count"], 1)

    def test_acp_group_dm_form_does_not_preselect_public(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            _login(client)
            with mock.patch(
                "modules.admin_mesh_chat.list_send_targets", return_value=(None, [])
            ), mock.patch("modules.admin_mesh_chat.default_mesh_interface", return_value=1):
                html = client.get("/group-dm").get_data(as_text=True)
        m = re.search(r'<input[^>]*id="group-dm-public"[^>]*>', html)
        self.assertIsNotNone(m)
        self.assertNotIn("checked", m.group(0))


def _row(num: int, lat: float, lon: float, *, is_self: bool = False) -> dict:
    return {
        "num": num,
        "favorite": False,
        "hops": None,
        "transport": None,
        "node_id": f"!{num:08x}",
        "shortName": f"N{num}",
        "longName": f"Node {num}",
        "lastHeard": "—",
        "lastHeard_raw": 0,
        "snr": "",
        "is_self": is_self,
        "has_gps": True,
        "lat": lat,
        "lon": lon,
        "location_source": "gps",
        "location_html": ops.format_node_location_html(True, lat, lon),
        "blitzwatch_html": "—",
    }


class _FuzzCase(_Case):
    def setUp(self):
        super().setUp()
        self._fuzz_all = getattr(st, "fuzzItAll", False)
        self._fuzz_cfg = getattr(st, "fuzz_config_location", True)
        st.fuzzItAll = False
        st.fuzz_config_location = True

    def tearDown(self):
        st.fuzzItAll = self._fuzz_all
        st.fuzz_config_location = self._fuzz_cfg
        super().tearDown()


class NodeDbPositionTests(_FuzzCase):
    def test_decimals_follow_viewer_and_fuzz_settings(self):
        self.assertEqual(ops.public_coord_decimals(), (3, 2))
        st.fuzz_config_location = False
        self.assertEqual(ops.public_coord_decimals(), (3, 3))
        st.fuzzItAll = True
        self.assertEqual(ops.public_coord_decimals(), (2, 2))
        self.assertEqual(ops.public_coord_decimals(viewer_authenticated=True), (5, 5))

    def test_public_rows_are_rounded_copies(self):
        rows = [_row(1, 50.123456, 8.654321), _row(2, 50.987654, 8.123456, is_self=True)]
        pub = ops.public_node_rows(rows)
        self.assertEqual((pub[0]["lat"], pub[0]["lon"]), (50.123, 8.654))
        self.assertIn("50.123, 8.654", pub[0]["location_html"])
        self.assertNotIn("50.12346", pub[0]["location_html"])
        # Bot selbst: fuzzConfigLocation → 2 Stellen
        self.assertEqual((pub[1]["lat"], pub[1]["lon"]), (50.99, 8.12))
        self.assertIn("50.99, 8.12", pub[1]["location_html"])
        # Original bleibt für das ACP unverändert
        self.assertEqual(rows[0]["lat"], 50.123456)
        self.assertIn("50.12346", rows[0]["location_html"])
        full = ops.public_node_rows(rows, viewer_authenticated=True)
        self.assertIn("50.12346", full[0]["location_html"])

    def test_nodedb_page_and_live_api_round_for_visitors(self):
        rows = [_row(1, 50.123456, 8.654321), _row(2, 50.987654, 8.123456, is_self=True)]
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            with mock.patch.object(ops, "iter_radio_interfaces", return_value=[1]), mock.patch.object(
                ops, "list_node_rows", return_value=(None, rows)
            ), mock.patch.object(wd, "_safe_link_status", return_value=None):
                page = client.get("/nodedb").get_data(as_text=True)
                live = client.get("/api/public/dashboard-live?view=nodedb").get_json()
                _login(client)
                admin_page = client.get("/nodedb").get_data(as_text=True)
        for text in (page, live["sections"]["nodedb"]):
            self.assertIn("50.123, 8.654", text)
            self.assertNotIn("50.1234", text)
            self.assertNotIn("8.6543", text)
            self.assertNotIn("50.9876", text)
            self.assertIn("50.99, 8.12", text)
        self.assertIn("50.12346", admin_page)


class LagebildPositionTests(_FuzzCase):
    BOT = {"lat": 50.110456789, "lon": 8.680456789, "node_id": 99}

    def setUp(self):
        super().setUp()
        from modules.mesh_store import MeshStore, MeshStoreConfig, NodeRecord, ObservationRecord
        from modules.mesh_store import ingest as ms_ingest

        self._view = getattr(st, "lagebild_view_center", "region")
        st.lagebild_view_center = "bot"
        ms_ingest.reset_ingest_state_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.store = MeshStore(
            MeshStoreConfig(
                enabled=True,
                db_path=os.path.join(self._td.name, "mesh_store.db"),
                flush_interval_s=0.05,
                batch_size=20,
                node_retain_days=30,
            )
        )
        self.assertTrue(self.store.start())
        now = time.time()
        self.lat, self.lon = 50.120456789, 8.690456789
        for nid, lat, lon in ((55, self.lat, self.lon), (99, self.BOT["lat"], self.BOT["lon"])):
            self.store.enqueue_upsert_node(
                NodeRecord(
                    node_id=nid, short_name=f"N{nid}", lat=lat, lon=lon, via_mqtt=0,
                    last_heard=now, role=0, position_src="position_app", position_ts=now,
                )
            )
        self.store.enqueue_observation(
            ObservationRecord(
                ts=now, from_id=55, to_id=99, port="TEXT_MESSAGE", via_mqtt=0,
                from_lat=self.lat, from_lon=self.lon,
                to_lat=self.BOT["lat"], to_lon=self.BOT["lon"],
            )
        )
        deadline = time.time() + 3.0
        while time.time() < deadline:
            conn = self.store.connect_readonly()
            try:
                n = conn.execute("SELECT COUNT(*) AS c FROM nodes").fetchone()["c"]
                o = conn.execute("SELECT COUNT(*) AS c FROM packet_observations").fetchone()["c"]
            finally:
                conn.close()
            if n >= 2 and o >= 1:
                break
            time.sleep(0.05)
        else:
            self.fail("mesh store did not flush")

    def tearDown(self):
        from modules.mesh_store import ingest as ms_ingest

        try:
            self.store.stop()
        except Exception:
            pass
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()
        st.lagebild_view_center = self._view
        super().tearDown()

    def _payload(self, **kw):
        with mock.patch.object(lb, "resolve_bot_center", return_value=dict(self.BOT)), mock.patch.object(
            lb, "_active_mesh_store", return_value=self.store
        ), mock.patch("modules.mesh_store.ingest.local_bot_node_ids", return_value={99}):
            return lb.collect_lagebild_payload(
                window_s=120, radius_km=30, include_mqtt=False, detail=50, **kw
            )

    def test_public_payload_rounds_nodes_events_centre_and_distance(self):
        payload = self._payload()
        node = next(n for n in payload["nodes"] if n["id"] == 55)
        self.assertEqual((node["lat"], node["lon"]), (round(self.lat, 3), round(self.lon, 3)))
        self.assertEqual(node["dist_km"], round(node["dist_km"], 1))
        ev = next(e for e in payload["events"] if e["from_id"] == 55)
        self.assertEqual((ev["from_lat"], ev["from_lon"]), (round(self.lat, 3), round(self.lon, 3)))
        # Bot: fuzzConfigLocation → 2 Stellen, überall gleich (Marker, Mittelpunkt, Ziel, Node-Liste)
        bot2 = (round(self.BOT["lat"], 2), round(self.BOT["lon"], 2))
        self.assertEqual((payload["bot"]["lat"], payload["bot"]["lon"]), bot2)
        self.assertEqual((payload["center"]["lat"], payload["center"]["lon"]), bot2)
        self.assertEqual((payload["map"]["center_lat"], payload["map"]["center_lon"]), bot2)
        self.assertEqual((ev["to_lat"], ev["to_lon"]), bot2)
        for n in payload["nodes"]:
            if n["id"] == 99:
                self.assertEqual((n["lat"], n["lon"]), bot2)
        # Kein Wert im JSON trägt mehr als 3 Nachkommastellen einer Koordinate.
        import json

        dumped = json.dumps(payload)
        self.assertNotIn("50.1204", dumped)
        self.assertNotIn("50.1104", dumped)
        self.assertNotIn("8.6804", dumped)

    def test_without_fuzz_settings_the_bot_keeps_three_decimals(self):
        st.fuzz_config_location = False
        payload = self._payload()
        self.assertEqual(
            (payload["bot"]["lat"], payload["bot"]["lon"]),
            (round(self.BOT["lat"], 3), round(self.BOT["lon"], 3)),
        )

    def test_fuzz_it_all_rounds_every_node_to_two_decimals(self):
        st.fuzzItAll = True
        payload = self._payload()
        node = next(n for n in payload["nodes"] if n["id"] == 55)
        self.assertEqual((node["lat"], node["lon"]), (round(self.lat, 2), round(self.lon, 2)))

    def test_logged_in_viewer_keeps_full_precision(self):
        payload = self._payload(precise=True)
        node = next(n for n in payload["nodes"] if n["id"] == 55)
        self.assertEqual((node["lat"], node["lon"]), (round(self.lat, 5), round(self.lon, 5)))
        self.assertEqual(payload["bot"]["lat"], round(self.BOT["lat"], 5))

    def test_route_rounds_for_visitors_also_in_the_error_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            with mock.patch.object(lb, "resolve_bot_center", return_value=dict(self.BOT)), mock.patch.object(
                lb, "_active_mesh_store", return_value=self.store
            ), mock.patch("modules.mesh_store.ingest.local_bot_node_ids", return_value={99}):
                ok = client.get("/api/public/lagebild?center=bot&radius_km=30").get_json()
                with mock.patch.object(
                    lb, "collect_lagebild_payload", side_effect=RuntimeError("kaputt")
                ):
                    failed = client.get("/api/public/lagebild?center=bot").get_json()
        bot2 = (round(self.BOT["lat"], 2), round(self.BOT["lon"], 2))
        self.assertEqual((ok["bot"]["lat"], ok["bot"]["lon"]), bot2)
        self.assertEqual(failed["error"], "lagebild_unavailable")
        self.assertEqual((failed["center"]["lat"], failed["center"]["lon"]), bot2)
        self.assertEqual((failed["map"]["center_lat"], failed["map"]["center_lon"]), bot2)


class ErrorTextTests(_Case):
    def test_render_failure_shows_a_generic_message(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            client = app.test_client()
            with mock.patch.object(
                wd, "render_public_dashboard", side_effect=KeyError("/opt/Hessenbot/geheim")
            ):
                page = client.get("/").get_data(as_text=True)
        self.assertIn("Das Dashboard ist gerade nicht verfügbar", page)
        self.assertNotIn("KeyError", page)
        self.assertNotIn("/opt/Hessenbot/geheim", page)

    def test_missing_log_does_not_print_the_path(self):
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "nirgends", "meshbot.log")
            stats = wd._parse_meshbot_log_uncached(missing)
            self.assertTrue(stats["log_error"])
            data = {
                "log": stats,
                "runtime": {
                    "motd": "ok", "bbs_enabled": False, "bbs_public_count": 0, "bbs_dm_count": 0,
                    "mesh_leaderboard": {}, "mesh_nodes_total": 0, "link_status": None,
                },
                "want_ack_on_dm": False,
                "dm_delivery_24h": None,
                "log_dir": None,
            }
            page = wd.render_dashboard_page(data, view="stats")
        self.assertIn("Es liegen noch keine Protokolldaten vor.", page)
        self.assertNotIn("nirgends", page)
        self.assertNotIn("Logdatei nicht gefunden", page)

    def test_bbs_block_failure_names_no_exception_type(self):
        data = {
            "log": {"bbs_dm_delivered": [], "bbs_dm_queued": []},
            "runtime": {"bbs_enabled": True, "bbs_public_messages": [], "bbs_dm_queue": [], "bbs_group_dm": []},
        }
        with mock.patch.object(wd, "_render_bbs_dm_queue_html", side_effect=ZeroDivisionError("x")), mock.patch.object(
            wd, "_render_bbs_group_dm_public_html", side_effect=ValueError("y")
        ):
            sections = wd._bbs_sections(data)
        joined = sections["bbs_dm"] + sections["bbs_group_dm"]
        self.assertIn("konnten nicht geladen werden", joined)
        self.assertNotIn("ZeroDivisionError", joined)
        self.assertNotIn("ValueError", joined)


if __name__ == "__main__":
    unittest.main()
