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


def _link(hw_connected=True, mqtt_state="ok"):
    return {
        "hardware": [
            {
                "interface": 1,
                "type_label": "Serial (USB)",
                "state": "ok" if hw_connected else "down",
                "connected": hw_connected,
                "detail": "" if hw_connected else "Reconnect geplant (Watchdog)",
            }
        ],
        "mqtt": {"state": mqtt_state, "text": "Daten fließen", "detail": "MQTT am Node aktiv"},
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
        self.assertIn("Serial (USB)", up)
        down = _hardware_status_card(_link(False))
        self.assertIn("Getrennt", down)
        self.assertIn("status-down", down)

    def test_mqtt_states(self):
        self.assertIn("Verbunden", _mqtt_status_card(_link(mqtt_state="ok")))
        self.assertIn("Keine Daten", _mqtt_status_card(_link(mqtt_state="warn")))
        self.assertIn("Unbekannt", _mqtt_status_card(_link(mqtt_state="unknown")))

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

    def test_hardware_tile_title_and_tcp_subtitle_hidden(self):
        link = _link(True)
        link["hardware"][0].update(type="tcp", type_label="TCP (meshtasticd)")
        html = _hardware_status_card(link)
        self.assertIn("LoRa Transceiver", html)
        self.assertNotIn("Funk-Hardware", html)
        self.assertNotIn("meshtasticd", html)
        self.assertNotIn("TCP", html)
        link["hardware"][0].update(connected=False, state="down", detail="")
        self.assertNotIn("meshtasticd", _hardware_status_card(link))
        serial = _hardware_status_card(_link(True))
        self.assertIn("Serial (USB)", serial)

    def test_mqtt_tile_splits_active_and_packet_count(self):
        link = _link(mqtt_state="ok")
        link["mqtt"]["detail"] = "MQTT am Node aktiv · 12 MQTT-Pakete seit Bot-Start"
        html = _mqtt_status_card(link)
        self.assertIn("MQTT am Node aktiv<br>12 MQTT-Pakete seit Start", html)
        self.assertNotIn("Bot-Start", html)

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
        self.assertEqual(set(bbs["sections"]), {"bbs_public", "bbs_dm"})
        self.assertEqual(set(nodedb["sections"]), {"nodedb"})
        self.assertNotIn("<script", nodedb["sections"]["nodedb"])
        self.assertEqual(fallback["view"], "stats")

    def test_page_has_live_sections_and_no_refresh_button_or_stand(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            page = web_dashboard.render_dashboard_page(web_dashboard.collect_dashboard(td))
        self.assertNotIn("dash-refresh-btn", page)
        self.assertNotIn("Aktualisieren", page)
        self.assertNotIn("dash-stand-time", page)
        self.assertIn('data-api="/api/public/dashboard-live"', page)
        for key in (
            "motd", "activity", "cmd_chart", "dm_delivery", "messages", "leaderboard",
            "recent_cmds", "recent_msgs", "bbs_public", "bbs_dm", "nodedb",
        ):
            self.assertIn(f'data-live-section="{key}"', page)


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
