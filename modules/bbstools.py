# helper functions for various BBS messaging tasks
# K7MHI Kelly Keeton 2024

import pickle # pip install pickle
import secrets
import threading
import time
from datetime import datetime
from typing import Any, Optional

from modules.log import logger
from modules.settings import (
    MESSAGE_CHUNK_SIZE,
    bbs_admin_list,
    bbs_ban_list,
    bbs_link_enabled,
    bbs_link_whitelist,
    responseDelay,
)

useSynchCompression = False

if useSynchCompression:
    import zlib
    from modules.system import send_raw_bytes

trap_list_bbs = ("bbslist", "bbspost", "bbsread", "bbsdelete", "bbshelp", "bbsinfo", "bbslink", "bbsack")

# global message list, later we will use a pickle on disk
bbs_messages = []
bbs_dm = []
# Watchdog tick, onReceive packet path, and Flask admin all touch bbs_dm.
_bbs_dm_lock = threading.RLock()

BBS_WEB_ADMIN_NODE_ID = 0

# BBS-DM user-ACK states (Issue #9)
DM_STATE_QUEUED = "queued"
DM_STATE_DELIVERING = "delivering"
DM_STATE_AWAITING_USER_ACK = "awaiting_user_ack"
DM_STATE_DELIVERED = "delivered"
DM_STATE_ACKED = "acked"
DM_STATE_EXPIRED = "expired"
DM_STATE_FAILED = "failed"

# Delivered / confirmed rows stay in bbsdm.pkl for portal+admin until delete or TTL.
BBS_DM_RETENTION_SECONDS = 24 * 3600
_DM_RETENTION_STATES = frozenset({DM_STATE_DELIVERED, DM_STATE_ACKED})

_PLACEHOLDER_TO = 1234567890
_PLACEHOLDER_FROM = 1234567890
_PLACEHOLDER_BODY = "Message"


def bbs_party_display_label(node_id, node_int: int = 1) -> str:
    """Anzeigename für BBS-Absender (Dashboard/Admin). Node 0 = Web/Admin → Hessenbot."""
    try:
        nid = int(node_id)
    except (TypeError, ValueError):
        return str(node_id) if node_id not in (None, "") else "—"
    if nid == BBS_WEB_ADMIN_NODE_ID:
        from modules.locale_de import BBS_WEB_ADMIN_SENDER

        return BBS_WEB_ADMIN_SENDER

    hex_id = f"!{nid:08x}"
    short = ""
    long_name = ""
    try:
        from modules.system import get_name_from_number

        short = str(get_name_from_number(nid, "short", node_int) or "").strip()
        long_name = str(get_name_from_number(nid, "long", node_int) or "").strip()
    except Exception:
        pass

    def _skip_name(name: str) -> bool:
        if not name:
            return True
        if name in (str(nid), hex_id):
            return True
        if name.startswith("!") and name.lower() == hex_id.lower():
            return True
        return False

    parts: list[str] = []
    if not _skip_name(short):
        parts.append(short)
    if not _skip_name(long_name) and long_name not in parts:
        parts.append(long_name)
    parts.append(hex_id)
    return " · ".join(parts)


def _bbs_now_str() -> str:
    """Wall-clock timestamp for BBS posts (Europe/Berlin)."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def format_bbs_timestamp_display(when_raw: Any) -> str:
    """Portal/Admin display: DD.MM.YYYY HH:MM (Europe/Berlin wall clock as stored)."""
    raw = str(when_raw or "").strip()
    if not raw or raw in ("0", "None"):
        return "—"
    try:
        return datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return raw[:16] if len(raw) >= 16 else raw


def normalize_bbs_public_entry(raw: Any, message_id: Optional[int] = None) -> list:
    """Normalize a bbsdb row to [id, subject, body, from, when, thread, replyto]."""
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        mid = int(message_id or 1)
        return [mid, "—", "", 0, "", 0, 0]
    try:
        mid = int(raw[0]) if message_id is None else int(message_id)
    except (TypeError, ValueError):
        mid = int(message_id or 1)
    subject = str(raw[1] or "")
    body = str(raw[2] or "")
    try:
        from_n = int(raw[3]) if len(raw) > 3 else 0
    except (TypeError, ValueError):
        from_n = 0
    when = ""
    if len(raw) > 4 and raw[4] not in (None, ""):
        # Reject bare thread/reply ints mistaken as timestamps (legacy short rows).
        candidate = str(raw[4]).strip()
        if candidate and not candidate.isdigit():
            when = candidate
        elif len(candidate) >= 19:
            when = candidate
    try:
        thread = int(raw[5]) if len(raw) > 5 else 0
    except (TypeError, ValueError):
        thread = 0
    try:
        replyto = int(raw[6]) if len(raw) > 6 else 0
    except (TypeError, ValueError):
        replyto = 0
    return [mid, subject, body, from_n, when, thread, replyto]


def load_bbsdb():
    global bbs_messages
    try:
        with open('data/bbsdb.pkl', 'rb') as f:
            new_bbs_messages = pickle.load(f)
            if isinstance(new_bbs_messages, list):
                for msg in new_bbs_messages:
                    if not isinstance(msg, (list, tuple)) or len(msg) < 3:
                        continue
                    msgHash = hash(tuple(msg[1:3]))
                    if all(hash(tuple(existing_msg[1:3])) != msgHash for existing_msg in bbs_messages):
                        new_id = len(bbs_messages) + 1
                        # Keep timestamp/thread/replyto — older load path dropped them.
                        bbs_messages.append(normalize_bbs_public_entry(msg, new_id))
                return True  # Loaded successfully, regardless of whether new messages were added
            return False # File existed but did not contain a valid list of messages (possibly corrupted)
    except FileNotFoundError:
        # create a new bbsdb.pkl with a welcome message
        # template ([messageID, subject, message, fromNode, now, thread, replyto])
        bbs_messages = [[1, "Willkommen bei Meshhessen-BBS", "Hessenbot-BBS — schreib eine Nachricht mit bbspost!",0,_bbs_now_str(),0,0]]
        logger.debug("System: bbsdb.pkl not found, creating new one")
        try:
            with open('data/bbsdb.pkl', 'wb') as f:
                pickle.dump(bbs_messages, f)
                return True
        except Exception as e:
            logger.error(f"System: Error creating bbsdb.pkl: {e}")
            return False
    except Exception as e:
        logger.error(f"System: Error loading bbsdb.pkl: {e}")
        return False

def save_bbsdb():
    global bbs_messages
    # save the bbs messages to the database file
    try:
        logger.debug("System: Saving data/bbsdb.pkl")
        with open('data/bbsdb.pkl', 'wb') as f:
            pickle.dump(bbs_messages, f)
    except Exception as e:
        logger.error(f"System: Error saving bbsdb: {e}")

def bbs_help():
    # help message
    return (
        "BBS-Befehle:\n"
        "bbslist — Liste\n"
        "bbspost $Betreff #Text\n"
        "bbspost @Knoten #Text (DM)\n"
        "bbspost ack @Knoten #Text (DM+Lesebestätigung)\n"
        "ack <id> — Lesebestätigung\n"
        "bbsread # — lesen\n"
        "bbsdelete # — löschen\n"
        "cmd? — Hilfe"
    )


def _bbs_ack_settings() -> tuple[bool, int, int, int, bool]:
    """Runtime ACK settings (survive settings reload)."""
    try:
        import modules.settings as st

        enabled = bool(getattr(st, "bbs_dm_user_ack_enabled", False))
        retry_s = int(getattr(st, "bbs_dm_ack_retry_seconds", 900) or 900)
        max_att = int(getattr(st, "bbs_dm_ack_max_attempts", 5) or 5)
        expire_s = int(getattr(st, "bbs_dm_ack_expire_seconds", 7200) or 7200)
        notify = bool(getattr(st, "bbs_dm_notify_sender", True))
    except Exception:
        return False, 900, 5, 7200, True
    retry_s = max(60, retry_s)
    max_att = max(1, max_att)
    expire_s = max(retry_s, expire_s)
    return enabled, retry_s, max_att, expire_s, notify


def _alloc_msg_id() -> str:
    existing = {
        str(e.get("msg_id") or "")
        for e in bbs_dm
        if isinstance(e, dict) and e.get("msg_id")
    }
    for _ in range(32):
        mid = secrets.token_hex(2)
        if mid not in existing:
            return mid
    return secrets.token_hex(3)


def _dm_now() -> float:
    return time.time()


def migrate_dm_entry(raw: Any) -> dict:
    """Normalize legacy [to, body, from] triples and partial dicts into DM records."""
    if isinstance(raw, dict):
        entry = dict(raw)
        try:
            entry["to"] = int(entry.get("to", entry.get(0, 0)) or 0)
        except (TypeError, ValueError):
            entry["to"] = 0
        entry["body"] = str(entry.get("body", entry.get("message", "")) or "")
        try:
            entry["from"] = int(entry.get("from", entry.get("fromNode", 0)) or 0)
        except (TypeError, ValueError):
            entry["from"] = 0
    elif isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            to_n = int(raw[0])
        except (TypeError, ValueError):
            to_n = 0
        try:
            from_n = int(raw[2])
        except (TypeError, ValueError):
            from_n = 0
        entry = {"to": to_n, "body": str(raw[1] or ""), "from": from_n}
    else:
        entry = {"to": 0, "body": "", "from": 0}

    entry.setdefault("require_user_ack", False)
    entry["require_user_ack"] = bool(entry.get("require_user_ack"))
    # Opt-out visibility: missing/legacy → public (shown on public portal).
    if "public" not in entry:
        entry["public"] = True
    else:
        entry["public"] = bool(entry.get("public"))
    entry.setdefault("alert_bell", False)
    entry["alert_bell"] = bool(entry.get("alert_bell"))
    entry.setdefault("state", DM_STATE_QUEUED)
    entry.setdefault("created_at", _dm_now())
    entry.setdefault("last_attempt_at", None)
    entry.setdefault("attempt_count", 0)
    if "mesh_acked" not in entry:
        entry["mesh_acked"] = None
    entry.setdefault("user_acked", False)
    entry["user_acked"] = bool(entry.get("user_acked"))
    if not entry.get("msg_id"):
        entry["msg_id"] = _alloc_msg_id() if entry.get("require_user_ack") else ""
    entry.setdefault("notify_sender", True)
    entry.setdefault("notified_unknown_target", False)
    entry.setdefault("placeholder", False)
    entry.setdefault("mesh_request_id", None)
    entry.setdefault("delivered_at", None)
    entry.setdefault("user_acked_at", None)
    entry.setdefault("status_changed_at", entry.get("created_at") or _dm_now())
    return entry


def make_placeholder_dm() -> dict:
    return {
        "to": _PLACEHOLDER_TO,
        "body": _PLACEHOLDER_BODY,
        "from": _PLACEHOLDER_FROM,
        "require_user_ack": False,
        "public": True,
        "alert_bell": False,
        "state": DM_STATE_QUEUED,
        "created_at": 0.0,
        "last_attempt_at": None,
        "attempt_count": 0,
        "mesh_acked": None,
        "user_acked": False,
        "msg_id": "",
        "notify_sender": False,
        "notified_unknown_target": False,
        "placeholder": True,
        "mesh_request_id": None,
        "delivered_at": None,
        "user_acked_at": None,
        "status_changed_at": 0.0,
    }


def _is_explicit_placeholder(entry: Any) -> bool:
    """True only for real placeholder rows (flag or classic sentinel values)."""
    if isinstance(entry, dict):
        if entry.get("placeholder"):
            return True
        try:
            return (
                int(entry.get("to") or 0) == _PLACEHOLDER_TO
                and str(entry.get("body") or "") == _PLACEHOLDER_BODY
                and int(entry.get("from") or 0) == _PLACEHOLDER_FROM
            )
        except (TypeError, ValueError):
            return False
    if isinstance(entry, (list, tuple)) and len(entry) >= 3:
        try:
            return int(entry[0]) == _PLACEHOLDER_TO and str(entry[1]) == _PLACEHOLDER_BODY
        except (TypeError, ValueError):
            return False
    return False


def is_placeholder_dm(entry: Any, index: int = -1) -> bool:
    if _is_explicit_placeholder(entry):
        return True
    # After normalize, index 0 is reserved; keep as safety net for delete/stats.
    if index == 0:
        return True
    return False


def dm_to(entry: Any) -> int:
    if isinstance(entry, dict):
        try:
            return int(entry.get("to") or 0)
        except (TypeError, ValueError):
            return 0
    if isinstance(entry, (list, tuple)) and len(entry) >= 1:
        try:
            return int(entry[0])
        except (TypeError, ValueError):
            return 0
    return 0


def dm_body(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("body") or "")
    if isinstance(entry, (list, tuple)) and len(entry) >= 2:
        return str(entry[1] or "")
    return ""


def dm_from(entry: Any) -> int:
    if isinstance(entry, dict):
        try:
            return int(entry.get("from") or 0)
        except (TypeError, ValueError):
            return 0
    if isinstance(entry, (list, tuple)) and len(entry) >= 3:
        try:
            return int(entry[2])
        except (TypeError, ValueError):
            return 0
    return 0


def dm_require_user_ack(entry: Any) -> bool:
    if isinstance(entry, dict):
        return bool(entry.get("require_user_ack"))
    return False


def dm_is_public(entry: Any) -> bool:
    """True unless explicitly marked private (opt-out). Legacy rows → public."""
    if isinstance(entry, dict):
        if "public" not in entry:
            return True
        return bool(entry.get("public"))
    return True


def dm_alert_bell(entry: Any) -> bool:
    if isinstance(entry, dict):
        return bool(entry.get("alert_bell"))
    return False


def dm_state(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("state") or DM_STATE_QUEUED)
    return DM_STATE_QUEUED


def dm_msg_id(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("msg_id") or "")
    return ""


def dm_is_retention_complete(entry: Any) -> bool:
    """True when delivery/ACK finished and the row is kept for portal/admin TTL."""
    return dm_state(entry) in _DM_RETENTION_STATES


def dm_retention_anchor(entry: Any) -> float:
    """Epoch used for 24h retention (ACK time, else delivery, else last change)."""
    if not isinstance(entry, dict):
        return 0.0
    for key in ("user_acked_at", "delivered_at", "status_changed_at", "last_attempt_at", "created_at"):
        raw = entry.get(key)
        if raw is None:
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if val > 0:
            return val
    return 0.0


def dm_retention_expired(entry: Any, now: Optional[float] = None) -> bool:
    if not dm_is_retention_complete(entry):
        return False
    now = _dm_now() if now is None else now
    anchor = dm_retention_anchor(entry)
    if anchor <= 0:
        return True
    return (now - anchor) >= BBS_DM_RETENTION_SECONDS


def _mark_dm_status(entry: dict, state: str, *, now: Optional[float] = None) -> None:
    """Set terminal/progress state and retention timestamps without removing the row."""
    ts = _dm_now() if now is None else now
    entry["state"] = state
    entry["status_changed_at"] = ts
    if state == DM_STATE_DELIVERED:
        entry["delivered_at"] = ts
    elif state == DM_STATE_ACKED:
        entry["user_acked"] = True
        entry["user_acked_at"] = ts
        if not entry.get("delivered_at"):
            entry["delivered_at"] = ts


def node_known_in_nodedb(node_id: int) -> bool:
    """True when target appears in persistent NodeDB or a live interface NodeDB."""
    try:
        nid = int(node_id)
    except (TypeError, ValueError):
        return False
    if nid <= 0:
        return False
    try:
        import modules.nodedb as ndb

        if ndb.get_node(nid):
            return True
    except Exception:
        pass
    try:
        from modules.system import _interface_node

        for iface in range(1, 10):
            if _interface_node(nid, iface) is not None:
                return True
    except Exception:
        pass
    return False


def bbs_dm_record_ui_status(
    to_node: int,
    text: str,
    device_id: int = 1,
    *,
    stage: bool = False,
    stage_tone: str = "",
) -> None:
    """Push a BBS-DM system line into the Admin Mesh-DM feed (polling ring).

    ``stage=True`` marks milestones. ``stage_tone``: ``ok`` (green),
    ``pending`` (yellow, e.g. Zugestellt waiting for user ACK), or empty.
    """
    try:
        to_i = int(to_node)
    except (TypeError, ValueError):
        return
    body = (text or "").strip()
    if to_i <= 0 or not body:
        return
    try:
        from datetime import datetime

        from modules.admin_mesh_chat import (
            _dest_peer_fields,
            default_mesh_interface,
            record_optimistic,
        )

        try:
            iface = int(device_id) if device_id else default_mesh_interface()
        except (TypeError, ValueError):
            iface = default_mesh_interface()
        now = datetime.now()
        tone = str(stage_tone or "").strip().lower()
        if tone not in ("ok", "pending", "info"):
            tone = "ok" if stage else ""
        ev: dict[str, Any] = {
            "time": now.isoformat(timespec="milliseconds"),
            "time_short": now.strftime("%H:%M:%S"),
            "dir": "sys",
            "kind": "dm",
            "channel": 0,
            "channel_label": "BBS",
            "device": iface,
            "text": body,
            "source": "bbs-status",
            "bbs_stage": bool(stage),
        }
        if tone:
            ev["bbs_stage_tone"] = tone
        ev.update(_dest_peer_fields(to_i, iface))
        record_optimistic(ev)
    except Exception as e:
        logger.debug(f"System: BBS DM UI status record failed: {e}")


def bbs_dm_record_ui_message(to_node: int, body: str, device_id: int = 1) -> None:
    """Show the queued BBS-DM wire text in the Admin Mesh-DM Verlauf."""
    try:
        to_i = int(to_node)
    except (TypeError, ValueError):
        return
    text = (body or "").strip()
    if to_i <= 0 or not text:
        return
    try:
        from datetime import datetime

        from modules.admin_mesh_chat import (
            _dest_peer_fields,
            default_mesh_interface,
            record_optimistic,
        )

        try:
            iface = int(device_id) if device_id else default_mesh_interface()
        except (TypeError, ValueError):
            iface = default_mesh_interface()
        now = datetime.now()
        ev: dict[str, Any] = {
            "time": now.isoformat(timespec="milliseconds"),
            "time_short": now.strftime("%H:%M:%S"),
            "dir": "out",
            "kind": "dm",
            "channel": 0,
            "channel_label": "DM",
            "device": iface,
            "text": text,
            "source": "web",
            "bbs_dm": True,
        }
        ev.update(_dest_peer_fields(to_i, iface))
        record_optimistic(ev)
    except Exception as e:
        logger.debug(f"System: BBS DM UI message record failed: {e}")


def _notify_sender(entry: dict, text: str, device_id: int = 1) -> None:
    _, _, _, _, notify_default = _bbs_ack_settings()
    if "notify_sender" in entry:
        if not entry.get("notify_sender"):
            return
    elif not notify_default:
        return
    from_n = dm_from(entry)
    if from_n <= 0:
        logger.info(f"System: BBS DM status (web/no-mesh sender): {text}")
        return
    try:
        from modules.system import send_message

        send_message(text, 0, from_n, device_id)
    except Exception as e:
        logger.debug(f"System: BBS DM sender notify failed: {e}")


def _ensure_dm_list_normalized() -> None:
    """Normalize rows in place. Insert placeholder at front — never overwrite real mail at 0."""
    global bbs_dm
    if not bbs_dm:
        bbs_dm = [make_placeholder_dm()]
        return
    for idx, raw in enumerate(bbs_dm):
        # Keep existing normalized dicts in place (preserve object identity for hooks)
        if (
            isinstance(raw, dict)
            and "to" in raw
            and "body" in raw
            and "from" in raw
            and "state" in raw
        ):
            raw.setdefault("require_user_ack", False)
            raw.setdefault("msg_id", "")
            raw.setdefault("attempt_count", 0)
            raw.setdefault("mesh_acked", None)
            raw.setdefault("user_acked", False)
            raw.setdefault("mesh_request_id", None)
            raw.setdefault("delivered_at", None)
            raw.setdefault("user_acked_at", None)
            raw.setdefault("status_changed_at", raw.get("created_at") or _dm_now())
            continue
        if _is_explicit_placeholder(raw):
            bbs_dm[idx] = make_placeholder_dm()
        else:
            bbs_dm[idx] = migrate_dm_entry(raw)
    # External writers (bbsAPI) may omit the sentinel row — insert, don't clobber.
    if not _is_explicit_placeholder(bbs_dm[0]):
        bbs_dm.insert(0, make_placeholder_dm())


def _reset_interrupted_deliveries() -> None:
    """Crash recovery: DELIVERING was persisted before send completed → back to QUEUED."""
    for msg in bbs_dm:
        if isinstance(msg, dict) and dm_state(msg) == DM_STATE_DELIVERING:
            msg["state"] = DM_STATE_QUEUED
            msg["mesh_request_id"] = None


def _expire_and_remove_dm(entry: dict, device_id: int = 1) -> None:
    """Mark expired, notify sender, remove from queue, persist."""
    global bbs_dm
    mid = dm_msg_id(entry) or "?"
    to_n = dm_to(entry)
    entry["state"] = DM_STATE_EXPIRED
    _notify_sender(entry, f"BBS-DM abgelaufen: ID {mid} an {to_n}", device_id)
    try:
        bbs_dm.remove(entry)
    except ValueError:
        pass
    save_bbsdm()


def bbs_purge_retained_dms(now: Optional[float] = None) -> int:
    """Drop delivered/acked rows older than BBS_DM_RETENTION_SECONDS. Returns count removed."""
    global bbs_dm
    with _bbs_dm_lock:
        _ensure_dm_list_normalized()
        now = _dm_now() if now is None else now
        removed = 0
        for idx, msg in list(enumerate(bbs_dm)):
            if is_placeholder_dm(msg, idx):
                continue
            if not isinstance(msg, dict):
                continue
            if not dm_retention_expired(msg, now):
                continue
            try:
                bbs_dm.remove(msg)
            except ValueError:
                continue
            removed += 1
        if removed:
            if len(bbs_dm) == 0:
                bbs_dm.append(make_placeholder_dm())
            _ensure_dm_list_normalized()
            save_bbsdm()
            logger.info(f"System: BBS DM retention purged {removed} row(s)")
        return removed


BBS_LIST_PAGE_SIZE = 10


def parse_list_page(message, keyword) -> int:
    """Seitenzahl aus „<keyword> 2“ lesen; ohne Zahl Seite 1."""
    words = str(message or "").lower().replace("!", " ").split()
    if keyword in words:
        rest = words[words.index(keyword) + 1:]
        if rest and rest[0].lstrip("#").isdigit():
            return max(1, int(rest[0].lstrip("#")))
    return 1


def bbs_list_messages(message=""):
    #print (f"System: raw bbs_messages: {bbs_messages}")
    # return a string with new line for each message subject in the list bbs_messages
    # Seitenweise (10 je Seite): eine kurze Anfrage darf nicht beliebig viele Pakete auslösen
    pages = max(1, -(-len(bbs_messages) // BBS_LIST_PAGE_SIZE))
    page = min(parse_list_page(message, "bbslist"), pages)
    start = (page - 1) * BBS_LIST_PAGE_SIZE
    message_list = ""
    for message in bbs_messages[start:start + BBS_LIST_PAGE_SIZE]:
        # message[0] is the messageID, message[1] is the subject
        message_list += "[#" + str(message[0]) + "] " + message[1] + "\n"

    if pages > 1:
        message_list += f"Seite {page}/{pages}"
        if page < pages:
            message_list += f" · weiter: bbslist {page + 1}"
        return message_list
    # last newline removed
    message_list = message_list[:-1]
    return message_list

def bbs_delete_message(messageID = 0, fromNode = 0):
    #if messageID out of range ignore
    if (messageID - 1) >= len(bbs_messages):
        return "Nachricht nicht gefunden."
    
    # delete a message from the bbsdb
    if messageID > 0:
        # if same user wrote message they can delete it; Admins nur angemeldet (DM + PKI)
        is_author = fromNode == bbs_messages[messageID - 1][3]
        is_admin = False
        if not is_author and str(fromNode) in bbs_admin_list:
            from modules.system import ADMIN_AUTH_REFUSED, is_authenticated_admin

            is_admin = is_authenticated_admin(fromNode)
            if not is_admin:
                logger.warning(f"System: node {fromNode}, admin delete of BBS #{messageID} without authenticated DM refused.")
                return ADMIN_AUTH_REFUSED
        if is_author or is_admin:
            bbs_messages.pop(messageID - 1)
            # reset the messageID
            for i in range(len(bbs_messages)):
                bbs_messages[i][0] = i + 1

            # save the bbsdb
            save_bbsdb()
            
            return "Nachricht #" + str(messageID) + " gelöscht."
        else:
            logger.warning(f"System: node {fromNode}, tried to delete a message: {bbs_messages[messageID - 1]} and was dropped.")
            return "Du darfst diese Nachricht nicht löschen."
    else:
        return "Bitte Nachrichtennummer angeben (bbsdelete #)."


def bbs_delete_message_system(message_id: int):
    """
    Remove a public BBS message by 1-based ID without author check (trusted: web admin).
    Renumbers message IDs and saves data/bbsdb.pkl.
    """
    global bbs_messages
    if message_id < 1 or message_id > len(bbs_messages):
        return False, "Nachricht nicht gefunden."
    bbs_messages.pop(message_id - 1)
    for i in range(len(bbs_messages)):
        bbs_messages[i][0] = i + 1
    save_bbsdb()
    logger.info(f"System: BBS message #{message_id} removed via web admin")
    return True, f"Nachricht #{message_id} gelöscht."


BBS_SUBJECT_MAX_CHARS = 60
BBS_SUBJECT_MAX_BYTES = 120


def cap_bbs_subject(subject) -> str:
    """Betreff auf eine Zeile, höchstens 60 Zeichen und 120 Byte kürzen (bbslist bleibt sendbar)."""
    text = " ".join(str(subject or "").split())[:BBS_SUBJECT_MAX_CHARS]
    while len(text.encode("utf-8", errors="replace")) > BBS_SUBJECT_MAX_BYTES:
        text = text[:-1]
    return text.rstrip()


def bbs_post_message(subject, message, fromNode, threadID=0, replytoID=0):
    # post a message to the bbsdb
    subject = cap_bbs_subject(subject)
    now = _bbs_now_str()
    thread = threadID
    replyto = replytoID
    # post a message to the bbsdb and assign a messageID
    messageID = len(bbs_messages) + 1

    # Check the BAN list for naughty nodes and silently drop the message
    if str(fromNode) in bbs_ban_list:
        logger.warning(f"System: Naughty node {fromNode}, tried to post a message: {subject}, {message} and was dropped.")
        return "Nachricht gespeichert. ID: " + str(messageID)
    # validate message length isnt three times the MESSAGE_CHUNK_SIZE
    if len(message) > (3 * MESSAGE_CHUNK_SIZE):
        return "Nachricht zu lang, max. " + str(3 * MESSAGE_CHUNK_SIZE) + " Zeichen."
    # validate not a duplicate message
    for msg in bbs_messages:
        if msg[1].strip().lower() == subject.strip().lower() and msg[2].strip().lower() == message.strip().lower():
            messageID = msg[0]
            return "Nachricht gespeichert. ID: " + str(messageID)
    # validate its not overlength by keeping in chunker limit
    # append the message to the list
    bbs_messages.append([messageID, subject, message, fromNode, now, thread, replyto])
    logger.info(f"System: NEW Message Posted, subject: {subject}, message: {message} from {fromNode}")

    # save the bbsdb
    save_bbsdb()

    return "Nachricht gespeichert. ID: " + str(messageID)

def bbs_read_message(messageID = 0):
    #if messageID out of range ignore
    if (messageID - 1) >= len(bbs_messages):
        return "Nachricht nicht gefunden."
    if messageID > 0:
        fromNode = bbs_messages[messageID - 1][3]
        fromNodeHex = hex(fromNode)[-4:]
        message = bbs_messages[messageID - 1]
        return f"#{message[0]}\nVon:{fromNodeHex}\n{message[2]}"
    else:
        return "Bitte Nachrichtennummer angeben (bbsread #)."
   
def save_bbsdm():
    global bbs_dm
    with _bbs_dm_lock:
        _ensure_dm_list_normalized()
        logger.debug("System: Saving Updated BBS Direct Messages data/bbsdm.pkl")
        with open('data/bbsdm.pkl', 'wb') as f:
            pickle.dump(bbs_dm, f)

def load_bbsdm():
    """Load/migrate bbsdm.pkl. Empty memory → full load; else merge new rows (bbsAPI)."""
    global bbs_dm
    with _bbs_dm_lock:
        try:
            with open('data/bbsdm.pkl', 'rb') as f:
                new_bbs_dm = pickle.load(f)
            if not isinstance(new_bbs_dm, list):
                return
            migrated = [migrate_dm_entry(m) for m in new_bbs_dm]
            if not bbs_dm:
                bbs_dm = migrated
                _ensure_dm_list_normalized()
                _reset_interrupted_deliveries()
                return
            existing_ids = {dm_msg_id(m) for m in bbs_dm if dm_msg_id(m)}
            existing_tb = {
                (dm_to(m), dm_body(m).strip().lower(), dm_from(m))
                for m in bbs_dm
            }
            changed = False
            for idx, entry in enumerate(migrated):
                if _is_explicit_placeholder(entry):
                    continue
                mid = dm_msg_id(entry)
                if mid and mid in existing_ids:
                    continue
                key = (dm_to(entry), dm_body(entry).strip().lower(), dm_from(entry))
                if key in existing_tb:
                    continue
                bbs_dm.append(entry)
                if mid:
                    existing_ids.add(mid)
                existing_tb.add(key)
                changed = True
            _ensure_dm_list_normalized()
            _reset_interrupted_deliveries()
            if changed:
                logger.debug("System: bbsdm.pkl merge added new DM row(s)")
            return
        except Exception as e:
            logger.debug(f"System: Creating new data/bbsdm.pkl ({e})")
        if not bbs_dm:
            bbs_dm = [make_placeholder_dm()]
            try:
                with open('data/bbsdm.pkl', 'wb') as f:
                    pickle.dump(bbs_dm, f)
            except Exception as err:
                logger.error(f"System: Error creating bbsdm.pkl: {err}")


def bbs_post_dm(
    toNode,
    message,
    fromNode,
    require_user_ack: bool = False,
    *,
    public: bool = False,
    alert_bell: bool = False,
):
    """Queue a BBS DM. require_user_ack enables Lesebestätigung (Issue #9).

    ``public=False`` (Standard, gilt für DMs aus dem Mesh) keeps the DM Admin-only
    (hidden from the public portal); das Portal übergibt ``public`` ausdrücklich.
    ``alert_bell`` prepends ASCII BEL to the wire text on delivery.
    """
    global bbs_dm
    with _bbs_dm_lock:
        _ensure_dm_list_normalized()
        ack_enabled, _, _, _, notify_default = _bbs_ack_settings()

        if str(fromNode) in bbs_ban_list:
            logger.warning(f"System: Naughty node {fromNode}, tried to post a message: {message} and was dropped.")
            return "DM für Knoten " + str(toNode) + " gespeichert."

        if len(message) > (3 * MESSAGE_CHUNK_SIZE):
            return "Nachricht zu lang, max. " + str(3 * MESSAGE_CHUNK_SIZE) + " Zeichen."

        want_ack = bool(require_user_ack)
        if want_ack and not ack_enabled:
            return (
                "Lesebestätigung ist deaktiviert (bbsDmUserAckEnabled=False). "
                "Nutze bbspost @Knoten #Text ohne ack."
            )

        to_i = int(toNode)
        from_i = int(fromNode)
        body = str(message)
        is_public = bool(public)
        want_bell = bool(alert_bell)

        for msg in bbs_dm[1:]:
            if dm_is_retention_complete(msg):
                continue
            if dm_to(msg) == to_i and dm_body(msg).strip().lower() == body.strip().lower():
                if want_ack and not dm_require_user_ack(msg):
                    continue
                if not want_ack and dm_require_user_ack(msg):
                    continue
                mid = dm_msg_id(msg)
                if want_ack and mid:
                    return f"BBS-DM (ACK) für Knoten {to_i} bereits gespeichert. ID {mid}"
                return "DM für Knoten " + str(to_i) + " gespeichert."

        created = _dm_now()
        entry = migrate_dm_entry({
            "to": to_i,
            "body": body,
            "from": from_i,
            "require_user_ack": want_ack,
            "public": is_public,
            "alert_bell": want_bell,
            "state": DM_STATE_QUEUED,
            "created_at": created,
            "last_attempt_at": None,
            "attempt_count": 0,
            "mesh_acked": None,
            "user_acked": False,
            "msg_id": _alloc_msg_id() if want_ack else "",
            "notify_sender": notify_default,
            "notified_unknown_target": False,
            "placeholder": False,
            "mesh_request_id": None,
            "delivered_at": None,
            "user_acked_at": None,
            "status_changed_at": created,
        })
        bbs_dm.append(entry)
        save_bbsdm()

        mid = entry.get("msg_id") or ""
        logger.info(
            f"System: BBS DM Queued: from={from_i} to={to_i} "
            f"ack={want_ack} msg_id={mid or '-'} public={is_public}"
        )

        if want_ack:
            reply = f"BBS-DM (ACK) für Knoten {to_i} gespeichert. ID {mid}"
            _notify_sender(
                entry,
                f"BBS-DM eingereiht an {to_i}, Lesebestätigung ja, ID {mid}",
            )
        else:
            reply = "BBS-DM für Knoten " + str(to_i) + " gespeichert."
            _notify_sender(entry, f"BBS-DM eingereiht an {to_i}, Lesebestätigung nein")

        # Verlauf: voller Wire-Text (Mail/From/ACK), nicht nur der eingegebene Body.
        try:
            from modules.admin_mesh_chat import default_mesh_interface

            ui_iface = default_mesh_interface()
        except Exception:
            ui_iface = 1
        bbs_dm_record_ui_message(to_i, _format_mail_body(entry, ui_iface), device_id=ui_iface)
        bbs_dm_record_ui_status(to_i, "Eingereicht", stage=True, stage_tone="ok")
        bbs_dm_record_ui_status(to_i, "Warten auf Empfänger-Aktivität")

        if not node_known_in_nodedb(to_i):
            entry["notified_unknown_target"] = True
            save_bbsdm()
            _notify_sender(entry, f"Ziel {to_i} noch nicht in NodeDB — warte.")

        return reply


def get_bbs_stats():
    global bbs_messages, bbs_dm
    _ensure_dm_list_normalized()
    pending = 0
    for idx, msg in enumerate(bbs_dm):
        if is_placeholder_dm(msg, idx):
            continue
        if dm_is_retention_complete(msg):
            continue
        pending += 1
    return f"📡 BBS: {len(bbs_messages)} Nachrichten.\n✉️ Wartende DMs: {pending}"


def bbs_check_dm(toNode):
    """Return the next deliverable DM record for toNode, or False.

    Legacy callers may index the result like a triple; dicts also support
    that via helpers. Prefer dm_to/dm_body/dm_from.
    """
    global bbs_dm
    _ensure_dm_list_normalized()
    try:
        target = int(toNode)
    except (TypeError, ValueError):
        return False
    for idx, msg in enumerate(bbs_dm):
        if is_placeholder_dm(msg, idx):
            continue
        if dm_to(msg) != target:
            continue
        state = dm_state(msg)
        if state in _DM_RETENTION_STATES:
            continue
        if state == DM_STATE_QUEUED:
            return msg
        if state == DM_STATE_AWAITING_USER_ACK and dm_require_user_ack(msg):
            # Packet sighting can complement retries; only when due
            if _retry_due(msg):
                return msg
    return False


def bbs_delete_dm(toNode, message):
    global bbs_dm
    with _bbs_dm_lock:
        _ensure_dm_list_normalized()
        try:
            target = int(toNode)
        except (TypeError, ValueError):
            return "System: No DM found for node " + str(toNode)
        for idx, msg in enumerate(list(bbs_dm)):
            if is_placeholder_dm(msg, idx):
                continue
            if dm_to(msg) == target and dm_body(msg) == message:
                bbs_dm.remove(msg)
                save_bbsdm()
                return "System: cleared mail for" + str(toNode)
        return "System: No DM found for node " + str(toNode)


def bbs_delete_dm_at_index(index: int):
    """
    Remove one row from bbs_dm by list index (trusted: web admin).
    Index 0 is reserved (placeholder / stats convention); cannot be removed.
    """
    global bbs_dm
    with _bbs_dm_lock:
        _ensure_dm_list_normalized()
        if index < 0 or index >= len(bbs_dm):
            return False, "Eintrag nicht gefunden."
        if index == 0 or is_placeholder_dm(bbs_dm[index], index):
            return False, "Der erste Eintrag ist reserviert (interner Platzhalter) und kann nicht gelöscht werden."
        bbs_dm.pop(index)
        if len(bbs_dm) == 0:
            bbs_dm.append(make_placeholder_dm())
            logger.debug("System: bbs_dm was empty after delete; restored placeholder row")
        _ensure_dm_list_normalized()
        save_bbsdm()
        logger.info(f"System: BBS DM row {index} removed via web admin")
        return True, "DM-Eintrag gelöscht."


def _retry_due(entry: dict, now: Optional[float] = None) -> bool:
    _, retry_s, _, _, _ = _bbs_ack_settings()
    now = _dm_now() if now is None else now
    last = entry.get("last_attempt_at")
    if last is None:
        return True
    try:
        return (now - float(last)) >= retry_s
    except (TypeError, ValueError):
        return True


def _is_expired(entry: dict, now: Optional[float] = None) -> bool:
    _, _, max_att, expire_s, _ = _bbs_ack_settings()
    now = _dm_now() if now is None else now
    try:
        created = float(entry.get("created_at") or now)
    except (TypeError, ValueError):
        created = now
    attempts = int(entry.get("attempt_count") or 0)
    if attempts >= max_att:
        return True
    if (now - created) >= expire_s:
        return True
    return False


def _bot_node_num(device_id: int = 1) -> int:
    """Local radio node number for interface ``device_id``, or 0 if unknown."""
    try:
        import modules.system as sm

        my = getattr(sm, f"myNodeNum{int(device_id)}", None)
        my_i = int(my) if my is not None else 0
        # 777 is the unset placeholder in system.py
        if my_i > 0 and my_i != 777:
            return my_i
    except Exception:
        pass
    return 0


def _node_short_name(node_id: int, device_id: int = 1) -> str:
    """Meshtastic short name for ``node_id``, or empty string."""
    try:
        import modules.system as sm

        return str(sm.get_name_from_number(int(node_id), "short", device_id) or "").strip()
    except Exception:
        return ""


def _bbs_mail_from_label(from_n: int, device_id: int = 1) -> str:
    """Mail From: Kurzname + !hex. Web-Admin (0) → Bot-Radio-Identität."""
    try:
        node_id = int(from_n)
        if node_id <= 0:
            node_id = _bot_node_num(device_id)
            if node_id <= 0:
                return "Hessenbot"
        short = _node_short_name(node_id, device_id)
        hex_id = f"!{int(node_id):08x}"
        if short and short.lower() != hex_id.lower() and not short.startswith("!"):
            return f"{short} {hex_id}"
        return hex_id
    except Exception:
        try:
            return f"!{int(from_n):08x}"
        except (TypeError, ValueError):
            return str(from_n)


def _format_mail_body(entry: dict, device_id: int = 1) -> str:
    from modules.mesh_alert import with_mesh_alert_bell

    from_name = _bbs_mail_from_label(dm_from(entry), device_id)
    text = f"Mail: {dm_body(entry)}  From: {from_name}"
    if dm_require_user_ack(entry):
        mid = dm_msg_id(entry) or "?"
        text += f"\nBitte bestätigen: ack {mid}"
    return with_mesh_alert_bell(text, dm_alert_bell(entry))



def _send_dm_to_recipient(entry: dict, device_id: int, channel: int = 0) -> bool:
    try:
        from modules.system import send_message

        packet_ids: list[int] = []
        ok = bool(
            send_message(
                _format_mail_body(entry, device_id),
                channel,
                dm_to(entry),
                device_id,
                packet_ids_out=packet_ids,
            )
        )
        if packet_ids:
            try:
                entry["mesh_request_id"] = int(packet_ids[0])
            except (TypeError, ValueError):
                entry["mesh_request_id"] = packet_ids[0]
        return ok
    except Exception as e:
        logger.error(f"System: BBS DM send failed: {e}")
        return False


def bbs_deliver_entry(entry: dict, device_id: int = 1, channel: int = 0, *, force: bool = False) -> str:
    """Deliver one DM entry.

    Non-ACK success → state ``delivered`` (kept 24h). ACK mails stay until user
    ACK / expiry; confirmed rows stay as ``acked`` for the same retention window.
    """
    global bbs_dm
    with _bbs_dm_lock:
        try:
            idx = bbs_dm.index(entry)
        except ValueError:
            return "not_found"
        if is_placeholder_dm(entry, idx):
            return "placeholder"
        if dm_is_retention_complete(entry) and not force:
            return "already_complete"

        now = _dm_now()
        to_n = dm_to(entry)
        want_ack = dm_require_user_ack(entry)

        # Admin redeliver (force) must not expire/delete the entry.
        if want_ack and not force and _is_expired(entry, now):
            _expire_and_remove_dm(entry, device_id)
            return "expired"

        if want_ack and not force and dm_state(entry) == DM_STATE_AWAITING_USER_ACK and not _retry_due(entry, now):
            return "wait_retry"

        if not node_known_in_nodedb(to_n) and not force:
            if want_ack and not entry.get("notified_unknown_target"):
                entry["notified_unknown_target"] = True
                save_bbsdm()
                _notify_sender(entry, f"Ziel {to_n} noch nicht in NodeDB — warte.", device_id)
            return "unknown_target"

        entry["state"] = DM_STATE_DELIVERING
        entry["status_changed_at"] = now
        entry["attempt_count"] = int(entry.get("attempt_count") or 0) + 1
        entry["last_attempt_at"] = now
        entry["mesh_request_id"] = None
        attempt = entry["attempt_count"]
        _, _, max_att, _, _ = _bbs_ack_settings()
        mid = dm_msg_id(entry) or "-"
        save_bbsdm()

        if want_ack:
            _notify_sender(
                entry,
                f"Zustellversuch #{attempt}/{max_att} (ID {mid}) an {to_n}",
                device_id,
            )
            if attempt > 1:
                _notify_sender(entry, f"Retry {attempt}/{max_att} für ID {mid}", device_id)

        bbs_dm_record_ui_status(to_n, f"Zustellversuch {attempt}", device_id)

        ok = _send_dm_to_recipient(entry, device_id, channel)
        if not want_ack:
            if ok:
                _mark_dm_status(entry, DM_STATE_DELIVERED, now=now)
                save_bbsdm()
                _notify_sender(entry, f"BBS-DM zugestellt an {to_n}", device_id)
                logger.info(
                    f"System: BBS DM Delivery: from={dm_from(entry)} to={to_n} "
                    f"ack=False msg_id=- public={dm_is_public(entry)}"
                )
                bbs_dm_record_ui_status(
                    to_n, "Zugestellt", device_id, stage=True, stage_tone="ok"
                )
                return "delivered"
            # Keep in queue for the next live packet trigger (do not drop on send fail).
            entry["state"] = DM_STATE_QUEUED
            entry["status_changed_at"] = now
            save_bbsdm()
            return "send_failed"

        entry["state"] = DM_STATE_AWAITING_USER_ACK
        entry["status_changed_at"] = now
        # mesh_acked stays None until mesh callback; unknown is fine
        save_bbsdm()
        logger.info(
            f"System: BBS DM Delivery (ACK pending): from={dm_from(entry)} to={to_n} "
            f"msg_id={mid} attempt={attempt} mesh_req={entry.get('mesh_request_id')} "
            f"public={dm_is_public(entry)}"
        )
        if ok:
            # Mesh send succeeded; user-ACK still open → yellow pending stage.
            bbs_dm_record_ui_status(
                to_n,
                "Zugestellt - noch nicht bestätigt",
                device_id,
                stage=True,
                stage_tone="pending",
            )
        return "awaiting_user_ack" if ok else "send_failed"


def bbs_try_deliver_for_node(to_node: int, device_id: int = 1, channel: int = 0) -> Optional[str]:
    """Packet/NodeDB trigger: deliver next eligible DM for this node."""
    with _bbs_dm_lock:
        try:
            target = int(to_node)
        except (TypeError, ValueError):
            return None
        for idx, msg in enumerate(bbs_dm):
            if is_placeholder_dm(msg, idx):
                continue
            if dm_to(msg) != target:
                continue
            state = dm_state(msg)
            if state in _DM_RETENTION_STATES:
                continue
            if state == DM_STATE_QUEUED:
                return bbs_deliver_entry(msg, device_id, channel)
            if state == DM_STATE_AWAITING_USER_ACK and dm_require_user_ack(msg) and _retry_due(msg):
                return bbs_deliver_entry(msg, device_id, channel)
        return None


def _dm_queue_max_days() -> int:
    import modules.settings as st

    try:
        return max(0, int(getattr(st, "bbs_dm_queue_max_days", 0) or 0))
    except (TypeError, ValueError):
        return 0


def bbs_expire_queued_dms(device_id: int = 1, now: Optional[float] = None) -> int:
    """[bbs] dmQueueMaxDays > 0: nie zugestellte, wartende DMs nach so vielen Tagen entfernen.

    0 (Standard) = nie; Post an Nodes, die es nicht gibt, bleibt dann wie bisher liegen.
    """
    days = _dm_queue_max_days()
    if days <= 0:
        return 0
    with _bbs_dm_lock:
        now = _dm_now() if now is None else now
        removed = 0
        for idx, msg in list(enumerate(bbs_dm)):
            if is_placeholder_dm(msg, idx) or not isinstance(msg, dict):
                continue
            if dm_state(msg) != DM_STATE_QUEUED:
                continue
            try:
                created = float(msg.get("created_at") or now)
            except (TypeError, ValueError):
                created = now
            if (now - created) < days * 86400:
                continue
            _expire_and_remove_dm(msg, device_id)
            removed += 1
        if removed:
            logger.info(f"System: BBS DM queue expiry removed {removed} undelivered row(s) older than {days} d")
        return removed


def bbs_ack_maintenance_tick(device_id: int = 1) -> None:
    """Periodic: purge 24h retention, expire/retry ACK-mails. Non-ACK wait for heard."""
    with _bbs_dm_lock:
        if not bbs_dm:
            return
        bbs_purge_retained_dms()
        bbs_expire_queued_dms(device_id)
        ack_enabled, _, _, _, _ = _bbs_ack_settings()
        if not ack_enabled:
            return
        now = _dm_now()
        # Snapshot to allow mutation while iterating
        for idx, msg in list(enumerate(bbs_dm)):
            if is_placeholder_dm(msg, idx):
                continue
            if not isinstance(msg, dict):
                continue
            if dm_is_retention_complete(msg):
                continue
            if not dm_require_user_ack(msg):
                continue
            if _is_expired(msg, now):
                _expire_and_remove_dm(msg, device_id)
                continue
            state = dm_state(msg)
            if state == DM_STATE_QUEUED and node_known_in_nodedb(dm_to(msg)):
                bbs_deliver_entry(msg, device_id, 0)
            elif state == DM_STATE_AWAITING_USER_ACK and _retry_due(msg, now) and node_known_in_nodedb(dm_to(msg)):
                bbs_deliver_entry(msg, device_id, 0)


def bbs_pending_user_acks_for(node_id: int) -> list[dict]:
    """ACK-pflichtige Mails, die der Empfänger bestätigen darf (nur nach Zustellung)."""
    try:
        target = int(node_id)
    except (TypeError, ValueError):
        return []
    out: list[dict] = []
    for idx, msg in enumerate(bbs_dm):
        if is_placeholder_dm(msg, idx):
            continue
        if not dm_require_user_ack(msg):
            continue
        if dm_to(msg) != target:
            continue
        # Flow: ack <id> erst im State awaiting_user_ack (nicht queued/delivering)
        if dm_state(msg) == DM_STATE_AWAITING_USER_ACK:
            out.append(msg)
    return out


def bbs_handle_user_ack(from_node: int, msg_id: Optional[str] = None, device_id: int = 1) -> Optional[str]:
    """Process recipient `ack` / `ack <id>`. Returns DE reply or None if not a BBS ACK."""
    with _bbs_dm_lock:
        ack_enabled, _, _, _, _ = _bbs_ack_settings()
        if not ack_enabled:
            return None
        pending = bbs_pending_user_acks_for(from_node)
        if not pending:
            return None

        mid = (msg_id or "").strip().lower()
        target: Optional[dict] = None
        if mid:
            for msg in pending:
                if dm_msg_id(msg).lower() == mid:
                    target = msg
                    break
            if target is None:
                # Explicit id that doesn't match — still a BBS ack attempt
                return f"Keine wartende Lesebestätigung mit ID {mid}."
        else:
            if len(pending) != 1:
                ids = ", ".join(dm_msg_id(m) or "?" for m in pending)
                return f"Mehrere wartende Mails — bitte ack <id> angeben ({ids})."
            target = pending[0]

        _mark_dm_status(target, DM_STATE_ACKED)
        mid_ok = dm_msg_id(target) or "?"
        _notify_sender(
            target,
            f"Nutzer bestätigt: ID {mid_ok} von Empfänger {from_node}",
            device_id,
        )
        bbs_dm_record_ui_status(
            from_node, "Bestätigt", device_id, stage=True, stage_tone="ok"
        )
        save_bbsdm()
        logger.info(f"System: BBS DM user-ACK from={from_node} msg_id={mid_ok}")
        return f"Danke — Lesebestätigung für ID {mid_ok} gespeichert."


def parse_ack_command(message: str) -> tuple[bool, Optional[str]]:
    """Return (is_ack_command, msg_id_or_None). Bare ack → (True, None)."""
    words = (message or "").strip().split()
    if not words:
        return False, None
    first = words[0].lstrip("!").lower()
    if first.endswith("?"):
        first = first[:-1]
    if first != "ack":
        return False, None
    if len(words) == 1:
        return True, None
    # ping-style "ack @node" is not user-ACK
    if words[1].startswith("@") or words[1].startswith("#"):
        return False, None
    return True, words[1].strip()


def _mesh_request_ids_equal(stored: Any, incoming: Any) -> bool:
    if stored is None or incoming is None:
        return False
    try:
        return int(stored) == int(incoming)
    except (TypeError, ValueError):
        return str(stored) == str(incoming)


def bbs_on_mesh_delivery_result(
    dest_node: int,
    success: bool,
    device_id: int = 1,
    request_id: Any = None,
) -> None:
    """Mesh/wantAck callback: correlate by requestId (not merely dest_node)."""
    with _bbs_dm_lock:
        try:
            target = int(dest_node)
        except (TypeError, ValueError):
            return
        for idx, msg in enumerate(bbs_dm):
            if is_placeholder_dm(msg, idx):
                continue
            if not dm_require_user_ack(msg):
                continue
            if dm_to(msg) != target:
                continue
            if dm_state(msg) not in (DM_STATE_AWAITING_USER_ACK, DM_STATE_DELIVERING):
                continue
            stored_rid = msg.get("mesh_request_id")
            if request_id is not None:
                if stored_rid is None or not _mesh_request_ids_equal(stored_rid, request_id):
                    continue
            elif stored_rid is not None:
                # Without a requestId we refuse to match entries that already have one
                # (avoids foreign DMs to the same node flipping mesh_acked).
                continue
            prev = msg.get("mesh_acked")
            new_val = bool(success)
            if prev is not None and bool(prev) == new_val:
                break
            msg["mesh_acked"] = new_val
            save_bbsdm()
            mid = dm_msg_id(msg) or "?"
            if success and prev is not True:
                _notify_sender(msg, f"Node-Empfang bestätigt (ID {mid})", device_id)
                # UI stage already set at send time as yellow pending user-ACK.
            elif not success and prev is not False:
                _notify_sender(msg, f"Node-Empfang fehlgeschlagen/offen (ID {mid})", device_id)
            break


def bbs_admin_redeliver(index: int, device_id: int = 1) -> tuple[bool, str]:
    with _bbs_dm_lock:
        if index <= 0 or index >= len(bbs_dm):
            return False, "Eintrag nicht gefunden."
        entry = bbs_dm[index]
        # Reset retry/expiry window so force delivery is not blocked by max attempts.
        entry["last_attempt_at"] = None
        entry["attempt_count"] = 0
        entry["created_at"] = _dm_now()
        entry["mesh_request_id"] = None
        entry["state"] = DM_STATE_QUEUED
        result = bbs_deliver_entry(entry, device_id, 0, force=True)
        return True, f"Erneute Zustellung: {result}"


def bbs_admin_mark_done(index: int, device_id: int = 1) -> tuple[bool, str]:
    with _bbs_dm_lock:
        if index <= 0 or index >= len(bbs_dm):
            return False, "Eintrag nicht gefunden."
        entry = bbs_dm[index]
        mid = dm_msg_id(entry) or "?"
        _mark_dm_status(entry, DM_STATE_ACKED)
        _notify_sender(entry, f"BBS-DM manuell erledigt: ID {mid}", device_id)
        save_bbsdm()
        return True, f"DM ID {mid} als erledigt markiert."


def bbs_dm_status_label(entry: Any) -> str:
    if not isinstance(entry, dict):
        return "queued"
    st = dm_state(entry)
    labels = {
        DM_STATE_QUEUED: "wartend",
        DM_STATE_DELIVERING: "zustellung",
        DM_STATE_AWAITING_USER_ACK: "warte auf Nutzer-ACK",
        DM_STATE_DELIVERED: "zugestellt",
        DM_STATE_ACKED: "bestätigt",
        DM_STATE_EXPIRED: "abgelaufen",
        DM_STATE_FAILED: "fehlgeschlagen",
    }
    label = labels.get(st, st)
    if st == DM_STATE_ACKED:
        when = entry.get("user_acked_at") or entry.get("status_changed_at")
        if when:
            try:
                from zoneinfo import ZoneInfo

                stamp = datetime.fromtimestamp(float(when), ZoneInfo("Europe/Berlin")).strftime(
                    "%d.%m.%Y %H:%M"
                )
                return f"{label} · {stamp}"
            except Exception:
                try:
                    stamp = datetime.fromtimestamp(float(when)).strftime("%d.%m.%Y %H:%M")
                    return f"{label} · {stamp}"
                except (OverflowError, OSError, TypeError, ValueError):
                    pass
    return label


def compress_data(data_to_compress):
    # Prepare message as bytes
    compressed = zlib.compress(data_to_compress.encode('utf-8'))
    return compressed

def decompress_data(data_bytes):
    try:
        decompressed = zlib.decompress(data_bytes)
        msg = decompressed.decode('utf-8')
        return msg
    except Exception as e:
        logger.warning(f"Error decompressing data: {e}")
        return False

def bbs_receive_compressed(data_bytes, fromNode, RxNode):
    try:
        decompressed = zlib.decompress(data_bytes)
        msg = decompressed.decode('utf-8')
        
        bbs_sync_posts(msg, fromNode, RxNode)

        return msg
    except Exception as e:
        logger.error(f"Error decompressing BBS message: {e}")
        return None

def bbs_sync_posts(input, peerNode, RxNode):
    messageID =  0

    # check if the bbs link is enabled
    if bbs_link_whitelist != ['']:
        if str(peerNode) not in bbs_link_whitelist:
            logger.warning(f"System: BBS Link is disabled for node {peerNode}.")
            return "System: BBS Link is disabled for your node."
    if bbs_link_enabled == False:
        return "System: BBS Link is disabled."
    
    # respond when another bot asks for the bbs posts to sync
    if "bbslink" in input.lower():
        if "$" in input and "#" in input:
            #store the message
            subject = input.split("$")[1].split("#")[0]
            body = input.split("#")[1]
            fromNodeHex = body.split("@")[1]
            #validate the fromNodeHex is a valid hex number
            try:
                int(fromNodeHex, 16)
            except ValueError:
                logger.error(f"System: Invalid fromNodeHex in bbslink from node {peerNode}: {input}")
                fromNodeHex = hex(peerNode)
            #validate the subject and body are not empty
            if subject.strip() == "" or body.strip() == "":
                logger.error(f"System: Empty subject or body in bbslink from node {peerNode}: {input}")
                return "System: Invalid bbslink format."
            
            #store the message in the bbsdb
            try:
                bbs_post_message(subject, body, int(fromNodeHex, 16))
            except Exception as e:
                logger.error(f"System: Error parsing bbslink from node {peerNode}: {input} ({e})")
                fromNodeHex = hex(peerNode)
            messageID = input.split(" ")[1]
            return f"bbsack {messageID}"
    elif "bbsack" in input.lower():
        # increment the messageID
        if len(input.split(" ")) > 1:
            try:
                messageID = int(input.split(" ")[1]) + 1
            except Exception as e:
                logger.error(f"System: Error parsing bbsack from node {peerNode}: {input} ({e})")
                return "link error"
        else:
            return "link error"

    # send message with delay to keep chutil happy
    if messageID < len(bbs_messages):
        logger.debug(f"System: wait to bbslink with peer " + str(peerNode))
        fromNodeHex = hex(bbs_messages[messageID][3])
        time.sleep(5 + responseDelay)
        # every 5 messages add extra delay
        if messageID % 5 == 0:
            time.sleep(10 + responseDelay)
        logger.debug(f"System: Sending bbslink message {messageID} of {len(bbs_messages)} to peer " + str(peerNode))
        msg = f"bbslink {messageID} ${bbs_messages[messageID][1]} #{bbs_messages[messageID][2]} @{fromNodeHex}"
        if useSynchCompression:
            compressed = compress_data(msg)
            send_raw_bytes(peerNode, compressed)
            logger.debug("System: Sent compressed bbslink message to peer " + str(peerNode))
        else:
            return msg
    else:
        logger.debug("System: bbslink sync complete with peer " + str(peerNode))


#initialize the bbsdb's
load_bbsdb()
load_bbsdm()
