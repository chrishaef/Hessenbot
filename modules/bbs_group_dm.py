#!/usr/bin/env python3
"""BBS Group-DM: fan-out one message to N nodes with per-recipient status.

Separate persistence from 1:1 ``bbsdm.pkl``. Always queued BBS delivery (no
immediate blast). Sequential send with configurable gap and max recipients.
"""
from __future__ import annotations

import logging
import os
import pickle
import secrets
import threading
import time
import uuid
from typing import Any, Optional

from modules.bbstools import (
    DM_STATE_ACKED,
    DM_STATE_AWAITING_USER_ACK,
    DM_STATE_DELIVERING,
    DM_STATE_EXPIRED,
    DM_STATE_FAILED,
    DM_STATE_QUEUED,
    _bbs_ack_settings,
    _bbs_mail_from_label,
    _dm_now,
    bbs_dm_record_ui_message,
    bbs_dm_record_ui_status,
    node_known_in_nodedb,
)
from modules.mesh_alert import with_mesh_alert_bell

logger = logging.getLogger("MeshBot")

GROUP_DM_PATH = "data/bbs_group_dm.pkl"
GROUP_PRESETS_PATH = "data/bbs_group_presets.pkl"

PARENT_OPEN = "open"
PARENT_DONE = "done"
PARENT_CANCELLED = "cancelled"

RECIPIENT_DELIVERED = "delivered"
RECIPIENT_CANCELLED = "cancelled"

_TERMINAL = frozenset(
    {
        RECIPIENT_DELIVERED,
        DM_STATE_ACKED,
        DM_STATE_EXPIRED,
        DM_STATE_FAILED,
        RECIPIENT_CANCELLED,
    }
)

_lock = threading.RLock()
group_dms: list[dict[str, Any]] = []
group_presets: list[dict[str, Any]] = []
_last_global_send_at: float = 0.0


def _group_settings() -> tuple[int, float]:
    """Return (max_recipients, send_gap_sec)."""
    try:
        import modules.settings as st

        max_n = int(getattr(st, "bbs_group_dm_max_recipients", 20) or 20)
        gap = float(getattr(st, "bbs_group_dm_send_gap_seconds", 5) or 5)
    except Exception:
        return 20, 5.0
    return max(1, min(100, max_n)), max(1.0, gap)


def _history_append(rec: dict[str, Any], state: str, note: str = "") -> None:
    now = _dm_now()
    rec["state"] = state
    rec["status_changed_at"] = now
    hist = list(rec.get("history") or [])
    hist.append({"at": now, "state": state, "note": note or ""})
    rec["history"] = hist[-20:]


def migrate_recipient(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {
            "to": 0,
            "state": DM_STATE_QUEUED,
            "attempt_count": 0,
            "last_attempt_at": None,
            "created_at": _dm_now(),
            "mesh_acked": None,
            "user_acked": False,
            "msg_id": "",
            "mesh_request_id": None,
            "status_changed_at": _dm_now(),
            "history": [],
        }
    rec = dict(raw)
    try:
        rec["to"] = int(rec.get("to") or 0)
    except (TypeError, ValueError):
        rec["to"] = 0
    rec.setdefault("state", DM_STATE_QUEUED)
    rec.setdefault("attempt_count", 0)
    rec.setdefault("last_attempt_at", None)
    rec.setdefault("created_at", _dm_now())
    if "mesh_acked" not in rec:
        rec["mesh_acked"] = None
    rec.setdefault("user_acked", False)
    rec["user_acked"] = bool(rec.get("user_acked"))
    rec.setdefault("msg_id", "")
    rec.setdefault("mesh_request_id", None)
    rec.setdefault("status_changed_at", rec.get("created_at") or _dm_now())
    rec.setdefault("history", [])
    if not isinstance(rec["history"], list):
        rec["history"] = []
    return rec


def migrate_group_dm(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {
            "id": secrets.token_hex(4),
            "created_at": _dm_now(),
            "from": 0,
            "body": "",
            "require_user_ack": False,
            "public": True,
            "alert_bell": False,
            "state": PARENT_OPEN,
            "recipients": [],
        }
    g = dict(raw)
    g.setdefault("id", secrets.token_hex(4))
    g.setdefault("created_at", _dm_now())
    try:
        g["from"] = int(g.get("from") or 0)
    except (TypeError, ValueError):
        g["from"] = 0
    g["body"] = str(g.get("body") or "")
    g["require_user_ack"] = bool(g.get("require_user_ack"))
    if "public" not in g:
        g["public"] = True
    else:
        g["public"] = bool(g.get("public"))
    g["alert_bell"] = bool(g.get("alert_bell"))
    g.setdefault("state", PARENT_OPEN)
    recs = g.get("recipients") or []
    if not isinstance(recs, list):
        recs = []
    g["recipients"] = [migrate_recipient(r) for r in recs]
    return g


def migrate_preset(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"id": secrets.token_hex(3), "name": "", "nodes": [], "updated_at": _dm_now()}
    p = dict(raw)
    p.setdefault("id", secrets.token_hex(3))
    p["name"] = str(p.get("name") or "").strip() or "Gruppe"
    nodes: list[int] = []
    for n in p.get("nodes") or []:
        try:
            ni = int(n)
        except (TypeError, ValueError):
            continue
        if ni > 0 and ni not in nodes:
            nodes.append(ni)
    p["nodes"] = nodes
    p.setdefault("updated_at", _dm_now())
    return p


def save_group_dms() -> None:
    os.makedirs(os.path.dirname(GROUP_DM_PATH) or "data", exist_ok=True)
    with open(GROUP_DM_PATH, "wb") as f:
        pickle.dump(group_dms, f)


def save_group_presets() -> None:
    os.makedirs(os.path.dirname(GROUP_PRESETS_PATH) or "data", exist_ok=True)
    with open(GROUP_PRESETS_PATH, "wb") as f:
        pickle.dump(group_presets, f)


def load_group_dms() -> None:
    global group_dms
    try:
        with open(GROUP_DM_PATH, "rb") as f:
            raw = pickle.load(f)
        if isinstance(raw, list):
            group_dms = [migrate_group_dm(x) for x in raw]
            return
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.debug(f"System: Creating new {GROUP_DM_PATH} ({e})")
    group_dms = []


def load_group_presets() -> None:
    global group_presets
    try:
        with open(GROUP_PRESETS_PATH, "rb") as f:
            raw = pickle.load(f)
        if isinstance(raw, list):
            group_presets = [migrate_preset(x) for x in raw]
            return
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.debug(f"System: Creating new {GROUP_PRESETS_PATH} ({e})")
    group_presets = []


def _alloc_group_msg_id() -> str:
    existing: set[str] = set()
    for g in group_dms:
        for r in g.get("recipients") or []:
            mid = str(r.get("msg_id") or "")
            if mid:
                existing.add(mid.lower())
    # Avoid colliding with 1:1 BBS-DM ids when possible.
    try:
        from modules import bbstools as bbs

        for e in getattr(bbs, "bbs_dm", []) or []:
            if isinstance(e, dict) and e.get("msg_id"):
                existing.add(str(e["msg_id"]).lower())
    except Exception:
        pass
    for _ in range(48):
        mid = secrets.token_hex(2)
        if mid.lower() not in existing:
            return mid
    return secrets.token_hex(3)


def _refresh_parent_state(g: dict[str, Any]) -> None:
    if g.get("state") == PARENT_CANCELLED:
        return
    recs = g.get("recipients") or []
    if not recs:
        g["state"] = PARENT_DONE
        return
    if all(str(r.get("state")) in _TERMINAL for r in recs):
        g["state"] = PARENT_DONE
    else:
        g["state"] = PARENT_OPEN


def format_group_mail_body(g: dict[str, Any], rec: dict[str, Any], device_id: int = 1) -> str:
    from_name = _bbs_mail_from_label(int(g.get("from") or 0), device_id)
    text = f"Mail: {g.get('body') or ''}  From: {from_name}"
    if g.get("require_user_ack"):
        mid = str(rec.get("msg_id") or "?")
        text += f"\nBitte bestätigen: ack {mid}"
    return with_mesh_alert_bell(text, bool(g.get("alert_bell")))


def _send_recipient(g: dict[str, Any], rec: dict[str, Any], device_id: int, channel: int = 0) -> bool:
    try:
        from modules.system import send_message

        packet_ids: list[int] = []
        ok = bool(
            send_message(
                format_group_mail_body(g, rec, device_id),
                channel,
                int(rec["to"]),
                device_id,
                packet_ids_out=packet_ids,
            )
        )
        if packet_ids:
            try:
                rec["mesh_request_id"] = int(packet_ids[0])
            except (TypeError, ValueError):
                rec["mesh_request_id"] = packet_ids[0]
        return ok
    except Exception as e:
        logger.error(f"System: BBS Group-DM send failed: {e}")
        return False


def bbs_post_group_dm(
    dest_nodes: list[int],
    message: str,
    from_node: int = 0,
    *,
    require_user_ack: bool = False,
    public: bool = True,
    alert_bell: bool = False,
) -> tuple[bool, str, Optional[dict[str, Any]]]:
    """Queue a group DM. Returns (ok, message, group_or_None)."""
    global group_dms
    max_n, _gap = _group_settings()
    ack_enabled, _, _, _, _ = _bbs_ack_settings()

    body = str(message or "").strip()
    if not body:
        return False, "Nachricht darf nicht leer sein.", None

    nodes: list[int] = []
    for n in dest_nodes or []:
        try:
            ni = int(n)
        except (TypeError, ValueError):
            continue
        if ni > 0 and ni not in nodes:
            nodes.append(ni)
    if not nodes:
        return False, "Keine gültigen Empfänger.", None
    if len(nodes) > max_n:
        return False, f"Maximal {max_n} Empfänger erlaubt.", None

    want_ack = bool(require_user_ack)
    if want_ack and not ack_enabled:
        return (
            False,
            "Lesebestätigung ist deaktiviert (bbsDmUserAckEnabled=False).",
            None,
        )

    now = _dm_now()
    recipients = []
    for to_n in nodes:
        rec = migrate_recipient(
            {
                "to": to_n,
                "state": DM_STATE_QUEUED,
                "created_at": now,
                "status_changed_at": now,
                "msg_id": _alloc_group_msg_id() if want_ack else "",
                "history": [{"at": now, "state": DM_STATE_QUEUED, "note": "Eingereiht"}],
            }
        )
        recipients.append(rec)

    g = migrate_group_dm(
        {
            "id": uuid.uuid4().hex[:10],
            "created_at": now,
            "from": int(from_node or 0),
            "body": body,
            "require_user_ack": want_ack,
            "public": bool(public),
            "alert_bell": bool(alert_bell),
            "state": PARENT_OPEN,
            "recipients": recipients,
        }
    )
    with _lock:
        group_dms.append(g)
        save_group_dms()

    logger.info(
        f"System: BBS Group-DM Queued: id={g['id']} n={len(recipients)} "
        f"ack={want_ack} public={bool(public)}"
    )

    # UI: record wire for first recipient shape; status aggregate.
    try:
        ui_iface = 1
        from modules.admin_mesh_chat import default_mesh_interface

        ui_iface = default_mesh_interface()
    except Exception:
        ui_iface = 1
    sample = recipients[0]
    wire = format_group_mail_body(g, sample, ui_iface)
    # Show once on first peer for feed visibility; PR-B will bind to group feed.
    bbs_dm_record_ui_message(int(sample["to"]), wire, device_id=ui_iface)
    bbs_dm_record_ui_status(
        int(sample["to"]),
        f"Group-DM eingereicht ({len(recipients)} Empfänger)",
        ui_iface,
        stage=True,
        stage_tone="ok",
    )

    return True, f"Group-DM gespeichert ({len(recipients)} Empfänger). ID {g['id']}", g


def get_group_dm(group_id: str) -> Optional[dict[str, Any]]:
    gid = str(group_id or "").strip()
    for g in group_dms:
        if str(g.get("id")) == gid:
            return g
    return None


def list_group_dms(*, include_done: bool = True) -> list[dict[str, Any]]:
    out = []
    for g in group_dms:
        if not include_done and g.get("state") == PARENT_DONE:
            continue
        out.append(g)
    return list(reversed(out))


def list_public_group_dms() -> list[dict[str, Any]]:
    return [g for g in list_group_dms() if bool(g.get("public", True))]


def cancel_group_dm(group_id: str) -> tuple[bool, str]:
    with _lock:
        g = get_group_dm(group_id)
        if not g:
            return False, "Group-DM nicht gefunden."
        if g.get("state") == PARENT_CANCELLED:
            return True, "Bereits abgebrochen."
        for rec in g.get("recipients") or []:
            st = str(rec.get("state") or "")
            if st not in _TERMINAL:
                _history_append(rec, RECIPIENT_CANCELLED, "Abgebrochen")
        g["state"] = PARENT_CANCELLED
        save_group_dms()
        return True, "Group-DM abgebrochen."


def delete_group_dm(group_id: str) -> tuple[bool, str]:
    global group_dms
    with _lock:
        gid = str(group_id or "").strip()
        before = len(group_dms)
        group_dms = [g for g in group_dms if str(g.get("id")) != gid]
        if len(group_dms) == before:
            return False, "Group-DM nicht gefunden."
        save_group_dms()
        return True, "Group-DM gelöscht."


def _retry_due(rec: dict[str, Any], now: Optional[float] = None) -> bool:
    _, retry_s, _, _, _ = _bbs_ack_settings()
    now = _dm_now() if now is None else now
    last = rec.get("last_attempt_at")
    if last is None:
        return True
    try:
        return (now - float(last)) >= retry_s
    except (TypeError, ValueError):
        return True


def _is_expired(rec: dict[str, Any], now: Optional[float] = None) -> bool:
    _, _, max_att, expire_s, _ = _bbs_ack_settings()
    now = _dm_now() if now is None else now
    try:
        created = float(rec.get("created_at") or now)
    except (TypeError, ValueError):
        created = now
    attempts = int(rec.get("attempt_count") or 0)
    if attempts >= max_att:
        return True
    if (now - created) >= expire_s:
        return True
    return False


def deliver_group_recipient(
    g: dict[str, Any],
    rec: dict[str, Any],
    device_id: int = 1,
    channel: int = 0,
    *,
    force: bool = False,
) -> str:
    """Deliver one recipient of a group DM. Updates global send clock on attempt."""
    global _last_global_send_at
    with _lock:
        if g.get("state") == PARENT_CANCELLED:
            return "cancelled"
        st = str(rec.get("state") or "")
        if st in _TERMINAL:
            return "terminal"
        want_ack = bool(g.get("require_user_ack"))
        now = _dm_now()
        if want_ack and not force and st == DM_STATE_AWAITING_USER_ACK and not _retry_due(rec, now):
            return "retry_wait"
        if want_ack and _is_expired(rec, now):
            _history_append(rec, DM_STATE_EXPIRED, "Abgelaufen")
            _refresh_parent_state(g)
            save_group_dms()
            return "expired"

        _history_append(rec, DM_STATE_DELIVERING, "Zustellversuch")
        rec["attempt_count"] = int(rec.get("attempt_count") or 0) + 1
        rec["last_attempt_at"] = now
        attempt = rec["attempt_count"]
        save_group_dms()

        to_n = int(rec["to"])
        bbs_dm_record_ui_status(to_n, f"Zustellversuch {attempt}", device_id)
        ok = _send_recipient(g, rec, device_id, channel)
        _last_global_send_at = _dm_now()

        if not want_ack:
            if ok:
                _history_append(rec, RECIPIENT_DELIVERED, "Zugestellt")
                bbs_dm_record_ui_status(
                    to_n, "Zugestellt", device_id, stage=True, stage_tone="ok"
                )
                logger.info(
                    f"System: BBS Group-DM Delivery: id={g.get('id')} to={to_n} "
                    f"ack=False public={bool(g.get('public', True))}"
                )
                _refresh_parent_state(g)
                save_group_dms()
                return "delivered"
            _history_append(rec, DM_STATE_QUEUED, "Send fehlgeschlagen — warte")
            save_group_dms()
            return "send_failed"

        if ok:
            _history_append(rec, DM_STATE_AWAITING_USER_ACK, "Warte auf Nutzer-ACK")
            bbs_dm_record_ui_status(
                to_n,
                "Zugestellt - noch nicht bestätigt",
                device_id,
                stage=True,
                stage_tone="pending",
            )
            logger.info(
                f"System: BBS Group-DM Delivery (ACK pending): id={g.get('id')} "
                f"to={to_n} msg_id={rec.get('msg_id')} public={bool(g.get('public', True))}"
            )
            _refresh_parent_state(g)
            save_group_dms()
            return "awaiting_user_ack"

        _history_append(rec, DM_STATE_QUEUED, "Send fehlgeschlagen — warte")
        save_group_dms()
        return "send_failed"


def group_dm_maintenance_tick(device_id: int = 1) -> None:
    """Periodic: expire ACK recipients; send next queued recipient if gap elapsed."""
    global _last_global_send_at
    with _lock:
        if not group_dms:
            return
        _max_n, gap = _group_settings()
        now = _dm_now()
        # Expire ACK-required first
        ack_enabled, _, _, _, _ = _bbs_ack_settings()
        for g in group_dms:
            if g.get("state") == PARENT_CANCELLED:
                continue
            if not g.get("require_user_ack") or not ack_enabled:
                continue
            for rec in g.get("recipients") or []:
                st = str(rec.get("state") or "")
                if st in _TERMINAL:
                    continue
                if _is_expired(rec, now):
                    _history_append(rec, DM_STATE_EXPIRED, "Abgelaufen")
            _refresh_parent_state(g)
        save_group_dms()

        if (_last_global_send_at and (now - _last_global_send_at) < gap):
            return

        # Next eligible queued / retry recipient across open groups (FIFO by created_at).
        candidates: list[tuple[dict, dict]] = []
        for g in sorted(group_dms, key=lambda x: float(x.get("created_at") or 0)):
            if g.get("state") != PARENT_OPEN:
                continue
            for rec in g.get("recipients") or []:
                st = str(rec.get("state") or "")
                if st == DM_STATE_QUEUED:
                    if node_known_in_nodedb(int(rec.get("to") or 0)):
                        candidates.append((g, rec))
                        break
                elif (
                    st == DM_STATE_AWAITING_USER_ACK
                    and g.get("require_user_ack")
                    and _retry_due(rec, now)
                    and node_known_in_nodedb(int(rec.get("to") or 0))
                ):
                    candidates.append((g, rec))
                    break
        if not candidates:
            return
        g, rec = candidates[0]
        deliver_group_recipient(g, rec, device_id=device_id)


def group_dm_try_deliver_for_node(to_node: int, device_id: int = 1, channel: int = 0) -> Optional[str]:
    """When a node is heard: deliver its queued group-DM if send gap allows."""
    global _last_global_send_at
    try:
        target = int(to_node)
    except (TypeError, ValueError):
        return None
    with _lock:
        _max_n, gap = _group_settings()
        now = _dm_now()
        if _last_global_send_at and (now - _last_global_send_at) < gap:
            return None
        for g in group_dms:
            if g.get("state") != PARENT_OPEN:
                continue
            for rec in g.get("recipients") or []:
                if int(rec.get("to") or 0) != target:
                    continue
                st = str(rec.get("state") or "")
                if st == DM_STATE_QUEUED:
                    return deliver_group_recipient(g, rec, device_id, channel)
                if (
                    st == DM_STATE_AWAITING_USER_ACK
                    and g.get("require_user_ack")
                    and _retry_due(rec, now)
                ):
                    return deliver_group_recipient(g, rec, device_id, channel)
        return None


def group_dm_pending_acks_for(node_id: int) -> list[tuple[dict, dict]]:
    try:
        target = int(node_id)
    except (TypeError, ValueError):
        return []
    out: list[tuple[dict, dict]] = []
    for g in group_dms:
        if not g.get("require_user_ack"):
            continue
        if g.get("state") == PARENT_CANCELLED:
            continue
        for rec in g.get("recipients") or []:
            if int(rec.get("to") or 0) != target:
                continue
            if str(rec.get("state")) == DM_STATE_AWAITING_USER_ACK:
                out.append((g, rec))
    return out


def group_dm_handle_user_ack(
    from_node: int, msg_id: Optional[str] = None, device_id: int = 1
) -> Optional[str]:
    """Process recipient ack for a group-DM. None if not applicable."""
    with _lock:
        ack_enabled, _, _, _, _ = _bbs_ack_settings()
        if not ack_enabled:
            return None
        pending = group_dm_pending_acks_for(from_node)
        if not pending:
            return None
        mid = (msg_id or "").strip().lower()
        target: Optional[tuple[dict, dict]] = None
        if mid:
            for pair in pending:
                if str(pair[1].get("msg_id") or "").lower() == mid:
                    target = pair
                    break
            if target is None:
                return f"Keine wartende Lesebestätigung mit ID {mid}."
        else:
            if len(pending) != 1:
                ids = ", ".join(str(r.get("msg_id") or "?") for _, r in pending)
                return f"Mehrere wartende Mails — bitte ack <id> angeben ({ids})."
            target = pending[0]

        g, rec = target
        rec["user_acked"] = True
        _history_append(rec, DM_STATE_ACKED, "Bestätigt")
        mid_ok = str(rec.get("msg_id") or "?")
        bbs_dm_record_ui_status(
            from_node, "Bestätigt", device_id, stage=True, stage_tone="ok"
        )
        _refresh_parent_state(g)
        save_group_dms()
        logger.info(
            f"System: BBS Group-DM user-ACK from={from_node} msg_id={mid_ok} "
            f"group={g.get('id')}"
        )
        return f"Danke — Lesebestätigung für ID {mid_ok} gespeichert."


# --- Presets ---


def list_presets() -> list[dict[str, Any]]:
    return list(group_presets)


def get_preset(preset_id: str) -> Optional[dict[str, Any]]:
    pid = str(preset_id or "").strip()
    for p in group_presets:
        if str(p.get("id")) == pid:
            return p
    return None


def create_preset(name: str, nodes: list[int]) -> tuple[bool, str, Optional[dict]]:
    global group_presets
    name_s = str(name or "").strip()
    if not name_s:
        return False, "Name fehlt.", None
    max_n, _ = _group_settings()
    clean: list[int] = []
    for n in nodes or []:
        try:
            ni = int(n)
        except (TypeError, ValueError):
            continue
        if ni > 0 and ni not in clean:
            clean.append(ni)
    if not clean:
        return False, "Keine gültigen Nodes.", None
    if len(clean) > max_n:
        return False, f"Maximal {max_n} Nodes pro Gruppe.", None
    p = migrate_preset(
        {"id": uuid.uuid4().hex[:8], "name": name_s, "nodes": clean, "updated_at": _dm_now()}
    )
    with _lock:
        group_presets.append(p)
        save_group_presets()
    return True, "Gruppe gespeichert.", p


def rename_preset(preset_id: str, name: str) -> tuple[bool, str]:
    with _lock:
        p = get_preset(preset_id)
        if not p:
            return False, "Gruppe nicht gefunden."
        name_s = str(name or "").strip()
        if not name_s:
            return False, "Name fehlt."
        p["name"] = name_s
        p["updated_at"] = _dm_now()
        save_group_presets()
        return True, "Umbenannt."


def update_preset_nodes(preset_id: str, nodes: list[int]) -> tuple[bool, str]:
    with _lock:
        p = get_preset(preset_id)
        if not p:
            return False, "Gruppe nicht gefunden."
        max_n, _ = _group_settings()
        clean: list[int] = []
        for n in nodes or []:
            try:
                ni = int(n)
            except (TypeError, ValueError):
                continue
            if ni > 0 and ni not in clean:
                clean.append(ni)
        if len(clean) > max_n:
            return False, f"Maximal {max_n} Nodes pro Gruppe."
        p["nodes"] = clean
        p["updated_at"] = _dm_now()
        save_group_presets()
        return True, "Nodes aktualisiert."


def delete_preset(preset_id: str) -> tuple[bool, str]:
    global group_presets
    with _lock:
        pid = str(preset_id or "").strip()
        before = len(group_presets)
        group_presets = [p for p in group_presets if str(p.get("id")) != pid]
        if len(group_presets) == before:
            return False, "Gruppe nicht gefunden."
        save_group_presets()
        return True, "Gruppe gelöscht."


def recipient_status_label(state: str) -> str:
    st = str(state or "")
    return {
        DM_STATE_QUEUED: "wartend",
        DM_STATE_DELIVERING: "wird zugestellt",
        RECIPIENT_DELIVERED: "zugestellt",
        DM_STATE_AWAITING_USER_ACK: "warte auf ACK",
        DM_STATE_ACKED: "bestätigt",
        DM_STATE_EXPIRED: "abgelaufen",
        DM_STATE_FAILED: "fehlgeschlagen",
        RECIPIENT_CANCELLED: "abgebrochen",
    }.get(st, st or "—")


# Load on import (same pattern as bbstools.load_bbsdm).
load_group_dms()
load_group_presets()
