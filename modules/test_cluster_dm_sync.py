#!/usr/bin/env python3
# Tests für die Cluster-Replikation der BBS-DM-Queue (hessenbot_bbs_dm).
# Run: python -m unittest modules.test_cluster_dm_sync -q
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class FakeCouch:
    """In-memory stand-in for cluster_store.CouchDB."""

    def __init__(self):
        self.dbs = {"hessenbot_bbs_dm": {}}

    def all_docs(self, db):
        return [dict(d) for d in self.dbs.get(db, {}).values()]

    def put(self, db, doc_id, doc):
        stored = dict(doc)
        stored["_id"] = doc_id
        self.dbs.setdefault(db, {})[doc_id] = stored
        return True

    def post(self, db, doc):
        doc_id = f"auto_{len(self.dbs.setdefault(db, {}))}"
        return doc_id if self.put(db, doc_id, doc) else None


class ClusterDmSyncTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)

        import modules.bbstools as bbs
        import modules.cluster_store as cs

        self.bbs = bbs
        self.cs = cs
        self.couch = FakeCouch()
        self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]
        cs._dm_seen_keys = set()

        self._patches = [
            mock.patch.object(cs, "_get_client", return_value=self.couch),
            mock.patch.object(cs, "_my_node_id", return_value="1111"),
            mock.patch.object(
                bbs, "_bbs_ack_settings", return_value=(True, 900, 5, 7200, True)
            ),
            mock.patch.object(bbs, "_notify_sender"),
            mock.patch.object(bbs, "node_known_in_nodedb", return_value=False),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.cs._dm_seen_keys = set()
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def _docs(self):
        return self.couch.dbs["hessenbot_bbs_dm"]

    def test_push_new_local_entry(self):
        self.bbs.bbs_post_dm(1001, "hallo welt", 2002, require_user_ack=True)
        self.cs._sync_bbs_dm()
        docs = list(self._docs().values())
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["to"], 1001)
        self.assertEqual(docs[0]["state"], self.bbs.DM_STATE_QUEUED)
        self.assertTrue(docs[0]["dm_key"].startswith("id_"))
        self.assertEqual(docs[0]["origin_node"], "1111")

    def test_pull_remote_entry_into_local_queue(self):
        self.couch.put("hessenbot_bbs_dm", "dm_id_beef", {
            "dm_key": "id_beef", "to": 3003, "body": "remote mail", "from": 4004,
            "require_user_ack": True, "state": "queued", "created_at": 1.0,
            "last_attempt_at": None, "attempt_count": 0, "mesh_acked": None,
            "user_acked": False, "msg_id": "beef", "notify_sender": True,
            "notified_unknown_target": False, "origin_node": "9999",
        })
        self.cs._sync_bbs_dm()
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        entry = self.bbs.bbs_dm[1]
        self.assertEqual(self.bbs.dm_to(entry), 3003)
        self.assertEqual(self.bbs.dm_msg_id(entry), "beef")
        self.assertIsNone(entry["mesh_request_id"])

    def test_private_flag_and_bell_survive_replication(self):
        # Push: Sichtbarkeit und Glocke stehen im replizierten Dokument
        self.bbs.bbs_post_dm(1001, "nicht oeffentlich", 2002, require_user_ack=True)
        self.bbs.bbs_dm[1]["public"] = False
        self.bbs.bbs_dm[1]["alert_bell"] = True
        self.cs._sync_bbs_dm()
        doc = list(self._docs().values())[0]
        self.assertIs(doc["public"], False)
        self.assertIs(doc["alert_bell"], True)

        # Pull auf einem anderen Knoten: die DM bleibt nicht oeffentlich
        self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]
        self.cs._dm_seen_keys = set()
        self.cs._sync_bbs_dm()
        self.assertEqual(len(self.bbs.bbs_dm), 2)
        self.assertIs(self.bbs.bbs_dm[1]["public"], False)
        self.assertIs(self.bbs.bbs_dm[1]["alert_bell"], True)

    def test_pull_of_legacy_doc_keeps_default_visibility(self):
        # Dokument eines aelteren Knotens ohne die neuen Felder
        self.couch.put("hessenbot_bbs_dm", "dm_id_f00d", {
            "dm_key": "id_f00d", "to": 3003, "body": "alte mail", "from": 4004,
            "require_user_ack": True, "state": "queued", "created_at": 5.0,
            "attempt_count": 0, "msg_id": "f00d",
        })
        self.cs._sync_bbs_dm()
        entry = self.bbs.bbs_dm[1]
        self.assertIs(entry["public"], True)
        self.assertIs(entry["alert_bell"], False)
        self.assertEqual(entry["status_changed_at"], 5.0)

    def test_pull_skips_terminal_and_resets_delivering(self):
        for state, key in (("acked", "id_dead"), ("delivering", "id_cafe")):
            self.couch.put("hessenbot_bbs_dm", f"dm_{key}", {
                "dm_key": key, "to": 5005, "body": f"mail {state}", "from": 6006,
                "require_user_ack": True, "state": state, "created_at": 1.0,
                "attempt_count": 1, "msg_id": key[3:],
            })
        self.cs._sync_bbs_dm()
        bodies = [self.bbs.dm_body(e) for e in self.bbs.bbs_dm[1:]]
        self.assertEqual(bodies, ["mail delivering"])
        self.assertEqual(self.bbs.bbs_dm[1]["state"], self.bbs.DM_STATE_QUEUED)

    def test_vanished_local_entry_closes_remote_doc(self):
        self.bbs.bbs_post_dm(1001, "wird zugestellt", 2002, require_user_ack=True)
        self.cs._sync_bbs_dm()  # push + remember key
        self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]  # delivered locally
        self.cs._sync_bbs_dm()
        docs = list(self._docs().values())
        self.assertEqual(docs[0]["state"], "closed")
        self.assertEqual(docs[0]["closed_by"], "1111")
        # And a later round must not pull the closed doc back in
        self.cs._dm_seen_keys = set()
        self.cs._sync_bbs_dm()
        self.assertEqual(len(self.bbs.bbs_dm), 1)

    def test_state_advance_pushed_to_remote(self):
        self.bbs.bbs_post_dm(1001, "ack mail", 2002, require_user_ack=True)
        self.cs._sync_bbs_dm()
        self.bbs.bbs_dm[1]["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        self.bbs.bbs_dm[1]["mesh_acked"] = True
        self.bbs.bbs_dm[1]["attempt_count"] = 1
        self.cs._sync_bbs_dm()
        docs = list(self._docs().values())
        self.assertEqual(docs[0]["state"], self.bbs.DM_STATE_AWAITING_USER_ACK)
        self.assertTrue(docs[0]["mesh_acked"])
        self.assertEqual(docs[0]["attempt_count"], 1)

    # --- Zustellstand von anderen Knoten übernehmen -------------------------

    def _queue_and_share(self, require_user_ack=True):
        """A DM this node holds and has already pushed; returns (entry, doc)."""
        self.bbs.bbs_post_dm(1001, "geteilte mail", 2002, require_user_ack=require_user_ack)
        self.cs._sync_bbs_dm()
        return self.bbs.bbs_dm[1], list(self._docs().values())[0]

    def test_delivery_elsewhere_marks_local_copy_delivered(self):
        entry, doc = self._queue_and_share(require_user_ack=False)
        doc.update(state="delivered", attempt_count=1, delivered_at=123.0, mesh_acked=True)
        self._docs()[doc["_id"]] = doc
        self.cs._sync_bbs_dm()
        self.assertEqual(entry["state"], self.bbs.DM_STATE_DELIVERED)
        self.assertEqual(entry["delivered_at"], 123.0)
        self.assertEqual(entry["attempt_count"], 1)
        # Bleibt für die 24-h-Anzeige erhalten, wird aber nicht mehr zugestellt
        self.assertIn(entry, self.bbs.bbs_dm)
        self.assertFalse(self.bbs.bbs_check_dm(1001))

    def test_ack_wait_elsewhere_is_copied(self):
        entry, doc = self._queue_and_share()
        doc.update(state="awaiting_user_ack", attempt_count=2, last_attempt_at=500.0)
        self._docs()[doc["_id"]] = doc
        self.cs._sync_bbs_dm()
        self.assertEqual(entry["state"], self.bbs.DM_STATE_AWAITING_USER_ACK)
        self.assertEqual(entry["attempt_count"], 2)
        self.assertEqual(entry["last_attempt_at"], 500.0)

    def test_close_or_expiry_elsewhere_removes_local_copy(self):
        for state in ("closed", "expired"):
            with self.subTest(state=state):
                self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]
                self._docs().clear()
                self.cs._dm_seen_keys = set()
                entry, doc = self._queue_and_share()
                doc.update(state=state)
                self._docs()[doc["_id"]] = doc
                self.cs._sync_bbs_dm()
                self.assertNotIn(entry, self.bbs.bbs_dm)
                # Die nächste Runde holt sie nicht zurück und ändert das Dokument nicht
                self.cs._sync_bbs_dm()
                self.assertEqual(len(self.bbs.bbs_dm), 1)
                self.assertEqual(list(self._docs().values())[0]["state"], state)

    def test_send_in_flight_elsewhere_stays_queued_here(self):
        entry, doc = self._queue_and_share()
        doc.update(state="delivering", attempt_count=1, last_attempt_at=500.0)
        self._docs()[doc["_id"]] = doc
        self.cs._sync_bbs_dm()
        self.assertEqual(entry["state"], self.bbs.DM_STATE_QUEUED)
        self.assertEqual(entry["attempt_count"], 1)

    def test_local_progress_wins_over_older_remote_state(self):
        entry, doc = self._queue_and_share()
        entry["state"] = self.bbs.DM_STATE_ACKED
        entry["user_acked"] = True
        doc.update(state="awaiting_user_ack", attempt_count=3)
        self._docs()[doc["_id"]] = doc
        self.cs._sync_bbs_dm()
        self.assertEqual(entry["state"], self.bbs.DM_STATE_ACKED)
        self.assertEqual(list(self._docs().values())[0]["state"], self.bbs.DM_STATE_ACKED)

    def test_more_attempts_do_not_reopen_a_finished_dm(self):
        # Lokal noch offen mit vielen Versuchen, woanders schon bestätigt
        entry, doc = self._queue_and_share()
        entry["state"] = self.bbs.DM_STATE_AWAITING_USER_ACK
        entry["attempt_count"] = 4
        doc.update(state="acked", attempt_count=1, user_acked=True)
        self._docs()[doc["_id"]] = doc
        self.cs._sync_bbs_dm()
        self.assertEqual(list(self._docs().values())[0]["state"], "acked")
        self.assertEqual(entry["state"], self.bbs.DM_STATE_ACKED)
        self.assertTrue(entry["user_acked"])


class ClusterDmDeliveryRuleTests(unittest.TestCase):
    """Im Cluster stellt der Master zu; ein Slave erst im Standalone-Modus."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)

        import modules.bbstools as bbs
        import modules.cluster as cluster

        self.bbs = bbs
        self.cluster = cluster
        self._config, self._mode = cluster.config, cluster.mode
        self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]
        self._patches = [
            mock.patch.object(bbs, "_bbs_ack_settings", return_value=(True, 900, 5, 7200, True)),
            mock.patch.object(bbs, "_notify_sender"),
            mock.patch.object(bbs, "bbs_dm_record_ui_status"),
            mock.patch.object(bbs, "bbs_dm_record_ui_message"),
            mock.patch.object(bbs, "node_known_in_nodedb", return_value=True),
            mock.patch.object(bbs, "_send_dm_to_recipient", return_value=True),
        ]
        self.send = None
        for p in self._patches:
            started = p.start()
            if p.attribute == "_send_dm_to_recipient":
                self.send = started

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.cluster.config, self.cluster.mode = self._config, self._mode
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def _as(self, role, mode="normal"):
        self.cluster.config = self.cluster.ClusterConfig(role=self.cluster.ClusterRole(role))
        self.cluster.mode = self.cluster.ClusterMode(mode)

    def _queue(self, require_user_ack=False):
        self.bbs.bbs_post_dm(1001, "hallo", 2002, require_user_ack=require_user_ack)
        return self.bbs.bbs_dm[-1]

    def test_slave_on_standby_does_not_deliver(self):
        self._as("slave")
        entry = self._queue()
        self.assertEqual(self.bbs.bbs_try_deliver_for_node(1001), "cluster_standby")
        self.send.assert_not_called()
        self.assertEqual(entry["state"], self.bbs.DM_STATE_QUEUED)
        self.assertEqual(entry["attempt_count"], 0)

    def test_slave_in_standalone_mode_delivers(self):
        self._as("slave", "standalone_active")
        entry = self._queue()
        self.assertEqual(self.bbs.bbs_try_deliver_for_node(1001), "delivered")
        self.send.assert_called_once()
        self.assertEqual(entry["state"], self.bbs.DM_STATE_DELIVERED)

    def test_master_and_single_bot_deliver(self):
        for role in ("master", "standalone"):
            with self.subTest(role=role):
                self.bbs.bbs_dm = [self.bbs.make_placeholder_dm()]
                self.send.reset_mock()
                self._as(role)
                self._queue()
                self.assertEqual(self.bbs.bbs_try_deliver_for_node(1001), "delivered")
                self.send.assert_called_once()

    def test_admin_redeliver_works_on_standby(self):
        self._as("slave")
        self._queue()
        ok, msg = self.bbs.bbs_admin_redeliver(1)
        self.assertTrue(ok, msg)
        self.send.assert_called_once()

    def test_group_dm_follows_the_same_rule(self):
        import modules.bbs_group_dm as gdm

        g = gdm.migrate_group_dm({"id": "abcd", "body": "hallo", "recipients": [{"to": 1001}]})
        rec = g["recipients"][0]
        with mock.patch.object(gdm, "group_dms", [g]), mock.patch.object(
            gdm, "_send_recipient", return_value=True
        ) as send, mock.patch.object(gdm, "save_group_dms"):
            self._as("slave")
            self.assertEqual(gdm.group_dm_try_deliver_for_node(1001), "cluster_standby")
            gdm.group_dm_maintenance_tick(1)
            send.assert_not_called()
            self.assertEqual(rec["state"], self.bbs.DM_STATE_QUEUED)
            self._as("slave", "standalone_active")
            self.assertEqual(gdm.group_dm_try_deliver_for_node(1001), "delivered")
            send.assert_called_once()

    def test_standby_slave_neither_retries_nor_expires_ack_mails(self):
        self._as("slave")
        entry = self._queue(require_user_ack=True)
        entry["created_at"] = 1.0          # längst abgelaufen
        entry["attempt_count"] = 9
        self.bbs._notify_sender.reset_mock()   # die Einreih-Meldung zählt nicht
        self.bbs.bbs_ack_maintenance_tick(1)
        self.assertIn(entry, self.bbs.bbs_dm)
        self.send.assert_not_called()
        self.bbs._notify_sender.assert_not_called()
        # Im Standalone-Modus greift die Wartung wieder
        self._as("slave", "standalone_active")
        self.bbs.bbs_ack_maintenance_tick(1)
        self.assertNotIn(entry, self.bbs.bbs_dm)


if __name__ == "__main__":
    unittest.main()
