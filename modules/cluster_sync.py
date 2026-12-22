"""
Hessenbot Cluster Sync — local stores ↔ CouchDB, record by record.

Covers the data the bot keeps outside the BBS-DM queue:

  hessenbot_bbs        public BBS posts (in-memory list + data/bbsdb.pkl)
  hessenbot_locations  saved locations (SQLite)
  hessenbot_checklist  check-ins and check-outs (SQLite)
  hessenbot_inventory  inventory items and transactions (SQLite)

Every node runs the same loop against its own CouchDB; CouchDB replication
carries the documents between the nodes (see cluster_store.py).

How one record is reconciled
----------------------------
Each record has a cluster-wide key and a hash of its portable fields (no
local row ids). The node remembers, per key, the hash it last agreed on with
CouchDB (the "base", data/cluster_sync_state.json). Comparing local, remote
and base tells who changed:

  local == remote                  nothing to do
  only local changed / new         push
  only remote changed / new        pull
  both changed                     local wins; the other side pulls next round
  gone locally, known in base      deleted here → tombstone in CouchDB
  tombstone in CouchDB, unchanged  deleted elsewhere → delete here
  tombstone, but changed/new here  re-created here → push again

Documents are never removed from CouchDB, only marked deleted, so a deletion
reaches nodes that were offline.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from modules.log import logger

STATE_FILE = os.path.join("data", "cluster_sync_state.json")

# A local store that is suddenly empty while this many records were in sync
# is treated as reset (file replaced, fresh install) — not as that many
# deletions. The records are pulled back instead of being deleted everywhere.
_RESET_GUARD = 3

Fields = Dict[str, Any]
Records = Dict[str, Fields]


def make_key(*parts: Any) -> str:
    """Cluster-wide record key from its identifying values."""
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]


def record_hash(fields: Fields) -> str:
    raw = json.dumps(fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Sync state (base hashes)
# ---------------------------------------------------------------------------

def load_state(path: str = STATE_FILE) -> Dict[str, Dict[str, str]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return {
                str(db): {str(k): str(v) for k, v in keys.items()}
                for db, keys in data.items()
                if isinstance(keys, dict)
            }
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning(f"ClusterSync: state file unreadable, starting fresh: {e}")
    return {}


def save_state(state: Dict[str, Dict[str, str]], path: str = STATE_FILE) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, sort_keys=True)
        os.replace(tmp, path)
    except Exception as e:
        logger.warning(f"ClusterSync: could not save sync state: {e}")


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class Collection:
    """One local store mirrored into one CouchDB database."""

    db = ""

    def read(self) -> Optional[Records]:
        """Local records by key, or None when the store is not available."""
        raise NotImplementedError

    def apply(self, upserts: Records, deletes: Records) -> None:
        """Write pulled records / remove deleted ones in the local store."""
        raise NotImplementedError


def _push(client: Any, db: str, key: str, fields: Fields, digest: str, node_id: str) -> bool:
    doc = {
        "sync_key": key,
        "sync_hash": digest,
        "fields": fields,
        "origin_node": node_id,
        "updated_at": time.time(),
    }
    return bool(client.put(db, f"r_{key}", doc))


def _tombstone(client: Any, db: str, key: str, node_id: str) -> bool:
    doc = {
        "sync_key": key,
        "deleted": True,
        "deleted_by": node_id,
        "deleted_at": time.time(),
    }
    return bool(client.put(db, f"r_{key}", doc))


def sync_collection(
    coll: Collection,
    client: Any,
    state: Dict[str, Dict[str, str]],
    node_id: str = "",
) -> Dict[str, int]:
    """Reconcile one collection. Returns counters; updates ``state`` in place."""
    stats = {"pushed": 0, "pulled": 0, "deleted_local": 0, "deleted_remote": 0}
    local = coll.read()
    if local is None:
        return stats

    base = dict(state.get(coll.db) or {})
    if not local and len(base) >= _RESET_GUARD:
        logger.warning(
            f"ClusterSync: {coll.db}: local store is empty but {len(base)} records "
            f"were in sync — treating it as reset and pulling them back"
        )
        base = {}

    remote: Dict[str, Dict] = {}
    for doc in client.all_docs(coll.db):
        key = doc.get("sync_key")
        if key:
            remote[str(key)] = doc

    new_base: Dict[str, str] = {}
    upserts: Records = {}
    deletes: Records = {}
    pending: Dict[str, str] = {}   # pulled key → remote hash, confirmed after apply

    for key in set(local) | set(remote) | set(base):
        mine = local.get(key)
        doc = remote.get(key)
        known = base.get(key)
        doc_deleted = bool(doc and doc.get("deleted"))

        if mine is not None:
            digest = record_hash(mine)
            if doc is not None and doc_deleted and known is not None and digest == known:
                deletes[key] = mine                      # deleted elsewhere
                continue
            if doc is not None and not doc_deleted:
                remote_hash = str(doc.get("sync_hash") or "")
                if remote_hash == digest:
                    new_base[key] = digest
                    continue
                if known is not None and digest == known and isinstance(doc.get("fields"), dict):
                    upserts[key] = doc["fields"]         # changed elsewhere
                    pending[key] = remote_hash
                    continue
            # new here, changed here, changed on both sides, or re-created
            if _push(client, coll.db, key, mine, digest, node_id):
                new_base[key] = digest
                stats["pushed"] += 1
            elif known is not None:
                new_base[key] = known
            continue

        if doc is None or doc_deleted:
            continue                                     # gone everywhere
        if known is not None:
            if _tombstone(client, coll.db, key, node_id):  # deleted here
                stats["deleted_remote"] += 1
            else:
                new_base[key] = known
            continue
        if isinstance(doc.get("fields"), dict):
            upserts[key] = doc["fields"]                 # new elsewhere
            pending[key] = str(doc.get("sync_hash") or "")

    if upserts or deletes:
        coll.apply(upserts, deletes)
        after = coll.read() or {}
        for key, remote_hash in pending.items():
            if key in after:
                new_base[key] = remote_hash
                stats["pulled"] += 1
            else:
                # Not applied (e.g. a reference is still missing): no base
                # entry, so the next round retries instead of reading the
                # missing record as a local deletion.
                logger.debug(f"ClusterSync: {coll.db}: could not apply {key}, will retry")
        for key in deletes:
            if key in after:
                if key in base:
                    new_base[key] = base[key]
            else:
                stats["deleted_local"] += 1

    state[coll.db] = new_base
    return stats


# ---------------------------------------------------------------------------
# BBS posts — bbstools.bbs_messages + data/bbsdb.pkl
# ---------------------------------------------------------------------------

class BbsPosts(Collection):
    """Row: [id, subject, body, from, when, thread, replyto]; ids are local.

    Key = subject + body, the same rule the BBS uses to reject duplicates.
    """

    db = "hessenbot_bbs"

    @staticmethod
    def _key(row: List[Any]) -> str:
        return make_key("bbs", _text(row[1]).strip().lower(), _text(row[2]).strip().lower())

    def read(self) -> Optional[Records]:
        import modules.bbstools as bbs
        import modules.settings as st

        if not getattr(st, "bbs_enabled", False):
            return None
        with bbs._bbs_lock:
            rows = [
                bbs.normalize_bbs_public_entry(m)
                for m in bbs.bbs_messages
                if isinstance(m, (list, tuple)) and len(m) >= 3
            ]
        if not rows:
            return None   # not loaded yet — an empty BBS always has the welcome post
        key_by_id = {row[0]: self._key(row) for row in rows}
        out: Records = {}
        for row in rows:
            key = key_by_id[row[0]]
            if key in out:
                continue
            out[key] = {
                "subject": _text(row[1]),
                "body": _text(row[2]),
                "from": _int(row[3]),
                "when": _text(row[4]),
                "thread_key": key_by_id.get(_int(row[5]), "") if _int(row[5]) else "",
                "replyto_key": key_by_id.get(_int(row[6]), "") if _int(row[6]) else "",
            }
        return out

    def apply(self, upserts: Records, deletes: Records) -> None:
        import modules.bbstools as bbs

        with bbs._bbs_lock:
            rows = [
                bbs.normalize_bbs_public_entry(m)
                for m in bbs.bbs_messages
                if isinstance(m, (list, tuple)) and len(m) >= 3
            ]
            rows = [row for row in rows if self._key(row) not in deletes]
            by_key = {self._key(row): row for row in rows}
            for key, f in upserts.items():
                row = by_key.get(key)
                if row is None:
                    row = [0, _text(f.get("subject")), _text(f.get("body")), 0, "", 0, 0]
                    rows.append(row)
                    by_key[key] = row
                row[3] = _int(f.get("from"))
                row[4] = _text(f.get("when"))
            for idx, row in enumerate(rows):
                row[0] = idx + 1
            id_by_key = {key: row[0] for key, row in by_key.items()}
            for key, f in upserts.items():
                row = by_key[key]
                row[5] = id_by_key.get(_text(f.get("thread_key")), 0)
                row[6] = id_by_key.get(_text(f.get("replyto_key")), 0)
            # Keep the list object: other modules hold a reference to it.
            bbs.bbs_messages[:] = rows
            bbs.save_bbsdb()


# ---------------------------------------------------------------------------
# SQLite helpers
# ---------------------------------------------------------------------------

class _SqliteCollection(Collection):
    enabled_flag = ""
    path_setting = ""

    def _path(self) -> Optional[str]:
        import modules.settings as st

        if self.enabled_flag and not getattr(st, self.enabled_flag, False):
            return None
        path = getattr(st, self.path_setting, "") or ""
        return path if path and os.path.exists(path) else None

    def _connect(self) -> Optional[sqlite3.Connection]:
        path = self._path()
        if not path:
            return None
        conn = sqlite3.connect(path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def read(self) -> Optional[Records]:
        conn = self._connect()
        if conn is None:
            return None
        try:
            return self._read(conn)
        except sqlite3.Error as e:
            logger.debug(f"ClusterSync: {self.db}: local read failed: {e}")
            return None
        finally:
            conn.close()

    def apply(self, upserts: Records, deletes: Records) -> None:
        conn = self._connect()
        if conn is None:
            return
        try:
            self._apply(conn, upserts, deletes)
            conn.commit()
        except sqlite3.Error as e:
            conn.rollback()
            logger.warning(f"ClusterSync: {self.db}: local write failed: {e}")
        finally:
            conn.close()

    def _read(self, conn: sqlite3.Connection) -> Records:
        raise NotImplementedError

    def _apply(self, conn: sqlite3.Connection, upserts: Records, deletes: Records) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Locations — table locations
# ---------------------------------------------------------------------------

class Locations(_SqliteCollection):
    db = "hessenbot_locations"
    path_setting = "locations_db"

    def _read(self, conn: sqlite3.Connection) -> Records:
        out: Records = {}
        for r in conn.execute(
            "SELECT location_name, latitude, longitude, altitude, description, "
            "userID, is_public, created_date, created_time FROM locations"
        ):
            f = {
                "name": _text(r["location_name"]),
                "lat": _float(r["latitude"]),
                "lon": _float(r["longitude"]),
                "altitude": _float(r["altitude"]),
                "description": _text(r["description"]),
                "user": _text(r["userID"]),
                "public": 1 if _int(r["is_public"]) else 0,
                "created_date": _text(r["created_date"]),
                "created_time": _text(r["created_time"]),
            }
            out.setdefault(make_key("loc", f["name"], f["user"], f["public"]), f)
        return out

    def _apply(self, conn: sqlite3.Connection, upserts: Records, deletes: Records) -> None:
        where = "location_name = ? AND COALESCE(userID, '') = ? AND COALESCE(is_public, 0) = ?"
        for f in deletes.values():
            conn.execute(f"DELETE FROM locations WHERE {where}", (f["name"], f["user"], f["public"]))
        for f in upserts.values():
            ident = (_text(f.get("name")), _text(f.get("user")), 1 if _int(f.get("public")) else 0)
            values = (
                _float(f.get("lat")), _float(f.get("lon")), _float(f.get("altitude")),
                _text(f.get("description")), _text(f.get("created_date")),
                _text(f.get("created_time")),
            )
            cur = conn.execute(
                "UPDATE locations SET latitude = ?, longitude = ?, altitude = ?, "
                f"description = ?, created_date = ?, created_time = ? WHERE {where}",
                values + ident,
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO locations (latitude, longitude, altitude, description, "
                    "created_date, created_time, location_name, userID, is_public) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    values + ident,
                )


# ---------------------------------------------------------------------------
# Checklist — tables checkin, checkout
# ---------------------------------------------------------------------------

class Checklist(_SqliteCollection):
    """Check-ins are identified by name + date + time. A check-out also
    carries the check-in it closes: "checkout all" writes several rows with
    the same name and time, one per open check-in.
    """

    db = "hessenbot_checklist"
    enabled_flag = "checklist_enabled"
    path_setting = "checklist_db"

    @staticmethod
    def _rows(conn: sqlite3.Connection) -> List[Tuple[str, int, str, Fields]]:
        """(table, local row id, key, fields) for every check-in and check-out."""
        out: List[Tuple[str, int, str, Fields]] = []
        key_by_id: Dict[int, str] = {}
        for r in conn.execute(
            "SELECT checkin_id, checkin_name, checkin_date, checkin_time, location, "
            "checkin_notes, approved, expected_checkin_interval, removed FROM checkin"
        ):
            f = {
                "kind": "checkin",
                "name": _text(r["checkin_name"]),
                "date": _text(r["checkin_date"]),
                "time": _text(r["checkin_time"]),
                "location": _text(r["location"]),
                "notes": _text(r["checkin_notes"]),
                "approved": _int(r["approved"], 1),
                "interval": _int(r["expected_checkin_interval"]),
                "removed": _int(r["removed"]),
            }
            key = make_key("checkin", f["name"], f["date"], f["time"])
            key_by_id[_int(r["checkin_id"])] = key
            out.append(("checkin", _int(r["checkin_id"]), key, f))
        for r in conn.execute(
            "SELECT checkout_id, checkout_name, checkout_date, checkout_time, location, "
            "checkout_notes, checkin_id, removed FROM checkout"
        ):
            f = {
                "kind": "checkout",
                "name": _text(r["checkout_name"]),
                "date": _text(r["checkout_date"]),
                "time": _text(r["checkout_time"]),
                "location": _text(r["location"]),
                "notes": _text(r["checkout_notes"]),
                "checkin_key": key_by_id.get(_int(r["checkin_id"]), ""),
                "removed": _int(r["removed"]),
            }
            key = make_key("checkout", f["name"], f["date"], f["time"], f["checkin_key"])
            out.append(("checkout", _int(r["checkout_id"]), key, f))
        return out

    def _read(self, conn: sqlite3.Connection) -> Records:
        out: Records = {}
        for _table, _row_id, key, f in self._rows(conn):
            out.setdefault(key, f)
        return out

    def _apply(self, conn: sqlite3.Connection, upserts: Records, deletes: Records) -> None:
        ids = {key: (table, row_id) for table, row_id, key, _f in self._rows(conn)}
        for key in deletes:
            if key in ids:
                table, row_id = ids[key]
                conn.execute(f"DELETE FROM {table} WHERE {table}_id = ?", (row_id,))
        # Check-ins first: check-outs refer to them
        for key, f in upserts.items():
            if f.get("kind") != "checkin":
                continue
            values = (
                _text(f.get("location")), _text(f.get("notes")), _int(f.get("approved"), 1),
                _int(f.get("interval")), _int(f.get("removed")),
            )
            if key in ids:
                conn.execute(
                    "UPDATE checkin SET location = ?, checkin_notes = ?, approved = ?, "
                    "expected_checkin_interval = ?, removed = ? WHERE checkin_id = ?",
                    values + (ids[key][1],),
                )
            else:
                conn.execute(
                    "INSERT INTO checkin (location, checkin_notes, approved, "
                    "expected_checkin_interval, removed, checkin_name, checkin_date, "
                    "checkin_time) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    values + (_text(f.get("name")), _text(f.get("date")), _text(f.get("time"))),
                )
        checkin_ids = {
            key: row_id for table, row_id, key, _f in self._rows(conn) if table == "checkin"
        }
        for key, f in upserts.items():
            if f.get("kind") != "checkout":
                continue
            checkin_key = _text(f.get("checkin_key"))
            if checkin_key and checkin_key not in checkin_ids:
                continue   # its check-in is not here yet — applied in a later round
            values = (_text(f.get("location")), _text(f.get("notes")), _int(f.get("removed")))
            if key in ids:
                conn.execute(
                    "UPDATE checkout SET location = ?, checkout_notes = ?, removed = ? "
                    "WHERE checkout_id = ?",
                    values + (ids[key][1],),
                )
            else:
                conn.execute(
                    "INSERT INTO checkout (location, checkout_notes, removed, checkout_name, "
                    "checkout_date, checkout_time, checkin_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    values + (
                        _text(f.get("name")), _text(f.get("date")), _text(f.get("time")),
                        checkin_ids.get(checkin_key),
                    ),
                )


# ---------------------------------------------------------------------------
# Inventory — tables items, transactions, transaction_items (carts stay local)
# ---------------------------------------------------------------------------

class Inventory(_SqliteCollection):
    db = "hessenbot_inventory"
    enabled_flag = "inventory_enabled"
    path_setting = "inventory_db"

    @staticmethod
    def _transactions(conn: sqlite3.Connection) -> List[Tuple[int, str, Fields]]:
        """(local transaction id, key, fields) for every transaction."""
        lines: Dict[int, List[Dict[str, Any]]] = {}
        for r in conn.execute(
            "SELECT ti.transaction_id, i.item_name, ti.quantity, ti.price_at_sale "
            "FROM transaction_items ti JOIN items i ON ti.item_id = i.item_id"
        ):
            lines.setdefault(_int(r["transaction_id"]), []).append({
                "item": _text(r["item_name"]),
                "quantity": _int(r["quantity"]),
                "price": _float(r["price_at_sale"]),
            })
        out = []
        for r in conn.execute(
            "SELECT transaction_id, transaction_type, transaction_date, transaction_time, "
            "user_name, total_amount, notes FROM transactions"
        ):
            tid = _int(r["transaction_id"])
            f = {
                "kind": "transaction",
                "type": _text(r["transaction_type"]),
                "date": _text(r["transaction_date"]),
                "time": _text(r["transaction_time"]),
                "user": _text(r["user_name"]),
                "total": _float(r["total_amount"]),
                "notes": _text(r["notes"]),
                "lines": sorted(
                    lines.get(tid, []),
                    key=lambda ln: (ln["item"], ln["quantity"], ln["price"] or 0.0),
                ),
            }
            # A transaction never changes, so its whole content is its identity.
            out.append((tid, make_key("tx", record_hash(f)), f))
        return out

    def _read(self, conn: sqlite3.Connection) -> Records:
        out: Records = {}
        for r in conn.execute(
            "SELECT item_name, item_price, item_quantity, location, created_date, "
            "updated_date FROM items"
        ):
            f = {
                "kind": "item",
                "name": _text(r["item_name"]),
                "price": _float(r["item_price"]),
                "quantity": _int(r["item_quantity"]),
                "location": _text(r["location"]),
                "created_date": _text(r["created_date"]),
                "updated_date": _text(r["updated_date"]),
            }
            out.setdefault(make_key("item", f["name"]), f)
        for _tid, key, f in self._transactions(conn):
            out.setdefault(key, f)
        return out

    def _apply(self, conn: sqlite3.Connection, upserts: Records, deletes: Records) -> None:
        tx_id_by_key = {key: tid for tid, key, _f in self._transactions(conn)}
        for key, f in deletes.items():
            if f.get("kind") == "transaction":
                tid = tx_id_by_key.get(key)
                if tid is not None:
                    conn.execute("DELETE FROM transaction_items WHERE transaction_id = ?", (tid,))
                    conn.execute("DELETE FROM transactions WHERE transaction_id = ?", (tid,))
        for f in deletes.values():
            if f.get("kind") == "item":
                conn.execute("DELETE FROM items WHERE item_name = ?", (f["name"],))
        # Items first: transaction lines refer to them by name
        for f in upserts.values():
            if f.get("kind") != "item":
                continue
            values = (
                _float(f.get("price")) or 0.0, _int(f.get("quantity")),
                _text(f.get("location")), _text(f.get("created_date")),
                _text(f.get("updated_date")), _text(f.get("name")),
            )
            cur = conn.execute(
                "UPDATE items SET item_price = ?, item_quantity = ?, location = ?, "
                "created_date = ?, updated_date = ? WHERE item_name = ?",
                values,
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO items (item_price, item_quantity, location, created_date, "
                    "updated_date, item_name) VALUES (?, ?, ?, ?, ?, ?)",
                    values,
                )
        item_ids = {
            _text(r["item_name"]): _int(r["item_id"])
            for r in conn.execute("SELECT item_id, item_name FROM items")
        }
        for key, f in upserts.items():
            if f.get("kind") != "transaction" or key in tx_id_by_key:
                continue
            lines = f.get("lines") or []
            if any(_text(ln.get("item")) not in item_ids for ln in lines):
                continue   # item not here yet — applied in a later round
            cur = conn.execute(
                "INSERT INTO transactions (transaction_type, transaction_date, "
                "transaction_time, user_name, total_amount, notes) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _text(f.get("type")), _text(f.get("date")), _text(f.get("time")),
                    _text(f.get("user")), _float(f.get("total")) or 0.0, _text(f.get("notes")),
                ),
            )
            for ln in lines:
                conn.execute(
                    "INSERT INTO transaction_items (transaction_id, item_id, quantity, "
                    "price_at_sale) VALUES (?, ?, ?, ?)",
                    (
                        cur.lastrowid, item_ids[_text(ln.get("item"))],
                        _int(ln.get("quantity")), _float(ln.get("price")) or 0.0,
                    ),
                )


# ---------------------------------------------------------------------------
# Entry points used by cluster_store's sync bridge
# ---------------------------------------------------------------------------

COLLECTIONS: Dict[str, Collection] = {
    "bbs": BbsPosts(),
    "locations": Locations(),
    "checklist": Checklist(),
    "inventory": Inventory(),
}


def sync(name: str, client: Any, node_id: str = "") -> Dict[str, int]:
    """Reconcile one named collection and persist the sync state."""
    coll = COLLECTIONS[name]
    state = load_state()
    before = json.dumps(state.get(coll.db) or {}, sort_keys=True)
    stats = sync_collection(coll, client, state, node_id)
    if json.dumps(state.get(coll.db) or {}, sort_keys=True) != before:
        save_state(state)
    if any(stats.values()):
        logger.info(
            f"ClusterSync: {coll.db}: {stats['pushed']} gesendet, {stats['pulled']} geholt, "
            f"{stats['deleted_local']} lokal gelöscht, {stats['deleted_remote']} als gelöscht gemeldet"
        )
    return stats
