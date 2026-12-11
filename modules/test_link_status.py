# Unit tests for link_status (no radio, no Flask).
# Run: python -m pytest modules/test_link_status.py -q
import os
import sys
import threading
import types
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import link_status as ls


class _ModuleConfig:
    def __init__(self, enabled, loaded=True):
        self.mqtt = types.SimpleNamespace(enabled=enabled)
        self._loaded = loaded

    def HasField(self, name):
        return self._loaded


class _LocalConfig:
    def __init__(self, tx_enabled=True, loaded=True):
        self.lora = types.SimpleNamespace(tx_enabled=tx_enabled)
        self._loaded = loaded

    def HasField(self, name):
        return self._loaded


def _iface(connected=True, mqtt_enabled=True, name="HESS", tx_enabled=True):
    ev = threading.Event()
    if connected:
        ev.set()
    return types.SimpleNamespace(
        isConnected=ev,
        localNode=types.SimpleNamespace(
            moduleConfig=_ModuleConfig(mqtt_enabled),
            localConfig=_LocalConfig(tx_enabled),
        ),
        getMyNodeInfo=lambda: {"user": {"shortName": name}},
    )


def _sm(iface=None, retry=False):
    return types.SimpleNamespace(
        interface1_enabled=True,
        interface1_type="tcp",
        interface1=iface,
        retry_int1=retry,
        _interface_reconnecting=set(),
    )


class TestLinkStatus(unittest.TestCase):
    def setUp(self):
        ls.reset_for_tests()

    def test_mqtt_transport_detection(self):
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "TRANSPORT_MQTT"}))
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "udp"}))
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "TRANSPORT_UDP"}))
        self.assertFalse(ls.packet_via_mqtt_transport({"transport_mechanism": "TRANSPORT_LORA"}))
        self.assertTrue(ls.packet_via_mqtt_transport({"decoded": {"viaMqtt": True}}))
        # Unknown/internal transport: viaMqtt is the only last-hop hint (aligned with tunneled).
        self.assertTrue(
            ls.packet_via_mqtt_transport(
                {"transport_mechanism": "unknown", "viaMqtt": True}
            )
        )
        self.assertTrue(
            ls.packet_via_mqtt_transport(
                {"transport_mechanism": "0", "decoded": {"via_mqtt": True}}
            )
        )
        # Last hop Funk — viaMqtt means path crossed MQTT, not last-hop transport.
        self.assertFalse(
            ls.packet_via_mqtt_transport(
                {"transport_mechanism": "TRANSPORT_LORA", "viaMqtt": True}
            )
        )
        self.assertTrue(
            ls.packet_crossed_mqtt(
                {"transport_mechanism": "TRANSPORT_LORA", "viaMqtt": True}
            )
        )
        self.assertFalse(ls.packet_via_mqtt_transport("nope"))

    def test_rx_via_log_token(self):
        self.assertEqual(ls.packet_rx_via({"transport_mechanism": "TRANSPORT_MQTT"}), "mqtt")
        self.assertEqual(ls.packet_rx_via({"transport_mechanism": "TRANSPORT_LORA"}), "radio")
        self.assertEqual(ls.rx_via_log_token({"transport_mechanism": "TRANSPORT_MQTT"}), " Via:MQTT")
        self.assertEqual(ls.rx_via_log_token({"transport_mechanism": "TRANSPORT_LORA"}), " Via:Funk")
        self.assertEqual(
            ls.rx_via_log_token(
                {"transport_mechanism": "TRANSPORT_LORA", "viaMqtt": True}
            ),
            " Via:Funk+MQTT",
        )

    def test_hardware_down_when_interface_missing(self):
        d = ls.collect_link_status(_sm(None, retry=True), now=1000.0)
        hw = d["hardware"][0]
        self.assertEqual(hw["state"], "down")
        self.assertIn("Reconnect", hw["detail"])
        self.assertEqual(d["mqtt"]["state"], "unknown")

    def test_hardware_warn_when_not_connected_event(self):
        d = ls.collect_link_status(_sm(_iface(connected=False)), now=1000.0)
        self.assertEqual(d["hardware"][0]["state"], "warn")

    def test_hardware_ok_and_mqtt_flow(self):
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=990.0)
        d = ls.collect_link_status(_sm(_iface()), now=1000.0)
        self.assertEqual(d["hardware"][0]["state"], "ok")
        self.assertEqual(d["hardware"][0]["last_rx_age_sec"], 10.0)
        self.assertEqual(d["mqtt"]["state"], "ok")
        self.assertEqual(d["mqtt"]["packet_count"], 1)

    def test_mqtt_stale_is_warn(self):
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=100.0)
        d = ls.collect_link_status(_sm(_iface()), now=100.0 + ls.MQTT_FLOW_WINDOW_SEC + 5)
        self.assertEqual(d["mqtt"]["state"], "warn")

    def _mqtt_panel_html(self, html: str) -> str:
        marker = 'data-kpi="mqtt"'
        start = html.find(marker)
        self.assertGreaterEqual(start, 0, "MQTT KPI tile missing")
        return html[start:]

    def test_mqtt_never_seen_is_warn_and_disabled_is_hf_only(self):
        d = ls.collect_link_status(_sm(_iface(mqtt_enabled=True)), now=1000.0)
        self.assertEqual(d["mqtt"]["state"], "warn")
        d = ls.collect_link_status(_sm(_iface(mqtt_enabled=False)), now=1000.0)
        self.assertEqual(d["mqtt"]["state"], "unknown")
        self.assertEqual(d["mqtt"]["node_enabled"], False)
        self.assertEqual(d["mqtt"]["text"], "Deaktiviert")
        self.assertEqual(d["mqtt"]["detail"], "")
        self.assertIsNone(d["mqtt"]["last_rx_ts"])
        self.assertEqual(d["hardware"][0]["text"], "Verbunden HF-Only")
        mqtt_html = self._mqtt_panel_html(d["html"])
        self.assertNotIn("Letztes Paket", mqtt_html)
        self.assertIn("Deaktiviert", mqtt_html)
        self.assertNotIn("Am Node nicht aktiviert", mqtt_html)
        self.assertIn("Verbunden HF-Only", d["html"])

    def test_mqtt_disabled_ignores_recent_mqtt_flow(self):
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=990.0)
        d = ls.collect_link_status(_sm(_iface(mqtt_enabled=False)), now=1000.0)
        self.assertEqual(d["mqtt"]["state"], "unknown")
        self.assertEqual(d["mqtt"]["node_enabled"], False)
        self.assertEqual(d["mqtt"]["text"], "Deaktiviert")
        self.assertIsNone(d["mqtt"]["last_rx_ts"])
        self.assertNotIn("Daten fließen", d["mqtt"]["text"])
        self.assertEqual(d["hardware"][0]["text"], "Verbunden HF-Only")
        mqtt_html = self._mqtt_panel_html(d["html"])
        self.assertNotIn("Letztes Paket", mqtt_html)
        self.assertNotIn("Daten fließen", mqtt_html)

    def test_lora_packets_do_not_count_as_mqtt(self):
        ls.record_rx({"transport_mechanism": "TRANSPORT_LORA"}, 1, now=990.0)
        d = ls.collect_link_status(_sm(_iface()), now=1000.0)
        self.assertEqual(d["hardware"][0]["last_rx_age_sec"], 10.0)
        self.assertEqual(d["mqtt"]["state"], "warn")

    def test_html_escaped_and_no_secrets(self):
        d = ls.collect_link_status(_sm(_iface(name="<b>")), now=1000.0)
        self.assertNotIn("<b>", d["html"])
        # KPI tiles no longer echo the short name; still no raw markup leakage.
        self.assertIn("metric-card", d["html"])

    def test_format_age(self):
        self.assertEqual(ls.format_age(5), "vor 5 s")
        self.assertEqual(ls.format_age(125), "vor 2 min")
        self.assertEqual(ls.format_age(None), "—")


class TestPacketRates(unittest.TestCase):
    T0 = 1_000_000 * 300.0

    def setUp(self):
        ls.reset_for_tests()
        ls._started_ts = self.T0 - 7200.0

    def test_buckets_split_lora_and_mqtt_in(self):
        lora = {"transport_mechanism": "TRANSPORT_LORA"}
        mqtt = {"transport_mechanism": "TRANSPORT_MQTT"}
        ls.record_rx(lora, 1, now=self.T0 - 300 + 5)
        for _ in range(3):
            ls.record_rx(lora, 1, now=self.T0 + 10)
        ls.record_rx(mqtt, 1, now=self.T0 + 20)
        r = ls.packet_rate_series(self.T0 + 30)
        self.assertEqual(r["lora"]["in"]["series"][-2:], [1, 3])
        self.assertEqual(r["mqtt"]["in"]["series"][-2:], [0, 1])
        self.assertEqual(len(r["lora"]["in"]["series"]), ls.RATE_BUCKET_COUNT)
        self.assertEqual(r["lora"]["in"]["per_hour"], 4)
        self.assertEqual(r["lora"]["out"]["per_hour"], 0)
        self.assertFalse(r["lora"]["partial"])
        self.assertFalse(r["lora"]["building"])
        self.assertEqual(r["lora"]["in"]["total_since_start"], 4)
        self.assertEqual(r["mqtt"]["in"]["total_since_start"], 1)

    def test_tx_buckets_split_lora_and_mqtt_out(self):
        ls.record_tx("lora", now=self.T0 - 300 + 5)
        for _ in range(2):
            ls.record_tx("lora", now=self.T0 + 10)
        ls.record_tx("mqtt", now=self.T0 + 20)
        r = ls.packet_rate_series(self.T0 + 30)
        self.assertEqual(r["lora"]["out"]["series"][-2:], [1, 2])
        self.assertEqual(r["mqtt"]["out"]["series"][-2:], [0, 1])
        self.assertEqual(r["lora"]["out"]["per_hour"], 3)
        self.assertEqual(r["mqtt"]["out"]["per_hour"], 1)
        self.assertEqual(r["lora"]["out"]["total_since_start"], 3)
        self.assertEqual(r["mqtt"]["out"]["total_since_start"], 1)
        self.assertEqual(r["lora"]["in"]["per_hour"], 0)

    def test_record_outbound_only_mqtt_when_node_mqtt_on(self):
        import modules.system as sm

        prev = getattr(sm, "interface1", None)
        sm.interface1 = _iface(mqtt_enabled=True)
        try:
            ls.record_outbound(1, now=self.T0)
            r = ls.packet_rate_series(self.T0 + 1)
            # LoRa Out is LocalStats-driven, not bot send hooks.
            self.assertEqual(r["lora"]["out"]["per_hour"], 0)
            self.assertEqual(r["mqtt"]["out"]["per_hour"], 1)
        finally:
            if prev is None:
                delattr(sm, "interface1")
            else:
                sm.interface1 = prev

        ls.reset_for_tests()
        ls._started_ts = self.T0 - 7200.0
        sm.interface1 = _iface(mqtt_enabled=False)
        try:
            ls.record_outbound(1, now=self.T0)
            r = ls.packet_rate_series(self.T0 + 1)
            self.assertEqual(r["lora"]["out"]["per_hour"], 0)
            self.assertEqual(r["mqtt"]["out"]["per_hour"], 0)
        finally:
            if prev is None and hasattr(sm, "interface1"):
                delattr(sm, "interface1")
            else:
                sm.interface1 = prev

    def test_localstats_tx_delta_counts_lora_out(self):
        self.assertEqual(ls.observe_lora_tx_total(1, 100, now=self.T0), 0)  # baseline
        self.assertEqual(ls.observe_lora_tx_total(1, 105, now=self.T0 + 10), 5)
        r = ls.packet_rate_series(self.T0 + 30)
        self.assertEqual(r["lora"]["out"]["per_hour"], 5)
        self.assertEqual(r["lora"]["out"]["total_since_start"], 5)
        # reboot / counter drop → new baseline
        self.assertEqual(ls.observe_lora_tx_total(1, 3, now=self.T0 + 40), 0)
        self.assertEqual(ls.observe_lora_tx_total(1, 4, now=self.T0 + 50), 1)
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 60)["lora"]["out"]["total_since_start"], 6
        )

    def test_observe_local_stats_camel_and_snake(self):
        self.assertEqual(
            ls.observe_local_stats(1, {"numPacketsTx": 10}, now=self.T0), 0
        )
        self.assertEqual(
            ls.observe_local_stats(1, {"num_packets_tx": 12}, now=self.T0 + 1), 2
        )
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 2)["lora"]["out"]["per_hour"], 2
        )

    def test_sample_lora_tx_from_system_uses_local_telemetry(self):
        import modules.system as sm

        sm.interface1_enabled = True
        sm.interface1 = _iface()
        sm.myNodeNum1 = 0xABCDE
        sm.localTelemetryData = {1: {"numPacketsTx": 50}}
        try:
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0), 0)
            sm.localTelemetryData[1]["numPacketsTx"] = 57
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 1), 7)
        finally:
            sm.interface1_enabled = False
            sm.interface1 = None
            sm.localTelemetryData = {}

    def test_sample_skips_placeholder_zero_until_real_stats(self):
        """initialize_telemetryData seeds numPacketsTx:0 — must not become baseline."""
        import modules.system as sm

        sm.interface1_enabled = True
        sm.interface1 = _iface()
        sm.myNodeNum1 = 0xABCDE
        sm.localTelemetryData = {
            1: {
                "numPacketsTx": 0,
                "numPacketsRx": 0,
                "numOnlineNodes": 0,
                "numPacketsTxErr": 0,
                "numPacketsRxErr": 0,
                "numTotalNodes": 0,
            }
        }
        try:
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0), 0)
            self.assertNotIn(1, ls._last_lora_tx_total)
            sm.localTelemetryData[1]["numPacketsTx"] = 9681
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 20), 0)
            self.assertEqual(
                ls.packet_rate_series(self.T0 + 20)["lora"]["out"]["per_hour"], 0
            )
            sm.localTelemetryData[1]["numPacketsTx"] = 9684
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 40), 3)
        finally:
            sm.interface1_enabled = False
            sm.interface1 = None
            sm.localTelemetryData = {}

    def test_lora_out_chris_116k_placeholder_lifetime_spike(self):
        """Reproduce live Admin CP: LoRa Out ≈ 116.169 Pakete/h (steep sparkline edge).

        Path: watchdog/dashboard samples placeholder numPacketsTx=0 → baseline 0;
        first real LocalStats lifetime counter (~9681 since radio boot) counted as
        delta; old rate math ``delta/observed*3600`` with observed≈300s → ≈116 172.
        """
        ls._started_ts = self.T0 - 300.0
        self.assertEqual(ls.observe_lora_tx_total(1, 0, now=self.T0 - 280), 0)
        lifetime = 9681
        self.assertEqual(ls.observe_lora_tx_total(1, lifetime, now=self.T0), 0)
        r = ls.packet_rate_series(self.T0)["lora"]
        self.assertEqual(r["out"]["per_hour"], 0)
        self.assertEqual(r["out"]["series"][-1], 0)
        old_extrapolated = int(round(lifetime / 300.0 * 3600))
        self.assertEqual(old_extrapolated, 116172)
        self.assertNotEqual(r["out"]["per_hour"], old_extrapolated)
        # Genuine TX after adopting the lifetime baseline still counts.
        self.assertEqual(
            ls.observe_lora_tx_total(1, lifetime + 3, now=self.T0 + 30), 3
        )
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 30)["lora"]["out"]["per_hour"], 3
        )

    def test_old_and_future_buckets_are_pruned(self):
        lora = {}
        ls.record_rx(lora, 1, now=self.T0 - 4000)
        ls.record_rx(lora, 1, now=self.T0 + 5000)
        ls.record_rx(lora, 1, now=self.T0)
        r = ls.packet_rate_series(self.T0 + 1)
        self.assertEqual(sum(r["lora"]["in"]["series"]), 1)

    def test_window_slides_and_zero_traffic(self):
        ls.record_rx({}, 1, now=self.T0)
        r = ls.packet_rate_series(self.T0 + ls.RATE_WINDOW_SEC + 1)
        self.assertEqual(r["lora"]["in"]["series"], [0] * ls.RATE_BUCKET_COUNT)
        self.assertEqual(r["lora"]["in"]["per_hour"], 0)
        self.assertEqual(r["lora"]["out"]["series"], [0] * ls.RATE_BUCKET_COUNT)

    def test_partial_window_no_extrapolation_and_building(self):
        ls._started_ts = self.T0 - 600.0
        for i in range(5):
            ls.record_rx({}, 1, now=self.T0 - 500 + i)
        r = ls.packet_rate_series(self.T0)["lora"]
        self.assertTrue(r["partial"])
        self.assertFalse(r["building"])
        # Window sum only — never scale short uptime to a fake hourly rate.
        self.assertEqual(r["in"]["per_hour"], 5)
        ls._started_ts = self.T0 - 60.0
        self.assertTrue(ls.packet_rate_series(self.T0)["lora"]["building"])

    def test_burst_does_not_invent_huge_hourly_rate(self):
        """Short rush after bot start must not extrapolate to ~20k Pakete/h."""
        ls._started_ts = self.T0 - 300.0  # just past building threshold
        burst = 1667
        for i in range(burst):
            ls.record_rx({"transport_mechanism": "TRANSPORT_LORA"}, 1, now=self.T0 + i * 0.001)
        r = ls.packet_rate_series(self.T0 + 1)["lora"]
        self.assertFalse(r["building"])
        self.assertTrue(r["partial"])
        self.assertEqual(r["in"]["per_hour"], burst)
        # Old bug: count/observed*3600 ≈ 20_004 for observed≈300s.
        self.assertLess(r["in"]["per_hour"], 5000)

    def test_empty_window_after_slide(self):
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=self.T0)
        later = self.T0 + ls.RATE_WINDOW_SEC + ls.RATE_BUCKET_SEC
        r = ls.packet_rate_series(later)
        self.assertEqual(r["mqtt"]["in"]["per_hour"], 0)
        self.assertEqual(r["mqtt"]["in"]["series"], [0] * ls.RATE_BUCKET_COUNT)
        self.assertEqual(r["mqtt"]["in"]["total_since_start"], 1)

    def test_reset_clears_rates_like_restart(self):
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=self.T0)
        ls.record_tx("mqtt", now=self.T0)
        ls.observe_lora_tx_total(1, 10, now=self.T0)
        ls.observe_lora_tx_total(1, 15, now=self.T0 + 1)
        ls.reset_for_tests()
        ls._started_ts = self.T0 - 7200.0
        r = ls.packet_rate_series(self.T0)
        self.assertEqual(r["mqtt"]["in"]["per_hour"], 0)
        self.assertEqual(r["mqtt"]["out"]["per_hour"], 0)
        self.assertEqual(r["lora"]["out"]["per_hour"], 0)
        self.assertEqual(r["mqtt"]["in"]["total_since_start"], 0)
        self.assertEqual(r["lora"]["out"]["total_since_start"], 0)

    def test_udp_and_unknown_count_as_mqtt_in(self):
        ls.record_rx({"transport_mechanism": "udp"}, 1, now=self.T0)
        ls.record_rx(
            {"transport_mechanism": "unknown", "viaMqtt": True}, 1, now=self.T0 + 1
        )
        ls.record_rx(
            {"transport_mechanism": "TRANSPORT_LORA", "viaMqtt": True}, 1, now=self.T0 + 2
        )
        r = ls.packet_rate_series(self.T0 + 3)
        self.assertEqual(r["mqtt"]["in"]["per_hour"], 2)
        self.assertEqual(r["lora"]["in"]["per_hour"], 1)
        self.assertEqual(r["mqtt"]["in"]["total_since_start"], 2)

    def test_collect_link_status_exposes_rates(self):
        ls.record_rx({}, 1, now=self.T0)
        ls.record_tx("lora", now=self.T0)
        d = ls.collect_link_status(_sm(_iface()), now=self.T0 + 1)
        self.assertEqual(d["rates"]["lora"]["in"]["per_hour"], 1)
        self.assertEqual(d["rates"]["lora"]["out"]["per_hour"], 1)
        self.assertIn("mqtt", d["rates"])
        self.assertIn("out", d["rates"]["mqtt"])


if __name__ == "__main__":
    unittest.main()
