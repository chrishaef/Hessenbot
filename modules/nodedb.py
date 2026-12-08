"""
Persistent node registry for Hessenbot.

Stores longName, shortName, publicKey (PKI) and last-seen timestamp per node.
Survives bot restarts and interface reconnects. Distinct from the radio's
flash NodeDB (meshtasticd / interface.nodes), which is size-limited and can
evict nodes — this file is the long-term backup for names and keys.

Cleanup policy: only drop entries older than NODE_DB_MAX_AGE_DAYS when the
total number of entries exceeds NODE_DB_MIN_SIZE (1000).
"""

from typing import Optional

import base64
import json
import os
import re
import time

from modules.log import logger
from modules.paths import ensure_parent_dir, path_in_repo

NODE_DB_PATH = "data/nodedb.json"
NODE_DB_MIN_SIZE = 1000
NODE_DB_MAX_AGE_DAYS = 60

_nodedb: dict = {}      # str(node_id_int) -> entry dict
_dirty: bool = False    # needs save
_load_failed: bool = False  # True after a corrupt-file load; block overwrite saves


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _path() -> str:
    return path_in_repo(NODE_DB_PATH)


def _to_str(value) -> str:
    """Normalise publicKey to a printable string (base64 if bytes)."""
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(value).decode("ascii")
    return str(value) if value is not None else ""


# ---------------------------------------------------------------------------
# Load / Save
# ---------------------------------------------------------------------------

def load_nodedb() -> None:
    global _nodedb, _load_failed
    path = _path()
    try:
        if os.path.isfile(path) and os.path.getsize(path) == 0:
            logger.warning(f"NodeDB: empty file at {path}, keeping in-memory DB")
            _load_failed = True
            if not _nodedb:
                _nodedb = {}
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _nodedb = data
            _load_failed = False
            logger.debug(f"NodeDB: loaded {len(_nodedb)} entries from {path}")
        else:
            logger.error(f"NodeDB: unexpected JSON type {type(data).__name__} in {path}")
            _load_failed = True
            if not _nodedb:
                _nodedb = {}
    except FileNotFoundError:
        _nodedb = {}
        _load_failed = False
        logger.debug("NodeDB: no file yet, starting fresh")
    except Exception as exc:
        # Do not wipe a good in-memory DB / do not mark dirty so a later save
        # would overwrite the on-disk file with {}.
        logger.error(f"NodeDB: load error: {exc}")
        _load_failed = True
        if not _nodedb:
            _nodedb = {}


def save_nodedb() -> bool:
    global _dirty, _load_failed
    if not _dirty:
        return True
    if _load_failed and not _nodedb:
        # Refuse to clobber a possibly recoverable on-disk file with {}.
        logger.error("NodeDB: skip save — previous load failed and DB is empty")
        return False
    path = _path()
    tmp_path = f"{path}.tmp"
    try:
        ensure_parent_dir(path)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(_nodedb, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        _dirty = False
        _load_failed = False
        logger.debug(f"NodeDB: saved {len(_nodedb)} entries")
        return True
    except Exception as exc:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        logger.error(f"NodeDB: save error: {exc}")
        return False


# ---------------------------------------------------------------------------
# Update / Query
# ---------------------------------------------------------------------------

def update_node(node_id: int, *,
                long_name: str = None,
                short_name: str = None,
                public_key=None,
                hops_away: int = None) -> None:
    """Create or refresh a node entry.  Only supplied kwargs are written."""
    global _dirty
    key = str(int(node_id))
    now = time.time()
    entry = _nodedb.setdefault(key, {"firstSeen": now})
    entry["lastSeen"] = now

    if long_name is not None:
        entry["longName"] = long_name
    if short_name is not None:
        entry["shortName"] = short_name
    if public_key is not None:
        pk_str = _to_str(public_key)
        if pk_str and entry.get("publicKey") != pk_str:
            entry["publicKey"] = pk_str
            logger.debug(f"NodeDB: PKI key stored/updated for node {key}")
    # Never store 0 from MQTT zero-diff copies — only positive learned hops.
    if hops_away is not None:
        try:
            hops_i = int(hops_away)
        except (TypeError, ValueError):
            hops_i = 0
        if hops_i > 0 and entry.get("hopsAway") != hops_i:
            entry["hopsAway"] = hops_i
            _dirty = True
            return
    _dirty = True


def get_node_long_name(node_id: int) -> str:
    return _nodedb.get(str(int(node_id)), {}).get("longName", "")


def get_node_short_name(node_id: int) -> str:
    return _nodedb.get(str(int(node_id)), {}).get("shortName", "")


def get_node_hops_away(node_id: int) -> int:
    """Last known positive hop count (from packet metadata or traceroute)."""
    try:
        return int(_nodedb.get(str(int(node_id)), {}).get("hopsAway") or 0)
    except (TypeError, ValueError):
        return 0


def get_node_pubkey(node_id: int) -> str:
    """Return cached public key string, or '' if unknown."""
    return _nodedb.get(str(int(node_id)), {}).get("publicKey", "")


def get_node(node_id: int) -> dict:
    return dict(_nodedb.get(str(int(node_id)), {}))


def list_nodes() -> list[tuple[int, dict]]:
    """All persistent NodeDB entries, newest lastSeen first."""
    _ensure_nodedb_loaded()
    items: list[tuple[int, dict]] = []
    for key, entry in _nodedb.items():
        try:
            items.append((int(key), dict(entry)))
        except (TypeError, ValueError):
            continue
    items.sort(key=lambda x: (-float(x[1].get("lastSeen") or 0), x[0]))
    return items


def _ensure_nodedb_loaded() -> None:
    if _nodedb:
        return
    try:
        load_nodedb()
    except Exception:
        pass


def _normalize_long_name_key(name: str) -> str:
    name = (name or "").strip()
    name = re.sub(r"\s*\|\s*\*?meshhessen\.de\*?\s*$", "", name, flags=re.IGNORECASE).strip()
    return name.casefold()


def find_node_id_by_long_name(long_name: str) -> Optional[int]:
    """Resolve a Meshtastic node id from a longName seen in logs."""
    long_name = (long_name or "").strip()
    if not long_name:
        return None
    _ensure_nodedb_loaded()
    want = _normalize_long_name_key(long_name)
    if not want:
        return None
    for key, entry in _nodedb.items():
        db_long = (entry.get("longName") or "").strip()
        if not db_long:
            continue
        if db_long == long_name:
            return int(key)
        if _normalize_long_name_key(db_long) == want:
            return int(key)
    return None


def find_node_id_by_short_name(short_name: str) -> Optional[int]:
    """Resolve a Meshtastic node id from a shortName."""
    short_name = (short_name or "").strip()
    if not short_name:
        return None
    _ensure_nodedb_loaded()
    for key, entry in _nodedb.items():
        db_short = (entry.get("shortName") or "").strip()
        if db_short and db_short == short_name:
            return int(key)
    return None


# ---------------------------------------------------------------------------
# Bulk populate from a live Meshtastic interface
# ---------------------------------------------------------------------------

def populate_from_interface(interface) -> int:
    """Walk interface.nodes and populate the DB.  Returns number of new/updated entries."""
    if interface is None:
        return 0
    nodes = getattr(interface, "nodes", None)
    if not nodes:
        return 0
    count = 0
    for node in nodes.values():
        try:
            nid = node.get("num")
            if not nid:
                continue
            user = node.get("user") or {}
            update_node(
                nid,
                long_name=user.get("longName") or None,
                short_name=user.get("shortName") or None,
                public_key=user.get("publicKey") or None,
            )
            count += 1
        except Exception as exc:
            logger.debug(f"NodeDB: populate_from_interface entry error: {exc}")
    if count:
        logger.debug(f"NodeDB: populated {count} entries from interface")
    return count


# ---------------------------------------------------------------------------
# TTL Cleanup
# ---------------------------------------------------------------------------

def cleanup_nodedb() -> int:
    """Remove entries older than NODE_DB_MAX_AGE_DAYS, but only if total > NODE_DB_MIN_SIZE."""
    global _dirty
    if len(_nodedb) <= NODE_DB_MIN_SIZE:
        return 0
    cutoff = time.time() - NODE_DB_MAX_AGE_DAYS * 86400
    stale = [k for k, v in _nodedb.items() if v.get("lastSeen", 0) < cutoff]
    if not stale:
        return 0
    for k in stale:
        del _nodedb[k]
    _dirty = True
    logger.info(f"NodeDB: removed {len(stale)} entries older than {NODE_DB_MAX_AGE_DAYS} days "
                f"({len(_nodedb)} remaining)")
    return len(stale)
