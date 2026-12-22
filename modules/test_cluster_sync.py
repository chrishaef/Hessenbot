#!/usr/bin/env python3
# Cluster-Abgleich: Mechanismus (cluster_sync.sync_collection) und die vier
# Datenarten BBS-Beiträge, Orte, Checkliste, Inventar.
# Run: python -m pytest modules/test_cluster_sync.py -q

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import cluster_sync as sync


class FakeCouch:
    """One document store shared by all nodes — stands in for replicated CouchDBs."""

    def __init__(self):
        self.dbs = {}
        self.fail_puts = False
        self.seq = 0

    def all_docs(self, db):
        return [dict(d) for d in self.dbs.get(db, {}).values()]

    def put(self, db, doc_id, doc):
        if self.fail_puts:
            return False
        stored = dict(doc)
        stored["_id"] = doc_id
        self.seq += 1
        stored["_seq"] = self.seq
        self.dbs.setdefault(db, {})[doc_id] = stored
        return True

    def live(self, db):
        return [d for d in self.all_docs(db) if not d.get("deleted")]

    def tombstones(self, db):
        return [d for d in self.all_docs(db) if d.get("deleted")]


class FeedCouch(FakeCouch):
    """Like CouchDB: also offers the changes feed the engine prefers."""

    def __init__(self):
        super().__init__()
        self.feed_calls = []

    def changes(self, db, since="0"):
        self.feed_calls.append(since)
        docs = [d for d in self.all_docs(db) if d["_seq"] > int(since)]
        return docs, str(self.seq)

    def all_docs(self, db):
        return [dict(d) for d in self.dbs.get(db, {}).values()]


class DictCollection(sync.Collection):
    db = "test_records"

    def __init__(self):
        self.rows = {}
        self.available = True
        self.refuse = set()

    def read(self):
        if not self.available:
            return None
        return {k: dict(v) for k, v in self.rows.items()}

    def apply(self, upserts, deletes):
        for key in deletes:
            self.rows.pop(key, None)
        for key, fields in upserts.items():
            if key not in self.refuse:
                self.rows[key] = dict(fields)


class Node:
    def __init__(self, couch):
        self.couch = couch
        self.coll = DictCollection()
        self.state = {}

    def sync(self):
        return sync.sync_collection(self.coll, self.couch, self.state, "node")


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.couch = FakeCouch()
        self.a = Node(self.couch)
        self.b = Node(self.couch)

    def _settle(self, rounds=3):
        for _ in range(rounds):
            self.a.sync()
            self.b.sync()

    def test_new_record_reaches_the_other_node(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self.assertEqual(self.a.sync()["pushed"], 1)
        self.assertEqual(self.b.sync()["pulled"], 1)
        self.assertEqual(self.b.coll.rows, {"k1": {"v": 1}})
        # Eingeschwungen: weitere Runden tun nichts
        self.assertFalse(any(self.a.sync().values()))
        self.assertFalse(any(self.b.sync().values()))

    def test_change_is_pulled_by_the_other_node(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        self.b.coll.rows["k1"] = {"v": 2}
        self._settle()
        self.assertEqual(self.a.coll.rows["k1"], {"v": 2})

    def test_conflict_converges_to_one_version(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        self.a.coll.rows["k1"] = {"v": "a"}
        self.b.coll.rows["k1"] = {"v": "b"}
        self._settle()
        self.assertEqual(self.a.coll.rows, self.b.coll.rows)
        self.assertIn(self.a.coll.rows["k1"]["v"], ("a", "b"))

    def test_same_key_created_on_both_nodes_converges(self):
        self.a.coll.rows["k1"] = {"v": "a"}
        self.b.coll.rows["k1"] = {"v": "b"}
        self._settle()
        self.assertEqual(self.a.coll.rows, self.b.coll.rows)
        self.assertEqual(len(self.couch.live("test_records")), 1)

    def test_deletion_reaches_the_other_node(self):
        self.a.coll.rows.update({"k1": {"v": 1}, "k2": {"v": 2}})
        self._settle()
        del self.a.coll.rows["k1"]
        self.assertEqual(self.a.sync()["deleted_remote"], 1)
        self.assertEqual(self.b.sync()["deleted_local"], 1)
        self.assertEqual(set(self.b.coll.rows), {"k2"})
        self.assertEqual(len(self.couch.tombstones("test_records")), 1)
        # Der Grabstein wird nicht wieder zum Datensatz
        self._settle()
        self.assertEqual(set(self.a.coll.rows), {"k2"})
        self.assertEqual(set(self.b.coll.rows), {"k2"})

    def test_deletion_reaches_a_node_that_was_offline(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        del self.a.coll.rows["k1"]
        for _ in range(5):
            self.a.sync()          # B gleicht währenddessen nicht ab
        self.b.sync()
        self.assertEqual(self.b.coll.rows, {})

    def test_record_created_again_after_deletion_survives(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        del self.a.coll.rows["k1"]
        self._settle()
        self.b.coll.rows["k1"] = {"v": "neu"}
        self._settle()
        self.assertEqual(self.a.coll.rows, {"k1": {"v": "neu"}})
        self.assertEqual(self.couch.tombstones("test_records"), [])

    def test_changed_record_beats_remote_deletion(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        del self.a.coll.rows["k1"]
        self.b.coll.rows["k1"] = {"v": "geändert"}
        self.a.sync()
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.a.coll.rows, {"k1": {"v": "geändert"}})

    def test_emptied_store_is_refilled_not_deleted_everywhere(self):
        for i in range(4):
            self.a.coll.rows[f"k{i}"] = {"v": i}
        self._settle()
        self.a.coll.rows.clear()       # Datei ersetzt / Neuinstallation
        with self.assertLogs(sync.logger, level="WARNING"):
            stats = self.a.sync()
        self.assertEqual(stats["deleted_remote"], 0)
        self.assertEqual(len(self.a.coll.rows), 4)
        self.assertEqual(len(self.b.coll.rows), 4)
        self.assertEqual(self.couch.tombstones("test_records"), [])

    def test_unavailable_store_changes_nothing(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        self.a.coll.available = False
        before = dict(self.a.state["test_records"])
        self.assertFalse(any(self.a.sync().values()))
        self.assertEqual(self.a.state["test_records"], before)
        self.assertEqual(self.couch.tombstones("test_records"), [])

    def test_record_that_cannot_be_applied_is_retried_not_deleted(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self.a.sync()
        self.b.coll.refuse.add("k1")
        for _ in range(3):
            self.assertEqual(self.b.sync()["pulled"], 0)
        # B hat den Datensatz nie gehabt und darf ihn nicht als gelöscht melden
        self.assertEqual(self.couch.tombstones("test_records"), [])
        self.assertEqual(self.a.sync()["deleted_local"], 0)
        self.b.coll.refuse.clear()
        self.assertEqual(self.b.sync()["pulled"], 1)

    def test_failed_push_is_repeated(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self.couch.fail_puts = True
        self.assertEqual(self.a.sync()["pushed"], 0)
        self.couch.fail_puts = False
        self.assertEqual(self.a.sync()["pushed"], 1)

    def test_failed_tombstone_is_repeated(self):
        self.a.coll.rows["k1"] = {"v": 1}
        self._settle()
        del self.a.coll.rows["k1"]
        self.couch.fail_puts = True
        self.assertEqual(self.a.sync()["deleted_remote"], 0)
        self.couch.fail_puts = False
        self.assertEqual(self.a.sync()["deleted_remote"], 1)

    def test_documents_without_sync_key_are_ignored(self):
        # Altbestand des früheren, nicht funktionierenden Abgleichs
        self.couch.put("test_records", "old1", {"name": "alt", "origin_node": "x"})
        self.assertFalse(any(self.a.sync().values()))
        self.assertEqual(self.a.coll.rows, {})


class MergeCollection(DictCollection):
    """Counters that only grow: merge takes the larger value per field."""

    def merge(self, mine, theirs):
        return {k: max(mine.get(k, 0), theirs.get(k, 0)) for k in set(mine) | set(theirs)}


class KeepCollection(DictCollection):
    propagate_deletes = False


class EngineOptionTests(unittest.TestCase):
    def _nodes(self, cls, couch=None):
        couch = couch or FakeCouch()
        nodes = []
        for _ in range(2):
            node = Node(couch)
            node.coll = cls()
            nodes.append(node)
        return couch, nodes[0], nodes[1]

    def test_merge_combines_changes_from_both_sides(self):
        couch, a, b = self._nodes(MergeCollection)
        a.coll.rows["k"] = {"x": 1, "y": 1}
        a.sync(); b.sync()
        a.coll.rows["k"] = {"x": 5, "y": 1}
        b.coll.rows["k"] = {"x": 1, "y": 7}
        for _ in range(3):
            a.sync(); b.sync()
        self.assertEqual(a.coll.rows["k"], {"x": 5, "y": 7})
        self.assertEqual(b.coll.rows["k"], {"x": 5, "y": 7})
        self.assertFalse(any(a.sync().values()))
        self.assertFalse(any(b.sync().values()))

    def test_merge_lets_the_side_that_is_ahead_win(self):
        couch, a, b = self._nodes(MergeCollection)
        a.coll.rows["k"] = {"x": 1}
        a.sync(); b.sync()
        a.coll.rows["k"] = {"x": 9}
        b.sync()                               # B unverändert, A noch nicht gesendet
        self.assertEqual(a.sync()["pushed"], 1)
        self.assertEqual(b.sync()["pulled"], 1)
        self.assertEqual(b.coll.rows["k"], {"x": 9})

    def test_local_removal_does_not_delete_elsewhere(self):
        couch, a, b = self._nodes(KeepCollection)
        a.coll.rows["k"] = {"v": 1}
        a.sync(); b.sync()
        del b.coll.rows["k"]                   # Aufräumen an einem Standort
        for _ in range(3):
            a.sync(); b.sync()
        self.assertEqual(a.coll.rows, {"k": {"v": 1}})
        self.assertEqual(b.coll.rows, {})      # und kommt nicht von selbst zurück
        self.assertEqual(couch.tombstones("test_records"), [])
        a.coll.rows["k"] = {"v": 2}            # ändert sich der Datensatz, kommt er wieder
        a.sync(); b.sync()
        self.assertEqual(b.coll.rows, {"k": {"v": 2}})

    def test_volatile_fields_travel_but_do_not_count_as_change(self):
        couch, a, b = self._nodes(DictCollection)
        a.coll.rows["k"] = {"v": 1, "~seen": 100}
        a.sync(); b.sync()
        self.assertEqual(b.coll.rows["k"]["~seen"], 100)
        a.coll.rows["k"]["~seen"] = 999
        self.assertFalse(any(a.sync().values()))
        self.assertEqual(sync.record_hash({"v": 1, "~seen": 1}), sync.record_hash({"v": 1}))

    def test_changes_feed_is_read_incrementally(self):
        couch = FeedCouch()
        couch2, a, b = self._nodes(DictCollection, couch)
        for i in range(5):
            a.coll.rows[f"k{i}"] = {"v": i}
        a.sync(); b.sync()
        self.assertEqual(len(b.coll.rows), 5)
        a.coll.rows["k0"] = {"v": "neu"}
        del a.coll.rows["k1"]
        a.sync(); b.sync()
        self.assertEqual(b.coll.rows["k0"], {"v": "neu"})
        self.assertNotIn("k1", b.coll.rows)
        # Nach der ersten Runde wird ab dem zuletzt gesehenen Stand gelesen
        self.assertEqual(couch.feed_calls[0], "0")
        self.assertTrue(all(int(s) > 0 for s in couch.feed_calls[2:]))


class StateFileTests(unittest.TestCase):
    def test_round_trip_and_garbage(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "data", "state.json")
            self.assertEqual(sync.load_state(path), {})
            sync.save_state({"db": {"k": "h"}}, path)
            self.assertEqual(sync.load_state(path), {"db": {"k": "h"}})
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{kaputt")
            with self.assertLogs(sync.logger, level="WARNING"):
                self.assertEqual(sync.load_state(path), {})


# ---------------------------------------------------------------------------
# Datenarten: zwei "Knoten" mit je eigenem Datenverzeichnis in einem Prozess
# ---------------------------------------------------------------------------

class StoreNode:
    """Data directory + BBS memory of one simulated node."""

    def __init__(self, root: str, name: str):
        self.dir = os.path.join(root, name)
        os.makedirs(os.path.join(self.dir, "data"))
        self.bbs_messages = None
        self.poll_store = {"next_id": 1, "polls": {}}
        self.nodedb = {}
        self.group_dms = []
        self.group_presets = []
        self.state = {}

    @contextlib.contextmanager
    def active(self):
        import modules.bbs_group_dm as gdm
        import modules.bbstools as bbs
        import modules.checklist as checklist
        import modules.inventory as inventory
        import modules.nodedb as ndb
        import modules.polls as polls
        import modules.settings as st

        data = os.path.join(self.dir, "data")
        paths = {
            "locations_db": os.path.join(data, "locations.db"),
            "checklist_db": os.path.join(data, "checklist.db"),
            "inventory_db": os.path.join(data, "inventory.db"),
        }
        cwd = os.getcwd()
        os.chdir(self.dir)
        saved_messages = bbs.bbs_messages
        if self.bbs_messages is None:
            self.bbs_messages = [[1, "Willkommen bei Meshhessen-BBS", "Hallo", 0, "2026-01-01 00:00:00", 0, 0]]
        bbs.bbs_messages = self.bbs_messages
        patches = [
            mock.patch.object(st, "bbs_enabled", True),
            mock.patch.object(st, "checklist_enabled", True),
            mock.patch.object(st, "inventory_enabled", True),
            mock.patch.object(st, "locations_db", paths["locations_db"]),
            mock.patch.object(st, "checklist_db", paths["checklist_db"]),
            mock.patch.object(st, "inventory_db", paths["inventory_db"]),
            mock.patch.object(checklist, "checklist_db", paths["checklist_db"]),
            mock.patch.object(inventory, "inventory_db", paths["inventory_db"]),
            mock.patch.object(st, "polls_enabled", True),
            mock.patch.object(st, "blitz_watch_enabled", True),
            mock.patch.object(st, "blitzwatch_db", os.path.join(data, "blitzwatch.db")),
            mock.patch.object(st, "news_file_path", os.path.join(data, "news.txt")),
            mock.patch.object(sync.News, "_data_dir", staticmethod(lambda: data)),
            mock.patch.object(polls, "POLL_DB_PATH", os.path.join(data, "polls.pkl")),
            mock.patch.object(polls, "_poll_store", self.poll_store),
            mock.patch.object(ndb, "_nodedb", self.nodedb),
            mock.patch.object(ndb, "load_nodedb", lambda: None),
            mock.patch.object(gdm, "group_dms", self.group_dms),
            mock.patch.object(gdm, "group_presets", self.group_presets),
        ]
        for p in patches:
            p.start()
        try:
            yield self
        finally:
            # Module code may have replaced these objects; keep what it left
            self.poll_store = polls._poll_store
            self.nodedb = ndb._nodedb
            self.group_dms = gdm.group_dms
            self.group_presets = gdm.group_presets
            for p in patches:
                p.stop()
            self.bbs_messages = bbs.bbs_messages
            bbs.bbs_messages = saved_messages
            os.chdir(cwd)

    def sync(self, couch, name):
        with self.active():
            return sync.sync_collection(sync.COLLECTIONS[name], couch, self.state, "n")

    def query(self, db_setting, sql):
        with self.active():
            import modules.settings as st

            conn = sqlite3.connect(getattr(st, db_setting))
            try:
                return conn.execute(sql).fetchall()
            finally:
                conn.close()


class StoreTestCase(unittest.TestCase):
    collection = ""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.couch = FakeCouch()
        self.a = StoreNode(self._td.name, "a")
        self.b = StoreNode(self._td.name, "b")

    def tearDown(self):
        self._td.cleanup()

    def settle(self, rounds=3):
        for _ in range(rounds):
            self.a.sync(self.couch, self.collection)
            self.b.sync(self.couch, self.collection)

    def assertQuiet(self):
        """A settled cluster must not keep writing."""
        for node in (self.a, self.b):
            stats = node.sync(self.couch, self.collection)
            self.assertFalse(any(stats.values()), stats)


class BbsPostTests(StoreTestCase):
    collection = "bbs"

    def _subjects(self, node):
        return [m[1] for m in node.bbs_messages]

    def test_posts_and_deletions_are_shared(self):
        import modules.bbstools as bbs

        with self.a.active():
            bbs.bbs_post_message("Treffen", "Samstag 14 Uhr", 0xAABBCCDD)
        with self.b.active():
            bbs.bbs_post_message("Suche", "Antenne gesucht", 0x11223344)
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(
                sorted(self._subjects(node)),
                ["Suche", "Treffen", "Willkommen bei Meshhessen-BBS"],
            )
            # IDs bleiben lückenlos — die Bot-Befehle adressieren per Position
            self.assertEqual([m[0] for m in node.bbs_messages], [1, 2, 3])
        # Absender und Zeit kommen mit
        treffen_b = next(m for m in self.b.bbs_messages if m[1] == "Treffen")
        self.assertEqual(treffen_b[3], 0xAABBCCDD)
        self.assertTrue(treffen_b[4])
        self.assertQuiet()

        with self.a.active():
            idx = next(m[0] for m in bbs.bbs_messages if m[1] == "Suche")
            bbs.bbs_delete_message_system(idx)
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(
                sorted(self._subjects(node)), ["Treffen", "Willkommen bei Meshhessen-BBS"]
            )
            self.assertEqual([m[0] for m in node.bbs_messages], [1, 2])
        self.assertQuiet()

    def test_welcome_post_is_not_duplicated(self):
        self.b.bbs_messages = [[1, "Willkommen bei Meshhessen-BBS", "Hallo", 0, "2026-02-02 02:02:02", 0, 0]]
        self.settle()
        self.assertEqual(len(self.a.bbs_messages), 1)
        self.assertEqual(len(self.b.bbs_messages), 1)
        self.assertEqual(self.a.bbs_messages[0][4], self.b.bbs_messages[0][4])
        self.assertQuiet()

    def test_pulled_posts_are_saved_to_disk(self):
        import pickle

        import modules.bbstools as bbs

        with self.a.active():
            bbs.bbs_post_message("Treffen", "Samstag 14 Uhr", 1)
        self.settle()
        with open(os.path.join(self.b.dir, "data", "bbsdb.pkl"), "rb") as fh:
            on_disk = pickle.load(fh)
        self.assertIn("Treffen", [m[1] for m in on_disk])

    def test_disabled_bbs_is_left_alone(self):
        import modules.bbstools as bbs
        import modules.settings as st

        with self.a.active():
            bbs.bbs_post_message("Treffen", "Samstag 14 Uhr", 1)
        self.a.sync(self.couch, "bbs")
        with self.b.active(), mock.patch.object(st, "bbs_enabled", False):
            stats = sync.sync_collection(sync.COLLECTIONS["bbs"], self.couch, self.b.state, "n")
        self.assertFalse(any(stats.values()))
        self.assertEqual(len(self.b.bbs_messages), 1)


class LocationTests(StoreTestCase):
    collection = "locations"

    def setUp(self):
        super().setUp()
        import modules.locationdata as loc

        self.loc = loc
        for node in (self.a, self.b):
            with node.active():
                self.assertTrue(loc.initialize_locations_database())

    def _names(self, node):
        return sorted(r[0] for r in node.query("locations_db", "SELECT location_name FROM locations"))

    def test_save_and_delete_are_shared(self):
        with self.a.active():
            ok, msg, _ = self.loc.save_location_to_db(
                "Feldberg", 50.2322, 8.4583, "Gipfel", "2864434397", True, 879.0
            )
            self.assertTrue(ok, msg)
        with self.b.active():
            ok, msg, _ = self.loc.save_location_to_db("Zuhause", 50.1, 8.6, "", "287454020", False)
            self.assertTrue(ok, msg)
        self.settle()
        self.assertEqual(self._names(self.a), ["Feldberg", "Zuhause"])
        self.assertEqual(self._names(self.b), ["Feldberg", "Zuhause"])
        row = self.b.query(
            "locations_db",
            "SELECT latitude, longitude, altitude, description, userID, is_public "
            "FROM locations WHERE location_name = 'Feldberg'",
        )[0]
        self.assertEqual(row, (50.2322, 8.4583, 879.0, "Gipfel", "2864434397", 1))
        self.assertQuiet()

        with self.b.active():
            ok, msg = self.loc.delete_location_from_db("Feldberg", "2864434397")[:2]
            self.assertTrue(ok, msg)
        self.settle()
        self.assertEqual(self._names(self.a), ["Zuhause"])
        self.assertEqual(self._names(self.b), ["Zuhause"])
        self.assertQuiet()

    def test_private_and_public_location_with_same_name_stay_apart(self):
        with self.a.active():
            self.loc.save_location_to_db("Basis", 50.0, 8.0, "privat", "1", False)
        with self.b.active():
            self.loc.save_location_to_db("Basis", 51.0, 9.0, "öffentlich", "2", True)
        self.settle()
        rows = self.a.query(
            "locations_db", "SELECT userID, is_public, latitude FROM locations ORDER BY userID"
        )
        self.assertEqual(rows, [("1", 0, 50.0), ("2", 1, 51.0)])
        self.assertQuiet()

    def test_missing_database_is_skipped(self):
        os.remove(os.path.join(self.b.dir, "data", "locations.db"))
        with self.a.active():
            self.loc.save_location_to_db("Feldberg", 50.2, 8.4, "", "1", True)
        self.a.sync(self.couch, "locations")
        self.assertFalse(any(self.b.sync(self.couch, "locations").values()))
        self.assertFalse(os.path.exists(os.path.join(self.b.dir, "data", "locations.db")))


class ChecklistTests(StoreTestCase):
    collection = "checklist"

    def setUp(self):
        super().setUp()
        import modules.checklist as checklist

        self.checklist = checklist
        for node in (self.a, self.b):
            with node.active():
                self.assertTrue(checklist.initialize_checklist_database())

    def test_checkin_checkout_and_flags_are_shared(self):
        cl = self.checklist
        with self.a.active(), mock.patch.object(cl, "checklist_auto_approve", False):
            cl.checkin("DL1ABC", "2026-12-22", "10:00:00", ["Feldberg"], "Wanderung")
        self.settle()
        self.assertEqual(
            self.b.query("checklist_db", "SELECT checkin_name, location, checkin_notes, approved FROM checkin"),
            [("DL1ABC", "Feldberg", "Wanderung", 0)],
        )
        self.assertQuiet()

        # Freigabe auf B, Intervall auf A: beide Änderungen landen überall
        with self.b.active():
            cid = self.b.query("checklist_db", "SELECT checkin_id FROM checkin")[0][0]
            cl.approve_checkin(cid)
        self.settle()
        conn = sqlite3.connect(os.path.join(self.a.dir, "data", "checklist.db"))
        conn.execute("UPDATE checkin SET expected_checkin_interval = 30")
        conn.commit()
        conn.close()
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(
                node.query("checklist_db", "SELECT approved, expected_checkin_interval FROM checkin"),
                [(1, 30)],
            )
        self.assertQuiet()

        # Checkout auf B verweist auf den Check-in — auf A über dessen eigene ID
        with self.b.active():
            cl.checkout("DL1ABC", "2026-12-22", "12:30:00", ["Feldberg"], "zurück")
        self.settle()
        rows = self.a.query(
            "checklist_db",
            "SELECT o.checkout_name, o.checkout_time, i.checkin_time FROM checkout o "
            "JOIN checkin i ON o.checkin_id = i.checkin_id",
        )
        self.assertEqual(rows, [("DL1ABC", "12:30:00", "10:00:00")])
        self.assertQuiet()

    def test_checkout_all_keeps_one_row_per_checkin(self):
        cl = self.checklist
        with self.a.active():
            cl.checkin("DL1ABC", "2026-12-22", "08:00:00", ["A"], "")
            cl.checkin("DL1ABC", "2026-12-22", "09:00:00", ["B"], "")
            cl.checkout("DL1ABC", "2026-12-22", "12:00:00", ["C"], "", all=True)
        self.settle()
        rows = self.b.query(
            "checklist_db",
            "SELECT i.checkin_time, o.checkout_time FROM checkout o "
            "JOIN checkin i ON o.checkin_id = i.checkin_id ORDER BY i.checkin_time",
        )
        self.assertEqual(rows, [("08:00:00", "12:00:00"), ("09:00:00", "12:00:00")])
        self.assertQuiet()

    def test_denied_checkin_disappears_everywhere(self):
        cl = self.checklist
        with self.a.active():
            cl.checkin("DL1ABC", "2026-12-22", "10:00:00", ["A"], "")
            cl.checkin("DL2XYZ", "2026-12-22", "11:00:00", ["B"], "")
        self.settle()
        with self.b.active():
            cid = self.b.query(
                "checklist_db", "SELECT checkin_id FROM checkin WHERE checkin_name = 'DL2XYZ'"
            )[0][0]
            cl.deny_checkin(cid)
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(
                node.query("checklist_db", "SELECT checkin_name FROM checkin"), [("DL1ABC",)]
            )
        self.assertQuiet()

    def test_disabled_checklist_is_left_alone(self):
        import modules.settings as st

        with self.a.active():
            self.checklist.checkin("DL1ABC", "2026-12-22", "10:00:00", ["A"], "")
        self.a.sync(self.couch, "checklist")
        with self.b.active(), mock.patch.object(st, "checklist_enabled", False):
            stats = sync.sync_collection(sync.COLLECTIONS["checklist"], self.couch, self.b.state, "n")
        self.assertFalse(any(stats.values()))
        self.assertEqual(self.b.query("checklist_db", "SELECT COUNT(*) FROM checkin"), [(0,)])


class InventoryTests(StoreTestCase):
    collection = "inventory"

    def setUp(self):
        super().setUp()
        import modules.inventory as inventory

        self.inv = inventory
        for node in (self.a, self.b):
            with node.active():
                self.assertTrue(inventory.initialize_inventory_database())

    def _items(self, node):
        return node.query(
            "inventory_db", "SELECT item_name, item_price, item_quantity FROM items ORDER BY item_name"
        )

    def _transactions(self, node):
        return node.query(
            "inventory_db",
            "SELECT t.transaction_type, t.total_amount, i.item_name, ti.quantity "
            "FROM transactions t JOIN transaction_items ti ON t.transaction_id = ti.transaction_id "
            "JOIN items i ON ti.item_id = i.item_id ORDER BY i.item_name",
        )

    def test_items_sales_and_returns_are_shared(self):
        inv = self.inv
        with self.a.active():
            inv.add_item("Antenne", 25.0, 10, "Regal 1")
            inv.add_item("Kabel", 5.5, 40, "Regal 2")
        self.settle()
        self.assertEqual(self._items(self.b), [("Antenne", 25.0, 10), ("Kabel", 5.5, 40)])
        self.assertQuiet()

        # Verkauf auf B: Bestand und Buchung kommen auf A an, ohne doppelt abzuziehen
        with self.b.active():
            inv.sell_item("Antenne", 3, "DL1ABC", "Flohmarkt")
        self.settle()
        self.assertEqual(self._items(self.a), [("Antenne", 25.0, 7), ("Kabel", 5.5, 40)])
        self.assertEqual(self._transactions(self.a), [("SALE", 75.0, "Antenne", 3)])
        self.assertQuiet()

        # Rückgabe auf A: Buchung verschwindet überall, Bestand ist wieder voll
        with self.a.active():
            tid = self.a.query("inventory_db", "SELECT transaction_id FROM transactions")[0][0]
            inv.return_item(tid)
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(self._items(node), [("Antenne", 25.0, 10), ("Kabel", 5.5, 40)])
            self.assertEqual(self._transactions(node), [])
            self.assertEqual(
                node.query("inventory_db", "SELECT COUNT(*) FROM transaction_items"), [(0,)]
            )
        self.assertQuiet()

    def test_price_change_and_removal_are_shared(self):
        inv = self.inv
        with self.a.active():
            inv.add_item("Antenne", 25.0, 10)
            inv.add_item("Kabel", 5.5, 40)
        self.settle()
        with self.b.active():
            inv.reset_item("Antenne", price=30.0)
            inv.remove_item("Kabel")
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(self._items(node), [("Antenne", 30.0, 10)])
        self.assertQuiet()

    def _carts(self, node):
        return node.query(
            "inventory_db",
            "SELECT c.user_id, i.item_name, c.quantity FROM carts c "
            "JOIN items i ON c.item_id = i.item_id ORDER BY i.item_name",
        )

    def test_carts_are_shared_and_cleared_everywhere(self):
        inv = self.inv
        with self.a.active():
            inv.add_item("Antenne", 25.0, 10)
            inv.add_item("Kabel", 5.5, 40)
            inv.add_to_cart("user1", "Antenne", 2)
        self.settle()
        self.assertEqual(self._carts(self.b), [("user1", "Antenne", 2)])
        self.assertQuiet()

        # Am anderen Standort weiter füllen, dort kaufen: Korb überall leer
        with self.b.active():
            inv.add_to_cart("user1", "Kabel", 3)
        self.settle()
        self.assertEqual(self._carts(self.a), [("user1", "Antenne", 2), ("user1", "Kabel", 3)])
        with self.a.active():
            inv.checkout_cart("user1", "DL1ABC")
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(self._carts(node), [])
            self.assertEqual(
                node.query("inventory_db", "SELECT item_name, item_quantity FROM items ORDER BY item_name"),
                [("Antenne", 8), ("Kabel", 37)],
            )
        self.assertQuiet()


class GroupDmTests(StoreTestCase):
    collection = "group_dm"

    def setUp(self):
        super().setUp()
        import modules.bbs_group_dm as gdm

        self.gdm = gdm

    def _states(self, node):
        return {
            g["id"]: (g["state"], {r["to"]: r["state"] for r in g["recipients"]})
            for g in node.group_dms
        }

    def test_group_progress_and_cancel_are_shared(self):
        gdm = self.gdm
        with self.a.active():
            ok, msg, g = gdm.bbs_post_group_dm([101, 102, 103], "Übung Samstag", 7)
            self.assertTrue(ok, msg)
        self.settle()
        self.assertEqual(
            self._states(self.b), {g["id"]: ("open", {101: "queued", 102: "queued", 103: "queued"})}
        )
        self.assertEqual(self.b.group_dms[0]["body"], "Übung Samstag")
        self.assertQuiet()

        # Zwei Standorte kommen bei verschiedenen Empfängern voran (Ausfall)
        with self.a.active():
            gdm._history_append(self.a.group_dms[0]["recipients"][0], "delivered", "Zugestellt")
        with self.b.active():
            gdm._history_append(self.b.group_dms[0]["recipients"][2], "delivered", "Zugestellt")
        self.settle()
        want = ("open", {101: "delivered", 102: "queued", 103: "delivered"})
        self.assertEqual(self._states(self.a), {g["id"]: want})
        self.assertEqual(self._states(self.b), {g["id"]: want})
        self.assertQuiet()

        with self.b.active():
            self.assertTrue(gdm.cancel_group_dm(g["id"])[0])
        self.settle()
        self.assertEqual(self._states(self.a)[g["id"]][0], "cancelled")
        self.assertQuiet()

        with self.a.active():
            self.assertTrue(gdm.delete_group_dm(g["id"])[0])
        self.settle()
        self.assertEqual(self.b.group_dms, [])
        self.assertQuiet()

    def test_send_in_flight_is_not_overwritten(self):
        gdm = self.gdm
        with self.a.active():
            _ok, _msg, g = gdm.bbs_post_group_dm([101], "Hallo", 7)
        self.settle()
        rec_b = self.b.group_dms[0]["recipients"][0]
        rec_b["state"] = "delivering"          # B sendet gerade
        with self.a.active():
            gdm._history_append(self.a.group_dms[0]["recipients"][0], "awaiting_user_ack", "x")
        self.a.sync(self.couch, "group_dm")
        self.b.sync(self.couch, "group_dm")
        self.assertEqual(rec_b["state"], "delivering")
        self.assertIs(self.b.group_dms[0]["recipients"][0], rec_b)

    def test_presets_are_shared(self):
        gdm = self.gdm
        with self.a.active():
            ok, msg, preset = gdm.create_preset("Vorstand", [101, 102])
            self.assertTrue(ok, msg)
        self.settle()
        self.assertEqual([(p["name"], p["nodes"]) for p in self.b.group_presets], [("Vorstand", [101, 102])])
        with self.b.active():
            self.assertTrue(gdm.update_preset_nodes(preset["id"], [101, 102, 103])[0])
        self.settle()
        self.assertEqual(self.a.group_presets[0]["nodes"], [101, 102, 103])
        with self.a.active():
            self.assertTrue(gdm.delete_preset(preset["id"])[0])
        self.settle()
        self.assertEqual(self.b.group_presets, [])
        self.assertQuiet()


class PollTests(StoreTestCase):
    collection = "polls"

    def setUp(self):
        super().setUp()
        import modules.polls as polls

        self.polls = polls

    def _totals(self, node):
        return {
            pid: [len(poll["votes"].get(str(i), [])) for i in range(len(poll["options"]))]
            for pid, poll in node.poll_store["polls"].items()
        }

    def test_polls_and_votes_from_all_sites_add_up(self):
        polls = self.polls
        with self.a.active():
            ok, msg, pid = polls.create_poll("Treffen", "Wann?", ["Sa", "So"])
            self.assertTrue(ok, msg)
        self.settle()
        self.assertEqual(self.b.poll_store["polls"]["1"]["question"], "Wann?")   # gleiche Nummer
        self.assertQuiet()

        # Gleichzeitige Stimmen an beiden Standorten gehen nicht verloren
        with self.a.active():
            polls.cast_vote(1, 1, 101)
            polls.cast_vote(1, 2, 102)
        with self.b.active():
            polls.cast_vote(1, 2, 201)
            polls.cast_vote(1, 2, 202)
        self.settle()
        self.assertEqual(self._totals(self.a), {"1": [1, 3]})
        self.assertEqual(self._totals(self.b), {"1": [1, 3]})
        self.assertQuiet()

        # Umentscheiden an einem anderen Standort zählt nicht doppelt
        with self.b.active():
            polls.cast_vote(1, 1, 102)
        self.settle()
        self.assertEqual(self._totals(self.a), {"1": [2, 2]})
        self.assertQuiet()

        with self.a.active():
            polls.set_poll_active(1, False)
            polls.reset_poll_votes(1)
        self.settle()
        self.assertEqual(self._totals(self.b), {"1": [0, 0]})
        self.assertFalse(self.b.poll_store["polls"]["1"]["active"])
        self.assertEqual(self.b.poll_store["polls"]["1"]["node_choice"], {})
        self.assertQuiet()

        with self.b.active():
            polls.delete_poll(1)
        self.settle()
        self.assertEqual(self.a.poll_store["polls"], {})
        self.assertQuiet()

    def test_polls_created_at_two_sites_get_distinct_numbers(self):
        polls = self.polls
        with self.a.active():
            polls.create_poll("A", "Frage A?", ["ja", "nein"])
        with self.b.active():
            polls.create_poll("B", "Frage B?", ["ja", "nein"])
        self.settle()
        for node in (self.a, self.b):
            questions = sorted(p["question"] for p in node.poll_store["polls"].values())
            self.assertEqual(questions, ["Frage A?", "Frage B?"])
            self.assertEqual(node.poll_store["next_id"], 3)
        self.assertQuiet()


class NodeDbTests(StoreTestCase):
    collection = "nodedb"

    def test_names_and_keys_are_combined(self):
        self.a.nodedb["101"] = {"firstSeen": 1.0, "lastSeen": 500.0, "longName": "Feldberg", "shortName": "FB"}
        self.b.nodedb["101"] = {"firstSeen": 2.0, "lastSeen": 400.0, "publicKey": "QUJD"}
        self.b.nodedb["202"] = {"firstSeen": 3.0, "lastSeen": 300.0, "longName": "Kassel"}
        self.b.nodedb["303"] = {"firstSeen": 3.0, "lastSeen": 300.0}       # nichts Teilbares
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(
                {k: node.nodedb["101"].get(k) for k in ("longName", "shortName", "publicKey")},
                {"longName": "Feldberg", "shortName": "FB", "publicKey": "QUJD"},
            )
        self.assertEqual(self.a.nodedb["202"]["longName"], "Kassel")
        self.assertEqual(self.a.nodedb["202"]["lastSeen"], 300.0)
        self.assertNotIn("303", self.a.nodedb)
        # Wann ein Node gehört wurde, bleibt je Standort
        self.assertEqual(self.a.nodedb["101"]["lastSeen"], 500.0)
        self.assertEqual(self.b.nodedb["101"]["lastSeen"], 400.0)
        self.assertQuiet()

    def test_newer_name_wins_and_hearing_a_node_is_no_change(self):
        self.a.nodedb["101"] = {"lastSeen": 100.0, "longName": "Alt"}
        self.settle()
        self.b.nodedb["101"]["longName"] = "Neu"
        self.b.nodedb["101"]["lastSeen"] = 900.0
        self.a.nodedb["101"]["lastSeen"] = 200.0
        self.settle()
        self.assertEqual(self.a.nodedb["101"]["longName"], "Neu")
        self.a.nodedb["101"]["lastSeen"] = 5000.0
        self.assertQuiet()

    def test_cleanup_at_one_site_keeps_the_node_elsewhere(self):
        self.a.nodedb["101"] = {"lastSeen": 100.0, "longName": "Feldberg"}
        self.settle()
        del self.b.nodedb["101"]
        self.settle()
        self.assertIn("101", self.a.nodedb)
        self.assertNotIn("101", self.b.nodedb)


class BlitzwatchTests(StoreTestCase):
    collection = "blitzwatch"

    def setUp(self):
        super().setUp()
        import modules.blitzwatch as bw

        self.bw = bw
        for node in (self.a, self.b):
            with node.active():
                self.assertTrue(bw.initialize_blitzwatch_database())

    def test_settings_locations_and_alert_times_are_shared(self):
        bw = self.bw
        with self.a.active():
            bw.set_home_fixed(101, 50.2, 8.4, "Zuhause", radius_km=6)
            loc, err = bw.add_location(101, 51.3, 9.5, "Hütte", 4)
            self.assertIsNone(err)
        self.settle()
        with self.b.active():
            prefs = bw.get_node_prefs(101)
            self.assertTrue(prefs["enabled"])
            self.assertEqual(prefs["radius_km"], 6)
            self.assertEqual([(l["label"], l["radius_km"]) for l in bw.list_locations(101)], [("Hütte", 4)])
        self.assertQuiet()

        # Alarmzeiten laufen nur vorwärts: der spätere Alarm gilt überall
        with self.a.active():
            bw.mark_home_alerted(101, 1000.0)
            bw.set_meta(bw.META_CHANNEL_TS, "1000.0")
        with self.b.active():
            bw.mark_home_alerted(101, 2000.0)
            bw.mark_location_alerted(101, loc["slot"], 1500.0)
        self.settle()
        for node in (self.a, self.b):
            self.assertEqual(node.query("blitzwatch_db", "SELECT last_alert_ts FROM blitzwatch"), [(2000.0,)])
            self.assertEqual(
                node.query("blitzwatch_db", "SELECT last_alert_ts FROM blitzwatch_locations"), [(1500.0,)]
            )
            with node.active():
                self.assertEqual(float(bw.get_meta(bw.META_CHANNEL_TS, "0")), 1000.0)
        self.assertQuiet()

        with self.b.active():
            self.assertTrue(bw.reset_watch_for_node(101))
        self.settle()
        self.assertEqual(self.a.query("blitzwatch_db", "SELECT COUNT(*) FROM blitzwatch"), [(0,)])
        self.assertEqual(self.a.query("blitzwatch_db", "SELECT COUNT(*) FROM blitzwatch_locations"), [(0,)])
        self.assertQuiet()

    def test_standby_slave_sends_no_alerts(self):
        import types

        import modules.cluster as cluster
        import modules.settings as st

        fake_system = types.ModuleType("modules.system")
        fake_system.send_message = mock.Mock()
        fake_wx = types.ModuleType("modules.wx_extra")
        fake_wx.fetch_live_strikes_for_region = mock.Mock(return_value=[])
        fake_wx.nearest_strike_for_point = mock.Mock(return_value=None)
        config, mode = cluster.config, cluster.mode
        try:
            with self.a.active(), mock.patch.dict(
                sys.modules, {"modules.system": fake_system, "modules.wx_extra": fake_wx}
            ), mock.patch.object(st, "blitz_live_data", True, create=True), mock.patch.object(
                st, "location_enabled", True
            ), mock.patch.object(self.bw, "_collect_watch_candidates", return_value=[]) as collect:
                cluster.config = cluster.ClusterConfig(role=cluster.ClusterRole.SLAVE)
                cluster.mode = cluster.ClusterMode.NORMAL
                self.bw._last_poll_ts = 0
                self.bw.run_blitzwatch_cycle(1)
                collect.assert_not_called()
                cluster.mode = cluster.ClusterMode.STANDALONE_ACTIVE
                self.bw.run_blitzwatch_cycle(1)
                collect.assert_called_once()
        finally:
            cluster.config, cluster.mode = config, mode


class NewsTests(StoreTestCase):
    collection = "news"

    def _write(self, node, name, text):
        with open(os.path.join(node.dir, "data", name), "wb") as fh:
            fh.write(text.encode("utf-8"))

    def _read(self, node, name):
        path = os.path.join(node.dir, "data", name)
        if not os.path.exists(path):
            return None
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8")

    def test_news_files_are_shared_byte_for_byte(self):
        self._write(self.a, "news.txt", "Zeile 1\r\nZeile 2 mit ä\n")
        self._write(self.b, "verein_news.txt", "Vereinsnews\n")
        self.settle()
        self.assertEqual(self._read(self.b, "news.txt"), "Zeile 1\r\nZeile 2 mit ä\n")
        self.assertEqual(self._read(self.a, "verein_news.txt"), "Vereinsnews\n")
        self.assertQuiet()

        self._write(self.b, "news.txt", "neu\n")
        os.remove(os.path.join(self.b.dir, "data", "verein_news.txt"))
        self.settle()
        self.assertEqual(self._read(self.a, "news.txt"), "neu\n")
        self.assertIsNone(self._read(self.a, "verein_news.txt"))
        self.assertQuiet()

    def test_only_news_files_are_written(self):
        # Ein Dokument mit fremdem Dateinamen darf nichts außerhalb anlegen
        with self.a.active():
            sync.COLLECTIONS["news"].apply(
                {"k1": {"name": "../config.ini", "content": "x"},
                 "k2": {"name": "bbsdb.pkl", "content": "x"},
                 "k3": {"name": "sub/x_news.txt", "content": "x"},
                 "k4": {"name": "ok_news.txt", "content": "gut"}},
                {},
            )
        self.assertEqual(sorted(os.listdir(os.path.join(self.a.dir, "data"))), ["ok_news.txt"])
        self.assertFalse(os.path.exists(os.path.join(self.a.dir, "config.ini")))

    def test_oversized_file_is_left_out(self):
        self._write(self.a, "news.txt", "x" * (sync.News.MAX_BYTES + 1))
        self.settle()
        self.assertIsNone(self._read(self.b, "news.txt"))


if __name__ == "__main__":
    unittest.main()
