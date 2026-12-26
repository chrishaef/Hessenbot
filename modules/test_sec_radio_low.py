"""L13, L15, L16, L20 und llm: kleinere Härtungen auf der Funk-/MQTT-Seite.

Run: python -m unittest modules.test_sec_radio_low
"""

from __future__ import annotations

import os
import time
import unittest
from unittest.mock import MagicMock, patch

from modules.test_sec_radio_helpers import REPO, load_bot, load_system

sysmod = load_system()
bot = load_bot()
import modules.filemon as fm  # noqa: E402
import modules.llm as llm  # noqa: E402
import modules.locationdata as loc  # noqa: E402
import modules.mqtt_listener as ml  # noqa: E402
import modules.radio as radio  # noqa: E402

NODE = 0x0A0B0C0D


class ReadNewsTests(unittest.TestCase):
    def test_path_like_sources_are_rejected(self):
        with patch.object(fm, "read_file", return_value="GEHEIM") as read_file, patch.object(
            fm, "newsSourcesList", ["mesh"]
        ):
            for source in ("../../x/y", "..\\..\\x", "a/b", "mesh.txt", "x y", "ä", "../config"):
                self.assertIsNone(fm.read_news(source=source), source)
            read_file.assert_not_called()
            self.assertEqual(fm.read_news(source="mesh"), "GEHEIM")
            self.assertEqual(fm.read_news(source="hr-info_2"), "GEHEIM")
            path = read_file.call_args[0][0]
            self.assertTrue(path.endswith("hr-info_2_news.txt"))

    def test_command_with_traversal_returns_no_news(self):
        with patch.object(fm, "read_file", return_value="GEHEIM") as read_file, patch.object(
            bot, "get_name_from_number", return_value="A"
        ):
            reply = bot.handleNews(NODE, 1, "!readnews ../../etc/x", True)
        self.assertEqual(reply, "No news for you!")
        read_file.assert_not_called()


class SysinfoTests(unittest.TestCase):
    def test_script_does_not_fetch_or_announce_updates(self):
        with open(os.path.join(REPO, "script", "sysEnv.sh"), encoding="utf-8") as f:
            code = "\n".join(line for line in f.read().splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("git fetch", code)
        self.assertNotIn("Update Available", code)
        self.assertNotIn("git ", code)

    def test_script_output_is_cached_for_a_minute(self):
        script = MagicMock(return_value="Disk:1G RAM:10.00% CPU:1.00% CPU-T:40.00°C")
        bot._sysenv_cache.update(ts=0.0, data=None)
        try:
            with patch.object(bot, "call_external_script", script, create=True):
                for _ in range(5):
                    self.assertIn("Disk:1G", bot.sysenv_script_output())
                self.assertEqual(script.call_count, 1)
                bot._sysenv_cache["ts"] -= 61
                bot.sysenv_script_output()
                self.assertEqual(script.call_count, 2)
        finally:
            bot._sysenv_cache.update(ts=0.0, data=None)


def _envelope(route=(), *, route_back=(), packet_id=77, padding=0):
    """Unverschlüsselt hochgeladenes Traceroute-Paket (Gateway ohne MQTT-Verschlüsselung)."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2

    rd = mesh_pb2.RouteDiscovery()
    rd.route.extend(route)
    rd.snr_towards.extend([4] * len(route))
    rd.route_back.extend(route_back)
    data = mesh_pb2.Data()
    data.portnum = ml.TRACEROUTE_PORTNUM
    data.payload = rd.SerializeToString()
    packet = mesh_pb2.MeshPacket()
    setattr(packet, "from", 0x11)
    packet.to = 0x99
    packet.id = packet_id
    packet.hop_start = 5
    packet.hop_limit = 5 - min(len(route), 5)
    packet.decoded.CopyFrom(data)
    envelope = mqtt_pb2.ServiceEnvelope()
    envelope.packet.CopyFrom(packet)
    envelope.channel_id = "LongFast" + "x" * padding
    envelope.gateway_id = "!00000022"
    return envelope.SerializeToString()


class MqttListenerTests(unittest.TestCase):
    def listener(self, **cfg):
        base = {"host": "broker.invalid", "port": 1883, "root": "msh/EU_868"}
        base.update(cfg)
        listener = ml.MqttTracerouteListener(base)
        listener._keys = [("LongFast", ml.DEFAULT_PSK)]
        listener._keys_ts = time.monotonic()
        return listener

    def test_route_longer_than_eight_hops_is_rejected(self):
        ok = _envelope(route=list(range(0x30, 0x38)))
        too_long = _envelope(route=list(range(0x30, 0x60)))
        back_too_long = _envelope(route=[0x30], route_back=list(range(0x40, 0x49)))
        self.assertEqual(len(ml.decode_traceroute_envelope(ok, [])["route"]), 8)
        self.assertIsNone(ml.decode_traceroute_envelope(too_long, []))
        self.assertIsNone(ml.decode_traceroute_envelope(back_too_long, []))

    def test_oversized_message_is_rejected(self):
        big = _envelope(route=[0x30], padding=2000)
        self.assertGreater(len(big), ml.MAX_ENVELOPE_BYTES)
        self.assertIsNone(ml.decode_traceroute_envelope(big, []))

    def test_listener_drops_plaintext_envelopes_by_default(self):
        payload = _envelope(route=[0x30])
        with patch.object(ml, "ingest_traceroute_snapshot", return_value=True) as ingest:
            self.assertFalse(self.listener().handle_message("t", payload))
            ingest.assert_not_called()
            self.assertTrue(self.listener(accept_plaintext=True).handle_message("t", payload))
            ingest.assert_called_once()

    def test_switch_is_read_from_settings(self):
        from configparser import ConfigParser

        import modules.settings as st

        cfg = ConfigParser()
        cfg.read_string("[mqttListener]\nenabled = True\n")
        self.assertFalse(st.read_mqtt_listener_settings(cfg)["mqtt_listener_accept_plaintext"])
        cfg.read_string("[mqttListener]\nacceptPlaintext = True\n")
        self.assertTrue(st.read_mqtt_listener_settings(cfg)["mqtt_listener_accept_plaintext"])
        fake = MagicMock(
            mqtt_listener_host="broker.invalid", mqtt_listener_from_node=False, mqtt_listener_tls=False,
            mqtt_listener_port=1883, mqtt_listener_username="", mqtt_listener_password="",
            mqtt_listener_root="msh/EU_868", mqtt_listener_client_id="", mqtt_listener_accept_plaintext=True,
        )
        self.assertTrue(ml.resolve_connection(fake)["accept_plaintext"])


class DigiModeTests(unittest.TestCase):
    def setUp(self):
        radio._digi_broadcast_times.clear()

    def tearDown(self):
        radio._digi_broadcast_times.clear()

    def test_queue_is_bounded_and_messages_fit_one_packet(self):
        queue = []
        for i in range(100):
            radio.queue_digi_message(queue, f"WSJT-X FT8: CQ DL{i}ABC " + "x" * 4000)
        self.assertEqual(len(queue), radio.DIGI_QUEUE_MAX)
        self.assertTrue(all(len(m) <= radio.DIGI_MSG_MAX_CHARS for m in queue))
        chunks = sysmod.messageChunker(queue[0])
        self.assertIsInstance(chunks, str, "eine Meldung = ein Funkpaket")

    def test_broadcasts_are_rate_limited_per_source(self):
        now = 1000.0
        allowed = [radio.digi_broadcast_allowed("wsjtx", now + i) for i in range(20)]
        self.assertEqual(allowed.count(True), radio.DIGI_BROADCAST_MAX)
        self.assertTrue(radio.digi_broadcast_allowed("js8call", now))
        self.assertTrue(radio.digi_broadcast_allowed("wsjtx", now + radio.DIGI_BROADCAST_WINDOW + 1))


class BoundedTablesTests(unittest.TestCase):
    def test_api_throttle_list_is_bounded(self):
        saved = list(sysmod.apiThrottleList)
        sysmod.apiThrottleList[:] = []
        sysmod.clear_rx_context()
        try:
            with patch.object(sysmod, "API_THROTTLE_MAX_ENTRIES", 50), patch.object(
                sysmod, "apiThrottleValue", 1000
            ):
                for nid in range(1, 400):
                    sysmod.api_throttle(nid, 1, apiName="t")
            self.assertLessEqual(len(sysmod.apiThrottleList), 50)
            self.assertEqual(sysmod.apiThrottleList[-1]["node_id"], "399")
        finally:
            sysmod.apiThrottleList[:] = saved

    def test_message_counters_keep_the_top_half(self):
        table = {i: i for i in range(1, 1202)}
        sysmod.bound_count_table(table, max_entries=1000)
        self.assertEqual(len(table), 500)
        self.assertIn(1201, table)
        self.assertNotIn(1, table)
        small = {1: 5, 2: 7}
        self.assertEqual(sysmod.bound_count_table(small), {1: 5, 2: 7})

    def test_geocode_cache_is_bounded(self):
        saved = dict(loc._geocode_cache)
        loc._geocode_cache.clear()
        response = MagicMock()
        response.json.return_value = {"results": []}
        try:
            with patch.object(loc.requests, "get", return_value=response):
                for i in range(loc.GEO_CACHE_MAX_ENTRIES + 200):
                    loc.geocode_place_name(f"Ort{i}", country="")
            self.assertLessEqual(len(loc._geocode_cache), loc.GEO_CACHE_MAX_ENTRIES)
            self.assertIn(f"|ort{loc.GEO_CACHE_MAX_ENTRIES + 199}", loc._geocode_cache)
        finally:
            loc._geocode_cache.clear()
            loc._geocode_cache.update(saved)


class LlmCalculatorTests(unittest.TestCase):
    def test_arithmetic_still_works(self):
        self.assertEqual(llm.llmTool_math_calculator("2 + 2"), "4")
        self.assertEqual(llm.llmTool_math_calculator("(3 - 1) * 2 ** 3 / 4"), "4.0")
        self.assertEqual(llm.llmTool_math_calculator("-7 // 2"), "-4")

    def test_code_is_not_evaluated(self):
        for expr in (
            "().__class__.__base__.__subclasses__()",
            "__import__('os').system('id')",
            "[x for x in (1).__class__.__mro__]",
            "open('config.ini').read()",
            "'a' * 10",
            "9 ** 9 ** 9",
            "1" + "+1" * 300,
        ):
            self.assertTrue(llm.llmTool_math_calculator(expr).startswith("Error in calculation"), expr)

    def test_no_eval_left_in_module(self):
        with open(os.path.join(REPO, "modules", "llm.py"), encoding="utf-8") as f:
            self.assertNotIn("eval(", f.read().replace("_safe_math_eval(", ""))


if __name__ == "__main__":
    unittest.main()
