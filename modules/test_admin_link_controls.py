# Unit tests for admin LoRa TX / MQTT quick toggles (no radio).
import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import admin_link_controls as alc
from modules import host_power
from modules import link_status as ls


class AdminLinkControlsTests(unittest.TestCase):
    def test_set_lora_tx_enabled_writes_config(self):
        node = MagicMock()
        node.localConfig.lora.tx_enabled = True
        with patch.object(alc, "_first_connected_iface_id", return_value=(1, None)):
            with patch(
                "modules.admin_web_ops._local_node_for_iface",
                return_value=(node, None),
            ):
                ok, msg = alc.set_lora_tx_enabled(False)
        self.assertTrue(ok)
        self.assertFalse(node.localConfig.lora.tx_enabled)
        node.writeConfig.assert_called_once_with("lora")
        self.assertIn("aus", msg)

    def test_set_mqtt_enabled_writes_module_config(self):
        node = MagicMock()
        node.moduleConfig.mqtt.enabled = True
        with patch.object(alc, "_first_connected_iface_id", return_value=(1, None)):
            with patch(
                "modules.admin_web_ops._local_node_for_iface",
                return_value=(node, None),
            ):
                ok, msg = alc.set_mqtt_enabled(False)
        self.assertTrue(ok)
        self.assertFalse(node.moduleConfig.mqtt.enabled)
        node.writeConfig.assert_called_once_with("mqtt")
        self.assertIn("MQTT", msg)

    def test_no_interface_returns_error(self):
        with patch.object(
            alc, "_first_connected_iface_id", return_value=(None, "Kein verbundenes Interface.")
        ):
            ok, msg = alc.set_lora_tx_enabled(True)
        self.assertFalse(ok)
        self.assertIn("Interface", msg)


class HostPowerTests(unittest.TestCase):
    def test_helper_unavailable(self):
        with patch.object(host_power, "helper_available", return_value=False):
            ok, msg = host_power.request_poweroff()
        self.assertFalse(ok)
        self.assertIn("Helper", msg)


class LinkStatusAdminRenderTests(unittest.TestCase):
    def _link(self):
        return {
            "hardware": [
                {
                    "interface": 1,
                    "type": "tcp",
                    "type_label": "TCP",
                    "state": "ok",
                    "text": "Verbunden",
                    "detail": "",
                    "connected": True,
                    "last_rx_ts": None,
                    "last_rx_age_sec": None,
                    "mqtt_enabled": True,
                    "tx_enabled": True,
                }
            ],
            "mqtt": {
                "state": "ok",
                "text": "Verbunden",
                "detail": "",
                "node_enabled": True,
                "last_rx_ts": None,
                "last_rx_age_sec": None,
            },
            "rates": {
                "lora": {
                    "building": False,
                    "in": {"per_hour": 10, "series": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]},
                    "out": {"per_hour": 3, "series": [0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1]},
                },
                "mqtt": {
                    "building": False,
                    "in": {"per_hour": 20, "series": [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]},
                    "out": {"per_hour": 5, "series": [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0]},
                },
            },
        }

    def test_tiles_have_kpi_without_switches(self):
        html = ls.render_link_status_rows(self._link(), can_control=True)
        self.assertNotIn("LoRa TX", html)
        self.assertNotIn('data-link-control="lora_tx"', html)
        self.assertNotIn("admin-link-switch", html)
        self.assertIn("metric-card", html)
        self.assertIn("In ≈", html)
        self.assertIn("Out ≈", html)
        self.assertIn("Pakete/h", html)
        self.assertIn("spark-line--in", html)
        self.assertIn("spark-line--out", html)

    def test_system_bar_has_switches(self):
        controls = {"lora_tx_enabled": True, "mqtt_enabled": False}
        html = ls.render_link_controls_bar(controls, can_control=True)
        self.assertIn("LoRa TX", html)
        self.assertIn("MQTT", html)
        self.assertIn('data-link-control="lora_tx"', html)
        self.assertIn('data-link-control="mqtt"', html)
        self.assertIn("admin-link-controls", html)
        self.assertEqual(html.count("link-control-switch"), 2)


if __name__ == "__main__":
    unittest.main()
