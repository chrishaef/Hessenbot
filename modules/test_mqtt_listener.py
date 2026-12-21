#!/usr/bin/env python3
# Tests: MQTT-Mithörer (Entschlüsselung, Zwischenstände), Traceroute-Sitzungen und
# deren Darstellung im Lagebild. Ohne Broker und ohne Radio.
# Run: python -m pytest modules/test_mqtt_listener.py -q

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from meshtastic.protobuf import mesh_pb2, mqtt_pb2

from modules import mqtt_listener as ml
from modules import web_lagebild as lb
from modules.lagebild_lines import (
    TR_COLOR_COUNT,
    assign_tr_colors,
    build_tr_sessions,
    latest_tr_sessions,
    parse_hop_list,
    reset_tr_color_memory_for_tests,
    tr_row_legs,
    tr_session_segments,
)
from modules.mesh_store import MeshStore, MeshStoreConfig, NodeRecord, ObservationRecord, TracerouteRecord
from modules.mesh_store import ingest as ms_ingest
from modules.mesh_store.store import SCHEMA_VERSION, connect_db, migrate

try:
    import cryptography  # noqa: F401

    CRYPTO_OK = True
except ImportError:  # lokale Minimal-Umgebung
    CRYPTO_OK = False

UNKNOWN = 0xFFFFFFFF
SECRET_KEY = bytes(range(32))


def make_envelope(
    *,
    from_id: int,
    to_id: int,
    packet_id: int,
    route=(),
    snr_towards=(),
    route_back=(),
    snr_back=(),
    request_id: int = 0,
    gateway: int = 0xAABBCCDD,
    key: bytes | None = ml.DEFAULT_PSK,
    channel: str = "LongFast",
    portnum: int = ml.TRACEROUTE_PORTNUM,
    pki: bool = False,
    hop_start: int = 5,
    hop_limit: int | None = None,
    rx_snr: float = 0.0,
    rx_rssi: int = 0,
) -> bytes:
    """ServiceEnvelope wie von einem Gateway hochgeladen (key=None → unverschlüsselt).

    Ohne ``hop_limit`` passt der Hop-Zähler zur Route (keine unbekannten Hops dazwischen).
    """
    rd = mesh_pb2.RouteDiscovery()
    rd.route.extend(route)
    rd.snr_towards.extend(snr_towards)
    rd.route_back.extend(route_back)
    rd.snr_back.extend(snr_back)
    data = mesh_pb2.Data()
    data.portnum = portnum
    data.payload = rd.SerializeToString()
    data.request_id = request_id
    packet = mesh_pb2.MeshPacket()
    setattr(packet, "from", from_id)
    packet.to = to_id
    packet.id = packet_id
    hops_done = len(route_back) if request_id else len(route)
    packet.hop_start = hop_start
    packet.hop_limit = hop_start - hops_done if hop_limit is None else hop_limit
    packet.rx_snr = rx_snr
    packet.rx_rssi = rx_rssi
    if key is None:
        packet.decoded.CopyFrom(data)
    else:
        # AES-CTR ist symmetrisch: Entschlüsseln == Verschlüsseln
        packet.encrypted = ml.decrypt_payload(key, packet_id, from_id, data.SerializeToString())
        packet.pki_encrypted = pki
    envelope = mqtt_pb2.ServiceEnvelope()
    envelope.packet.CopyFrom(packet)
    envelope.channel_id = channel
    envelope.gateway_id = f"!{gateway:08x}"
    return envelope.SerializeToString()


class KeyTests(unittest.TestCase):
    def test_expand_psk_like_firmware(self) -> None:
        self.assertIsNone(ml.expand_psk(b""))
        self.assertIsNone(ml.expand_psk(b"\x00"))
        self.assertEqual(ml.expand_psk(b"\x01"), ml.DEFAULT_PSK)
        bumped = ml.expand_psk(b"\x03")
        self.assertEqual(bumped[:-1], ml.DEFAULT_PSK[:-1])
        self.assertEqual(bumped[-1], (ml.DEFAULT_PSK[-1] + 2) & 0xFF)
        self.assertEqual(ml.expand_psk(SECRET_KEY), SECRET_KEY)
        self.assertEqual(ml.expand_psk(SECRET_KEY[:16]), SECRET_KEY[:16])
        self.assertEqual(ml.expand_psk(b"abc"), b"abc" + b"\x00" * 13)
        self.assertEqual(len(ml.expand_psk(bytes(20))), 32)

    def test_nonce_layout(self) -> None:
        nonce = ml.packet_nonce(0x11223344, 0xA1B2C3D4)
        self.assertEqual(nonce, bytes.fromhex("4433221100000000" "d4c3b2a1" "00000000"))

    def test_split_host_port(self) -> None:
        self.assertEqual(ml._split_host_port("mqtt.example.org", 1883), ("mqtt.example.org", 1883))
        self.assertEqual(ml._split_host_port("mqtt.example.org:8883", 1883), ("mqtt.example.org", 8883))
        self.assertEqual(ml._split_host_port("mqtts://mqtt.example.org/", 8883), ("mqtt.example.org", 8883))


@unittest.skipUnless(CRYPTO_OK, "cryptography nicht installiert")
class DecodeTests(unittest.TestCase):
    KEYS = [("LongFast", ml.DEFAULT_PSK)]

    def test_encrypted_traceroute_request(self) -> None:
        payload = make_envelope(
            from_id=0x11, to_id=0x99, packet_id=4711, route=[0x22, UNKNOWN, 0x33],
            snr_towards=[40, -128, 0], gateway=0x33,
        )
        snap = ml.decode_traceroute_envelope(payload, self.KEYS)
        self.assertEqual(
            snap,
            {
                "from": 0x11, "to": 0x99, "id": 4711, "request_id": 0,
                "route": [0x22, UNKNOWN, 0x33], "snr_towards": [40, -128, 0],
                "route_back": [], "snr_back": [],
                "gateway_id": 0x33, "channel_id": "LongFast", "hop_start": 5, "hop_limit": 2,
            },
        )

    def test_reply_carries_request_id_and_back_route(self) -> None:
        payload = make_envelope(
            from_id=0x99, to_id=0x11, packet_id=4712, request_id=4711,
            route=[0x22], snr_towards=[40, 12], route_back=[0x44], snr_back=[-20], gateway=0x44,
        )
        snap = ml.decode_traceroute_envelope(payload, self.KEYS)
        self.assertEqual(snap["request_id"], 4711)
        self.assertEqual(snap["route_back"], [0x44])
        self.assertEqual(snap["snr_back"], [-20])

    def test_private_channel_key_and_wrong_key(self) -> None:
        payload = make_envelope(
            from_id=0x11, to_id=0x99, packet_id=5, route=[0x22], key=SECRET_KEY, channel="Hessen", gateway=0x22
        )
        self.assertIsNone(ml.decode_traceroute_envelope(payload, self.KEYS), "Standardschlüssel passt nicht")
        keys = [("LongFast", ml.DEFAULT_PSK), ("Hessen", SECRET_KEY)]
        self.assertEqual(ml.decode_traceroute_envelope(payload, keys)["route"], [0x22])

    def test_other_ports_pki_and_garbage_are_ignored(self) -> None:
        text = make_envelope(from_id=0x11, to_id=0x99, packet_id=6, portnum=1)
        self.assertIsNone(ml.decode_traceroute_envelope(text, self.KEYS))
        pki = make_envelope(from_id=0x11, to_id=0x99, packet_id=7, pki=True)
        self.assertIsNone(ml.decode_traceroute_envelope(pki, self.KEYS))
        self.assertIsNone(ml.decode_traceroute_envelope(b"\xff\x00garbage", self.KEYS))
        self.assertIsNone(ml.decode_traceroute_envelope(b"", self.KEYS))

    def test_successful_non_traceroute_skips_remaining_keys(self) -> None:
        text = make_envelope(from_id=0x11, to_id=0x99, packet_id=6, portnum=1)
        keys = [("LongFast", ml.DEFAULT_PSK), ("Hessen", SECRET_KEY), ("Other", bytes(range(32)))]
        with mock.patch.object(ml, "decrypt_payload", wraps=ml.decrypt_payload) as dec:
            self.assertIsNone(ml.decode_traceroute_envelope(text, keys))
            self.assertEqual(dec.call_count, 1)

    def test_wrong_first_key_still_finds_traceroute(self) -> None:
        payload = make_envelope(
            from_id=0x11, to_id=0x99, packet_id=9, route=[0x22], key=SECRET_KEY,
            channel="Hessen", gateway=0x22,
        )
        keys = [("Other", bytes(reversed(range(32)))), ("Hessen", SECRET_KEY)]
        snap = ml.decode_traceroute_envelope(payload, keys)
        self.assertEqual(snap["route"], [0x22])

    def test_unencrypted_uplink(self) -> None:
        # Ohne MQTT-Verschlüsselung lädt das Gateway den selbst fortgeschriebenen Stand hoch
        payload = make_envelope(from_id=0x11, to_id=0x99, packet_id=8, route=[0x22], snr_towards=[40], key=None, gateway=0x22)
        snap = ml.decode_traceroute_envelope(payload, [])
        self.assertEqual((snap["route"], snap["snr_towards"]), ([0x22], [40]))


@unittest.skipUnless(CRYPTO_OK, "cryptography nicht installiert")
class GatewayReceptionTests(unittest.TestCase):
    """Mit MQTT-Verschlüsselung kommt das Paket so an, wie das Gateway es gehört hat."""

    KEYS = [("LongFast", ml.DEFAULT_PSK)]
    GW = 0x77

    def decode(self, **kw):
        return ml.decode_traceroute_envelope(make_envelope(gateway=self.GW, **kw), self.KEYS)

    def test_request_heard_directly_from_sender(self) -> None:
        snap = self.decode(from_id=0x11, to_id=0x99, packet_id=1, rx_snr=7.25, rx_rssi=-80)
        self.assertEqual((snap["route"], snap["snr_towards"]), ([self.GW], [29]))

    def test_request_heard_from_relay(self) -> None:
        snap = self.decode(from_id=0x11, to_id=0x99, packet_id=2, route=[0x22], snr_towards=[40], rx_snr=-3.5, rx_rssi=-101)
        self.assertEqual((snap["route"], snap["snr_towards"]), ([0x22, self.GW], [40, -14]))

    def test_missing_hops_become_unknown(self) -> None:
        # Zwei Hops verbraucht, aber nur einer steht in der Route (Relais ohne Kanalschlüssel)
        snap = self.decode(from_id=0x11, to_id=0x99, packet_id=3, route=[0x22], snr_towards=[40],
                           hop_start=5, hop_limit=3, rx_snr=2.0, rx_rssi=-90)
        self.assertEqual(snap["route"], [0x22, UNKNOWN, self.GW])
        self.assertEqual(snap["snr_towards"], [40, -128, 8])

    def test_gateway_is_destination_completes_the_leg(self) -> None:
        snap = ml.decode_traceroute_envelope(
            make_envelope(from_id=0x11, to_id=self.GW, packet_id=4, route=[0x22], snr_towards=[40],
                          gateway=self.GW, rx_snr=5.0, rx_rssi=-70),
            self.KEYS,
        )
        self.assertEqual((snap["route"], snap["snr_towards"]), ([0x22], [40, 20]), "nur der Pegel, kein eigener Hop")
        row_ = row(from_id=0x11, to_id=self.GW, route_json="[34]", snr_towards_json="[40,20]",
                   packet_id=4, request_id=0, source="mqtt", gateway_id=self.GW)
        leg = tr_row_legs(row_, set())[0]
        self.assertEqual((leg["nodes"], leg["vias"], leg["complete"]), ([0x11, 0x22, self.GW], ["rf", "rf"], True))

    def test_reply_extends_the_back_route(self) -> None:
        snap = self.decode(from_id=0x99, to_id=0x11, packet_id=6, request_id=5, route=[0x22], snr_towards=[40, 12],
                           route_back=[0x44], snr_back=[-20], rx_snr=1.0, rx_rssi=-95)
        self.assertEqual((snap["route"], snap["snr_towards"]), ([0x22], [40, 12]), "Hinweg bleibt")
        self.assertEqual((snap["route_back"], snap["snr_back"]), ([0x44, self.GW], [-20, 4]))

    def test_own_packet_and_missing_level(self) -> None:
        own = ml.decode_traceroute_envelope(
            make_envelope(from_id=self.GW, to_id=0x99, packet_id=7, gateway=self.GW), self.KEYS
        )
        self.assertEqual((own["route"], own["snr_towards"]), ([], []), "beim Absenden hochgeladen")
        no_level = self.decode(from_id=0x11, to_id=0x99, packet_id=8)
        self.assertEqual((no_level["route"], no_level["snr_towards"]), ([self.GW], [-128]))

    def test_route_is_capped_like_firmware(self) -> None:
        full = list(range(0x30, 0x38))
        snap = self.decode(from_id=0x11, to_id=0x99, packet_id=9, route=full, snr_towards=[4] * 8, hop_start=7, hop_limit=0)
        self.assertEqual(snap["route"], full)
        self.assertEqual(len(snap["snr_towards"]), 8)


class _StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        ms_ingest.reset_ingest_state_for_tests()
        reset_tr_color_memory_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._td.name, "mesh_store.db")
        self.store = MeshStore(
            MeshStoreConfig(enabled=True, db_path=self.path, flush_interval_s=0.05, batch_size=20)
        )
        self.assertTrue(self.store.start())
        ms_ingest.bind_store(self.store)

    def tearDown(self) -> None:
        self.store.stop(timeout=5)
        ms_ingest.reset_ingest_state_for_tests()
        self._td.cleanup()

    def rows(self, sql: str, params: tuple = ()) -> list:
        conn = self.store.connect_readonly()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def wait_count(self, sql: str, want: int, timeout: float = 3.0) -> int:
        deadline = time.time() + timeout
        last = -1
        while time.time() < deadline:
            last = int(self.rows(sql)[0][0])
            if last >= want:
                return last
            time.sleep(0.05)
        self.fail(f"writer flush timeout: {sql!r} last={last} want>={want}")
        return last

    def node(self, nid: int, lat: float, lon: float, name: str = "") -> None:
        self.store.enqueue_upsert_node(
            NodeRecord(node_id=nid, short_name=name or f"N{nid:x}", lat=lat, lon=lon, last_heard=time.time(), role=0)
        )

    def payload(self, bot: int, **kwargs) -> dict:
        import modules.settings as st

        defaults = dict(window_s=600, radius_km=100, include_mqtt=False, detail=100)
        defaults.update(kwargs)
        with mock.patch.object(
            lb, "resolve_bot_center", return_value={"lat": 50.11, "lon": 8.68, "node_id": bot}
        ), mock.patch.object(lb, "_active_mesh_store", return_value=self.store), mock.patch(
            "modules.mesh_store.ingest.local_bot_node_ids", return_value={bot}
        ), mock.patch.object(st, "lagebild_view_center", "bot", create=True):
            return lb.collect_lagebild_payload(**defaults)


@unittest.skipUnless(CRYPTO_OK, "cryptography nicht installiert")
class ListenerTests(_StoreCase):
    def listener(self) -> ml.MqttTracerouteListener:
        listener = ml.MqttTracerouteListener({"host": "broker.invalid", "port": 1883, "root": "msh/EU_868"})
        listener._keys = [("LongFast", ml.DEFAULT_PSK)]
        listener._keys_ts = time.monotonic()
        return listener

    def test_snapshots_are_stored_once_per_gateway_and_route(self) -> None:
        listener = self.listener()
        first = make_envelope(from_id=0x11, to_id=0x99, packet_id=900, route=[0x22], snr_towards=[40], gateway=0x22)
        self.assertTrue(listener.handle_message("msh/EU_868/2/e/LongFast/!00000022", first))
        self.assertFalse(listener.handle_message("msh/EU_868/2/e/LongFast/!00000022", first), "Wiederholung")
        second = make_envelope(
            from_id=0x11, to_id=0x99, packet_id=900, route=[0x22, 0x33], snr_towards=[40, 28], gateway=0x33
        )
        self.assertTrue(listener.handle_message("msh/EU_868/2/e/LongFast/!00000033", second))
        self.assertFalse(listener.handle_message("t", make_envelope(from_id=1, to_id=2, packet_id=3, portnum=1)))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 2)
        stored = self.rows(
            "SELECT from_id, to_id, packet_id, request_id, gateway_id, source, obs_id, route_json, "
            "snr_towards_json FROM traceroute_paths ORDER BY id"
        )
        self.assertEqual(
            [tuple(r) for r in stored],
            [
                (0x11, 0x99, 900, 0, 0x22, "mqtt", None, "[34]", "[40]"),
                (0x11, 0x99, 900, 0, 0x33, "mqtt", None, "[34,51]", "[40,28]"),
            ],
        )
        self.assertEqual(listener.stats["messages"], 4)
        self.assertEqual(listener.stats["traceroutes"], 3)
        self.assertEqual(listener.stats["stored"], 2)
        # Kein Eintrag in den Paket-Beobachtungen: gehört hat der Bot diese Pakete nicht selbst
        self.assertEqual(int(self.rows("SELECT COUNT(*) FROM packet_observations")[0][0]), 0)

    def test_writer_drops_duplicate_snapshot_after_restart(self) -> None:
        snap = dict(
            ts=time.time(), from_id=0x11, to_id=0x99, route_json="[34]", packet_id=901,
            request_id=0, gateway_id=0x22, source="mqtt",
        )
        self.store.enqueue_traceroute(TracerouteRecord(**snap))
        self.store.enqueue_traceroute(TracerouteRecord(**snap))
        self.store.enqueue_traceroute(TracerouteRecord(**{**snap, "gateway_id": 0x33}))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 2)
        time.sleep(0.2)
        self.assertEqual(int(self.rows("SELECT COUNT(*) FROM traceroute_paths")[0][0]), 2)

    def test_radio_traceroute_keeps_packet_and_request_id(self) -> None:
        packet = {
            "from": 0x99, "to": 0x1, "id": 777, "rxTime": time.time(),
            "decoded": {
                "portnum": "TRACEROUTE_APP", "requestId": 555,
                "traceroute": {"route": [0x22], "snrTowards": [40, 12], "routeBack": [0x22], "snrBack": [8, 20]},
            },
        }
        self.assertTrue(ms_ingest.try_ingest_after_dedup(packet))
        ms_ingest.ingest_own_tx(from_id=0x1, to_id=0x99, port="TRACEROUTE", packet_id=555)
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 2)
        stored = {
            int(r["from_id"]): (r["packet_id"], r["request_id"], r["source"])
            for r in self.rows("SELECT from_id, packet_id, request_id, source FROM traceroute_paths")
        }
        self.assertEqual(stored, {0x99: (777, 555, "radio"), 0x1: (555, 0, "radio")})


class SchemaTests(unittest.TestCase):
    def test_v7_database_gets_new_columns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "old.db")
            conn = connect_db(path)
            try:
                migrate(conn)
                # Stand vor v8 nachstellen
                conn.execute("DROP INDEX IF EXISTS idx_tr_packet")
                for col in ("packet_id", "request_id", "gateway_id", "source"):
                    conn.execute(f"ALTER TABLE traceroute_paths DROP COLUMN {col}")
                conn.execute("UPDATE schema_meta SET value='7' WHERE key='schema_version'")
                conn.execute(
                    "INSERT INTO traceroute_paths(ts, from_id, to_id, route_json) VALUES (1.0, 5, 6, '[7]')"
                )
                conn.commit()
                self.assertEqual(migrate(conn), SCHEMA_VERSION)
                self.assertEqual(migrate(conn), SCHEMA_VERSION, "idempotent")
                row = conn.execute(
                    "SELECT packet_id, request_id, gateway_id, source, route_json FROM traceroute_paths"
                ).fetchone()
                self.assertEqual(tuple(row), (None, None, None, "radio", "[7]"))
            except sqlite3.OperationalError as e:  # sehr altes SQLite ohne DROP COLUMN
                self.skipTest(f"SQLite ohne DROP COLUMN: {e}")
            finally:
                conn.close()


class ConnectionTests(unittest.TestCase):
    def settings(self, **overrides) -> SimpleNamespace:
        base = dict(
            mesh_store_enabled=True, mqtt_listener_enabled=True, mqtt_listener_from_node=True,
            mqtt_listener_host="", mqtt_listener_port=0, mqtt_listener_username="",
            mqtt_listener_password="", mqtt_listener_tls=False, mqtt_listener_root="",
            mqtt_listener_client_id="",
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def fake_node(self, **mqtt) -> SimpleNamespace:
        defaults = dict(enabled=True, address="mqtt.example.org:1884", username="gw", password="pw",
                        tls_enabled=False, root="msh/EU_868/HE")
        defaults.update(mqtt)
        return SimpleNamespace(
            localNode=SimpleNamespace(moduleConfig=SimpleNamespace(mqtt=SimpleNamespace(**defaults)), channels=[])
        )

    def test_explicit_config_wins(self) -> None:
        cfg = ml.resolve_connection(
            self.settings(mqtt_listener_host="broker.example.org", mqtt_listener_tls=True,
                          mqtt_listener_username="bot", mqtt_listener_password="s3", mqtt_listener_root="/msh/EU_868/",
                          mqtt_listener_from_node=False)
        )
        self.assertEqual(
            (cfg["host"], cfg["port"], cfg["username"], cfg["password"], cfg["tls"], cfg["root"], cfg["origin"]),
            ("broker.example.org", 8883, "bot", "s3", True, "msh/EU_868", "config"),
        )

    def test_values_from_radio_node(self) -> None:
        import modules.system as sm

        with mock.patch.dict(sm.__dict__, {"interface1": self.fake_node(), "interface1_enabled": True}):
            cfg = ml.resolve_connection(self.settings())
            self.assertEqual(
                (cfg["host"], cfg["port"], cfg["username"], cfg["password"], cfg["root"], cfg["origin"]),
                ("mqtt.example.org", 1884, "gw", "pw", "msh/EU_868/HE", "node"),
            )
            # Root-Topic lässt sich allein überschreiben
            self.assertEqual(ml.resolve_connection(self.settings(mqtt_listener_root="msh/EU_868"))["root"], "msh/EU_868")
            # Node mit ausgeschaltetem MQTT liefert nichts
        with mock.patch.dict(sm.__dict__, {"interface1": self.fake_node(enabled=False), "interface1_enabled": True}):
            self.assertIsNone(ml.resolve_connection(self.settings()))

    def test_firmware_defaults_when_node_has_no_own_broker(self) -> None:
        import modules.system as sm

        node = self.fake_node(address="", username="", password="", root="")
        with mock.patch.dict(sm.__dict__, {"interface1": node, "interface1_enabled": True}):
            cfg = ml.resolve_connection(self.settings())
        self.assertEqual(
            (cfg["host"], cfg["username"], cfg["root"]),
            (ml.FIRMWARE_DEFAULT_HOST, ml.FIRMWARE_DEFAULT_USER, ml.FIRMWARE_DEFAULT_ROOT),
        )

    def tearDown(self) -> None:
        ml.stop()

    def test_retry_after_reconnect_starts_from_node_when_not_running(self) -> None:
        ml.stop()
        started: list = []

        def fake_start(settings=None):
            started.append(settings)
            return object()

        st = self.settings()
        with mock.patch.object(ml, "start_from_settings", side_effect=fake_start):
            ml.retry_after_interface_reconnect(st)
        self.assertEqual(started, [st])

    def test_retry_after_reconnect_skips_when_running_or_not_from_node(self) -> None:
        started: list = []

        def fake_start(settings=None):
            started.append(settings)
            return object()

        ml._listener = SimpleNamespace(stop=lambda: None)
        with mock.patch.object(ml, "start_from_settings", side_effect=fake_start):
            ml.retry_after_interface_reconnect(self.settings())
            ml._listener = None
            ml.retry_after_interface_reconnect(self.settings(mqtt_listener_from_node=False))
            ml.retry_after_interface_reconnect(self.settings(mqtt_listener_enabled=False))
        self.assertEqual(started, [])

    def test_enabled_needs_mesh_store_and_status_hides_credentials(self) -> None:
        self.assertTrue(ml.is_enabled(self.settings()))
        self.assertFalse(ml.is_enabled(self.settings(mesh_store_enabled=False)))
        self.assertFalse(ml.is_enabled(self.settings(mqtt_listener_enabled=False)))
        info = ml.status(self.settings(mqtt_listener_password="geheim"))
        self.assertEqual(info["enabled"], True)
        self.assertNotIn("geheim", repr(info))

    def test_channel_keys_from_radio(self) -> None:
        import modules.system as sm

        def channel(role, name, psk):
            return SimpleNamespace(role=role, settings=SimpleNamespace(name=name, psk=psk))

        node = self.fake_node()
        node.localNode.channels = [
            channel(1, "", b"\x01"), channel(2, "Hessen", SECRET_KEY), channel(2, "Offen", b""), channel(0, "aus", b"\x05"),
        ]
        with mock.patch.dict(sm.__dict__, {"interface1": node, "interface1_enabled": True}):
            keys = ml.collect_channel_keys()
        self.assertEqual(keys, [("", ml.DEFAULT_PSK), ("Hessen", SECRET_KEY)])

    def test_settings_reader_defaults(self) -> None:
        import configparser

        import modules.settings as st

        cfg = configparser.ConfigParser()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HESSENBOT_MQTT_LISTENER_PASSWORD", None)
            values = st.read_mqtt_listener_settings(cfg)
        self.assertEqual(values["mqtt_listener_enabled"], False)
        self.assertEqual(values["mqtt_listener_from_node"], True)
        self.assertEqual(values["mqtt_listener_port"], 0)
        cfg.read_string("[mqttListener]\nenabled = True\nport = 8883\npassword = x\n")
        with mock.patch.dict(os.environ, {"HESSENBOT_MQTT_LISTENER_PASSWORD": "aus-env"}):
            values = st.read_mqtt_listener_settings(cfg)
        self.assertEqual(
            (values["mqtt_listener_enabled"], values["mqtt_listener_port"], values["mqtt_listener_password"]),
            (True, 8883, "aus-env"),
        )


def row(**kw) -> dict:
    base = dict(
        ts=100.0, from_id=0, to_id=0, route_json=None, route_back_json=None, snr_towards_json=None,
        snr_back_json=None, packet_id=None, request_id=None, gateway_id=None, source="radio", last_hop_mqtt=0,
    )
    base.update(kw)
    return base


class SessionTests(unittest.TestCase):
    BOT = 0x1
    POS = {n: (50.0 + n / 100.0, 8.0 + n / 100.0) for n in range(2, 0x40)}

    def segments(self, session, include_mqtt=False, pos=None):
        segs = tr_session_segments(
            session, pos_by_id=self.POS if pos is None else pos, bot_ids={self.BOT},
            bot_center={"lat": 50.0, "lon": 8.0}, include_mqtt=include_mqtt,
        )
        return [(s["dir"], s["a"]["id"], s["b"]["id"], s["via"]) for s in segs]

    def test_unknown_hops_stay_in_place(self) -> None:
        self.assertEqual(parse_hop_list(f"[5,{UNKNOWN},7]"), [5, None, 7])
        self.assertEqual(parse_hop_list(None), [])
        self.assertEqual(parse_hop_list("kaputt"), [])

    def test_own_request_is_no_observation(self) -> None:
        own = row(from_id=self.BOT, to_id=9, route_json="[5]", snr_towards_json="[12,8]", packet_id=10, request_id=0)
        self.assertEqual(tr_row_legs(own, {self.BOT}), [])
        legacy_own = row(from_id=self.BOT, to_id=9, route_json="[5]")
        self.assertEqual(tr_row_legs(legacy_own, {self.BOT}), [])

    def test_mqtt_snapshot_ends_at_uploading_gateway(self) -> None:
        snap = row(from_id=0x11, to_id=0x19, route_json="[18,19]", snr_towards_json="[40,0]",
                   packet_id=50, request_id=0, source="mqtt", gateway_id=19)
        legs = tr_row_legs(snap, {self.BOT})
        self.assertEqual(len(legs), 1)
        self.assertEqual(legs[0]["nodes"], [0x11, 18, 19], "kein Strich zum Ziel: der Rest ist unbekannt")
        self.assertFalse(legs[0]["complete"])
        self.assertEqual(
            legs[0]["vias"], ["rf", "heard"],
            "davor lief alles über Funk (SNR 0 = 0 dB); das Gateway selbst hat nur gehört",
        )

    def test_request_and_reply_snapshots_form_one_traceroute(self) -> None:
        a, g1, g2, x, b = 0x11, 0x12, 0x13, 0x14, 0x19
        rows = [
            # Anfrage a→b: g1 leitet weiter und lädt hoch
            row(ts=100, from_id=a, to_id=b, route_json=f"[{g1}]", snr_towards_json="[40]",
                packet_id=700, request_id=0, source="mqtt", gateway_id=g1),
            # Antwort b→a: vollständiger Hinweg (g1 → g2 über MQTT), Rückweg bis x
            row(ts=104, from_id=b, to_id=a, route_json=f"[{g1},{g2}]", snr_towards_json="[40,0,24]",
                route_back_json=f"[{x}]", snr_back_json="[16]",
                packet_id=701, request_id=700, source="mqtt", gateway_id=x),
        ]
        sessions = build_tr_sessions(rows, {self.BOT})
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual((s["requester"], s["target"], s["sid"], s["scope"]), (a, b, 700, "overheard"))
        self.assertEqual((s["has_reply"], s["fwd_complete"], s["back_complete"], s["observations"]), (True, True, False, 2))
        self.assertEqual(s["sources"], ["mqtt"])
        self.assertEqual((s["ts_first"], s["ts_last"]), (100, 104))
        # Ohne MQTT: zwei Funk-Teilstrecken auf dem Hinweg, dazu der halbe Rückweg.
        # a → g1 war im ersten Stand nur "gehört"; die Antwort belegt, dass g1 weitergeleitet hat.
        self.assertEqual(
            self.segments(s),
            [("fwd", a, g1, "rf"), ("fwd", g2, b, "rf"), ("back", b, x, "heard")],
        )
        # Mit MQTT: der Abschnitt über den Broker kommt dazu
        self.assertEqual(
            self.segments(s, include_mqtt=True),
            [("fwd", a, g1, "rf"), ("fwd", g1, g2, "mqtt"), ("fwd", g2, b, "rf"), ("back", b, x, "heard")],
        )

    def test_heard_edge_becomes_route_when_gateway_relays(self) -> None:
        a, g1, g2, g3, b = 0x11, 0x12, 0x13, 0x14, 0x19
        first = [
            row(ts=100, from_id=a, to_id=b, route_json=f"[{g1}]", snr_towards_json="[40]",
                packet_id=710, request_id=0, source="mqtt", gateway_id=g1),
            row(ts=100, from_id=a, to_id=b, route_json=f"[{g2}]", snr_towards_json="[12]",
                packet_id=710, request_id=0, source="mqtt", gateway_id=g2),
        ]
        s = build_tr_sessions(first, {self.BOT})[0]
        self.assertEqual(self.segments(s), [("fwd", a, g1, "heard"), ("fwd", a, g2, "heard")], "zwei Gateways hören a")
        # g3 hört das Paket von g1: g1 hat also weitergeleitet, g2 bleibt ein Zuhörer
        later = first + [
            row(ts=101, from_id=a, to_id=b, route_json=f"[{g1},{g3}]", snr_towards_json="[40,20]",
                packet_id=710, request_id=0, source="mqtt", gateway_id=g3),
        ]
        s = build_tr_sessions(later, {self.BOT})[0]
        self.assertEqual(
            self.segments(s),
            [("fwd", a, g1, "rf"), ("fwd", a, g2, "heard"), ("fwd", g1, g3, "heard")],
        )

    def test_gap_for_unknown_hop_and_missing_position(self) -> None:
        a, h1, h3, b = 0x11, 0x12, 0x14, 0x19
        reply = row(from_id=b, to_id=a, route_json=f"[{h1},{UNKNOWN},{h3}]", snr_towards_json="[40,-128,12,20]",
                    packet_id=801, request_id=800, source="mqtt", gateway_id=b)
        s = build_tr_sessions([reply], {self.BOT})[0]
        self.assertEqual(
            self.segments(s),
            [("fwd", a, h1, "rf"), ("fwd", h1, h3, "gap"), ("fwd", h3, b, "rf")],
        )
        # h1 ohne Position: die Lücke überbrückt a → h3; ganz ohne Positionen bleibt nichts
        pos = {k: v for k, v in self.POS.items() if k != h1}
        self.assertEqual(self.segments(s, pos=pos), [("fwd", a, h3, "gap"), ("fwd", h3, b, "rf")])
        self.assertEqual(self.segments(s, pos={}), [])

    def test_identical_return_path_is_not_drawn_twice(self) -> None:
        peer, hop = 0x19, 0x15
        reply = row(from_id=peer, to_id=self.BOT, route_json=f"[{hop}]", snr_towards_json="[40,12]",
                    route_back_json=f"[{hop}]", snr_back_json="[12,40]", packet_id=901, request_id=900)
        s = build_tr_sessions([reply], {self.BOT})[0]
        self.assertEqual(s["scope"], "bot")
        self.assertTrue(s["back_complete"])
        self.assertEqual(self.segments(s), [("fwd", self.BOT, hop, "rf"), ("fwd", hop, peer, "rf")])

    def test_last_hop_mqtt_marks_final_edge(self) -> None:
        peer, hop = 0x19, 0x15
        reply = row(from_id=peer, to_id=self.BOT, route_json="[]", snr_towards_json="[40]",
                    route_back_json=f"[{hop}]", snr_back_json="[12,36]", packet_id=911, request_id=910, last_hop_mqtt=1)
        s = build_tr_sessions([reply], {self.BOT})[0]
        self.assertEqual(
            self.segments(s, include_mqtt=True),
            [("fwd", self.BOT, peer, "rf"), ("back", peer, hop, "rf"), ("back", hop, self.BOT, "mqtt")],
        )
        self.assertEqual(self.segments(s), [("fwd", self.BOT, peer, "rf"), ("back", peer, hop, "rf")])

    def test_legacy_rows_one_traceroute_per_pair(self) -> None:
        rows = [
            row(ts=10, from_id=self.BOT, to_id=9, route_json="[]"),
            row(ts=11, from_id=9, to_id=self.BOT, route_json="[5]", route_back_json="[5]",
                snr_towards_json="[12,8]", snr_back_json="[8,12]"),
        ]
        sessions = build_tr_sessions(rows, {self.BOT})
        self.assertEqual(len(sessions), 1)
        self.assertEqual((sessions[0]["requester"], sessions[0]["target"]), (self.BOT, 9))
        self.assertEqual(self.segments(sessions[0]), [("fwd", self.BOT, 5, "rf"), ("fwd", 5, 9, "rf")])

    def test_two_traceroutes_between_same_nodes_stay_separate(self) -> None:
        rows = [
            row(ts=10, from_id=0x11, to_id=0x19, route_json="[18]", snr_towards_json="[40]",
                packet_id=1, request_id=0, source="mqtt", gateway_id=18),
            row(ts=90, from_id=0x11, to_id=0x19, route_json="[21]", snr_towards_json="[40]",
                packet_id=2, request_id=0, source="mqtt", gateway_id=21),
        ]
        sessions = build_tr_sessions(rows, {self.BOT})
        self.assertEqual([s["sid"] for s in sessions], [2, 1], "neueste zuerst")

    def test_only_newest_traceroute_per_direction(self) -> None:
        rows = [
            row(ts=10 + i, from_id=0x11, to_id=0x19, route_json="[18]", snr_towards_json="[40]",
                packet_id=100 + i, request_id=0, source="mqtt", gateway_id=18)
            for i in range(3)
        ] + [
            row(ts=5, from_id=0x19, to_id=0x11, route_json="[18]", snr_towards_json="[40]",
                packet_id=90, request_id=0, source="mqtt", gateway_id=18),
        ]
        latest = latest_tr_sessions(build_tr_sessions(rows, {self.BOT}))
        self.assertEqual(
            [(s["requester"], s["target"], s["sid"], s["repeats"]) for s in latest],
            [(0x11, 0x19, 102, 3), (0x19, 0x11, 90, 1)],
            "Gegenrichtung ist eine eigene Traceroute",
        )


class ColorTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_tr_color_memory_for_tests()

    @staticmethod
    def session(i: int, ts: float | None = None) -> dict:
        return {"sid": 1000 + i, "requester": 0x100 + i, "target": 0x200, "ts_first": float(i if ts is None else ts),
                "key": f"s{i}"}

    def test_up_to_palette_size_all_distinct_and_stable(self) -> None:
        sessions = [self.session(i) for i in range(TR_COLOR_COUNT)]
        assign_tr_colors(sessions)
        self.assertEqual(sorted(s["color"] for s in sessions), list(range(TR_COLOR_COUNT)))
        first = {s["key"]: s["color"] for s in sessions}
        # Älteste fällt aus dem Fenster, eine neue kommt dazu: die übrigen behalten ihre Farbe
        later = [self.session(i) for i in range(1, TR_COLOR_COUNT)] + [self.session(99)]
        assign_tr_colors(later)
        self.assertEqual({s["key"]: s["color"] for s in later if s["key"] != "s99"},
                         {k: v for k, v in first.items() if k != "s0"})
        self.assertEqual(later[-1]["color"], first["s0"], "die frei gewordene Farbe")

    def test_same_direction_keeps_its_color_on_repeat(self) -> None:
        one = self.session(1)
        assign_tr_colors([one, self.session(2)])
        again = dict(self.session(1), sid=5555, key="neu", ts_first=50.0)
        assign_tr_colors([again, self.session(2), self.session(3)])
        self.assertEqual(again["color"], one["color"])

    def test_more_than_palette_never_same_color_on_shared_route(self) -> None:
        # Mehr Traceroutes als Farben; je ein Viertel teilt sich dieselbe Strecke
        total = TR_COLOR_COUNT * 2 + 4
        sessions = [self.session(i) for i in range(total)]
        edges = {s["key"]: {(1000 + i % 4, 2000 + i % 4)} for i, s in enumerate(sessions)}
        assign_tr_colors(sessions, edges_by_key=edges)
        for group in range(4):
            colors = [s["color"] for i, s in enumerate(sessions) if i % 4 == group]
            self.assertEqual(len(set(colors)), len(colors), f"Strecke {group}: {colors}")
        usage = [sum(1 for s in sessions if s["color"] == c) for c in range(TR_COLOR_COUNT)]
        self.assertLessEqual(max(usage) - min(usage), 1, f"gleichmäßig verteilt: {usage}")

    def test_few_traceroutes_get_the_clearest_colors_first(self) -> None:
        sessions = [self.session(i) for i in range(5)]
        assign_tr_colors(sessions)
        self.assertEqual([s["color"] for s in sessions], [0, 1, 2, 3, 4])

    def test_palette_matches_script_and_stylesheet(self) -> None:
        import re

        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(repo, "static", "portal", "lagebild-radar.js"), encoding="utf-8") as fh:
            js = fh.read()
        with open(os.path.join(repo, "static", "portal", "lagebild.css"), encoding="utf-8") as fh:
            css = fh.read()
        block = re.search(r"var TR_COLORS = \[(.*?)\];", js, re.S)
        self.assertIsNotNone(block)
        js_colors = re.findall(r'"(#[0-9a-f]{6})"', block.group(1))
        css_colors = dict(re.findall(r"--lb-tr-(\d+): (#[0-9a-f]{6});", css))
        self.assertEqual(len(js_colors), TR_COLOR_COUNT)
        self.assertEqual(len(set(js_colors)), TR_COLOR_COUNT, "keine Farbe doppelt")
        self.assertEqual([css_colors.get(str(i)) for i in range(TR_COLOR_COUNT)], js_colors)

    def test_more_on_one_route_than_colors_spreads_evenly(self) -> None:
        sessions = [self.session(i) for i in range(TR_COLOR_COUNT * 2)]
        edges = {s["key"]: {(1, 2)} for s in sessions}
        assign_tr_colors(sessions, edges_by_key=edges)
        usage = [sum(1 for s in sessions if s["color"] == c) for c in range(TR_COLOR_COUNT)]
        self.assertEqual(usage, [2] * TR_COLOR_COUNT)


class LagebildPayloadTests(_StoreCase):
    def test_overheard_mqtt_traceroute_shows_parts_without_mqtt_checkbox(self) -> None:
        bot, a, g1, g2, b = 0x1, 0x11, 0x12, 0x13, 0x19
        for nid, lat, lon in ((a, 50.20, 8.60), (g1, 50.25, 8.70), (g2, 50.40, 8.90), (b, 50.45, 9.00)):
            self.node(nid, lat, lon)
        now = time.time()
        for rec in (
            dict(ts=now - 20, from_id=a, to_id=b, route_json=f"[{g1}]", snr_towards_json="[40]",
                 packet_id=700, request_id=0, gateway_id=g1, source="mqtt"),
            dict(ts=now - 10, from_id=b, to_id=a, route_json=f"[{g1},{g2}]", snr_towards_json="[40,0,24]",
                 packet_id=701, request_id=700, gateway_id=b, source="mqtt"),
        ):
            self.store.enqueue_traceroute(TracerouteRecord(**rec))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 2)
        self.wait_count("SELECT COUNT(*) FROM nodes", 4)

        payload = self.payload(bot)
        tr = [e for e in payload["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1)
        ev = tr[0]
        self.assertEqual((ev["from_id"], ev["to_id"], ev["tr_scope"], ev["line_class"]), (a, b, "overheard", "tr"))
        self.assertEqual(
            [(s["dir"], s["a"]["id"], s["b"]["id"], s["via"]) for s in ev["segments"]],
            [("fwd", a, g1, "rf"), ("fwd", g2, b, "rf")],
        )
        self.assertEqual(
            (ev["tr_reply"], ev["tr_complete"], ev["tr_parts"], ev["tr_sources"], ev["tr_mqtt"], ev["tr_mqtt_shown"]),
            (True, False, 2, ["mqtt"], True, False),
        )
        self.assertEqual(ev["tr_key"], f"{a:x}-{b:x}-2bc")
        self.assertEqual(payload["stats"]["traceroutes"], 1)
        self.assertIn("mqtt_listener", payload["stats"])
        # Alle Hop-Nodes bekommen einen Marker
        on_map = {n["id"] for n in payload["nodes"]}
        self.assertTrue({a, g1, g2, b} <= on_map)

        with_mqtt = self.payload(bot, include_mqtt=True)
        ev_on = [e for e in with_mqtt["events"] if e["port"] == "TRACEROUTE"][0]
        self.assertEqual([s["via"] for s in ev_on["segments"]], ["rf", "mqtt", "rf"])
        self.assertTrue(ev_on["tr_mqtt_shown"])

    def test_bot_traceroute_merges_radio_reply_with_mqtt_parts(self) -> None:
        bot, h1, h2, dest = 0x1, 0x21, 0x22, 0x29
        for nid, lat, lon in ((h1, 50.15, 8.70), (h2, 50.20, 8.75), (dest, 50.25, 8.80)):
            self.node(nid, lat, lon)
        now = time.time()
        ms_ingest.ingest_own_tx(from_id=bot, to_id=dest, port="TRACEROUTE", packet_id=3000, ts=now - 30)
        # Unterwegs mitgehört: h1 hat die Anfrage weitergeleitet und hochgeladen
        self.store.enqueue_traceroute(TracerouteRecord(
            ts=now - 28, from_id=bot, to_id=dest, route_json=f"[{h1}]", snr_towards_json="[36]",
            packet_id=3000, request_id=0, gateway_id=h1, source="mqtt"))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 2)

        partial = [e for e in self.payload(bot)["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(partial), 1, "Teilstrecke schon vor der Antwort sichtbar")
        self.assertEqual([(s["a"]["id"], s["b"]["id"]) for s in partial[0]["segments"]], [(bot, h1)])
        self.assertEqual((partial[0]["tr_reply"], partial[0]["tr_scope"]), (False, "bot"))

        # Antwort kommt am Funk-Node an
        self.assertTrue(ms_ingest.try_ingest_after_dedup({
            "from": dest, "to": bot, "id": 3001, "rxTime": now - 5,
            "decoded": {"portnum": "TRACEROUTE_APP", "requestId": 3000, "traceroute": {
                "route": [h1, h2], "snrTowards": [36, 20, 28], "routeBack": [h2, h1], "snrBack": [24, 16, 32]}},
        }))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 3)
        full = [e for e in self.payload(bot)["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(full), 1, "Anfrage, Zwischenstand und Antwort sind eine Traceroute")
        ev = full[0]
        self.assertEqual(
            [(s["dir"], s["a"]["id"], s["b"]["id"], s["via"]) for s in ev["segments"]],
            [("fwd", bot, h1, "rf"), ("fwd", h1, h2, "rf"), ("fwd", h2, dest, "rf")],
        )
        self.assertEqual((ev["tr_reply"], ev["tr_complete"], ev["tr_parts"]), (True, True, 3))
        self.assertEqual(ev["tr_sources"], ["mqtt", "radio"])
        self.assertEqual(ev["tr_key"], partial[0]["tr_key"])
        self.assertEqual(ev["tr_color"], partial[0]["tr_color"], "Farbe bleibt")

    def test_parallel_traceroutes_get_own_colors_and_lanes(self) -> None:
        bot = 0x1
        a, g, b, c = 0x31, 0x32, 0x33, 0x34
        for nid, lat, lon in ((a, 50.20, 8.60), (g, 50.25, 8.70), (b, 50.30, 8.80), (c, 50.35, 8.60)):
            self.node(nid, lat, lon)
        now = time.time()
        for i, (src, dst) in enumerate(((a, b), (a, c), (c, a))):
            self.store.enqueue_traceroute(TracerouteRecord(
                ts=now - 30 + i, from_id=src, to_id=dst, route_json=f"[{g}]", snr_towards_json="[40]",
                packet_id=4000 + 8 * i, request_id=0, gateway_id=g, source="mqtt"))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 3)
        tr = [e for e in self.payload(bot)["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 3)
        self.assertEqual(len({e["tr_color"] for e in tr}), 3, "je Traceroute eine Farbe")
        by_pair = {(e["from_id"], e["to_id"]): e["segments"][0]["lane"] for e in tr}
        # a–g teilen sich zwei Traceroutes: nebeneinander; c–g hat die dritte allein
        self.assertEqual(sorted([by_pair[(a, b)], by_pair[(a, c)]]), [0, 1])
        self.assertEqual(by_pair[(c, a)], 0)

    def test_repeated_traceroute_shows_newest_and_counts_repeats(self) -> None:
        bot, a, g, b = 0x1, 0x41, 0x42, 0x43
        for nid, lat, lon in ((a, 50.20, 8.60), (g, 50.25, 8.70), (b, 50.30, 8.80)):
            self.node(nid, lat, lon)
        now = time.time()
        for i in range(4):
            self.store.enqueue_traceroute(TracerouteRecord(
                ts=now - 200 + 50 * i, from_id=a, to_id=b, route_json=f"[{g}]", snr_towards_json="[40]",
                packet_id=5000 + i, request_id=0, gateway_id=g, source="mqtt"))
        self.wait_count("SELECT COUNT(*) FROM traceroute_paths", 4)
        tr = [e for e in self.payload(bot)["events"] if e["port"] == "TRACEROUTE"]
        self.assertEqual(len(tr), 1, "eine Linie statt vier nebeneinander")
        self.assertEqual((tr[0]["tr_repeats"], tr[0]["tr_key"]), (4, f"{a:x}-{b:x}-{5003:x}"))
        self.assertEqual([s["lane"] for s in tr[0]["segments"]], [0])

    def test_page_has_traceroute_list_and_legend(self) -> None:
        html = lb.render_lagebild_page()
        for needle in ('id="lagebild-tr-body"', "je Traceroute eine Farbe", "Traceroute-Abschnitt über MQTT", "Lücke: Hop unbekannt"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
