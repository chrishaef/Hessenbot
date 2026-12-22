#!/usr/bin/env python3
# Cluster-Kern: Funk-Interface, Heartbeat-Antwort, Key-Ansage, Replikations-Setup.
# Run: python -m pytest modules/test_cluster_core.py -q

from __future__ import annotations

import os
import sys
import tempfile
import threading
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


class _RecordingCouch:
    def __init__(self, reject=()):
        self.docs = {}
        self.ensured = []
        self.reject = set(reject)

    def ping(self):
        return True

    def ensure_db(self, name):
        self.ensured.append(name)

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
        # 5 Datenbanken in beide Richtungen + Keys nur Master → Slave
        self.assertEqual(len(couch.docs), 11)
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

    def test_init_creates_system_databases(self):
        couch = _RecordingCouch()
        with mock.patch.object(cs, "_get_client", return_value=couch):
            self.assertTrue(cs.init_databases())
        self.assertEqual(couch.ensured[:2], ["_users", "_replicator"])
        self.assertIn("hessenbot_bbs_dm", couch.ensured)


if __name__ == "__main__":
    unittest.main()
