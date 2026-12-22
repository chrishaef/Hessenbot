# Funk last hop + ViaMQTT path flag (Meshtastic MeshPacket.via_mqtt).
# Run: python3 -m unittest modules.test_mqtt_path_detection -q
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules.channel_test_reply import build_test_reply, parse_hop_info
from modules import link_status as ls


class MqttPathDetectionTests(unittest.TestCase):
    def test_link_status_separates_last_hop_and_path(self):
        pkt = {"transport_mechanism": "TRANSPORT_LORA", "viaMqtt": True}
        self.assertFalse(ls.packet_via_mqtt_transport(pkt))
        self.assertTrue(ls.packet_crossed_mqtt(pkt))
        self.assertEqual(ls.rx_via_log_token(pkt), " Via:Funk+MQTT")

    def test_udp_gateway_counts_as_mqtt_last_hop(self):
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "udp"}))
        self.assertEqual(
            ls.rx_via_log_token({"transport_mechanism": "TRANSPORT_UDP"}), " Via:MQTT"
        )

    def test_top_level_via_mqtt_flag(self):
        self.assertTrue(ls.packet_crossed_mqtt({"via_mqtt": True}))
        self.assertFalse(ls.packet_crossed_mqtt({"transport_mechanism": "TRANSPORT_LORA"}))

    def test_parse_and_reply_via_mqtt_on_path(self):
        self.assertEqual(parse_hop_info("3 Hops viaMQTT"), (3, "LoRa+MQTT"))
        self.assertEqual(parse_hop_info("3 Hops MQTT"), (3, "MQTT"))
        out = build_test_reply("Ada", "Kassel", "JO41", "2 Hops viaMQTT", 4.0, -100)
        self.assertIn("📡 Funk & ☁️ MQTT · 2 Hops", out)
        self.assertNotIn("\n☁️ MQTT", out)


if __name__ == "__main__":
    unittest.main()
