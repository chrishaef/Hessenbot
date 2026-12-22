"""
Hessenbot Cluster Storage — CouchDB adapter + sync bridge.

In STANDALONE mode: this module is never used; existing pkl/SQLite stays intact.
In MASTER/SLAVE mode:
  • CouchDB (local container) is the live data store.
  • A sync-bridge daemon periodically reconciles CouchDB ↔ local pkl/SQLite
    so existing bot code keeps working without modification.
  • CouchDB's built-in replication handles master ↔ slave sync over HTTPS.
  • An outbox table in CouchDB accumulates offline writes on slaves so they
    can be pushed to master on reconnect.

CouchDB databases
-----------------
  hessenbot_bbs         — BBS messages (replicated)
  hessenbot_bbs_dm      — BBS direct-message queue incl. ACK state (replicated)
  hessenbot_locations   — Saved map locations (replicated)
  hessenbot_checklist   — Checklist data (replicated)
  hessenbot_inventory   — Inventory / POS data (replicated)
  hessenbot_slaves      — Slave registry (master-local, NOT replicated)
  hessenbot_outbox      — Offline write buffer on slaves (slave-local)
  hessenbot_keys        — Encrypted key material (filtered replication)
"""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.auth import HTTPBasicAuth

from modules.log import logger


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------

class CouchDB:
    """Minimal CouchDB REST client."""

    def __init__(self, url: str, user: str, password: str) -> None:
        self.base = url.rstrip("/")
        self.auth = HTTPBasicAuth(user, password)
        self.session = requests.Session()
        self.session.auth = self.auth
        self.session.headers.update({"Content-Type": "application/json"})

    def ping(self) -> bool:
        try:
            r = self.session.get(self.base, timeout=5)
            return r.status_code == 200
        except Exception:
            return False

    def ensure_db(self, name: str) -> None:
        url = f"{self.base}/{name}"
        r = self.session.head(url, timeout=5)
        if r.status_code == 404:
            self.session.put(url, timeout=5)

    def get(self, db: str, doc_id: str) -> Optional[Dict]:
        r = self.session.get(f"{self.base}/{db}/{doc_id}", timeout=10)
        return r.json() if r.status_code == 200 else None

    def put(self, db: str, doc_id: str, doc: Dict) -> bool:
        doc = dict(doc)  # never mutate the caller's dict
        existing = self.get(db, doc_id)
        if existing:
            doc["_rev"] = existing["_rev"]
        r = self.session.put(
            f"{self.base}/{db}/{doc_id}",
            data=json.dumps(doc),
            timeout=10,
        )
        return r.status_code in (200, 201)

    def post(self, db: str, doc: Dict) -> Optional[str]:
        """Insert new doc, returns assigned _id or None."""
        r = self.session.post(
            f"{self.base}/{db}",
            data=json.dumps(doc),
            timeout=10,
        )
        if r.status_code in (200, 201):
            return r.json().get("id")
        return None

    def delete(self, db: str, doc_id: str) -> bool:
        doc = self.get(db, doc_id)
        if not doc:
            return False
        r = self.session.delete(
            f"{self.base}/{db}/{doc_id}",
            params={"rev": doc["_rev"]},
            timeout=10,
        )
        return r.status_code in (200, 201)

    def all_docs(self, db: str, include_deleted: bool = False) -> List[Dict]:
        params: Dict[str, Any] = {"include_docs": "true"}
        r = self.session.get(
            f"{self.base}/{db}/_all_docs",
            params=params,
            timeout=30,
        )
        if r.status_code != 200:
            return []
        rows = r.json().get("rows", [])
        docs = [row["doc"] for row in rows if "doc" in row]
        if not include_deleted:
            docs = [d for d in docs if not d.get("_deleted")]
        return docs

    def changes(self, db: str, since: str = "0") -> Tuple[List[Dict], str]:
        """Returns (changed_docs, last_seq)."""
        r = self.session.get(
            f"{self.base}/{db}/_changes",
            params={"since": since, "include_docs": "true"},
            timeout=30,
        )
        if r.status_code != 200:
            return [], since
        data = r.json()
        docs = [
            row["doc"]
            for row in data.get("results", [])
            if "doc" in row and not row["doc"].get("_deleted")
        ]
        return docs, str(data.get("last_seq", since))

    def setup_replication(
        self,
        source: Any,
        target: Any,
        rep_id: str,
        continuous: bool = True,
        selector: Optional[Dict] = None,
    ) -> bool:
        """Create a replication document in _replicator.

        source/target are endpoint objects from replication_endpoint().
        CouchDB 3 rejects bare local database names
        ("local_endpoints_not_supported").
        """
        doc: Dict[str, Any] = {
            "_id": rep_id,
            "source": source,
            "target": target,
            "continuous": continuous,
            "create_target": True,
        }
        if selector:
            doc["selector"] = selector
        return self.put("_replicator", rep_id, doc)


# ---------------------------------------------------------------------------
# Module-level client (lazy init)
# ---------------------------------------------------------------------------

_client: Optional[CouchDB] = None
_lock = threading.Lock()
_bbs_lock = threading.Lock()   # serialises pkl reads/writes vs sync bridge
_SYNC_INTERVAL = 60  # seconds between bridge sync cycles
_sync_thread: Optional[threading.Thread] = None

# CouchDB system databases a single node does not create on its own. The
# replicator needs _replicator, authentication needs _users.
_SYSTEM_DBS = ["_users", "_replicator"]

_DBS = [
    "hessenbot_bbs",
    "hessenbot_bbs_dm",
    "hessenbot_locations",
    "hessenbot_checklist",
    "hessenbot_inventory",
    "hessenbot_slaves",
    "hessenbot_outbox",
    "hessenbot_keys",
]


def _get_client() -> CouchDB:
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                from modules.cluster import config as cluster_cfg
                _client = CouchDB(
                    cluster_cfg.couch_url,
                    cluster_cfg.couch_user,
                    cluster_cfg.couch_pass,
                )
    return _client


def init_databases() -> bool:
    """Ensure all required CouchDB databases exist. Returns True on success."""
    client = _get_client()
    if not client.ping():
        logger.error("ClusterStore: CouchDB not reachable")
        return False
    for db in _SYSTEM_DBS + _DBS:
        client.ensure_db(db)
    logger.info("ClusterStore: databases ready")
    return True


# ---------------------------------------------------------------------------
# Slave registry (master-local)
# ---------------------------------------------------------------------------

def load_slave_registry() -> Dict[str, Dict]:
    client = _get_client()
    docs = client.all_docs("hessenbot_slaves")
    return {d["node_id"]: d for d in docs if "node_id" in d}


def save_slave_registry(registry: Dict[str, Dict]) -> None:
    client = _get_client()
    for node_id, record in registry.items():
        doc = dict(record)
        doc.setdefault("_id", f"slave_{node_id}")
        client.put("hessenbot_slaves", doc["_id"], doc)


# ---------------------------------------------------------------------------
# Key storage (master → slave key transfer via CouchDB replication)
# ---------------------------------------------------------------------------

def store_master_key_for_slave(node_id: str, key_b64: str) -> bool:
    """
    Master stores the encrypted private key so the authorized slave
    can pull it during CouchDB replication.
    The key document is stored in hessenbot_keys and filtered to only
    replicate to the target slave's CouchDB.
    """
    client = _get_client()
    doc = {
        "_id": f"masterkey_{node_id}",
        "type": "master_private_key",
        "target_slave": node_id,
        "key_b64": key_b64,          # in production: encrypt with slave public key
        "issued_at": time.time(),
    }
    return client.put("hessenbot_keys", doc["_id"], doc)


def fetch_master_key(node_id: str) -> Optional[str]:
    """Slave pulls its key document from local CouchDB (replicated from master)."""
    client = _get_client()
    doc = client.get("hessenbot_keys", f"masterkey_{node_id}")
    if doc:
        return doc.get("key_b64")
    return None


# ---------------------------------------------------------------------------
# Outbox — offline write buffer on slaves
# ---------------------------------------------------------------------------

def outbox_append(db_name: str, operation: str, doc: Dict) -> None:
    """
    Record a local write to the outbox when offline.
    On reconnect, push_outbox() drains this to master.
    """
    client = _get_client()
    entry = {
        "db": db_name,
        "operation": operation,   # "upsert" | "delete"
        "doc": doc,
        "ts": time.time(),
    }
    client.post("hessenbot_outbox", entry)


def push_outbox() -> int:
    """
    Drain outbox → POST to master REST API.
    Returns number of records pushed.
    """
    from modules.cluster import master_post
    client = _get_client()
    docs = client.all_docs("hessenbot_outbox")
    pushed = 0
    for entry in docs:
        resp = master_post("/cluster/sync/push", json=entry)
        if resp and resp.status_code == 200:
            client.delete("hessenbot_outbox", entry["_id"])
            pushed += 1
        else:
            logger.warning(
                f"ClusterStore: outbox push failed for {entry.get('_id')}"
            )
    return pushed


# ---------------------------------------------------------------------------
# Replication setup
# ---------------------------------------------------------------------------

# The replicator runs inside the master's CouchDB and reaches its own
# databases under this address (CouchDB's port inside its container).
_REPLICATOR_LOCAL_URL = "http://127.0.0.1:5984"


def replication_endpoint(base_url: str, db: str, user: str, password: str) -> Dict:
    """Endpoint object for a replication document (CouchDB >= 3.2).

    Credentials go into the auth object, not into the URL, so passwords with
    special characters need no escaping.
    """
    return {
        "url": f"{base_url.rstrip('/')}/{db}",
        "auth": {"basic": {"username": user, "password": password}},
    }


def setup_slave_replication(
    slave_couch_url: str,
    slave_user: str,
    slave_pass: str,
    slave_node_id: str,
    replicate_dbs: Optional[List[str]] = None,
) -> None:
    """
    Called on master: set up continuous bidirectional replication
    for the given slave's CouchDB instance.

    slave_couch_url must be reachable from the master's CouchDB.
    Raises RuntimeError when CouchDB rejects a replication document.
    """
    if replicate_dbs is None:
        replicate_dbs = [
            "hessenbot_bbs",
            "hessenbot_bbs_dm",
            "hessenbot_locations",
            "hessenbot_checklist",
            "hessenbot_inventory",
        ]

    client = _get_client()
    from modules.cluster import config as cluster_cfg

    def local(db: str) -> Dict:
        return replication_endpoint(
            _REPLICATOR_LOCAL_URL, db, cluster_cfg.couch_user, cluster_cfg.couch_pass
        )

    def remote(db: str) -> Dict:
        return replication_endpoint(slave_couch_url, db, slave_user, slave_pass)

    safe_id = slave_node_id.replace("!", "").replace(".", "_")
    failed: List[str] = []
    for db in replicate_dbs:
        # Master → Slave
        if not client.setup_replication(
            source=local(db), target=remote(db), rep_id=f"push_{safe_id}_{db}"
        ):
            failed.append(f"push_{safe_id}_{db}")
        # Slave → Master
        if not client.setup_replication(
            source=remote(db), target=local(db), rep_id=f"pull_{safe_id}_{db}"
        ):
            failed.append(f"pull_{safe_id}_{db}")

    # Keys DB: push only master → slave, and only this slave's key document
    if not client.setup_replication(
        source=local("hessenbot_keys"),
        target=remote("hessenbot_keys"),
        rep_id=f"keys_{safe_id}",
        selector={"target_slave": slave_node_id},
    ):
        failed.append(f"keys_{safe_id}")

    if failed:
        raise RuntimeError(
            "CouchDB hat Replikationsdokumente abgelehnt: " + ", ".join(failed)
        )
    logger.info(
        f"ClusterStore: replication configured for slave {slave_node_id}"
    )


# ---------------------------------------------------------------------------
# Sync bridge — CouchDB ↔ local pkl/SQLite
# ---------------------------------------------------------------------------
# This lets existing bot code keep reading/writing pkl+SQLite files
# while CouchDB handles cluster sync in the background.

def start_sync_bridge() -> None:
    global _sync_thread
    if _sync_thread and _sync_thread.is_alive():
        return
    _sync_thread = threading.Thread(
        target=_sync_bridge_loop, daemon=True, name="cluster-sync-bridge"
    )
    _sync_thread.start()
    logger.info(f"ClusterStore: sync bridge started (interval={_SYNC_INTERVAL}s)")


def _sync_bridge_loop() -> None:
    while True:
        try:
            _sync_bbs()
            _sync_bbs_dm()
            _sync_locations()
            _sync_checklist()
            _sync_inventory()
        except Exception as e:
            logger.error(f"ClusterStore: sync bridge error: {e}")
        time.sleep(_SYNC_INTERVAL)


def _sync_bbs() -> None:
    """Push local bbsdb.pkl posts → CouchDB; pull remote posts → bbsdb.pkl."""
    try:
        import modules.settings as st
        bbsdb_path = getattr(st, "bbsdb", "data/bbsdb.pkl")
        if not os.path.exists(bbsdb_path):
            return

        # _bbs_lock serialises us against any other thread writing the pkl
        with _bbs_lock:
            with open(bbsdb_path, "rb") as f:
                local_posts: List[Dict] = pickle.load(f)

        client = _get_client()
        existing = {d.get("local_id"): d for d in client.all_docs("hessenbot_bbs")}

        for post in local_posts:
            post_id = str(post.get("id", ""))
            if post_id and post_id not in existing:
                doc = dict(post)
                doc["local_id"] = post_id
                doc["origin_node"] = _my_node_id()
                client.post("hessenbot_bbs", doc)

        # Pull posts from CouchDB not in local
        local_ids = {str(p.get("id", "")) for p in local_posts}
        remote_new = []
        for doc in client.all_docs("hessenbot_bbs"):
            local_id = str(doc.get("local_id", ""))
            if local_id and local_id not in local_ids:
                remote_new.append({k: v for k, v in doc.items() if not k.startswith("_")})

        if remote_new:
            with _bbs_lock:
                # Re-read under lock so we don't clobber concurrent bot writes
                with open(bbsdb_path, "rb") as f:
                    local_posts = pickle.load(f)
                existing_ids = {str(p.get("id", "")) for p in local_posts}
                added = [p for p in remote_new if str(p.get("local_id", "")) not in existing_ids]
                if added:
                    local_posts.extend(added)
                    with open(bbsdb_path, "wb") as f:
                        pickle.dump(local_posts, f)
    except Exception as e:
        logger.debug(f"ClusterStore: BBS sync error: {e}")


# DM queue sync (hessenbot_bbs_dm) — replicates the bbsdm.pkl state machine
# (Issue #9 / PR #10) so queued DMs and ACK progress survive a failover.
#
# Works directly on modules.bbstools' in-memory queue under its RLock instead
# of the pkl file, so the bot sees pulled entries immediately.

_DM_TERMINAL_STATES = ("acked", "expired", "failed", "delivered", "closed")
_DM_STATE_RANK = {
    "queued": 0,
    "delivering": 1,
    "awaiting_user_ack": 2,
    "acked": 3,
    "expired": 3,
    "failed": 3,
    "delivered": 3,
    "closed": 3,
}
# DM-queue keys seen locally in the previous bridge round; a key that
# disappears between rounds was closed locally (delivered/acked/expired).
_dm_seen_keys: set = set()


def _dm_key(entry: Dict) -> str:
    """Stable cluster-wide identity for a DM entry.

    ACK mails carry a random msg_id; plain DMs are keyed by content hash.
    """
    mid = str(entry.get("msg_id") or "")
    if mid:
        return f"id_{mid}"
    base = (
        f"{entry.get('to')}|{entry.get('from')}|{entry.get('body')}|"
        f"{entry.get('created_at')}"
    )
    return "h_" + hashlib.sha1(base.encode("utf-8", "replace")).hexdigest()[:20]


# Fields added to the DM record after the first cluster version (portal
# visibility, bell, retention timestamps). Docs written by older nodes lack
# them, so they are copied only when present; bbstools.migrate_dm_entry()
# then fills the defaults instead of reading a missing value as False.
_DM_SYNC_OPTIONAL_FIELDS = (
    "public", "alert_bell", "delivered_at", "user_acked_at", "status_changed_at",
)


def _dm_sync_fields(entry: Dict) -> Dict:
    """The replicated subset of a DM entry (no _id/_rev, JSON-safe)."""
    fields = {
        k: entry.get(k)
        for k in (
            "to", "body", "from", "require_user_ack", "state", "created_at",
            "last_attempt_at", "attempt_count", "mesh_acked", "user_acked",
            "msg_id", "notify_sender", "notified_unknown_target",
        )
    }
    for k in _DM_SYNC_OPTIONAL_FIELDS:
        if k in entry:
            fields[k] = entry[k]
    return fields


def _sync_bbs_dm() -> None:
    """Push local DM queue + ACK state → CouchDB; pull remote queued DMs."""
    global _dm_seen_keys
    try:
        import modules.bbstools as bbs

        client = _get_client()
        remote = {
            d.get("dm_key"): d
            for d in client.all_docs("hessenbot_bbs_dm")
            if d.get("dm_key")
        }

        with bbs._bbs_dm_lock:
            local_by_key = {
                _dm_key(e): dict(e)
                for idx, e in enumerate(bbs.bbs_dm)
                if isinstance(e, dict) and not bbs.is_placeholder_dm(e, idx)
            }

        # Push: new entries, and state that advanced locally
        for key, entry in local_by_key.items():
            state = str(entry.get("state") or "queued")
            doc = remote.get(key)
            if doc is None:
                payload = _dm_sync_fields(entry)
                payload["dm_key"] = key
                payload["origin_node"] = _my_node_id()
                client.put("hessenbot_bbs_dm", f"dm_{key}", payload)
            else:
                remote_state = str(doc.get("state") or "queued")
                advanced = (
                    _DM_STATE_RANK.get(state, 0) > _DM_STATE_RANK.get(remote_state, 0)
                    or bool(entry.get("mesh_acked")) and not doc.get("mesh_acked")
                    or int(entry.get("attempt_count") or 0) > int(doc.get("attempt_count") or 0)
                )
                if advanced:
                    updated = dict(doc)
                    updated.update(_dm_sync_fields(entry))
                    client.put("hessenbot_bbs_dm", doc.get("_id", f"dm_{key}"), updated)

        # Entries gone from the local queue since last round were closed
        # here (delivered/acked/expired) — close them cluster-wide so no
        # other node re-delivers them.
        for key in _dm_seen_keys - set(local_by_key):
            doc = remote.get(key)
            if doc and str(doc.get("state") or "") not in _DM_TERMINAL_STATES:
                updated = dict(doc)
                updated["state"] = "closed"
                updated["closed_by"] = _my_node_id()
                client.put("hessenbot_bbs_dm", doc.get("_id", f"dm_{key}"), updated)

        # Pull: open remote DMs this node has never held
        pulled = 0
        incoming = [
            d for k, d in remote.items()
            if k not in local_by_key
            and k not in _dm_seen_keys
            and str(d.get("state") or "queued") not in _DM_TERMINAL_STATES
        ]
        if incoming:
            with bbs._bbs_dm_lock:
                present = {
                    _dm_key(e)
                    for idx, e in enumerate(bbs.bbs_dm)
                    if isinstance(e, dict) and not bbs.is_placeholder_dm(e, idx)
                }
                for doc in incoming:
                    if doc.get("dm_key") in present:
                        continue
                    entry = bbs.migrate_dm_entry(_dm_sync_fields(doc))
                    # A DELIVERING snapshot from a crashed peer must retry here
                    if str(entry.get("state")) == "delivering":
                        entry["state"] = "queued"
                    entry["mesh_request_id"] = None
                    bbs.bbs_dm.append(entry)
                    pulled += 1
                if pulled:
                    bbs.save_bbsdm()
        if pulled:
            logger.info(f"ClusterStore: bbs_dm: pulled {pulled} remote DM(s)")

        _dm_seen_keys = set(local_by_key)
    except Exception as e:
        logger.debug(f"ClusterStore: bbs_dm sync error: {e}")


def _sync_locations() -> None:
    """Sync locations SQLite ↔ CouchDB."""
    try:
        import modules.settings as st
        db_path = getattr(st, "locations_db", "data/locations.db")
        if not os.path.exists(db_path):
            return

        client = _get_client()
        existing_couch = {
            d.get("name", "") + "_" + d.get("owner_id", ""): d
            for d in client.all_docs("hessenbot_locations")
        }

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT * FROM locations")
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()

        for row in rows:
            key = f"{row.get('name', '')}_{row.get('owner_id', '')}"
            if key not in existing_couch:
                doc = dict(row)
                doc["origin_node"] = _my_node_id()
                client.post("hessenbot_locations", doc)

        # Pull from CouchDB → SQLite (new rows from other nodes)
        local_keys = {
            f"{r.get('name', '')}_{r.get('owner_id', '')}" for r in rows
        }
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        inserted = 0
        for doc in client.all_docs("hessenbot_locations"):
            key = f"{doc.get('name', '')}_{doc.get('owner_id', '')}"
            if key not in local_keys:
                try:
                    cur.execute(
                        """INSERT OR IGNORE INTO locations
                           (name, lat, lon, description, owner_id, is_public, altitude, created_at)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (
                            doc.get("name"),
                            doc.get("lat"),
                            doc.get("lon"),
                            doc.get("description", ""),
                            doc.get("owner_id"),
                            doc.get("is_public", 0),
                            doc.get("altitude"),
                            doc.get("created_at"),
                        ),
                    )
                    inserted += 1
                except Exception:
                    pass
        conn.commit()
        conn.close()
        if inserted:
            logger.debug(f"ClusterStore: locations: pulled {inserted} remote entries")
    except Exception as e:
        logger.debug(f"ClusterStore: locations sync error: {e}")


def _sync_sqlite_table(
    db_path: str,
    couch_db: str,
    table: str,
    pk_col: str,
    columns: List[str],
    insert_sql: str,
) -> None:
    """Generic SQLite ↔ CouchDB sync for simple tables."""
    if not os.path.exists(db_path):
        return
    client = _get_client()
    existing_couch = {
        str(d.get(pk_col, "")): d
        for d in client.all_docs(couch_db)
        if d.get(pk_col) is not None
    }

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM {table}")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()

    local_pks = set()
    for row in rows:
        pk = str(row.get(pk_col, ""))
        local_pks.add(pk)
        if pk and pk not in existing_couch:
            doc = dict(row)
            doc["origin_node"] = _my_node_id()
            client.post(couch_db, doc)

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    inserted = 0
    for doc in client.all_docs(couch_db):
        pk = str(doc.get(pk_col, ""))
        if pk and pk not in local_pks:
            try:
                values = tuple(doc.get(col) for col in columns)
                cur.execute(insert_sql, values)
                inserted += 1
            except Exception:
                pass
    conn.commit()
    conn.close()
    if inserted:
        logger.debug(f"ClusterStore: {table}: pulled {inserted} remote entries")


def _sync_checklist() -> None:
    try:
        import modules.settings as st
        db_path = getattr(st, "checklist_db", "data/checklist.db")
        _sync_sqlite_table(
            db_path,
            "hessenbot_checklist",
            "checklist_items",
            "id",
            ["id", "checklist_name", "node_id", "checked_in", "timestamp", "comment"],
            "INSERT OR IGNORE INTO checklist_items "
            "(id, checklist_name, node_id, checked_in, timestamp, comment) "
            "VALUES (?,?,?,?,?,?)",
        )
    except Exception as e:
        logger.debug(f"ClusterStore: checklist sync error: {e}")


def _sync_inventory() -> None:
    try:
        import modules.settings as st
        db_path = getattr(st, "inventory_db", "data/inventory.db")
        _sync_sqlite_table(
            db_path,
            "hessenbot_inventory",
            "items",
            "id",
            ["id", "name", "quantity", "price", "owner", "description"],
            "INSERT OR IGNORE INTO items "
            "(id, name, quantity, price, owner, description) VALUES (?,?,?,?,?,?)",
        )
    except Exception as e:
        logger.debug(f"ClusterStore: inventory sync error: {e}")


# ---------------------------------------------------------------------------
# DB Adapter — chooses local vs CouchDB based on cluster role
# ---------------------------------------------------------------------------
# Usage in bot modules (opt-in):
#   from modules.cluster_store import db_write, db_read_all
#   db_write("bbs", {"id": "123", "text": "Hello"})
#
# In STANDALONE mode: writes go to local storage only (no-op in CouchDB).
# In MASTER/SLAVE mode: writes go to local storage AND CouchDB immediately
#   (no waiting for the 60s sync bridge cycle).
# On reconnect: offline outbox is drained automatically (cluster.py).

def _is_clustered() -> bool:
    try:
        import modules.settings as st
        return getattr(st, "cluster_enabled", False)
    except Exception:
        return False


def db_write(collection: str, doc: Dict, offline_buffer: bool = True) -> bool:
    """
    Write a document to CouchDB immediately (cluster mode only).
    In standalone mode this is a no-op — existing code handles local storage.
    If CouchDB is unreachable and offline_buffer=True, the write is queued
    in the outbox for push on reconnect.
    """
    if not _is_clustered():
        return False

    couch_db = f"hessenbot_{collection}"
    try:
        client = _get_client()
        doc_id = doc.get("_id") or doc.get("id")
        if doc_id:
            return client.put(couch_db, str(doc_id), doc)
        else:
            return bool(client.post(couch_db, doc))
    except Exception as e:
        logger.debug(f"ClusterStore: db_write failed ({collection}): {e}")
        if offline_buffer:
            try:
                outbox_append(couch_db, "upsert", doc)
            except Exception:
                pass
        return False


def db_read_all(collection: str) -> List[Dict]:
    """
    Read all documents from CouchDB (cluster mode).
    Falls back to empty list in standalone mode (caller uses local storage).
    """
    if not _is_clustered():
        return []
    try:
        client = _get_client()
        return client.all_docs(f"hessenbot_{collection}")
    except Exception as e:
        logger.debug(f"ClusterStore: db_read_all failed ({collection}): {e}")
        return []


def db_delete(collection: str, doc_id: str) -> bool:
    """Delete a document from CouchDB (cluster mode only)."""
    if not _is_clustered():
        return False
    try:
        client = _get_client()
        ok = client.delete(f"hessenbot_{collection}", doc_id)
        if not ok:
            outbox_append(f"hessenbot_{collection}", "delete", {"_id": doc_id})
        return ok
    except Exception as e:
        logger.debug(f"ClusterStore: db_delete failed ({collection}/{doc_id}): {e}")
        return False


def _my_node_id() -> str:
    try:
        from modules.cluster import local_node_num
        return str(local_node_num() or "")
    except Exception:
        pass
    return ""
