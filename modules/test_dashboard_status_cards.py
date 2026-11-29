# Unit tests for dashboard Funk-Hardware / MQTT KPI cards (no radio, no Flask).
# Run: python -m pytest modules/test_dashboard_status_cards.py -q
import unittest

from modules.web_dashboard import _hardware_status_card, _mqtt_status_card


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


if __name__ == "__main__":
    unittest.main()
