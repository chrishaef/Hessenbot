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


def _stats(tx=None, rx=None, uptime=None):
    d = {}
    if tx is not None:
        d["numPacketsTx"] = tx
    if rx is not None:
        d["numPacketsRx"] = rx
    if uptime is not None:
        d["uptimeSeconds"] = uptime
    return d


class TestLinkStatus(unittest.TestCase):
    def setUp(self):
        ls.reset_for_tests()

    def test_mqtt_transport_detection(self):
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "TRANSPORT_MQTT"}))
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "udp"}))
        self.assertTrue(ls.packet_via_mqtt_transport({"transport_mechanism": "TRANSPORT_UDP"}))
        self.assertFalse(ls.packet_via_mqtt_transport({"transport_mechanism": "TRANSPORT_LORA"}))
        self.assertTrue(ls.packet_via_mqtt_transport({"decoded": {"viaMqtt": True}}))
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

    def test_lora_from_localstats_rx_tx_not_record_rx(self):
        """LoRa rates use LocalStats; record_rx LoRa packets do not inflate LoRa In."""
        ls.observe_local_stats(1, _stats(tx=100, rx=200, uptime=60), now=self.T0)
        ls.observe_local_stats(1, _stats(tx=103, rx=210, uptime=90), now=self.T0 + 30)
        for _ in range(5):
            ls.record_rx({"transport_mechanism": "TRANSPORT_LORA"}, 1, now=self.T0 + 40)
        r = ls.packet_rate_series(self.T0 + 50)
        self.assertFalse(r["lora"]["building"])
        self.assertEqual(r["lora"]["in"]["per_hour"], 10)
        self.assertEqual(r["lora"]["out"]["per_hour"], 3)
        self.assertEqual(r["lora"]["in"]["total_since_start"], 10)
        self.assertEqual(r["lora"]["out"]["total_since_start"], 3)

    def test_mqtt_in_all_portnums_before_dedup_semantics(self):
        """MQTT In counts every last-hop MQTT/UDP packet regardless of portnum/decode."""
        packets = [
            {"transport_mechanism": "TRANSPORT_MQTT", "decoded": {"portnum": "TEXT_MESSAGE_APP"}},
            {"transport_mechanism": "TRANSPORT_MQTT", "decoded": {"portnum": "TELEMETRY_APP"}},
            {"transport_mechanism": "TRANSPORT_MQTT", "decoded": {"portnum": "POSITION_APP"}},
            {"transport_mechanism": "TRANSPORT_MQTT", "decoded": {"portnum": "NODEINFO_APP"}},
            {"transport_mechanism": "TRANSPORT_MQTT", "decoded": {"portnum": "ROUTING_APP"}},
            {"transport_mechanism": "udp", "decoded": {"portnum": "MAP_REPORT_APP"}},
            # Encrypted / undecoded — still a raw mesh delivery from meshtasticd.
            {"transport_mechanism": "TRANSPORT_MQTT", "encrypted": "xxxx"},
            {"transport_mechanism": "TRANSPORT_MQTT"},
        ]
        for i, pkt in enumerate(packets):
            ls.record_rx(pkt, 1, now=self.T0 + i)
        r = ls.packet_rate_series(self.T0 + 20)
        self.assertEqual(r["mqtt"]["in"]["per_hour"], len(packets))
        self.assertEqual(r["mqtt"]["in"]["total_since_start"], len(packets))
        self.assertGreater(r["mqtt"]["in"]["per_hour"], 0)

    def test_normal_traffic_rates_not_zero(self):
        """Regression: after #110 Out/In must not stay stuck at 0 with real traffic."""
        ls.observe_local_stats(1, _stats(tx=50, rx=80, uptime=100), now=self.T0)
        # Watchdog re-samples same counters (must not poison later deltas).
        for i in range(5):
            ls.observe_local_stats(1, _stats(tx=50, rx=80, uptime=100 + i), now=self.T0 + 20 * (i + 1))
        ls.observe_local_stats(1, _stats(tx=58, rx=95, uptime=220), now=self.T0 + 200)
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=self.T0 + 201)
        ls.record_rx({"transport_mechanism": "udp"}, 1, now=self.T0 + 202)
        ls.record_tx("mqtt", now=self.T0 + 203)
        r = ls.packet_rate_series(self.T0 + 210)
        self.assertFalse(r["lora"]["building"])
        self.assertEqual(r["lora"]["out"]["per_hour"], 8)
        self.assertEqual(r["lora"]["in"]["per_hour"], 15)
        self.assertGreater(r["mqtt"]["in"]["per_hour"], 0)
        self.assertGreater(r["mqtt"]["out"]["per_hour"], 0)

    def test_tx_buckets_mqtt_out_and_localstats_lora_out(self):
        ls.observe_local_stats(1, _stats(tx=10, rx=0, uptime=1), now=self.T0 - 300 + 5)
        ls.observe_local_stats(1, _stats(tx=13, rx=0, uptime=30), now=self.T0 + 10)
        ls.record_tx("mqtt", now=self.T0 + 20)
        r = ls.packet_rate_series(self.T0 + 30)
        self.assertEqual(r["lora"]["out"]["per_hour"], 3)
        self.assertEqual(r["mqtt"]["out"]["per_hour"], 1)

    def test_record_outbound_only_mqtt_when_node_mqtt_on(self):
        import modules.system as sm

        prev = getattr(sm, "interface1", None)
        sm.interface1 = _iface(mqtt_enabled=True)
        try:
            ls.record_outbound(1, now=self.T0)
            r = ls.packet_rate_series(self.T0 + 1)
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

    def test_localstats_reboot_and_uptime_drop_rebaseline(self):
        self.assertEqual(ls.observe_local_stats(1, _stats(tx=100, rx=50, uptime=1000), now=self.T0), 0)
        self.assertEqual(ls.observe_local_stats(1, _stats(tx=105, rx=55, uptime=1010), now=self.T0 + 10), 5)
        # Counter drop → reboot baseline
        self.assertEqual(ls.observe_local_stats(1, _stats(tx=3, rx=1, uptime=5), now=self.T0 + 20), 0)
        self.assertEqual(ls.observe_local_stats(1, _stats(tx=4, rx=3, uptime=15), now=self.T0 + 30), 1)
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 40)["lora"]["out"]["total_since_start"], 6
        )
        # Uptime drop with rising counters still rebaselines
        self.assertEqual(
            ls.observe_local_stats(1, _stats(tx=10, rx=8, uptime=2), now=self.T0 + 50), 0
        )
        self.assertEqual(
            ls.observe_local_stats(1, _stats(tx=12, rx=9, uptime=12), now=self.T0 + 60), 2
        )

    def test_observe_local_stats_camel_and_snake(self):
        self.assertEqual(
            ls.observe_local_stats(1, {"numPacketsTx": 10, "uptimeSeconds": 1}, now=self.T0),
            0,
        )
        self.assertEqual(
            ls.observe_local_stats(1, {"num_packets_tx": 12, "uptime_seconds": 2}, now=self.T0 + 1),
            2,
        )
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 2)["lora"]["out"]["per_hour"], 2
        )

    def test_first_sample_building_then_ready(self):
        ls._started_ts = self.T0 - 600.0
        ls.observe_local_stats(1, _stats(tx=1, rx=1, uptime=1), now=self.T0)
        self.assertTrue(ls.packet_rate_series(self.T0)["lora"]["building"])
        ls.observe_local_stats(1, _stats(tx=2, rx=3, uptime=30), now=self.T0 + 30)
        r = ls.packet_rate_series(self.T0 + 30)["lora"]
        self.assertFalse(r["building"])
        self.assertEqual(r["out"]["per_hour"], 1)
        self.assertEqual(r["in"]["per_hour"], 2)

    def test_identical_cache_repoll_keeps_building(self):
        """#111: watchdog/dashboard must not finish building on the same cached LocalStats."""
        ls._started_ts = self.T0 - 600.0
        stats = _stats(tx=9681, rx=12000, uptime=86400)
        self.assertEqual(ls.observe_local_stats(1, stats, now=self.T0), 0)
        for i in range(1, 12):
            self.assertEqual(
                ls.observe_local_stats(1, stats, now=self.T0 + 20 * i), 0
            )
            self.assertTrue(
                ls.packet_rate_series(self.T0 + 20 * i)["lora"]["building"],
                msg=f"building flipped after identical re-poll #{i}",
            )
        self.assertEqual(ls._lora_stats_samples.get(1), 1)
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 240)["lora"]["out"]["per_hour"], 0
        )

    def test_message_to_dict_localstats_sequence_nonzero(self):
        """Realistic camelCase LocalStats (MessageToDict) with traffic must yield non-zero rates."""
        # Shape from python-meshtastic 2.7.11 MessageToDict(Telemetry with local_stats).
        s1 = {
            "uptimeSeconds": 86400,
            "channelUtilization": 12.5,
            "airUtilTx": 3.2,
            "numPacketsTx": 9681,
            "numPacketsRx": 12000,
            "numPacketsRxBad": 3,
            "numOnlineNodes": 40,
            "numTotalNodes": 100,
            "numRxDupe": 5,
            "numTxRelay": 20,
            "numTxRelayCanceled": 1,
        }
        s2 = dict(s1)
        s2["numPacketsTx"] = 9700
        s2["numPacketsRx"] = 12150
        s2["uptimeSeconds"] = 86460
        ls._started_ts = self.T0 - 600.0
        self.assertEqual(ls.observe_local_stats(1, s1, now=self.T0), 0)
        # Identical re-poll (watchdog) must not unlock building
        self.assertEqual(ls.observe_local_stats(1, s1, now=self.T0 + 20), 0)
        self.assertTrue(ls.packet_rate_series(self.T0 + 20)["lora"]["building"])
        counted = ls.observe_local_stats(1, s2, now=self.T0 + 60)
        self.assertEqual(counted, 19)
        r = ls.packet_rate_series(self.T0 + 60)["lora"]
        self.assertFalse(r["building"])
        self.assertEqual(r["out"]["per_hour"], 19)
        self.assertEqual(r["in"]["per_hour"], 150)
        # Fail closed: normal mesh delta must never report ready-with-zero.
        self.assertGreater(r["out"]["per_hour"] + r["in"]["per_hour"], 0)

    def test_sample_from_nodes_by_num_local_stats(self):
        import modules.system as sm

        mid = 0xABCD1234
        sm.interface1_enabled = True
        sm.myNodeNum1 = mid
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
        sm.interface1 = types.SimpleNamespace(
            nodes={},
            nodesByNum={
                mid: {
                    "num": mid,
                    "localStats": {
                        "numPacketsTx": 100,
                        "numPacketsRx": 200,
                        "uptimeSeconds": 50,
                    },
                }
            },
        )
        try:
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0), 0)
            sm.interface1.nodesByNum[mid]["localStats"]["numPacketsTx"] = 107
            sm.interface1.nodesByNum[mid]["localStats"]["numPacketsRx"] = 210
            sm.interface1.nodesByNum[mid]["localStats"]["uptimeSeconds"] = 70
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 20), 7)
            r = ls.packet_rate_series(self.T0 + 20)["lora"]
            self.assertEqual(r["in"]["per_hour"], 10)
            self.assertEqual(r["out"]["per_hour"], 7)
        finally:
            sm.interface1_enabled = False
            sm.interface1 = None
            sm.localTelemetryData = {}

    def test_request_local_stats_poll_sends_to_self_no_wait(self):
        """Poll uses sendData(wantResponse, hopLimit=0, dest=self) — no waitForTelemetry."""
        import modules.system as sm

        mid = 0xABCD1234
        sent = []

        def sendData(*args, **kwargs):
            sent.append(kwargs)
            return types.SimpleNamespace(id=1)

        ev = threading.Event()
        ev.set()
        sm.interface1_enabled = True
        sm.myNodeNum1 = mid
        sm.interface1 = types.SimpleNamespace(isConnected=ev, sendData=sendData)
        try:
            n = ls.request_local_stats_poll(sm, now=self.T0, poll_sec=60)
            self.assertEqual(n, 1)
            self.assertEqual(len(sent), 1)
            kw = sent[0]
            self.assertEqual(kw["destinationId"], mid)
            self.assertTrue(kw["wantResponse"])
            self.assertEqual(kw["hopLimit"], 0)
            self.assertFalse(kw.get("wantAck", True))
            # Second call within interval: no re-send
            self.assertEqual(
                ls.request_local_stats_poll(sm, now=self.T0 + 30, poll_sec=60), 0
            )
            self.assertEqual(len(sent), 1)
            self.assertEqual(
                ls.request_local_stats_poll(sm, now=self.T0 + 61, poll_sec=60), 1
            )
            self.assertEqual(len(sent), 2)
            # Disabled
            self.assertEqual(
                ls.request_local_stats_poll(sm, now=self.T0 + 200, poll_sec=0), 0
            )
        finally:
            sm.interface1_enabled = False
            sm.interface1 = None

    def test_request_local_stats_fail_keeps_last_rates(self):
        """Send failure / missing reply must not zero existing LoRa rates."""
        import modules.system as sm
        import logging

        ls.observe_local_stats(1, _stats(tx=10, rx=20, uptime=100), now=self.T0)
        ls.observe_local_stats(1, _stats(tx=15, rx=30, uptime=160), now=self.T0 + 60)
        before = ls.packet_rate_series(self.T0 + 60)["lora"]
        self.assertEqual(before["out"]["per_hour"], 5)
        self.assertEqual(before["in"]["per_hour"], 10)

        mid = 0xABCD1234
        ev = threading.Event()
        ev.set()

        def boom(*_a, **_k):
            raise RuntimeError("link down")

        sm.interface1_enabled = True
        sm.myNodeNum1 = mid
        sm.interface1 = types.SimpleNamespace(isConnected=ev, sendData=boom)
        # Allow fail log (throttle state cleared by reset_for_tests in setUp)
        with self.assertLogs("modules.link_status", level="WARNING") as cm:
            n = ls.request_local_stats_poll(sm, now=self.T0 + 120, poll_sec=60)
        self.assertEqual(n, 0)
        self.assertTrue(any("fehlgeschlagen" in x for x in cm.output))
        after = ls.packet_rate_series(self.T0 + 120)["lora"]
        self.assertEqual(after["out"]["per_hour"], 5)
        self.assertEqual(after["in"]["per_hour"], 10)
        # Second fail within throttle: no new warning spam, still keep rates
        logging.getLogger("modules.link_status").setLevel(logging.WARNING)
        n2 = ls.request_local_stats_poll(sm, now=self.T0 + 200, poll_sec=60)
        self.assertEqual(n2, 0)
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 200)["lora"]["out"]["per_hour"], 5
        )
        # Missing reply timeout: pending without observe → throttled warn, rates intact
        sm.interface1 = types.SimpleNamespace(
            isConnected=ev, sendData=lambda *a, **k: types.SimpleNamespace(id=9)
        )
        ls.request_local_stats_poll(sm, now=self.T0 + 900, poll_sec=60)
        self.assertIn(1, ls._pending_local_stats_request)
        ls.request_local_stats_poll(
            sm, now=self.T0 + 900 + ls.LOCAL_STATS_REPLY_TIMEOUT_SEC + 1, poll_sec=60
        )
        self.assertNotIn(1, ls._pending_local_stats_request)
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 1000)["lora"]["out"]["per_hour"], 5
        )
        sm.interface1_enabled = False
        sm.interface1 = None

    def test_sample_lora_tx_from_system_uses_local_telemetry(self):
        import modules.system as sm

        sm.interface1_enabled = True
        sm.interface1 = _iface()
        sm.myNodeNum1 = 0xABCDE
        sm.localTelemetryData = {1: {"numPacketsTx": 50, "numPacketsRx": 10, "uptimeSeconds": 9}}
        try:
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0), 0)
            sm.localTelemetryData[1]["numPacketsTx"] = 57
            sm.localTelemetryData[1]["numPacketsRx"] = 14
            sm.localTelemetryData[1]["uptimeSeconds"] = 29
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 20), 7)
            r = ls.packet_rate_series(self.T0 + 20)
            self.assertEqual(r["lora"]["in"]["per_hour"], 4)
        finally:
            sm.interface1_enabled = False
            sm.interface1 = None
            sm.localTelemetryData = {}

    def test_sample_skips_placeholder_zero_until_real_stats(self):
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
            sm.localTelemetryData[1]["numPacketsRx"] = 12000
            sm.localTelemetryData[1]["uptimeSeconds"] = 86400
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 20), 0)
            self.assertEqual(
                ls.packet_rate_series(self.T0 + 20)["lora"]["out"]["per_hour"], 0
            )
            sm.localTelemetryData[1]["numPacketsTx"] = 9684
            sm.localTelemetryData[1]["uptimeSeconds"] = 86420
            self.assertEqual(ls.sample_lora_tx_from_system(sm, now=self.T0 + 40), 3)
        finally:
            sm.interface1_enabled = False
            sm.interface1 = None
            sm.localTelemetryData = {}

    def test_lora_out_chris_116k_placeholder_lifetime_spike(self):
        """Placeholder 0 must not baseline; lifetime total must not become a counted burst."""
        ls._started_ts = self.T0 - 300.0
        # Bare zero without uptime = placeholder → ignored
        self.assertEqual(ls.observe_lora_tx_total(1, 0, now=self.T0 - 280), 0)
        self.assertNotIn(1, ls._last_lora_tx_total)
        lifetime = 9681
        self.assertEqual(
            ls.observe_local_stats(
                1, _stats(tx=lifetime, rx=5000, uptime=86400), now=self.T0
            ),
            0,
        )
        r = ls.packet_rate_series(self.T0)["lora"]
        self.assertEqual(r["out"]["per_hour"], 0)
        old_extrapolated = int(round(lifetime / 300.0 * 3600))
        self.assertEqual(old_extrapolated, 116172)
        self.assertNotEqual(r["out"]["per_hour"], old_extrapolated)
        self.assertEqual(
            ls.observe_local_stats(
                1, _stats(tx=lifetime + 3, rx=5001, uptime=86430), now=self.T0 + 30
            ),
            3,
        )
        self.assertEqual(
            ls.packet_rate_series(self.T0 + 30)["lora"]["out"]["per_hour"], 3
        )

    def test_watchdog_same_sample_does_not_reject_later_delta(self):
        """#110 regression: polling identical LocalStats must not zero later real deltas."""
        ls.observe_local_stats(1, _stats(tx=100, rx=200, uptime=50), now=self.T0)
        for i in range(10):
            ls.observe_local_stats(
                1, _stats(tx=100, rx=200, uptime=50 + i), now=self.T0 + 20 * (i + 1)
            )
        # Large jump after many identical polls (telemetry interval) must still count.
        counted = ls.observe_local_stats(
            1, _stats(tx=250, rx=400, uptime=300), now=self.T0 + 250
        )
        self.assertEqual(counted, 150)
        r = ls.packet_rate_series(self.T0 + 250)
        self.assertEqual(r["lora"]["out"]["per_hour"], 150)
        self.assertEqual(r["lora"]["in"]["per_hour"], 200)

    def test_window_slides_and_zero_traffic(self):
        ls.observe_local_stats(1, _stats(tx=1, rx=1, uptime=1), now=self.T0)
        ls.observe_local_stats(1, _stats(tx=2, rx=2, uptime=2), now=self.T0 + 1)
        r = ls.packet_rate_series(self.T0 + ls.RATE_WINDOW_SEC + 1)
        self.assertEqual(r["lora"]["in"]["series"], [0] * ls.RATE_BUCKET_COUNT)
        self.assertEqual(r["lora"]["in"]["per_hour"], 0)
        self.assertEqual(r["lora"]["out"]["series"], [0] * ls.RATE_BUCKET_COUNT)

    def test_partial_window_no_extrapolation(self):
        ls._started_ts = self.T0 - 600.0
        ls.observe_local_stats(1, _stats(tx=0, rx=0, uptime=1), now=self.T0 - 500)
        ls.observe_local_stats(1, _stats(tx=0, rx=5, uptime=100), now=self.T0)
        r = ls.packet_rate_series(self.T0)["lora"]
        self.assertTrue(r["partial"])
        self.assertFalse(r["building"])
        self.assertEqual(r["in"]["per_hour"], 5)

    def test_mqtt_building_uses_uptime(self):
        ls._started_ts = self.T0 - 60.0
        ls.record_rx({"transport_mechanism": "TRANSPORT_MQTT"}, 1, now=self.T0)
        self.assertTrue(ls.packet_rate_series(self.T0)["mqtt"]["building"])
        ls._started_ts = self.T0 - 600.0
        self.assertFalse(ls.packet_rate_series(self.T0)["mqtt"]["building"])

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
        ls.observe_local_stats(1, _stats(tx=10, rx=5, uptime=1), now=self.T0)
        ls.observe_local_stats(1, _stats(tx=15, rx=8, uptime=2), now=self.T0 + 1)
        ls.reset_for_tests()
        ls._started_ts = self.T0 - 7200.0
        r = ls.packet_rate_series(self.T0)
        self.assertEqual(r["mqtt"]["in"]["per_hour"], 0)
        self.assertEqual(r["mqtt"]["out"]["per_hour"], 0)
        self.assertEqual(r["lora"]["out"]["per_hour"], 0)
        self.assertTrue(r["lora"]["building"])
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
        # Funk last hop is not MQTT-In; LoRa In comes from LocalStats only.
        self.assertEqual(r["lora"]["in"]["per_hour"], 0)
        self.assertEqual(r["mqtt"]["in"]["total_since_start"], 2)

    def test_collect_link_status_exposes_rates(self):
        ls.observe_local_stats(1, _stats(tx=1, rx=1, uptime=1), now=self.T0)
        ls.observe_local_stats(1, _stats(tx=2, rx=3, uptime=2), now=self.T0 + 1)
        d = ls.collect_link_status(_sm(_iface()), now=self.T0 + 2)
        self.assertEqual(d["rates"]["lora"]["in"]["per_hour"], 2)
        self.assertEqual(d["rates"]["lora"]["out"]["per_hour"], 1)
        self.assertIn("mqtt", d["rates"])
        self.assertIn("out", d["rates"]["mqtt"])


if __name__ == "__main__":
    unittest.main()
