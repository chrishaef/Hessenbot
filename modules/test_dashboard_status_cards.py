# Unit tests for dashboard Funk-Hardware / MQTT KPI cards (no radio, no Flask).
# Run: python -m pytest modules/test_dashboard_status_cards.py -q
import sys
import unittest
from unittest import mock

from modules import web_dashboard
from modules.web_dashboard import (
    _hardware_status_card,
    _mqtt_status_card,
    _safe_link_status,
    _safe_status_card,
)


def _link(hw_connected=True, mqtt_state="ok", node_enabled=True):
    mqtt = {"state": mqtt_state, "text": "Daten fließen", "detail": "MQTT am Node aktiv"}
    if node_enabled is False:
        mqtt = {
            "state": "unknown",
            "text": "Deaktiviert",
            "detail": "",
            "node_enabled": False,
            "last_rx_ts": None,
            "last_rx_age_sec": None,
        }
    elif node_enabled is not None:
        mqtt["node_enabled"] = node_enabled
    hw = {
        "interface": 1,
        "type_label": "Serial (USB)",
        "state": "ok" if hw_connected else "down",
        "connected": hw_connected,
        "detail": "" if hw_connected else "Reconnect geplant (Watchdog)",
        "mqtt_enabled": node_enabled if hw_connected else None,
        "text": (
            "Verbunden HF-Only"
            if hw_connected and node_enabled is False
            else ("Verbunden" if hw_connected else "Nicht verbunden")
        ),
    }
    return {"hardware": [hw], "mqtt": mqtt}


def _rate(series_in, per_hour_in=0, series_out=None, per_hour_out=0, partial=False, building=False):
    if series_out is None:
        series_out = [0] * len(series_in) if isinstance(series_in, (list, tuple)) else []
    return {
        "in": {"series": series_in, "per_hour": per_hour_in},
        "out": {"series": series_out, "per_hour": per_hour_out},
        "partial": partial,
        "building": building,
    }


class DashboardStatusCardTests(unittest.TestCase):
    def test_placeholder_without_link_status(self):
        for html in (_hardware_status_card(None), _mqtt_status_card(None)):
            self.assertIn("—", html)
            self.assertIn('data-link-state="unknown"', html)

    def test_hardware_connected_and_disconnected(self):
        up = _hardware_status_card(_link(True))
        self.assertIn("Verbunden", up)
        self.assertIn("status-up status-dot--pulse", up)
        self.assertNotIn("Serial (USB)", up)
        down = _hardware_status_card(_link(False))
        self.assertIn("Getrennt", down)
        self.assertIn("status-down", down)

    def test_mqtt_states(self):
        self.assertIn("Verbunden", _mqtt_status_card(_link(mqtt_state="ok")))
        self.assertIn("Keine Daten", _mqtt_status_card(_link(mqtt_state="warn")))
        self.assertIn("Unbekannt", _mqtt_status_card(_link(mqtt_state="unknown", node_enabled=None)))
        html = _mqtt_status_card(_link(node_enabled=False))
        self.assertIn("Deaktiviert", html)
        self.assertNotIn("Am Node nicht aktiviert", html)
        self.assertNotIn("Verbunden", html)
        self.assertNotIn("Keine Daten", html)
        self.assertNotIn("Unbekannt", html)
        self.assertNotIn("Pakete/h", html)
        self.assertNotIn("<svg", html)

    def test_hardware_hf_only_when_mqtt_disabled(self):
        html = _hardware_status_card(_link(True, node_enabled=False))
        self.assertIn("Verbunden HF-Only", html)
        self.assertIn("status-up", html)
        normal = _hardware_status_card(_link(True, node_enabled=True))
        self.assertIn("Verbunden", normal)
        self.assertNotIn("HF-Only", normal)

    def test_safe_status_card_survives_malformed_link_data(self):
        html = _safe_status_card(_hardware_status_card, {"hardware": ["not-a-dict"]}, "Funk-Hardware", "hardware")
        self.assertIn('data-link-state="unknown"', html)
        html = _safe_status_card(_mqtt_status_card, "garbage", "MQTT-Status", "mqtt")
        self.assertIn('data-link-state="unknown"', html)

    def test_safe_link_status_never_raises(self):
        with mock.patch.dict(sys.modules, {"modules.system": object()}):
            with mock.patch("modules.link_status.collect_link_status", side_effect=RuntimeError("boom")):
                self.assertIsNone(_safe_link_status())
        with mock.patch.dict(sys.modules):
            sys.modules.pop("modules.system", None)
            self.assertIsNone(_safe_link_status())

    def test_collect_runtime_stats_tolerates_link_failure(self):
        with mock.patch.object(web_dashboard, "_safe_link_status", return_value=None):
            self.assertIsNone(web_dashboard.collect_runtime_stats()["link_status"])

    def test_hardware_tile_title_and_no_connection_type(self):
        link = _link(True)
        link["hardware"][0].update(type="tcp", type_label="TCP (meshtasticd)")
        for lnk in (link, _link(True), _link(False)):
            html = _hardware_status_card(lnk)
            self.assertIn("LoRa Transceiver", html)
            self.assertNotIn("Funk-Hardware", html)
            for word in ("meshtasticd", "TCP", "Serial", "USB"):
                self.assertNotIn(word, html)

    def test_lora_tile_rate_and_sparkline(self):
        link = _link(True)
        link["rates"] = {
            "lora": _rate(
                [0, 2, 5, 3, 1, 0, 4, 6, 2, 1, 3, 9],
                per_hour_in=1234,
                series_out=[1, 0, 2, 1, 0, 3, 1, 2, 0, 1, 0, 4],
                per_hour_out=56,
            )
        }
        html = _hardware_status_card(link)
        self.assertIn("metric-card--spark", html)
        self.assertIn('class="metric-spark-bg"', html)
        self.assertIn("spark-line--in", html)
        self.assertIn("spark-line--out", html)
        self.assertIn("In ≈ <strong>1.234</strong> · Out ≈ <strong>56</strong> Pakete/h", html)
        self.assertNotIn("Hochrechnung", html)
        self.assertEqual(html.count("<svg"), 1)
        self.assertEqual(html, _hardware_status_card(link))

    def test_lora_tile_partial_building_and_missing_rate(self):
        link = _link(True)
        link["rates"] = {"lora": _rate([0] * 12, per_hour_in=0, partial=True)}
        html = _hardware_status_card(link)
        self.assertIn("In ≈ <strong>0</strong> · Out ≈ <strong>0</strong> Pakete/h", html)
        self.assertNotIn("Hochrechnung", html)
        self.assertIn("metric-spark-bg", html)
        link["rates"] = {"lora": _rate([0] * 12, building=True, partial=True)}
        html = _hardware_status_card(link)
        self.assertIn("Verlauf wird aufgebaut", html)
        self.assertNotIn("metric-spark-bg", html)
        link["rates"] = {}
        html = _hardware_status_card(link)
        self.assertNotIn("Pakete/h", html)
        self.assertNotIn("<svg", html)

    def test_lora_disconnected_has_no_rate(self):
        link = _link(False)
        link["rates"] = {"lora": _rate([1] * 12, per_hour_in=99, per_hour_out=12)}
        html = _hardware_status_card(link)
        self.assertIn("Getrennt", html)
        self.assertNotIn("Pakete/h", html)
        self.assertNotIn("metric-spark-bg", html)

    def test_mqtt_tile_shows_only_rate_no_total(self):
        link = _link(mqtt_state="ok")
        link["mqtt"]["detail"] = "MQTT am Node aktiv · 12 MQTT-Pakete seit Bot-Start"
        link["rates"] = {
            "mqtt": _rate(
                [4, 6, 5, 7, 3, 8, 9, 2, 6, 5, 4, 7],
                per_hour_in=66,
                series_out=[1, 1, 0, 2, 1, 0, 1, 1, 0, 1, 2, 1],
                per_hour_out=11,
            )
        }
        html = _mqtt_status_card(link)
        self.assertIn("In ≈ <strong>66</strong> Pakete/h", html)
        self.assertNotIn("Out ≈", html)
        self.assertIn("metric-spark-bg", html)
        self.assertIn("spark-line--in", html)
        self.assertNotIn("spark-line--out", html)
        for word in ("seit Start", "seit Bot-Start", "MQTT-Pakete", "am Node aktiv"):
            self.assertNotIn(word, html)

    def test_mqtt_warn_keeps_text_and_zero_rate_only_when_not_disabled(self):
        link = _link(mqtt_state="warn")
        link["mqtt"]["text"] = "Keine MQTT-Pakete seit 10 min"
        link["rates"] = {"mqtt": _rate([3, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], per_hour_in=4)}
        html = _mqtt_status_card(link)
        self.assertIn("Keine MQTT-Pakete seit 10 min", html)
        self.assertIn("In ≈ <strong>4</strong> Pakete/h", html)
        self.assertNotIn("Out ≈", html)
        for state in ("unknown", "down"):
            link["mqtt"]["state"] = state
            html = _mqtt_status_card(link)
            self.assertNotIn("Pakete/h", html)
            self.assertNotIn("<svg", html)

    def test_safe_link_status_passes_rates(self):
        snap = {
            "hardware": [],
            "mqtt": None,
            "rates": {"lora": {"in": {"series": [1]}, "out": {"series": [0]}}},
        }
        with mock.patch.dict(sys.modules, {"modules.system": object()}):
            with mock.patch("modules.link_status.collect_link_status", return_value=snap):
                self.assertEqual(_safe_link_status()["rates"], snap["rates"])

    def test_lora_and_mqtt_tiles_carry_logos_and_other_tiles_do_not(self):
        import os

        lora = _hardware_status_card(_link(True))
        mqtt = _mqtt_status_card(_link())
        self.assertIn("metric-card--logo", lora)
        self.assertIn("/static/portal/lora-logo.png", lora)
        self.assertIn("/static/portal/lora-logo-dark.png", lora)
        self.assertIn("metric-card--logo", mqtt)
        self.assertIn("/static/portal/mqtt-logo.png", mqtt)
        self.assertIn("/static/portal/mqtt-logo-dark.png", mqtt)
        icons = {"messages": "messages", "users": "users", "nodes": "mesh", "bbs_dm": "crypted",
                 "commands": "commands", "bbs_public": "bbs-public"}
        for key, name in icons.items():
            card = web_dashboard._metric_card("T", "1", key=key)
            self.assertIn("metric-card--logo", card, key)
            self.assertIn(f"/static/portal/{name}-logo.png", card, key)
            self.assertIn(f"/static/portal/{name}-logo-dark.png", card, key)
            self.assertIn(f'data-kpi="{key}"', card, key)
        for key in ("",):
            self.assertNotIn("metric-logo", web_dashboard._metric_card("T", "1", key=key), key)
        root = os.path.join(os.path.dirname(__file__), "..", "static", "portal")
        for name in ("lora", "mqtt", "users", "mesh", "crypted", "messages", "commands", "bbs-public"):
            for suffix in ("", "-dark"):
                self.assertTrue(os.path.isfile(os.path.join(root, f"{name}-logo{suffix}.png")), name + suffix)

    def test_live_payload_covers_all_views(self):
        import tempfile

        web_dashboard._live_cache.clear()
        with tempfile.TemporaryDirectory() as td:
            stats = web_dashboard.collect_live_payload(td, "stats")
            bbs = web_dashboard.collect_live_payload(td, "bbs")
            nodedb = web_dashboard.collect_live_payload(td, "nodedb")
            fallback = web_dashboard.collect_live_payload(td, "bogus")
        self.assertEqual(
            set(stats["tiles"]),
            {"messages", "commands", "users", "bbs_public", "bbs_dm", "nodes", "hardware", "mqtt"},
        )
        for key, html in stats["tiles"].items():
            self.assertIn(f'data-kpi="{key}"', html)
        self.assertEqual(
            set(stats["sections"]),
            {"motd", "activity", "cmd_chart", "dm_delivery", "messages", "leaderboard", "recent_cmds", "recent_msgs"},
        )
        self.assertIn("cmdLabels", stats["charts"])
        self.assertEqual(set(bbs["sections"]), {"bbs_public", "bbs_dm", "bbs_group_dm"})
        self.assertEqual(set(nodedb["sections"]), {"nodedb"})
        self.assertNotIn("<script", nodedb["sections"]["nodedb"])
        self.assertEqual(fallback["view"], "stats")

    def test_page_has_live_sections_and_no_refresh_button_or_stand(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            stats = web_dashboard.render_dashboard_page(
                web_dashboard.collect_dashboard(td, view="stats"), view="stats"
            )
            bbs = web_dashboard.render_dashboard_page(
                web_dashboard.collect_dashboard(td, view="bbs"), view="bbs"
            )
            nodedb = web_dashboard.render_dashboard_page(
                web_dashboard.collect_dashboard(td, view="nodedb"), view="nodedb"
            )
        self.assertNotIn("dash-refresh-btn", stats)
        self.assertNotIn("Aktualisieren", stats)
        self.assertNotIn("dash-stand-time", stats)
        self.assertIn('data-api="/api/public/dashboard-live"', stats)
        self.assertIn('data-dash-view="stats"', stats)
        for key in (
            "motd", "activity", "cmd_chart", "dm_delivery", "messages", "leaderboard",
            "recent_cmds", "recent_msgs",
        ):
            self.assertIn(f'data-live-section="{key}"', stats)
        self.assertNotIn('data-live-section="bbs_public"', stats)
        self.assertNotIn('data-live-section="nodedb"', stats)
        for key in ("bbs_public", "bbs_dm", "bbs_group_dm"):
            self.assertIn(f'data-live-section="{key}"', bbs)
        self.assertNotIn('data-live-section="motd"', bbs)
        self.assertIn('data-live-section="nodedb"', nodedb)
        self.assertNotIn('data-live-section="bbs_public"', nodedb)

    def test_runtime_skips_heavy_lists_for_other_views(self):
        with mock.patch.object(
            web_dashboard,
            "_load_bbs_public_messages",
            return_value=[["1", "s", "body", 1, "t"]],
        ), mock.patch.object(web_dashboard, "_load_bbs_dm_queue", return_value=[{"x": 1}]):
            stats = web_dashboard.collect_runtime_stats(view="stats")
            bbs = web_dashboard.collect_runtime_stats(view="bbs")
            nodedb = web_dashboard.collect_runtime_stats(view="nodedb")
        self.assertEqual(stats["bbs_public_count"], 1)
        self.assertEqual(stats["bbs_public_messages"], [])
        self.assertEqual(bbs["bbs_public_messages"][0][1], "s")
        self.assertEqual(nodedb["bbs_public_messages"], [])
        self.assertEqual(nodedb["bbs_public_count"], 0)


class CommandsHelpIntroTests(unittest.TestCase):
    def test_knoten_position_intro_renders_html_not_escaped(self):
        import modules.settings as st
        from modules.web_commands_help import render_commands_page_body

        with mock.patch.object(st, "location_enabled", True, create=True):
            body = render_commands_page_body()
        self.assertNotIn("&lt;code&gt;", body)
        self.assertNotIn("&lt;em&gt;", body)
        self.assertIn("<em>Standort angefragt – kurz warten…</em>", body)
        self.assertIn("wx Fulda</code>", body)
        self.assertIn("map save public &lt;Name&gt;</code>", body)
        self.assertGreaterEqual(body.count('<p class="mb-2">'), 5)


if __name__ == "__main__":
    unittest.main()
