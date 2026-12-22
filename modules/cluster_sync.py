"""
Hessenbot Cluster Sync — local stores ↔ CouchDB, record by record.

Covers the data the bot keeps outside the BBS-DM queue:

  hessenbot_bbs         public BBS posts (in-memory list + data/bbsdb.pkl)
  hessenbot_locations   saved locations (SQLite)
  hessenbot_checklist   check-ins and check-outs (SQLite)
  hessenbot_inventory   inventory items, transactions and carts (SQLite)
  hessenbot_group_dm    group DMs with per-recipient progress, presets
  hessenbot_polls       polls and votes (data/polls.pkl)
  hessenbot_nodedb      names and public keys of known nodes (data/nodedb.json)
  hessenbot_blitzwatch  lightning watch settings and last alerts (SQLite)
  hessenbot_news        news text files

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
    """Hash of a record's stable fields.

    Fields whose name starts with "~" travel with the record but do not count
    as a change (e.g. when a node was last heard).
    """
    stable = {k: v for k, v in fields.items() if not k.startswith("~")}
    raw = json.dumps(stable, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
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
    # False: a record removed here stays in the cluster (NodeDB housekeeping
    # at one site must not make the others forget a node).
    propagate_deletes = True
    # False for stores that legitimately run empty (retention clears them).
    guard_reset = True

    def read(self) -> Optional[Records]:
        """Local records by key, or None when the store is not available."""
        raise NotImplementedError

    def apply(self, upserts: Records, deletes: Records) -> None:
        """Write pulled records / remove deleted ones in the local store."""
        raise NotImplementedError

    def merge(self, mine: Fields, theirs: Fields) -> Optional[Fields]:
        """Combine two differing versions of one record, or None.

        None (default) means whole-record rules: the side that changed wins.
        A merge must give the same result on every node for the same pair,
        whichever side is "mine".
        """
        return None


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


# Remote documents per database, kept between rounds and refreshed from
# CouchDB's changes feed, so a round costs what changed, not the whole
# database. Lost on restart; the first round then reads everything once.
_remote_cache: Dict[Tuple[int, str], Dict[str, Any]] = {}


def _remote_docs(client: Any, db: str) -> Dict[str, Dict]:
    changes = getattr(client, "changes", None)
    if not callable(changes):
        return {str(d["sync_key"]): d for d in client.all_docs(db) if d.get("sync_key")}
    cache = _remote_cache.setdefault((id(client), db), {"seq": "0", "docs": {}})
    docs, seq = changes(db, cache["seq"])
    for doc in docs:
        key = doc.get("sync_key")
        if key:
            cache["docs"][str(key)] = doc
    cache["seq"] = seq
    return dict(cache["docs"])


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
    if coll.guard_reset and not local and len(base) >= _RESET_GUARD:
        logger.warning(
            f"ClusterSync: {coll.db}: local store is empty but {len(base)} records "
            f"were in sync — treating it as reset and pulling them back"
        )
        base = {}

    remote = _remote_docs(client, coll.db)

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
                theirs = doc.get("fields")
                merged = coll.merge(mine, theirs) if isinstance(theirs, dict) else None
                if merged is not None:
                    merged_hash = record_hash(merged)
                    if merged_hash == remote_hash:
                        upserts[key] = theirs            # the other side is ahead
                        pending[key] = remote_hash
                        continue
                    if merged_hash != digest:
                        # Both sides contribute: store the combination here and there
                        if _push(client, coll.db, key, merged, merged_hash, node_id):
                            stats["pushed"] += 1
                            upserts[key] = merged
                            pending[key] = merged_hash
                        elif known is not None:
                            new_base[key] = known
                        continue
                    # merged == mine: this side is ahead, push below
                elif known is not None and digest == known and isinstance(theirs, dict):
                    upserts[key] = theirs                # changed elsewhere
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
            if not coll.propagate_deletes:
                if str(doc.get("sync_hash") or "") == known:
                    new_base[key] = known                # removed here only
                    continue
                # changed elsewhere since: take it again (falls through to pull)
            elif _tombstone(client, coll.db, key, node_id):  # deleted here
                stats["deleted_remote"] += 1
                continue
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
# Inventory — tables items, transactions, transaction_items, carts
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
        for r in conn.execute(
            "SELECT c.user_id, i.item_name, c.quantity, c.added_date "
            "FROM carts c JOIN items i ON c.item_id = i.item_id"
        ):
            f = {
                "kind": "cart",
                "user": _text(r["user_id"]),
                "item": _text(r["item_name"]),
                "quantity": _int(r["quantity"]),
                "added_date": _text(r["added_date"]),
            }
            out.setdefault(make_key("cart", f["user"], f["item"]), f)
        return out

    def _apply(self, conn: sqlite3.Connection, upserts: Records, deletes: Records) -> None:
        tx_id_by_key = {key: tid for tid, key, _f in self._transactions(conn)}
        for key, f in deletes.items():
            if f.get("kind") == "transaction":
                tid = tx_id_by_key.get(key)
                if tid is not None:
                    conn.execute("DELETE FROM transaction_items WHERE transaction_id = ?", (tid,))
                    conn.execute("DELETE FROM transactions WHERE transaction_id = ?", (tid,))
        cart_where = "user_id = ? AND item_id = (SELECT item_id FROM items WHERE item_name = ?)"
        for f in deletes.values():
            if f.get("kind") == "cart":
                conn.execute(f"DELETE FROM carts WHERE {cart_where}", (f["user"], f["item"]))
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
        for f in upserts.values():
            if f.get("kind") != "cart" or _text(f.get("item")) not in item_ids:
                continue
            ident = (_text(f.get("user")), _text(f.get("item")))
            cur = conn.execute(
                f"UPDATE carts SET quantity = ?, added_date = ? WHERE {cart_where}",
                (_int(f.get("quantity")), _text(f.get("added_date"))) + ident,
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO carts (user_id, item_id, quantity, added_date) VALUES (?, ?, ?, ?)",
                    (ident[0], item_ids[ident[1]], _int(f.get("quantity")), _text(f.get("added_date"))),
                )


# ---------------------------------------------------------------------------
# Group DMs — bbs_group_dm.group_dms / group_presets (pickle)
# ---------------------------------------------------------------------------

_PROGRESS_RANK = {
    "queued": 0, "delivering": 0, "awaiting_user_ack": 2,
    "delivered": 3, "acked": 3, "expired": 3, "failed": 3, "cancelled": 3,
}


def _tiebreak(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _recipient_progress(rec: Fields) -> Tuple[int, int, int, float, str]:
    return (
        _PROGRESS_RANK.get(_text(rec.get("state")) or "queued", 0),
        1 if rec.get("mesh_acked") else 0,
        _int(rec.get("attempt_count")),
        _float(rec.get("status_changed_at")) or 0.0,
        _tiebreak(rec),
    )


class GroupDms(Collection):
    """Group DMs are identified by their random id; so are presets.

    Like 1:1 DMs they are delivered by one node at a time (see
    cluster.is_acting_node), but two nodes may have made progress on
    different recipients — e.g. a slave during an outage. merge() keeps the
    further state of every recipient.
    """

    db = "hessenbot_group_dm"
    guard_reset = False   # groups leave the list after their retention time

    _REC_FIELDS = (
        "to", "state", "attempt_count", "last_attempt_at", "created_at", "mesh_acked",
        "user_acked", "user_acked_at", "msg_id", "status_changed_at", "history",
    )
    _GROUP_FIELDS = ("created_at", "from", "body", "require_user_ack", "public", "alert_bell")

    def read(self) -> Optional[Records]:
        import modules.bbs_group_dm as gdm
        import modules.settings as st

        if not getattr(st, "bbs_enabled", False):
            return None
        out: Records = {}
        with gdm._lock:
            for g in gdm.group_dms:
                gid = _text(g.get("id"))
                if not gid:
                    continue
                recs = []
                for rec in g.get("recipients") or []:
                    r = {k: rec.get(k) for k in self._REC_FIELDS}
                    if r["state"] == "delivering":
                        r["state"] = "queued"   # a send in flight is not shared
                    recs.append(r)
                f: Fields = {"kind": "group", "id": gid, "state": _text(g.get("state")) or "open"}
                f.update({k: g.get(k) for k in self._GROUP_FIELDS})
                f["recipients"] = recs
                out[f"g{gid}"] = f
            for p in gdm.group_presets:
                pid = _text(p.get("id"))
                if pid:
                    out[f"p{pid}"] = {
                        "kind": "preset", "id": pid, "name": _text(p.get("name")),
                        "nodes": [_int(n) for n in p.get("nodes") or []],
                        "updated_at": _float(p.get("updated_at")) or 0.0,
                    }
        return out

    def merge(self, mine: Fields, theirs: Fields) -> Optional[Fields]:
        kind = mine.get("kind")
        if kind != theirs.get("kind"):
            return None
        if kind == "preset":
            a = (_float(mine.get("updated_at")) or 0.0, _tiebreak(mine))
            b = (_float(theirs.get("updated_at")) or 0.0, _tiebreak(theirs))
            return dict(mine if a >= b else theirs)
        if kind != "group":
            return None
        by_to: Dict[int, Fields] = {}
        for rec in list(mine.get("recipients") or []) + list(theirs.get("recipients") or []):
            to = _int(rec.get("to"))
            best = by_to.get(to)
            if best is None or _recipient_progress(rec) > _recipient_progress(best):
                by_to[to] = rec
        recipients = [dict(by_to[to]) for to in sorted(by_to)]
        base = mine if _tiebreak(mine) >= _tiebreak(theirs) else theirs
        merged = {k: v for k, v in base.items() if k != "recipients"}
        if "cancelled" in (mine.get("state"), theirs.get("state")):
            merged["state"] = "cancelled"
        elif recipients and all(
            _PROGRESS_RANK.get(_text(r.get("state")), 0) >= 3 for r in recipients
        ):
            merged["state"] = "done"
        else:
            merged["state"] = "open"
        merged["recipients"] = recipients
        return merged

    def apply(self, upserts: Records, deletes: Records) -> None:
        import modules.bbs_group_dm as gdm

        with gdm._lock:
            for f in deletes.values():
                target = gdm.group_dms if f.get("kind") == "group" else gdm.group_presets
                target[:] = [x for x in target if _text(x.get("id")) != f.get("id")]
            groups = {_text(g.get("id")): g for g in gdm.group_dms}
            presets = {_text(p.get("id")): p for p in gdm.group_presets}
            for f in upserts.values():
                if f.get("kind") == "preset":
                    preset = presets.get(_text(f.get("id")))
                    fresh = gdm.migrate_preset(
                        {"id": f.get("id"), "name": f.get("name"), "nodes": f.get("nodes"),
                         "updated_at": f.get("updated_at")}
                    )
                    if preset is None:
                        gdm.group_presets.append(fresh)
                    else:
                        preset.update(fresh)
                    continue
                if f.get("kind") != "group":
                    continue
                g = groups.get(_text(f.get("id")))
                if g is None:
                    gdm.group_dms.append(
                        gdm.migrate_group_dm({k: v for k, v in f.items() if k != "kind"})
                    )
                    continue
                for k in self._GROUP_FIELDS + ("state",):
                    if k in f:
                        g[k] = f[k]
                current = {_int(r.get("to")): r for r in g.get("recipients") or []}
                ordered = []
                for rf in f.get("recipients") or []:
                    rec = current.get(_int(rf.get("to")))
                    if rec is None:
                        rec = gdm.migrate_recipient(dict(rf))
                    elif rec.get("state") != "delivering":
                        # Same dict object: a delivery in progress holds on to it
                        rec.update({k: rf.get(k) for k in self._REC_FIELDS if k in rf})
                    ordered.append(rec)
                g["recipients"] = ordered
            gdm.save_group_dms()
            gdm.save_group_presets()


# ---------------------------------------------------------------------------
# Polls — polls._poll_store (data/polls.pkl)
# ---------------------------------------------------------------------------

class Polls(Collection):
    """A poll is identified by question + creation time; every vote is its own
    record (poll + voter), so votes cast at different sites never collide.
    Poll numbers are local; a pulled poll keeps the origin's number if free.
    """

    db = "hessenbot_polls"
    guard_reset = False

    @staticmethod
    def _poll_key(poll: Fields) -> str:
        return make_key("poll", _text(poll.get("question")), _text(poll.get("created")))

    def read(self) -> Optional[Records]:
        import modules.polls as polls
        import modules.settings as st

        if not getattr(st, "polls_enabled", True):
            return None
        out: Records = {}
        for pid, poll in list((polls._poll_store.get("polls") or {}).items()):
            pkey = self._poll_key(poll)
            out[pkey] = {
                "kind": "poll",
                "title": _text(poll.get("title")),
                "question": _text(poll.get("question")),
                "options": [_text(o) for o in poll.get("options") or []],
                "active": bool(poll.get("active", True)),
                "created": _text(poll.get("created")),
                "~id": _int(pid),
            }
            for node, option in list((poll.get("node_choice") or {}).items()):
                out[make_key("vote", pkey, node)] = {
                    "kind": "vote", "poll_key": pkey, "node": _text(node), "option": _int(option),
                }
        return out

    @staticmethod
    def _set_vote(poll: Fields, node: str, option: Optional[int]) -> None:
        votes = poll.setdefault("votes", {})
        for voters in votes.values():
            if node in voters:
                voters.remove(node)
        choice = poll.setdefault("node_choice", {})
        if option is None:
            choice.pop(node, None)
        else:
            votes.setdefault(str(option), []).append(node)
            choice[node] = option

    def apply(self, upserts: Records, deletes: Records) -> None:
        import modules.polls as polls

        store = polls._poll_store
        items = store.setdefault("polls", {})
        by_key = {self._poll_key(poll): pid for pid, poll in items.items()}
        for key, f in deletes.items():
            if f.get("kind") == "vote" and f.get("poll_key") in by_key:
                self._set_vote(items[by_key[f["poll_key"]]], _text(f.get("node")), None)
        for key, f in deletes.items():
            if f.get("kind") == "poll" and key in by_key:
                del items[by_key.pop(key)]
        for key, f in upserts.items():
            if f.get("kind") != "poll":
                continue
            options = [_text(o) for o in f.get("options") or []]
            if key in by_key:
                poll = items[by_key[key]]
                poll["title"] = _text(f.get("title"))
                poll["options"] = options
                poll["active"] = bool(f.get("active", True))
                continue
            pid = _int(f.get("~id"))
            if pid <= 0 or str(pid) in items:
                pid = max([_int(store.get("next_id"), 1)] + [_int(p) + 1 for p in items])
            items[str(pid)] = {
                "id": pid,
                "title": _text(f.get("title")),
                "question": _text(f.get("question")),
                "options": options,
                "active": bool(f.get("active", True)),
                "created": _text(f.get("created")),
                "votes": {str(i): [] for i in range(len(options))},
                "node_choice": {},
            }
            by_key[key] = str(pid)
            store["next_id"] = max(_int(store.get("next_id"), 1), pid + 1)
        for f in upserts.values():
            if f.get("kind") != "vote" or f.get("poll_key") not in by_key:
                continue   # its poll is not here yet — applied in a later round
            poll = items[by_key[f["poll_key"]]]
            option = _int(f.get("option"), -1)
            if 0 <= option < len(poll.get("options") or []):
                self._set_vote(poll, _text(f.get("node")), option)
        polls.save_polls()


# ---------------------------------------------------------------------------
# NodeDB — nodedb._nodedb (data/nodedb.json): names and public keys
# ---------------------------------------------------------------------------

class NodeDb(Collection):
    """Shares what is stable about a node: long name, short name, public key.

    When a node was last heard and how many hops away it is differ per site
    and stay local. Housekeeping that drops old entries at one site does not
    remove them elsewhere.
    """

    db = "hessenbot_nodedb"
    propagate_deletes = False
    _SHARED = ("longName", "shortName", "publicKey")

    def read(self) -> Optional[Records]:
        import modules.nodedb as ndb

        ndb._ensure_nodedb_loaded()
        if getattr(ndb, "_load_failed", False):
            return None
        try:
            entries = list(ndb._nodedb.items())
        except RuntimeError:
            return None   # changed while copying; next round
        out: Records = {}
        for node_id, entry in entries:
            f: Fields = {"id": _text(node_id)}
            f.update({k: _text(entry.get(k)) for k in self._SHARED})
            if not any(f[k] for k in self._SHARED):
                continue
            f["~seen"] = _float(entry.get("lastSeen")) or 0.0
            out[f"n{f['id']}"] = f
        return out

    def merge(self, mine: Fields, theirs: Fields) -> Optional[Fields]:
        newer_first = sorted(
            (mine, theirs),
            key=lambda f: (_float(f.get("~seen")) or 0.0, _tiebreak(f)),
            reverse=True,
        )
        merged: Fields = {"id": _text(mine.get("id"))}
        for k in self._SHARED:
            merged[k] = _text(newer_first[0].get(k)) or _text(newer_first[1].get(k))
        merged["~seen"] = _float(newer_first[0].get("~seen")) or 0.0
        return merged

    def apply(self, upserts: Records, deletes: Records) -> None:
        import modules.nodedb as ndb

        now = time.time()
        for f in upserts.values():
            node_id = _text(f.get("id"))
            if not node_id.isdigit():
                continue
            seen = _float(f.get("~seen")) or now
            entry = ndb._nodedb.setdefault(node_id, {"firstSeen": seen, "lastSeen": seen})
            for k in self._SHARED:
                if _text(f.get(k)):
                    entry[k] = _text(f.get(k))
        if upserts:
            ndb._dirty = True


# ---------------------------------------------------------------------------
# Blitzwatch — tables blitzwatch, blitzwatch_locations, blitzwatch_meta
# ---------------------------------------------------------------------------

class Blitzwatch(_SqliteCollection):
    """Watch settings per node and extra locations, plus when each was last
    alerted. The alert times are records of their own that only move
    forward, so a failover does not repeat an alert inside the cooldown.
    One-time web setup codes stay local.
    """

    db = "hessenbot_blitzwatch"
    _CHANNEL_META = "last_channel_alert_ts"

    def _path(self) -> Optional[str]:
        import modules.blitzwatch as bw
        import modules.settings as st

        if not getattr(st, "blitz_watch_enabled", True):
            return None
        path = bw._db_path()
        return path if os.path.exists(path) else None

    def _read(self, conn: sqlite3.Connection) -> Records:
        out: Records = {}
        for r in conn.execute(
            "SELECT node_id, enabled, radius_km, last_alert_ts, home_mode, home_lat, "
            "home_lon, home_label FROM blitzwatch"
        ):
            node = _int(r["node_id"])
            out[f"bw{node}"] = {
                "kind": "prefs", "node": node, "enabled": _int(r["enabled"], 1),
                "radius": _int(r["radius_km"]), "home_mode": _text(r["home_mode"]),
                "home_lat": _float(r["home_lat"]), "home_lon": _float(r["home_lon"]),
                "home_label": _text(r["home_label"]),
            }
            if (_float(r["last_alert_ts"]) or 0.0) > 0:
                out[f"bwa{node}"] = {
                    "kind": "alert", "node": node, "slot": 0, "ts": _float(r["last_alert_ts"]),
                }
        for r in conn.execute(
            "SELECT node_id, slot, label, lat, lon, radius_km, last_alert_ts "
            "FROM blitzwatch_locations"
        ):
            node, slot = _int(r["node_id"]), _int(r["slot"])
            out[f"bwl{node}_{slot}"] = {
                "kind": "location", "node": node, "slot": slot, "label": _text(r["label"]),
                "lat": _float(r["lat"]), "lon": _float(r["lon"]), "radius": _int(r["radius_km"]),
            }
            if (_float(r["last_alert_ts"]) or 0.0) > 0:
                out[f"bwa{node}_{slot}"] = {
                    "kind": "alert", "node": node, "slot": slot, "ts": _float(r["last_alert_ts"]),
                }
        row = conn.execute(
            "SELECT value FROM blitzwatch_meta WHERE key = ?", (self._CHANNEL_META,)
        ).fetchone()
        channel_ts = _float(row["value"]) if row else None
        if channel_ts and channel_ts > 0:
            out["bwa_channel"] = {"kind": "alert", "node": 0, "slot": -1, "ts": channel_ts}
        return out

    def merge(self, mine: Fields, theirs: Fields) -> Optional[Fields]:
        if mine.get("kind") != "alert" or theirs.get("kind") != "alert":
            return None
        return dict(mine if (_float(mine.get("ts")) or 0.0) >= (_float(theirs.get("ts")) or 0.0) else theirs)

    def _apply(self, conn: sqlite3.Connection, upserts: Records, deletes: Records) -> None:
        for f in deletes.values():
            if f.get("kind") == "prefs":
                conn.execute("DELETE FROM blitzwatch WHERE node_id = ?", (f["node"],))
            elif f.get("kind") == "location":
                conn.execute(
                    "DELETE FROM blitzwatch_locations WHERE node_id = ? AND slot = ?",
                    (f["node"], f["slot"]),
                )
        for f in upserts.values():
            kind = f.get("kind")
            node, slot = _int(f.get("node")), _int(f.get("slot"))
            if kind == "prefs":
                values = (
                    _int(f.get("enabled"), 1), _int(f.get("radius")),
                    _text(f.get("home_mode")) or "gps", _float(f.get("home_lat")),
                    _float(f.get("home_lon")), f.get("home_label"),
                )
                cur = conn.execute(
                    "UPDATE blitzwatch SET enabled = ?, radius_km = ?, home_mode = ?, "
                    "home_lat = ?, home_lon = ?, home_label = ? WHERE node_id = ?",
                    values + (node,),
                )
                if cur.rowcount == 0:
                    conn.execute(
                        "INSERT INTO blitzwatch (enabled, radius_km, home_mode, home_lat, "
                        "home_lon, home_label, node_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        values + (node,),
                    )
            elif kind == "location":
                values = (
                    _text(f.get("label")), _float(f.get("lat")), _float(f.get("lon")),
                    _int(f.get("radius")),
                )
                cur = conn.execute(
                    "UPDATE blitzwatch_locations SET label = ?, lat = ?, lon = ?, "
                    "radius_km = ? WHERE node_id = ? AND slot = ?",
                    values + (node, slot),
                )
                if cur.rowcount == 0:
                    conn.execute(
                        "INSERT INTO blitzwatch_locations (label, lat, lon, radius_km, "
                        "node_id, slot) VALUES (?, ?, ?, ?, ?, ?)",
                        values + (node, slot),
                    )
        # Alert times last: their rows may have been created just above
        for f in upserts.values():
            if f.get("kind") != "alert":
                continue
            node, slot, ts = _int(f.get("node")), _int(f.get("slot")), _float(f.get("ts")) or 0.0
            if slot < 0:
                conn.execute(
                    "INSERT OR REPLACE INTO blitzwatch_meta (key, value) VALUES (?, ?)",
                    (self._CHANNEL_META, repr(ts)),
                )
            elif slot == 0:
                conn.execute(
                    "UPDATE blitzwatch SET last_alert_ts = ? WHERE node_id = ?", (ts, node)
                )
            else:
                conn.execute(
                    "UPDATE blitzwatch_locations SET last_alert_ts = ? "
                    "WHERE node_id = ? AND slot = ?",
                    (ts, node, slot),
                )


# ---------------------------------------------------------------------------
# News — the main news file and data/<source>_news.txt
# ---------------------------------------------------------------------------

class News(Collection):
    db = "hessenbot_news"
    MAX_BYTES = 64 * 1024
    _SOURCE_NAME = "_news.txt"

    @staticmethod
    def _main_path() -> str:
        import modules.settings as st
        from modules.paths import path_in_repo

        return path_in_repo(getattr(st, "news_file_path", "") or "data/news.txt")

    @staticmethod
    def _data_dir() -> str:
        from modules.paths import path_in_repo

        return path_in_repo("data")

    def _path_for(self, name: str) -> Optional[str]:
        """File behind a record name; None for anything but a plain news file name."""
        if name == "main":
            return self._main_path()
        ok = (
            name.endswith(self._SOURCE_NAME)
            and name == os.path.basename(name)
            and all(c.isalnum() or c in "_.-" for c in name)
            and not name.startswith(".")
        )
        return os.path.join(self._data_dir(), name) if ok else None

    def read(self) -> Optional[Records]:
        names = ["main"]
        main = os.path.abspath(self._main_path())
        try:
            for entry in sorted(os.listdir(self._data_dir())):
                path = os.path.join(self._data_dir(), entry)
                if self._path_for(entry) and os.path.abspath(path) != main:
                    names.append(entry)
        except OSError:
            pass
        out: Records = {}
        for name in names:
            path = self._path_for(name)
            try:
                if not path or not os.path.isfile(path) or os.path.getsize(path) > self.MAX_BYTES:
                    continue
                with open(path, "rb") as fh:
                    out[make_key("news", name)] = {
                        "name": name, "content": fh.read().decode("utf-8", "replace"),
                    }
            except OSError as e:
                logger.debug(f"ClusterSync: news file {name} unreadable: {e}")
                return None
        return out

    def apply(self, upserts: Records, deletes: Records) -> None:
        for f in deletes.values():
            path = self._path_for(_text(f.get("name")))
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except OSError as e:
                logger.warning(f"ClusterSync: could not remove news file: {e}")
        for f in upserts.values():
            path = self._path_for(_text(f.get("name")))
            content = _text(f.get("content")).encode("utf-8")
            if not path or len(content) > self.MAX_BYTES:
                continue
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                tmp = f"{path}.clustertmp"
                with open(tmp, "wb") as fh:
                    fh.write(content)
                os.replace(tmp, path)
            except OSError as e:
                logger.warning(f"ClusterSync: could not write news file: {e}")


# ---------------------------------------------------------------------------
# Entry points used by cluster_store's sync bridge
# ---------------------------------------------------------------------------

COLLECTIONS: Dict[str, Collection] = {
    "bbs": BbsPosts(),
    "locations": Locations(),
    "checklist": Checklist(),
    "inventory": Inventory(),
    "group_dm": GroupDms(),
    "polls": Polls(),
    "nodedb": NodeDb(),
    "blitzwatch": Blitzwatch(),
    "news": News(),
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
