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

    def all_docs(self, db):
        return [dict(d) for d in self.dbs.get(db, {}).values()]

    def put(self, db, doc_id, doc):
        if self.fail_puts:
            return False
        stored = dict(doc)
        stored["_id"] = doc_id
        self.dbs.setdefault(db, {})[doc_id] = stored
        return True

    def live(self, db):
        return [d for d in self.all_docs(db) if not d.get("deleted")]

    def tombstones(self, db):
        return [d for d in self.all_docs(db) if d.get("deleted")]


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
        self.state = {}

    @contextlib.contextmanager
    def active(self):
        import modules.bbstools as bbs
        import modules.checklist as checklist
        import modules.inventory as inventory
        import modules.settings as st

        paths = {
            "locations_db": os.path.join(self.dir, "data", "locations.db"),
            "checklist_db": os.path.join(self.dir, "data", "checklist.db"),
            "inventory_db": os.path.join(self.dir, "data", "inventory.db"),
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
        ]
        for p in patches:
            p.start()
        try:
            yield self
        finally:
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

    def test_carts_stay_local(self):
        inv = self.inv
        with self.a.active():
            inv.add_item("Antenne", 25.0, 10)
            inv.add_to_cart("user1", "Antenne", 2)
        self.settle()
        self.assertEqual(self.b.query("inventory_db", "SELECT COUNT(*) FROM carts"), [(0,)])
        self.assertEqual(self.a.query("inventory_db", "SELECT COUNT(*) FROM carts"), [(1,)])
        self.assertQuiet()


if __name__ == "__main__":
    unittest.main()
