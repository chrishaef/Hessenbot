"""Persistent NodeDB: name fallback, atomic save, corrupt-load safety."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch


class TestNodedbPersistence(unittest.TestCase):
    def setUp(self):
        from modules import nodedb as ndb

        self.ndb = ndb
        self._prev = dict(ndb._nodedb)
        self._dirty = ndb._dirty
        self._failed = ndb._load_failed
        ndb._nodedb = {}
        ndb._dirty = False
        ndb._load_failed = False

    def tearDown(self):
        self.ndb._nodedb = self._prev
        self.ndb._dirty = self._dirty
        self.ndb._load_failed = self._failed

    def test_atomic_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "nodedb.json")
            with patch.object(self.ndb, "_path", return_value=path):
                self.ndb.update_node(42, long_name="Chris", short_name="CR36")
                self.assertTrue(self.ndb.save_nodedb())
                self.assertTrue(os.path.isfile(path))
                self.assertFalse(os.path.exists(path + ".tmp"))
                self.ndb._nodedb = {}
                self.ndb.load_nodedb()
                self.assertEqual(self.ndb.get_node_short_name(42), "CR36")

    def test_corrupt_load_does_not_clobber_with_empty_save(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "nodedb.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not-json")
            with patch.object(self.ndb, "_path", return_value=path):
                self.ndb.load_nodedb()
                self.assertTrue(self.ndb._load_failed)
                self.ndb._dirty = True
                self.assertFalse(self.ndb.save_nodedb())
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(f.read(), "{not-json")

    def test_get_name_falls_back_when_live_stub_has_no_user(self):
        from modules import system as sysmod

        node_id = 0xBACE3F38
        stub = {"num": node_id, "user": {}}
        iface = MagicMock()
        iface.nodesByNum = {node_id: stub}
        iface.nodes = {"x": stub}

        self.ndb.update_node(node_id, long_name="CR36p *meshhessen.de*", short_name="CR36")
        with patch.dict(sysmod.__dict__, {"interface1": iface}):
            self.assertEqual(
                sysmod.get_name_from_number(node_id, "short", 1), "CR36"
            )
            self.assertEqual(
                sysmod.get_name_from_number(node_id, "long", 1),
                "CR36p *meshhessen.de*",
            )


if __name__ == "__main__":
    unittest.main()
