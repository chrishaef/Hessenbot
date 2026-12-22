#!/usr/bin/env python3
# Cluster-Kern: Funk-Interface, Heartbeat-Antwort, Key-Ansage, Replikations-Setup.
# Run: python -m pytest modules/test_cluster_core.py -q

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from modules import cluster
from modules import cluster_store as cs
from modules import service_api as sapi

TOKEN = "cluster-test-token-0123456789"


def _fake_system(iface):
    mod = types.ModuleType("modules.system")
    mod.interface1 = iface
    return mod


def _iface(*, connected=True, node_num=0xAABBCCDD, public_key="QUJDREVGR0hJSktMTU5PUFFSU1RVVldY"):
    event = threading.Event()
    if connected:
        event.set()
    iface = mock.Mock()
    iface.isConnected = event
    iface.localNode.nodeNum = node_num
    iface.getMyNodeInfo.return_value = {"num": node_num, "user": {"publicKey": public_key}}
    iface.nodesByNum = {0x11223344: {"user": {"publicKey": "ZnJvbS1yYWRpbw=="}}}
    return iface


class LocalInterfaceTests(unittest.TestCase):
    def test_no_interface_when_system_module_not_loaded(self):
        with mock.patch.dict(sys.modules):
            sys.modules.pop("modules.system", None)
            self.assertIsNone(cluster.local_interface())
            self.assertFalse(cluster.local_link_ok())
            self.assertEqual(cluster.local_node_num(), 0)
            # Der Blick ins Interface darf modules.system nicht importieren
            self.assertNotIn("modules.system", sys.modules)

    def test_interface_comes_from_modules_system(self):
        iface = _iface()
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(iface)}):
            self.assertIs(cluster.local_interface(), iface)
            self.assertTrue(cluster.local_link_ok())
            self.assertEqual(cluster.local_node_num(), 0xAABBCCDD)
            self.assertEqual(cs._my_node_id(), str(0xAABBCCDD))

    def test_link_down_when_radio_disconnected(self):
        iface = _iface(connected=False)
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(iface)}):
            self.assertFalse(cluster.local_link_ok())

    def test_interface_slot_empty(self):
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(None)}):
            self.assertFalse(cluster.local_link_ok())
            self.assertEqual(cs._my_node_id(), "")

    def test_lost_mqtt_connection_of_the_bot_counts_as_link_down(self):
        listener = types.ModuleType("modules.mqtt_listener")
        states = {
            "aus": ({"enabled": False, "running": False, "connected": False}, True),
            "verbunden": ({"enabled": True, "running": True, "connected": True}, True),
            "getrennt": ({"enabled": True, "running": True, "connected": False}, False),
            "nicht gestartet": ({"enabled": True, "running": False, "connected": False}, True),
        }
        for name, (status, expected) in states.items():
            with self.subTest(name):
                listener.status = lambda status=status: status
                mods = {"modules.system": _fake_system(_iface()), "modules.mqtt_listener": listener}
                with mock.patch.dict(sys.modules, mods):
                    self.assertIs(cluster.local_link_ok(), expected)


class NodeIdTests(unittest.TestCase):
    def test_all_spellings_give_the_same_id(self):
        for raw in ("!aabbccdd", "!AABBCCDD", " aabbccdd ", "0xAABBCCDD", "2864434397"):
            with self.subTest(raw):
                self.assertEqual(cluster.normalize_node_id(raw), "!aabbccdd")
        self.assertEqual(cluster.normalize_node_id("!1a2b"), "!00001a2b")

    def test_unusable_values_are_kept_as_typed(self):
        self.assertEqual(cluster.normalize_node_id(" slave-ffm "), "slave-ffm")
        self.assertEqual(cluster.normalize_node_id(""), "")
        self.assertEqual(cluster.normalize_node_id("0"), "0")


class SlaveRegistryTests(unittest.TestCase):
    def setUp(self):
        self._registry = cluster._slave_registry
        cluster._slave_registry = {}
        patcher = mock.patch("modules.cluster_store.save_slave_registry")
        self.save = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cluster._slave_registry = self._registry

    def test_heartbeat_sets_last_seen_and_mode(self):
        cluster.authorize_slave("!aabbccdd", "Slave FFM")
        self.save.reset_mock()
        self.assertIsNone(cluster.get_slave_registry()["!aabbccdd"]["last_seen"])
        cluster.update_slave_heartbeat("AABBCCDD", "standalone_active", "Slave FFM")
        rec = cluster.get_slave_registry()["!aabbccdd"]
        self.assertAlmostEqual(rec["last_seen"], time.time(), delta=5)
        self.assertEqual(rec["mode"], "standalone_active")
        self.assertTrue(rec["authorized"])
        # last_seen ändert sich alle 30 s und wird nicht jedes Mal gespeichert
        self.save.assert_not_called()

    def test_unknown_slave_is_listed_as_not_authorized_and_saved_once(self):
        cluster.update_slave_heartbeat("!11223344", "normal", "Slave KS")
        cluster.update_slave_heartbeat("!11223344", "normal", "Slave KS")
        rec = cluster.get_slave_registry()["!11223344"]
        self.assertFalse(rec["authorized"])
        self.assertEqual(rec["name"], "Slave KS")
        self.assertEqual(self.save.call_count, 1)
        self.assertFalse(cluster.is_slave_authorized("!11223344"))

    def test_authorizing_keeps_what_the_heartbeat_reported(self):
        cluster.update_slave_heartbeat("!11223344", "normal", "Slave KS")
        seen = cluster.get_slave_registry()["!11223344"]["last_seen"]
        rec = cluster.authorize_slave("11223344", "")
        self.assertEqual(rec["name"], "Slave KS")
        self.assertEqual(rec["last_seen"], seen)
        self.assertEqual(rec["mode"], "normal")
        self.assertTrue(cluster.is_slave_authorized("0x11223344"))

    def test_registry_copy_can_be_decorated_without_side_effects(self):
        cluster.authorize_slave("!aabbccdd", "Slave FFM")
        cluster.get_slave_registry()["!aabbccdd"]["_last_seen_str"] = "vor 5 s"
        # CouchDB lehnt Felder mit führendem Unterstrich ab
        self.assertNotIn("_last_seen_str", cluster._slave_registry["!aabbccdd"])

    def test_identity_headers_survive_non_ascii_names(self):
        config = cluster.config
        cluster.config = cluster.ClusterConfig(node_name="Hessenbot Gießen 📡")
        try:
            with mock.patch.dict(sys.modules, {"modules.system": _fake_system(_iface())}):
                headers = cluster._identity_headers()
        finally:
            cluster.config = config
        self.assertEqual(headers["X-Cluster-Node"], "!aabbccdd")
        self.assertEqual(headers["X-Cluster-Mode"], cluster.mode.value)
        headers["X-Cluster-Name"].encode("latin-1")   # als HTTP-Header sendbar
        self.assertEqual(
            cluster.decode_name_header(headers["X-Cluster-Name"]), "Hessenbot Gießen 📡"
        )
        self.assertEqual(cluster.decode_name_header("kein base64!"), "")


class PublicKeyLookupTests(unittest.TestCase):
    def test_nodedb_first_then_radio_node_list(self):
        iface = _iface()
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(iface)}):
            with mock.patch("modules.nodedb.get_node_pubkey", return_value="ZnJvbS1ub2RlZGI="):
                self.assertEqual(
                    cluster._get_node_public_key(0x11223344), "ZnJvbS1ub2RlZGI="
                )
            with mock.patch("modules.nodedb.get_node_pubkey", return_value=""):
                self.assertEqual(
                    cluster._get_node_public_key(0x11223344), "ZnJvbS1yYWRpbw=="
                )
                self.assertIsNone(cluster._get_node_public_key(0x55667788))


class KeyAnnounceTests(unittest.TestCase):
    def setUp(self):
        self._config = cluster.config
        self._send_fn = cluster._send_fn
        cluster.config = cluster.ClusterConfig(
            node_name="Hessenbot FFM", standalone_announce_channel=2
        )
        self.sent = []
        cluster._send_fn = lambda msg, channel=0: self.sent.append((msg, channel))

    def tearDown(self):
        cluster.config = self._config
        cluster._send_fn = self._send_fn

    def test_announce_uses_own_public_key(self):
        iface = _iface(public_key="QUJDREVGR0hJSktMTU5PUFFSU1RVVldY")
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(iface)}):
            cluster._do_key_announce()
        self.assertEqual(len(self.sent), 1)
        msg, channel = self.sent[0]
        self.assertEqual(channel, 2)
        self.assertIn("Hessenbot FFM", msg)
        self.assertIn("QUJDREVGR0hJSktMTU5PUFFS", msg)

    def test_no_announce_without_key_or_interface(self):
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(_iface(public_key=""))}):
            cluster._do_key_announce()
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(None)}):
            cluster._do_key_announce()
        self.assertEqual(self.sent, [])

    def test_interval_zero_disables_announce_thread(self):
        cluster.config.key_announce_interval = 0
        with mock.patch("threading.Thread") as thread:
            cluster._start_key_announce()
        thread.assert_not_called()


class ClusterPingTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        td = self._td.name
        from modules import admin_web as aw

        for name in ("alert.txt", "news.txt"):
            with open(os.path.join(td, name), "w", encoding="utf-8") as fh:
                fh.write("x")
        sapi.configure(
            enabled=True, token_hash="", env_token=TOKEN,
            log_dir=os.path.join(td, "logs"),
        )
        app = aw.create_app(
            alert_path=os.path.join(td, "alert.txt"),
            news_path=os.path.join(td, "news.txt"),
            log_dir=os.path.join(td, "logs"),
            admin_username="admin",
            admin_password="test-password-xyz",
            secret_key="unit-test-secret-key-32bytes!!",
            users_db_path=os.path.join(td, "users.db"),
        )
        app.config["TESTING"] = True
        self.client = app.test_client()

    def tearDown(self):
        sapi.configure(enabled=False, token_hash="", env_token="", log_dir="logs")
        self._td.cleanup()

    def _ping(self):
        return self.client.get(
            "/cluster/ping", headers={"Authorization": f"Bearer {TOKEN}"}
        )

    def test_ping_requires_token(self):
        self.assertEqual(self.client.get("/cluster/ping").status_code, 401)
        wrong = self.client.get(
            "/cluster/ping", headers={"Authorization": "Bearer falsch"}
        )
        self.assertEqual(wrong.status_code, 401)

    def test_ping_reports_connected_radio(self):
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(_iface())}):
            resp = self._ping()
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertIs(body["mqtt_ok"], True)

    def test_ping_reports_radio_down(self):
        iface = _iface(connected=False)
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(iface)}):
            self.assertIs(self._ping().get_json()["mqtt_ok"], False)
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(None)}):
            self.assertIs(self._ping().get_json()["mqtt_ok"], False)


class ClusterPingRegistryTests(ClusterPingTests):
    """Der Heartbeat trägt den Slave in die Liste des Masters ein."""

    def setUp(self):
        super().setUp()
        import modules.settings as st

        self._registry = cluster._slave_registry
        cluster._slave_registry = {}
        for patcher in (
            mock.patch.object(st, "cluster_role", "master"),
            mock.patch("modules.cluster_store.save_slave_registry"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        cluster._slave_registry = self._registry
        super().tearDown()

    def _ping_as(self, node, mode="normal", token=TOKEN):
        return self.client.get("/cluster/ping", headers={
            "Authorization": f"Bearer {token}",
            "X-Cluster-Node": node,
            "X-Cluster-Mode": mode,
            "X-Cluster-Name": "U2xhdmUgRkZN",   # "Slave FFM"
        })

    def test_ping_updates_the_slave_list(self):
        cluster.authorize_slave("!aabbccdd", "Slave FFM")
        self.assertEqual(self._ping_as("!aabbccdd", "standalone_active").status_code, 200)
        rec = cluster.get_slave_registry()["!aabbccdd"]
        self.assertAlmostEqual(rec["last_seen"], time.time(), delta=5)
        self.assertEqual(rec["mode"], "standalone_active")

    def test_ping_with_wrong_token_leaves_the_list_alone(self):
        self.assertEqual(self._ping_as("!aabbccdd", token="falsch").status_code, 401)
        self.assertEqual(cluster.get_slave_registry(), {})

    def test_slave_does_not_keep_a_list(self):
        import modules.settings as st

        with mock.patch.object(st, "cluster_role", "slave"):
            self.assertEqual(self._ping_as("!aabbccdd").status_code, 200)
        self.assertEqual(cluster.get_slave_registry(), {})


# Testvektor aus den Firmware-Tests (test/test_crypto, test_PKC)
PKC_PRIVATE = bytes.fromhex("a00330633e63522f8a4d81ec6d9d1e6617f6c8ffd3a4c698229537d44e522277")
PKC_PUBLIC = bytes.fromhex("db18fc50eea47f00251cb784819a3cf5fc361882597f589f0d7ff820e8064457")
PKC_FROM = 0x0929
PKC_PACKET_ID = 0x13B2D662
PKC_PAYLOAD = bytes.fromhex("40df24abfcc30a17a3d9046726099e796a1c036a792b")
PKC_PLAIN = bytes.fromhex("08011204746573744800")     # Data: Textnachricht "test"
MASTER_ID = 0x0A0B0C0D


class PkiDecryptTests(unittest.TestCase):
    def test_firmware_test_vector(self):
        plain = cluster.decrypt_pki_payload(
            PKC_PRIVATE, PKC_PUBLIC, PKC_FROM, PKC_PACKET_ID, PKC_PAYLOAD
        )
        self.assertEqual(plain, PKC_PLAIN)

    def test_wrong_key_or_tampered_packet_is_rejected(self):
        other = bytes(32 - 1) + b"\x09"
        self.assertIsNone(
            cluster.decrypt_pki_payload(PKC_PRIVATE, other, PKC_FROM, PKC_PACKET_ID, PKC_PAYLOAD)
        )
        tampered = bytes([PKC_PAYLOAD[0] ^ 1]) + PKC_PAYLOAD[1:]
        self.assertIsNone(
            cluster.decrypt_pki_payload(PKC_PRIVATE, PKC_PUBLIC, PKC_FROM, PKC_PACKET_ID, tampered)
        )
        self.assertIsNone(
            cluster.decrypt_pki_payload(PKC_PRIVATE, PKC_PUBLIC, PKC_FROM + 1, PKC_PACKET_ID, PKC_PAYLOAD)
        )
        self.assertIsNone(
            cluster.decrypt_pki_payload(PKC_PRIVATE, PKC_PUBLIC, PKC_FROM, PKC_PACKET_ID, b"kurz")
        )


class MasterDmTakeoverTests(unittest.TestCase):
    """DMs an den Master: über MQTT lesen, im Standalone-Modus beantworten."""

    def setUp(self):
        import base64

        self._saved = (cluster.config, cluster.mode, cluster._master_dm_fn)
        cluster.config = cluster.ClusterConfig(
            role=cluster.ClusterRole.SLAVE,
            master_node_id=MASTER_ID,
            master_private_key_b64=base64.b64encode(PKC_PRIVATE).decode(),
        )
        cluster.mode = cluster.ClusterMode.STANDALONE_ACTIVE
        cluster._seen_master_dms.clear()
        self.answered = []
        cluster._master_dm_fn = lambda from_id, text: self.answered.append((from_id, text))
        patcher = mock.patch.object(
            cluster, "_get_node_public_key",
            side_effect=lambda node: base64.b64encode(PKC_PUBLIC).decode() if node == PKC_FROM else None,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cluster.config, cluster.mode, cluster._master_dm_fn = self._saved
        cluster._seen_master_dms.clear()

    def _envelope(self, to=MASTER_ID, from_node=PKC_FROM, packet_id=PKC_PACKET_ID,
                  payload=PKC_PAYLOAD, gateway="!000000aa"):
        from meshtastic.protobuf import mqtt_pb2

        env = mqtt_pb2.ServiceEnvelope()
        env.channel_id = "PKI"
        env.gateway_id = gateway
        setattr(env.packet, "from", from_node)
        env.packet.to = to
        env.packet.id = packet_id
        env.packet.encrypted = payload
        env.packet.pki_encrypted = True
        return env.SerializeToString()

    def test_dm_to_master_is_answered_once(self):
        topic = "msh/EU_868/2/e/PKI/!000000aa"
        self.assertTrue(cluster.handle_mqtt_message(topic, self._envelope()))
        self.assertEqual(self.answered, [(PKC_FROM, "test")])
        # Dasselbe Paket von einem zweiten Gateway
        self.assertFalse(cluster.handle_mqtt_message(topic, self._envelope(gateway="!000000bb")))
        self.assertEqual(len(self.answered), 1)

    def test_other_packets_are_ignored(self):
        cases = {
            "an einen anderen Node": self._envelope(to=MASTER_ID + 1),
            "unbekannter Absender": self._envelope(from_node=PKC_FROM + 5),
            "nicht entschlüsselbar": self._envelope(packet_id=PKC_PACKET_ID + 1),
            "kein Protobuf": b"\xff\xff\xff",
        }
        for name, payload in cases.items():
            with self.subTest(name):
                self.assertFalse(cluster.handle_mqtt_message("t", payload))
        self.assertEqual(self.answered, [])

    def test_only_a_slave_in_standalone_mode_with_key_takes_over(self):
        cluster.mode = cluster.ClusterMode.NORMAL
        self.assertFalse(cluster.handle_mqtt_message("t", self._envelope()))
        cluster.mode = cluster.ClusterMode.STANDALONE_ACTIVE
        cluster.config.role = cluster.ClusterRole.MASTER
        self.assertFalse(cluster.handle_mqtt_message("t", self._envelope()))
        cluster.config.role = cluster.ClusterRole.SLAVE
        cluster.config.master_private_key_b64 = ""
        self.assertFalse(cluster.handle_mqtt_message("t", self._envelope()))
        self.assertEqual(self.answered, [])

    def test_master_key_is_not_touched_in_normal_operation(self):
        # Im Normalbetrieb wird nicht einmal versucht zu entschlüsseln
        cluster.mode = cluster.ClusterMode.NORMAL
        with mock.patch.object(cluster, "decrypt_pki_payload") as decrypt, mock.patch.object(
            cluster, "decrypt_master_dm"
        ) as decrypt_dm:
            self.assertFalse(cluster.handle_mqtt_message("t", self._envelope()))
            self.assertFalse(cluster.should_intercept({"to": MASTER_ID, "from": PKC_FROM}))
        decrypt.assert_not_called()
        decrypt_dm.assert_not_called()
        self.assertEqual(self.answered, [])

    def test_key_announce_never_uses_the_master_key(self):
        # Die Ansage nennt den eigenen Schlüssel des Slave-Funkgeräts
        sent = []
        send_fn = cluster._send_fn
        cluster._send_fn = lambda msg, channel=0: sent.append(msg)
        own_key = "RUlHRU5FUi1TQ0hMVUVTU0VMLURFUy1TTEFWRVM="
        try:
            with mock.patch.dict(sys.modules, {"modules.system": _fake_system(_iface(public_key=own_key))}):
                cluster._do_key_announce()
        finally:
            cluster._send_fn = send_fn
        self.assertEqual(len(sent), 1)
        self.assertIn(own_key[:24], sent[0])
        self.assertNotIn(cluster.config.master_private_key_b64[:16], sent[0])

    def _trace_line(self, to=MASTER_ID, from_node=PKC_FROM, packet_id=PKC_PACKET_ID):
        import json

        return json.dumps({
            "id": packet_id, "time_ms": 1234.0, "timestamp": 1766400000, "to": to,
            "from": from_node, "channel": 0, "want_ack": True, "rssi": -97, "snr": 6.25,
            "size": len(PKC_PAYLOAD), "bytes": PKC_PAYLOAD.hex(),
        }).encode() + b"\n"

    def test_dm_arrives_from_the_radio_trace_without_any_network(self):
        from modules import cluster_trace

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "packets.json")
            with open(path, "wb") as fh:
                fh.write(self._trace_line())                    # von vor dem Start
            follower = cluster_trace.TraceFollower(path, cluster.handle_raw_packet)
            self.assertEqual(follower.read_new(), 0)            # Altbestand wird nicht nachgeholt
            self.assertEqual(self.answered, [])
            with open(path, "ab") as fh:
                fh.write(self._trace_line(to=MASTER_ID + 1))    # an jemand anderen
                fh.write(b'{"id":1,"from":2,"to":3,"type":"text","payload":{"text":"x"}}\n')
                fh.write(b"kein json\n")
                fh.write(self._trace_line())
            self.assertEqual(follower.read_new(), 2)            # zwei Paketzeilen
            self.assertEqual(self.answered, [(PKC_FROM, "test")])
            # Dieselbe DM zusätzlich über den Broker: keine zweite Antwort
            self.assertFalse(cluster.handle_mqtt_message("t", self._envelope()))
            self.assertEqual(len(self.answered), 1)
            follower._close()

    def test_trace_survives_truncation_rotation_and_split_lines(self):
        from modules import cluster_trace

        seen = []
        handler = lambda f, t, i, payload, ch: seen.append(i)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "packets.json")
            open(path, "wb").close()
            follower = cluster_trace.TraceFollower(path, handler)
            follower.read_new()
            line = self._trace_line(packet_id=1)
            with open(path, "ab") as fh:
                fh.write(line[:20])                             # Zeile noch nicht fertig
            self.assertEqual(follower.read_new(), 0)
            with open(path, "ab") as fh:
                fh.write(line[20:])
            self.assertEqual(follower.read_new(), 1)
            with open(path, "ab") as fh:
                fh.write(self._trace_line(packet_id=5))
            self.assertEqual(follower.read_new(), 1)
            # logrotate copytruncate: Datei wird geleert und weiter beschrieben
            with open(path, "wb") as fh:
                fh.write(self._trace_line(packet_id=2))
            self.assertEqual(follower.read_new(), 1)
            self.assertEqual(seen, [1, 5, 2])
            if os.name != "nt":      # Windows lässt das Umbenennen offener Dateien nicht zu
                # Datei ersetzt (umbenannt + neu angelegt): die neue wird von vorn gelesen
                os.replace(path, path + ".1")
                with open(path, "wb") as fh:
                    fh.write(self._trace_line(packet_id=3))
                self.assertEqual(follower.read_new(), 1)
                with open(path, "ab") as fh:
                    fh.write(self._trace_line(packet_id=4))
                self.assertEqual(follower.read_new(), 1)
                self.assertEqual(seen, [1, 5, 2, 3, 4])
            follower._close()

    def test_missing_trace_file_is_reported_and_picked_up_later(self):
        from modules import cluster_trace

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "packets.json")
            follower = cluster_trace.TraceFollower(path, lambda *a: None)
            self.assertEqual(follower.read_new(), 0)
            self.assertFalse(follower.stats["open"])
            self.assertTrue(follower.stats["error"])
            open(path, "wb").close()
            follower.read_new()
            self.assertTrue(follower.stats["open"])
            follower._close()

    def test_listener_passes_every_message_to_the_hook(self):
        from modules import mqtt_listener

        seen = []
        hook = lambda topic, payload: seen.append((topic, payload))
        boom = mock.Mock(side_effect=RuntimeError("kaputt"))
        with mock.patch.object(mqtt_listener, "message_hooks", [boom, hook]):
            listener = mqtt_listener.MqttTracerouteListener.__new__(mqtt_listener.MqttTracerouteListener)
            listener.stats = {"messages": 0, "last_message_ts": 0}
            with mock.patch.object(mqtt_listener, "decode_traceroute_envelope", return_value=None), \
                 mock.patch.object(mqtt_listener.MqttTracerouteListener, "channel_keys", return_value=[]):
                listener.handle_message("msh/x/2/e/PKI/!aa", b"abc")
        self.assertEqual(seen, [("msh/x/2/e/PKI/!aa", b"abc")])   # trotz Fehler im ersten Hook
        boom.assert_called_once()


class MqttHeartbeatTests(unittest.TestCase):
    """Zweiter Heartbeat-Weg: Der Master meldet sich signiert über MQTT."""

    def setUp(self):
        self._saved = (cluster.config, cluster.mode, dict(cluster._mqtt_heartbeat),
                       cluster._master_via_mqtt_only)
        cluster._mqtt_heartbeat.update(at=0.0, ts=0.0, link_ok=True)
        cluster._master_via_mqtt_only = False
        self.listener = types.ModuleType("modules.mqtt_listener")
        self.listener.root_topic = lambda: "msh/EU_868"
        self.listener.status = lambda: {"enabled": True, "running": True, "connected": True}
        self.published = []
        self.listener.publish = lambda topic, payload: self.published.append((topic, payload)) or True
        patcher = mock.patch.dict(sys.modules, {
            "modules.mqtt_listener": self.listener,
            "modules.system": _fake_system(_iface(node_num=MASTER_ID)),
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cluster.config, cluster.mode, saved, cluster._master_via_mqtt_only = self._saved
        cluster._mqtt_heartbeat.update(saved)

    def _master(self, token="geheimes-token"):
        cluster.config = cluster.ClusterConfig(
            role=cluster.ClusterRole.MASTER, api_token=token, node_name="Master"
        )

    def _slave(self, token="geheimes-token", master_id=MASTER_ID):
        cluster.config = cluster.ClusterConfig(
            role=cluster.ClusterRole.SLAVE, api_token=token, master_node_id=master_id,
            heartbeat_interval=30,
        )

    def _heartbeat(self, now=1000.0, token="geheimes-token"):
        self._master(token)
        return cluster.build_mqtt_heartbeat(now)

    def test_master_publishes_on_its_own_topic(self):
        self._master()
        self.assertTrue(cluster.publish_mqtt_heartbeat())
        topic, payload = self.published[0]
        self.assertEqual(topic, "msh/EU_868/hessenbot/cluster")
        # Nicht unter den Mesh-Topics, die Funkgeräte abonnieren
        self.assertNotIn("/2/e/", topic)
        import json

        msg = json.loads(payload)
        self.assertEqual(msg["node"], f"!{MASTER_ID:08x}")
        self.assertIs(msg["link_ok"], True)

    def test_nothing_is_published_without_token_or_connection(self):
        self._master(token="")
        self.assertFalse(cluster.publish_mqtt_heartbeat())
        self._master()
        self.listener.root_topic = lambda: ""          # Mithörer läuft nicht
        self.assertFalse(cluster.publish_mqtt_heartbeat())
        self.assertEqual(self.published, [])

    def test_slave_accepts_only_a_fresh_heartbeat_signed_with_the_cluster_token(self):
        import json

        good = self._heartbeat(now=1000.0)
        self._slave()
        self.assertTrue(cluster.accept_mqtt_heartbeat(good, now=1001.0))
        self.assertFalse(cluster.accept_mqtt_heartbeat(good, now=1002.0))       # Wiederholung
        forged = json.loads(self._heartbeat(now=1010.0))
        forged["link_ok"] = not forged["link_ok"]                               # verändert
        self._slave()
        self.assertFalse(cluster.accept_mqtt_heartbeat(json.dumps(forged).encode(), now=1011.0))
        other = self._heartbeat(now=1020.0, token="anderes-token")
        self._slave()
        self.assertFalse(cluster.accept_mqtt_heartbeat(other, now=1021.0))
        old = self._heartbeat(now=1030.0)
        self._slave()
        self.assertFalse(cluster.accept_mqtt_heartbeat(old, now=1030.0 + 301))  # zu alt
        self.assertFalse(cluster.accept_mqtt_heartbeat(b"kein json", now=1031.0))
        late = self._heartbeat(now=1040.0)
        self._slave(master_id=MASTER_ID + 1)                                    # fremder Master
        self.assertFalse(cluster.accept_mqtt_heartbeat(late, now=1041.0))

    def test_heartbeat_goes_stale_after_two_and_a_half_intervals(self):
        payload = self._heartbeat(now=1000.0)
        self._slave()
        self.assertIsNone(cluster.mqtt_heartbeat_fresh(now=1000.0))
        cluster.accept_mqtt_heartbeat(payload, now=1000.0)
        self.assertIs(cluster.mqtt_heartbeat_fresh(now=1000.0 + 74), True)
        self.assertIsNone(cluster.mqtt_heartbeat_fresh(now=1000.0 + 76))

    def test_no_takeover_while_the_master_is_still_heard_over_mqtt(self):
        now = time.time()
        payload = self._heartbeat(now=now)
        self._slave()
        with mock.patch.object(cluster.requests, "get", side_effect=OSError("VPN weg")):
            self.assertEqual(cluster._ping_master(), (False, True))             # ohne MQTT: Ausfall
            self.assertTrue(cluster.handle_mqtt_message("msh/EU_868/hessenbot/cluster", payload) is False)
            with self.assertLogs(cluster.logger, level="WARNING") as logs:
                self.assertEqual(cluster._ping_master(), (True, True))
            self.assertIn("keine Übernahme", logs.output[0])
            # Meldet der Master seine Funkanbindung als gestört, zählt das als Ausfall
            cluster._mqtt_heartbeat["link_ok"] = False
            self.assertEqual(cluster._ping_master(), (True, False))

    def test_heartbeat_on_other_topics_is_ignored(self):
        payload = self._heartbeat(now=time.time())
        self._slave()
        cluster.handle_mqtt_message("msh/EU_868/2/e/LongFast/!aa", payload)
        self.assertIsNone(cluster.mqtt_heartbeat_fresh())

    def test_listener_subscribes_extra_topics_and_publishes_only_when_connected(self):
        import importlib

        with mock.patch.dict(sys.modules):
            sys.modules.pop("modules.mqtt_listener", None)
            real = importlib.import_module("modules.mqtt_listener")
            listener = real.MqttTracerouteListener({"root": "msh/EU_868", "host": "h", "port": 1883})
            client = mock.Mock()
            with mock.patch.object(real, "extra_topics", ["{root}/hessenbot/cluster"]):
                listener._on_connect(client, None, None, 0)
            topics = [call.args[0] for call in client.subscribe.call_args_list]
            self.assertEqual(topics, ["msh/EU_868/2/e/#", "msh/EU_868/hessenbot/cluster"])
            listener._client = client
            with mock.patch.object(real, "_listener", listener):
                self.assertEqual(real.root_topic(), "msh/EU_868")
                self.assertTrue(real.publish("msh/EU_868/hessenbot/cluster", b"x"))
                client.publish.assert_called_once_with(
                    "msh/EU_868/hessenbot/cluster", b"x", qos=0, retain=False
                )
                listener.stats["connected"] = False
                self.assertFalse(real.publish("t", b"x"))
            with mock.patch.object(real, "_listener", None):
                self.assertEqual(real.root_topic(), "")
                self.assertFalse(real.publish("t", b"x"))


class MasterKeyTransferTests(unittest.TestCase):
    def setUp(self):
        self._saved = (cluster.config, cluster.mode)

    def tearDown(self):
        cluster.config, cluster.mode = self._saved

    def test_master_reads_its_key_from_the_radio(self):
        import base64

        iface = _iface()
        iface.localNode.localConfig.security.private_key = PKC_PRIVATE
        cluster.config = cluster.ClusterConfig(role=cluster.ClusterRole.MASTER)
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(iface)}):
            self.assertEqual(base64.b64decode(cluster.own_private_key_b64()), PKC_PRIVATE)
            # Die Umgebungsvariable hat Vorrang
            cluster.config.master_private_key_b64 = "QUJD"
            self.assertEqual(cluster.own_private_key_b64(), "QUJD")
        cluster.config.master_private_key_b64 = ""
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(None)}):
            self.assertEqual(cluster.own_private_key_b64(), "")

    def test_key_document_carries_the_master_id(self):
        couch = mock.Mock()
        couch.put.return_value = True
        with mock.patch.object(cs, "_get_client", return_value=couch):
            self.assertTrue(cs.store_master_key_for_slave("!aabbccdd", "QUJD", MASTER_ID))
        db, doc_id, doc = couch.put.call_args[0]
        self.assertEqual((db, doc_id), ("hessenbot_keys", "masterkey_!aabbccdd"))
        self.assertEqual(doc["target_slave"], "!aabbccdd")
        self.assertEqual(doc["master_node_id"], MASTER_ID)

    def test_slave_takes_key_and_master_id_from_its_couchdb(self):
        import base64

        key_b64 = base64.b64encode(PKC_PRIVATE).decode()
        cluster.config = cluster.ClusterConfig(role=cluster.ClusterRole.SLAVE)
        doc = {"key_b64": key_b64, "master_node_id": MASTER_ID}
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(_iface())}), \
             mock.patch("modules.cluster_store.fetch_master_key_doc", return_value=None) as fetch:
            self.assertFalse(cluster.refresh_master_key())          # noch nicht repliziert
            fetch.assert_called_once_with("!aabbccdd")
            fetch.return_value = doc
            self.assertTrue(cluster.refresh_master_key())
            self.assertEqual(cluster.config.master_private_key, PKC_PRIVATE)
            self.assertEqual(cluster.config.master_node_id, MASTER_ID)
            fetch.reset_mock()
            self.assertTrue(cluster.refresh_master_key())           # fragt nicht erneut
            fetch.assert_not_called()

    def test_environment_values_are_not_overwritten(self):
        cluster.config = cluster.ClusterConfig(
            role=cluster.ClusterRole.SLAVE, master_node_id=77, master_private_key_b64="",
        )
        doc = {"key_b64": "QUJD", "master_node_id": MASTER_ID}
        with mock.patch.dict(sys.modules, {"modules.system": _fake_system(_iface())}), \
             mock.patch("modules.cluster_store.fetch_master_key_doc", return_value=doc):
            cluster.refresh_master_key()
        self.assertEqual(cluster.config.master_node_id, 77)
        self.assertEqual(cluster.config.master_private_key_b64, "QUJD")

    def test_takeover_status_names_what_is_missing(self):
        cluster.config = cluster.ClusterConfig(role=cluster.ClusterRole.SLAVE)
        listener = types.ModuleType("modules.mqtt_listener")
        listener.status = lambda: {"enabled": False}
        with mock.patch.dict(sys.modules, {"modules.mqtt_listener": listener}):
            ready, missing = cluster.interception_status()
            self.assertFalse(ready)
            self.assertEqual(len(missing), 3)
            cluster.config.master_node_id = MASTER_ID
            cluster.config.master_private_key_b64 = "QUJD"
            listener.status = lambda: {"enabled": True, "connected": True}
            self.assertEqual(cluster.interception_status(), (True, []))
            # Ohne Broker genügt die Trace-Datei des eigenen Funkgeräts
            listener.status = lambda: {"enabled": False}
            ready, missing = cluster.interception_status()
            self.assertFalse(ready)
            self.assertIn("HESSENBOT_RADIO_TRACE_FILE", missing[0])
            trace = types.ModuleType("modules.cluster_trace")
            trace.status = lambda: {"configured": True, "open": True}
            with mock.patch.dict(sys.modules, {"modules.cluster_trace": trace}):
                self.assertEqual(cluster.interception_status(), (True, []))
                trace.status = lambda: {"configured": True, "open": False}
                cluster.config.radio_trace_file = "/var/log/meshtasticd/packets.json"
                ready, missing = cluster.interception_status()
                self.assertFalse(ready)
                self.assertIn("nicht lesbar", missing[0])


class _RecordingCouch:
    def __init__(self, reject=()):
        self.docs = {}
        self.ensured = []
        self.reject = set(reject)

    def ping(self):
        return True

    def ensure_db(self, name):
        self.ensured.append(name)

    def all_docs(self, db):
        return [dict(doc, _id=doc_id) for doc_id, doc in self.docs.items()]

    def delete(self, db, doc_id):
        return self.docs.pop(doc_id, None) is not None

    def setup_replication(self, source, target, rep_id, continuous=True, selector=None):
        if rep_id in self.reject:
            return False
        self.docs[rep_id] = {"source": source, "target": target, "selector": selector}
        return True


class ReplicationSetupTests(unittest.TestCase):
    def setUp(self):
        self._config = cluster.config
        cluster.config = cluster.ClusterConfig(couch_user="admin", couch_pass="m@ster:pw")

    def tearDown(self):
        cluster.config = self._config

    def test_endpoints_are_full_urls_with_auth_objects(self):
        couch = _RecordingCouch()
        with mock.patch.object(cs, "_get_client", return_value=couch):
            cs.setup_slave_replication(
                "http://10.8.0.2:5984/", "admin", "sl@ve/pw", "!aabbccdd"
            )
        # 10 Datenbanken in beide Richtungen + Keys nur Master → Slave
        self.assertEqual(len(couch.docs), 21)
        self.assertEqual(len(cs._REPLICATED_DBS), 10)
        push = couch.docs["push_aabbccdd_hessenbot_bbs_dm"]
        pull = couch.docs["pull_aabbccdd_hessenbot_bbs_dm"]
        local = {
            "url": "http://127.0.0.1:5984/hessenbot_bbs_dm",
            "auth": {"basic": {"username": "admin", "password": "m@ster:pw"}},
        }
        remote = {
            "url": "http://10.8.0.2:5984/hessenbot_bbs_dm",
            "auth": {"basic": {"username": "admin", "password": "sl@ve/pw"}},
        }
        self.assertEqual(push["source"], local)
        self.assertEqual(push["target"], remote)
        self.assertEqual(pull["source"], remote)
        self.assertEqual(pull["target"], local)
        # CouchDB 3 lehnt blanke lokale Datenbanknamen ab
        for doc in couch.docs.values():
            for end in (doc["source"], doc["target"]):
                self.assertTrue(end["url"].startswith("http://"))
                self.assertNotIn("@", end["url"])

    def test_key_replication_is_limited_to_the_slave(self):
        couch = _RecordingCouch()
        with mock.patch.object(cs, "_get_client", return_value=couch):
            cs.setup_slave_replication("http://10.8.0.2:5984", "admin", "pw", "!aabbccdd")
        keys = couch.docs["keys_aabbccdd"]
        self.assertEqual(keys["selector"], {"target_slave": "!aabbccdd"})
        self.assertTrue(keys["source"]["url"].endswith("/hessenbot_keys"))
        self.assertNotIn("pull_aabbccdd_hessenbot_keys", couch.docs)

    def test_rejected_documents_raise(self):
        couch = _RecordingCouch(reject={"pull_aabbccdd_hessenbot_bbs"})
        with mock.patch.object(cs, "_get_client", return_value=couch):
            with self.assertRaises(RuntimeError) as ctx:
                cs.setup_slave_replication("http://10.8.0.2:5984", "admin", "pw", "!aabbccdd")
        self.assertIn("pull_aabbccdd_hessenbot_bbs", str(ctx.exception))

    def test_removing_a_slave_deletes_only_its_replication(self):
        couch = _RecordingCouch()
        with mock.patch.object(cs, "_get_client", return_value=couch):
            cs.setup_slave_replication("http://10.8.0.2:5984", "admin", "pw", "!aabbccdd")
            cs.setup_slave_replication("http://10.8.0.3:5984", "admin", "pw", "!11223344")
            couch.docs["_design/_replicator"] = {}
            self.assertEqual(cs.remove_slave_replication("!aabbccdd"), 21)
        self.assertEqual(len(couch.docs), 22)
        self.assertFalse([d for d in couch.docs if "aabbccdd" in d])
        self.assertIn("_design/_replicator", couch.docs)

    def test_new_databases_get_replication_for_existing_slaves(self):
        # Stand vor dem Update: ein Slave mit Replikation für fünf Datenbanken
        couch = _RecordingCouch()
        old = cs._REPLICATED_DBS[:5]
        with mock.patch.object(cs, "_get_client", return_value=couch):
            cs.setup_slave_replication("http://10.8.0.2:5984", "admin", "sl@ve", "!aabbccdd", old)
            self.assertEqual(len(couch.docs), 11)
            self.assertEqual(cs.ensure_replication_complete(), 10)
            self.assertEqual(cs.ensure_replication_complete(), 0)     # nichts doppelt
        self.assertEqual(len(couch.docs), 21)
        push = couch.docs["push_aabbccdd_hessenbot_polls"]
        pull = couch.docs["pull_aabbccdd_hessenbot_polls"]
        self.assertEqual(push["source"]["url"], "http://127.0.0.1:5984/hessenbot_polls")
        self.assertEqual(push["target"]["url"], "http://10.8.0.2:5984/hessenbot_polls")
        self.assertEqual(push["target"]["auth"]["basic"]["password"], "sl@ve")
        self.assertEqual(pull["source"], push["target"])
        self.assertEqual(pull["target"], push["source"])

    def test_init_creates_system_databases(self):
        couch = _RecordingCouch()
        with mock.patch.object(cs, "_get_client", return_value=couch):
            self.assertTrue(cs.init_databases())
        self.assertEqual(couch.ensured[:2], ["_users", "_replicator"])
        self.assertIn("hessenbot_bbs_dm", couch.ensured)


if __name__ == "__main__":
    unittest.main()
