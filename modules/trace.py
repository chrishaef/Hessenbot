# !trace — Meshtastic traceroute to a node, result sent via DM.

from __future__ import annotations

import base64
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import google.protobuf.json_format
from google.protobuf.message import DecodeError
from meshtastic import mesh_pb2, portnums_pb2

from modules.log import logger
from modules.system import (
    api_throttle,
    decimal_to_hex,
    get_name_from_number,
    send_message,
    record_mesh_hops_from_trace,
)

trap_list_trace = ("trace",)

_UNK_SNR = -128
_TRACE_HOP_LIMIT = 7
# Firmware TraceRouteModule.h: cooldownMs = 30000 (silent local drop if faster).
# Bot: at most one traceroute send every 60s (airtime; ≥ firmware minimum).
# Wall-clock wait is 45s, so cooldown always outlasts an in-flight trace.
# The next queued job starts only after the previous one succeeded or timed out.
_TRACE_INTERFACE_COOLDOWN_S = 60.0
_TRACE_HARD_TIMEOUT_S = 45.0
_TRACE_RESULT_MIN_GAP_S = 5.0  # min seconds after job start before result DM (after ack)
# meshtastic waitForTraceRoute ≈ expireTimeout(20s) * waitFactor(≤hop_limit+).
# The 45s cap returns earlier; drain must still join that worker before the next send.
_TRACE_LIB_WAIT_MAX_S = float(20 * (_TRACE_HOP_LIMIT + 1))
_TRACE_STUCK_AFTER_S = _TRACE_LIB_WAIT_MAX_S + 30.0  # watchdog slack past a hung library wait
_TRACE_WATCHDOG_INTERVAL_S = 15.0
# Join after hard-timeout unblock. Must cover the library wait so two traces never overlap.
_TRACE_RADIO_DRAIN_S = _TRACE_LIB_WAIT_MAX_S

# Höchstens so viele wartende Trace-Aufträge aus dem Mesh (je Anfragendem ohnehin nur einer)
TRACE_QUEUE_MAX_WAITING = 10
_DM_TRACE_QUEUE_FULL = "⏳ Trace-Warteschlange ist voll — bitte später erneut versuchen."
_DM_TRACE_STILL_RUNNING = (
    "⏳ Dein Trace läuft noch — bitte auf die Antwort warten."
)
_DM_TRACE_ALREADY_QUEUED = (
    "⏳ Dein Trace steht bereits in der Warteschlange — "
    "bitte auf die Antwort warten."
)

# ROUTING_APP NAK reasons we map to short DE hints (unknown → raw reason).
_ROUTING_ERROR_HINTS: Dict[str, str] = {
    "NO_ROUTE": "keine Route",
    "TIMEOUT": "Zeitüberschreitung",
    "MAX_RETRANSMIT": "MAX_RETRANSMIT",
    "NO_RESPONSE": "keine Antwort",
    "NO_CHANNEL": "Kanal unbekannt/ohne Key",
    "NO_INTERFACE": "kein Interface",
    "GOT_NAK": "NAK",
    "TOO_LARGE": "Paket zu groß",
    "DUTY_CYCLE_LIMIT": "Duty-Cycle",
    "RATE_LIMIT_EXCEEDED": "Rate-Limit",
    "PKI_FAILED": "PKI fehlgeschlagen",
    "PKI_UNKNOWN_PUBKEY": "unbekannter Public Key",
    "NOT_AUTHORIZED": "nicht autorisiert",
}


@dataclass(frozen=True)
class _TraceJob:
    dest_id: int
    requester_id: int
    node_int: int
    channel: int
    enqueued_mono: float = 0.0
    db_job_id: Optional[int] = None
    source: str = "mesh"  # mesh | acp
    notify_dm: bool = True


# ACP requester ids live in a high private range so they never collide with mesh nodes.
_ACP_REQUESTER_BASE = 0x7F000000

_STATE_LOCK = threading.Lock()
_TRACE_QUEUE: queue.Queue[_TraceJob] = queue.Queue()
_PENDING_REQUESTERS: set[int] = set()
_QUEUED_JOBS: List[_TraceJob] = []  # FIFO snapshot for ACP live list
_QUEUE_DEPTH = 0  # reliable depth (Queue.empty() is approximate)
_TRACE_RUNNING = False
# Dequeued job owns the radio path (cooldown gap or run) but has not timed the wait yet.
_TRACE_BUSY_HOLD = False
_JOB_STARTED_MONO: Optional[float] = None
_CURRENT_JOB: Optional[_TraceJob] = None
_JOB_EPOCH = 0  # bumped on watchdog recovery to drop late DMs from aborted runs
_DISPATCHER_STARTED = False
_DISPATCHER_THREAD: Optional[threading.Thread] = None
_DISPATCHER_GEN = 0  # bumped to retire orphaned dispatcher threads
_WATCHDOG_STARTED = False
_INTERFACE_LAST_TRACE_START: Dict[int, float] = {}
# Mutual exclusion for radio traceroute I/O (queue is serial; this guards hard-timeout workers).
_RADIO_LOCK = threading.Lock()

# Counters / last outcomes (ACP + !trace status).
_STATS: Dict[str, Any] = {
    "queued_total": 0,
    "completed_ok": 0,
    "completed_fail": 0,
    "timeouts": 0,
    "watchdog_recoveries": 0,
    "last_success_mono": None,
    "last_fail_mono": None,
    "last_success_dest": None,
    "last_fail_dest": None,
    "last_fail_reason": None,
}


def acp_requester_id_for_user(*, db_id: Optional[int], username: str) -> int:
    """Stable synthetic requester id per ACP user (per-user queue slot)."""
    if db_id is not None:
        try:
            return _ACP_REQUESTER_BASE + (int(db_id) & 0x00FFFFFF)
        except (TypeError, ValueError):
            pass
    h = 0
    for ch in (username or "admin").encode("utf-8"):
        h = (h * 33 + ch) & 0x00FFFFFF
    return _ACP_REQUESTER_BASE + h


def _fail_reason_code(
    result: str, *, timed_out: bool = False, aborted: bool = False
) -> Optional[str]:
    """Whitelist short fail reason for DB/ACP (no secrets)."""
    if aborted:
        return "aborted"
    if timed_out:
        return "timeout"
    text = result or ""
    if "Zeitüberschreitung" in text:
        return "timeout"
    if "Routing-Fehler" in text:
        return "routing"
    if "nicht erreicht" in text:
        return "unreachable"
    if "unlesbar" in text:
        return "decode"
    if "leere Antwort" in text or "keine Antwort" in text:
        return "empty"
    if "nicht verbunden" in text:
        return "no_interface"
    if "fehlgeschlagen" in text:
        return "error"
    if _result_is_failure(text):
        return "fail"
    return None


def _mesh_store_for_jobs():
    """Return started mesh store when enabled, else None."""
    try:
        import modules.settings as st
        from modules.mesh_store import config_from_module_settings, get_or_create_store

        store = get_or_create_store(config_from_module_settings(st))
        if not store.cfg.enabled:
            return None
        if not store.is_started:
            store.start()
        return store if store.is_started else None
    except Exception:
        return None


def _persist_job_create(job: _TraceJob) -> Optional[int]:
    store = _mesh_store_for_jobs()
    if store is None:
        return None
    try:
        from modules.mesh_store import TracerouteJobRecord

        return store.create_traceroute_job(
            TracerouteJobRecord(
                ts_enqueued=time.time(),
                status="queued",
                dest_id=job.dest_id,
                requester_id=job.requester_id,
                node_int=job.node_int,
                channel=job.channel,
                source=job.source or "mesh",
            )
        )
    except Exception as e:
        logger.debug(f"Trace: job persist create failed: {e}")
        return None


def _persist_job_update(
    job_id: Optional[int],
    *,
    status: Optional[str] = None,
    ts_started: Optional[float] = None,
    ts_finished: Optional[float] = None,
    fail_reason: Optional[str] = None,
    result_text: Optional[str] = None,
    path_id: Optional[int] = None,
) -> None:
    if job_id is None:
        return
    store = _mesh_store_for_jobs()
    if store is None:
        return
    try:
        from modules.mesh_store import TracerouteJobUpdate

        store.enqueue_traceroute_job_update(
            TracerouteJobUpdate(
                job_id=int(job_id),
                status=status,
                ts_started=ts_started,
                ts_finished=ts_finished,
                fail_reason=fail_reason,
                result_text=result_text,
                path_id=path_id,
            )
        )
    except Exception as e:
        logger.debug(f"Trace: job persist update failed id={job_id}: {e}")


def _path_route_score(route_json: Any, route_back_json: Any) -> int:
    """Intermediate hop count used to prefer reply rows over empty TX requests."""
    from modules.lagebild_lines import parse_id_list

    return len(parse_id_list(route_json)) + len(parse_id_list(route_back_json))


def _lookup_recent_path_id(
    dest_id: int,
    local_id: Optional[int],
    *,
    around_ts: Optional[float] = None,
    window_s: float = 600.0,
) -> Optional[int]:
    """Best-effort link to traceroute_paths after a successful run.

    Prefer the hop-rich reply (``from=dest``, ``to=local``) over the bot's TX
    request (``from=local``, ``to=dest``), which usually has empty route/SNR and
    made ACP history show ``—0 Hops`` / ``? dB`` without LoRa/MQTT logos.
    """
    store = _mesh_store_for_jobs()
    if store is None:
        return None
    try:
        conn = store.connect_readonly()
    except Exception:
        return None
    try:
        center = float(around_ts) if around_ts is not None else time.time()
        lo = center - float(window_s)
        hi = center + float(window_s)
        dest = int(dest_id)
        # Nur Beobachtungen des eigenen Funk-Nodes: Zwischenstände vom MQTT-Mithörer
        # (source='mqtt', ab Schema v8) sind Teilstrecken und gehören nicht in die Job-Historie.
        has_source = any(
            str(r[1]) == "source"
            for r in conn.execute("PRAGMA table_info(traceroute_paths)").fetchall()
        )
        source_clause = "AND source = 'radio'" if has_source else ""
        rows = conn.execute(
            f"""
            SELECT id, from_id, to_id, route_json, route_back_json, ts
            FROM traceroute_paths
            WHERE ts >= ? AND ts <= ? AND (from_id = ? OR to_id = ?) {source_clause}
            ORDER BY ts DESC
            LIMIT 40
            """,
            (lo, hi, dest, dest),
        ).fetchall()
        best_id: Optional[int] = None
        best_key: Optional[Tuple[int, int, float]] = None
        local = int(local_id) if local_id is not None else None
        for r in rows:
            fid = int(r["from_id"])
            tid = int(r["to_id"])
            score = _path_route_score(r["route_json"], r["route_back_json"])
            is_reply = 1 if (fid == dest and local is not None and tid == local) else 0
            # Prefer richer routes, then reply-to-local, then newer ts.
            key = (score, is_reply, float(r["ts"]))
            if best_key is None or key > best_key:
                best_key = key
                best_id = int(r["id"])
        return best_id
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _hop_count_from_result_text(text: Optional[str]) -> Optional[int]:
    """Parse hop count from DM/result text when path JSON is missing or empty."""
    import re

    if not text:
        return None
    m = re.search(r"(\d+)\s+Hops?\b", text, flags=re.IGNORECASE)
    if m:
        try:
            return int(m.group(1))
        except (TypeError, ValueError):
            return None
    if "Direktverbindung" in text:
        return 0
    return None


def is_acp_requester_id(requester_id: Optional[int]) -> bool:
    try:
        return int(requester_id) >= _ACP_REQUESTER_BASE
    except (TypeError, ValueError):
        return False


def acp_db_id_from_requester(requester_id: int) -> Optional[int]:
    """Inverse of ``acp_requester_id_for_user`` when keyed by DB id."""
    try:
        rid = int(requester_id)
    except (TypeError, ValueError):
        return None
    if rid < _ACP_REQUESTER_BASE:
        return None
    return rid - _ACP_REQUESTER_BASE


def requester_label_for_job(
    *,
    requester_id: Optional[int],
    source: Optional[str],
    node_int: int = 1,
    acp_username: Optional[str] = None,
) -> str:
    """Human label for history: mesh node or ACP user (not bare ``mesh``/``acp``).

    Trust ``source`` first — real mesh node ids can fall in the ACP synthetic
    range (``>= 0x7F000000``), so id-range alone is not decisive.
    """
    src = (source or "").lower()
    rid = None
    try:
        rid = int(requester_id) if requester_id is not None else None
    except (TypeError, ValueError):
        rid = None
    if src == "acp" or (not src and rid is not None and is_acp_requester_id(rid)):
        if acp_username:
            return f"ACP · {acp_username}"
        return "ACP"
    if rid is None:
        return src or "—"
    short = get_name_from_number(rid, "short", node_int) or "?"
    return f"{short} {decimal_to_hex(rid)}"


def _node_label(node_num, node_int: int) -> str:
    try:
        n = int(node_num)
    except (TypeError, ValueError):
        return str(node_num)
    short = get_name_from_number(n, "short", node_int) or "?"
    return f"{short} {decimal_to_hex(n)}"


def _snr_db(raw) -> str:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return "?"
    if val == _UNK_SNR:
        return "?"
    return f"{val / 4:.0f}"


def _local_node_num(node_int: int) -> int | None:
    import modules.system as sys

    n = sys.__dict__.get(f"myNodeNum{node_int}")
    if n is None:
        return None
    try:
        return int(n)
    except (TypeError, ValueError):
        return None


def _coerce_payload_bytes(value: Any) -> Optional[bytes]:
    """Normalize decoded.payload to bytes (library may leave base64 str)."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return b""
        try:
            return base64.b64decode(s, validate=True)
        except Exception:
            return None
    return None


def _routing_error_reason(decoded: Dict[str, Any]) -> Optional[str]:
    """Return non-NONE ROUTING errorReason, or None if not a routing NAK."""
    routing = decoded.get("routing")
    if not isinstance(routing, dict):
        return None
    reason = routing.get("errorReason") or routing.get("error_reason")
    if reason is None or str(reason) in ("", "NONE", "0"):
        return None
    return str(reason)


def _is_routing_app(decoded: Dict[str, Any]) -> bool:
    return str(decoded.get("portnum") or "") == "ROUTING_APP"


def _format_routing_failure(dest_label: str, reason: str) -> str:
    hint = _ROUTING_ERROR_HINTS.get(reason, reason)
    return f"Trace zu {dest_label}: Routing-Fehler ({hint})."


def _route_discovery_dict(
    packet: dict,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Extract RouteDiscovery as a MessageToDict-style dict.

    Prefers the library-decoded ``decoded.traceroute`` map (avoids re-parse).
    Falls back to ParseFromString on payload bytes.

    Returns (as_dict, error_code). error_code is set on failure:
    empty | decode | missing
    """
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}
    pre = decoded.get("traceroute")
    if isinstance(pre, dict):
        # Drop non-JSON ``raw`` protobuf object from meshtastic handler.
        return {k: v for k, v in pre.items() if k != "raw"}, None

    payload = _coerce_payload_bytes(decoded.get("payload"))
    if payload is None:
        return None, "missing"
    if not payload:
        return None, "empty"

    route_discovery = mesh_pb2.RouteDiscovery()
    try:
        route_discovery.ParseFromString(payload)
    except DecodeError:
        return None, "decode"

    as_dict = google.protobuf.json_format.MessageToDict(route_discovery)
    return as_dict, None


def _trace_reached_dest(
    packet: dict,
    dest_id: int,
    route: list,
    route_back: list,
    node_int: int,
) -> bool:
    """True if the traceroute response indicates the destination was reached."""
    pkt_from = packet.get("from")
    if pkt_from is not None and int(pkt_from) == int(dest_id):
        return True
    dest_s = int(dest_id)
    for hop in route + route_back:
        try:
            if int(hop) == dest_s:
                return True
        except (TypeError, ValueError):
            continue
    my_num = _local_node_num(node_int)
    if my_num is not None and dest_s == my_num and not route and not route_back:
        return True
    return False


def format_traceroute_packet(packet: dict, node_int: int, dest_id: int) -> str:
    """Format a TRACEROUTE_APP (or ROUTING_APP NAK) response packet for mesh DM."""
    if not packet:
        return "Trace: keine Antwort vom Netz."

    dest_label = _node_label(dest_id, node_int)
    decoded = packet.get("decoded") if isinstance(packet.get("decoded"), dict) else {}

    # wantResponse NAKs/ACKs arrive as ROUTING_APP; never parse those as RouteDiscovery
    # (nested route_request wire bytes → DecodeError on RouteDiscovery).
    if _is_routing_app(decoded):
        routing_reason = _routing_error_reason(decoded)
        if routing_reason is not None:
            logger.info(
                f"Trace: routing error dest={dest_label} reason={routing_reason} "
                f"from={packet.get('from')} to={packet.get('to')}"
            )
            return _format_routing_failure(dest_label, routing_reason)
        return (
            f"Trace zu {dest_label}: Ziel nicht erreicht "
            "(Routing-ACK ohne Route — ggf. zu weit, offline oder MAX_RETRANSMIT)."
        )

    as_dict, err = _route_discovery_dict(packet)
    if err == "empty":
        return "Trace: leere Antwort."
    if err == "missing":
        return "Trace: leere Antwort."
    if err == "decode" or as_dict is None:
        logger.info(
            f"Trace: RouteDiscovery decode failed dest={dest_label} "
            f"portnum={decoded.get('portnum')} "
            f"payload_type={type(decoded.get('payload')).__name__}"
        )
        return (
            f"Trace zu {dest_label}: Antwort unlesbar "
            "(Protokoll/Firmware — bitte meshtastic-Lib und Node-FW prüfen)."
        )

    pkt_to = packet.get("to")
    pkt_from = packet.get("from")
    my_num = _local_node_num(node_int)

    route = as_dict.get("route") or []
    snr_towards = as_dict.get("snrTowards") or as_dict.get("snr_towards") or []
    len_towards = len(route)
    snr_t_valid = len(snr_towards) == len_towards + 1

    route_back = as_dict.get("routeBack") or as_dict.get("route_back") or []
    snr_back = as_dict.get("snrBack") or as_dict.get("snr_back") or []
    len_back = len(route_back)

    if not _trace_reached_dest(packet, dest_id, route, route_back, node_int):
        logger.info(
            f"Trace: invalid response dest={dest_label} from={pkt_from} to={pkt_to} "
            f"route_len={len_towards} route_back_len={len_back} my={my_num}"
        )
        return (
            f"Trace zu {dest_label}: Ziel nicht erreicht "
            "(keine gültige Route — ggf. zu weit, offline oder MAX_RETRANSMIT)."
        )

    lines = [f"🔍 Trace → {dest_label}"]

    towards = _node_label(pkt_to if pkt_to is not None else dest_id, node_int)
    if route:
        for idx, node_num in enumerate(route):
            snr = _snr_db(snr_towards[idx]) if snr_t_valid else "?"
            towards += f" → {_node_label(node_num, node_int)} ({snr} dB)"
    if pkt_from is not None:
        snr = _snr_db(snr_towards[-1]) if snr_t_valid and snr_towards else "?"
        if snr_t_valid or not route:
            towards += f" → {_node_label(pkt_from, node_int)} ({snr} dB)"
    lines.append(f"Hin:  {towards}")

    back_valid = "hopStart" in packet and len(snr_back) == len_back + 1

    if back_valid and pkt_from is not None:
        back = _node_label(pkt_from, node_int)
        if route_back:
            for idx, node_num in enumerate(route_back):
                back += f" → {_node_label(node_num, node_int)} ({_snr_db(snr_back[idx])} dB)"
        back += f" → {_node_label(pkt_to if pkt_to is not None else dest_id, node_int)} ({_snr_db(snr_back[-1])} dB)"
        lines.append(f"Zurück: {back}")

    hop_count = max(len_towards, len_back)
    if hop_count:
        lines.append(f"{hop_count} Hop{'s' if hop_count != 1 else ''}")
        record_mesh_hops_from_trace(dest_id, hop_count)
    else:
        lines.append("Direktverbindung (0 Hops)")

    return "\n".join(lines)


def _try_unblock_wait_for_traceroute(node_int: int) -> None:
    """Best-effort: unblock a stuck meshtastic waitForTraceRoute via acknowledgment flag."""
    import modules.system as sys

    interface = sys.__dict__.get(f"interface{node_int}")
    if interface is None:
        return
    try:
        ack = getattr(interface, "_acknowledgment", None)
        if ack is not None:
            ack.receivedTraceRoute = True
    except Exception:
        pass


def run_traceroute(dest_id: int, node_int: int, channel: int, hop_limit: int = _TRACE_HOP_LIMIT) -> str:
    """Blocking traceroute on the radio interface (one at a time; call via the queue worker)."""
    import modules.system as sys

    # Never allow overlapping radio traceroute I/O (firmware + airtime).
    if not _RADIO_LOCK.acquire(blocking=False):
        logger.error(
            f"Trace: concurrent run_traceroute blocked dest={dest_id} node_int={node_int}"
        )
        return "Trace: Interner Fehler (gleichzeitiger Trace blockiert)."

    try:
        interface = sys.__dict__.get(f"interface{node_int}")
        if interface is None:
            return f"Trace: Interface {node_int} nicht verbunden."

        dest = decimal_to_hex(dest_id)
        captured: Dict[str, Any] = {}

        def on_response(p: dict):
            captured["packet"] = p
            try:
                interface._acknowledgment.receivedTraceRoute = True
            except Exception:
                pass
            try:
                from modules.mesh_store.ingest import try_ingest_after_dedup

                try_ingest_after_dedup(p)
            except Exception:
                pass

        route_msg = mesh_pb2.RouteDiscovery()
        node_count = len(interface.nodes) if interface.nodes else 0
        wait_factor = max(1, min(max(node_count - 1, 0), hop_limit))

        # Cooldown clock: mark at send time (firmware lastTraceRouteTime semantics).
        _mark_interface_trace_started(node_int)

        sent = interface.sendData(
            route_msg,
            destinationId=dest,
            portNum=portnums_pb2.PortNum.TRACEROUTE_APP,
            wantResponse=True,
            onResponse=on_response,
            channelIndex=channel,
            hopLimit=hop_limit,
        )
        try:
            from modules.link_status import record_outbound

            record_outbound(node_int)
        except Exception:
            pass
        try:
            from_id = sys.__dict__.get(f"myNodeNum{node_int}")
            dest_int = int(dest_id)
            from modules.mesh_store.ingest import ingest_own_tx
            from modules.system import _extract_mesh_packet_id

            if from_id:
                ingest_own_tx(
                    from_id=int(from_id),
                    to_id=dest_int,
                    port="TRACEROUTE",
                    packet_id=_extract_mesh_packet_id(sent),
                    node_int=node_int,
                    want_response=1,
                )
        except Exception:
            pass
        interface.waitForTraceRoute(wait_factor)

        return format_traceroute_packet(captured.get("packet"), node_int, dest_id)
    finally:
        _RADIO_LOCK.release()


def _exception_to_trace_result(dest_label: str, exc: BaseException) -> str:
    err = str(exc).strip()
    if "Timed out" in err or "timeout" in err.lower() or "Zeitüberschreitung" in err:
        return f"Trace zu {dest_label}: Zeitüberschreitung (keine Antwort)."
    if "RouteDiscovery" in err or "Wire format was corrupt" in err:
        return (
            f"Trace zu {dest_label}: Antwort unlesbar "
            "(Protokoll/Firmware — bitte meshtastic-Lib und Node-FW prüfen)."
        )
    if not err:
        return f"Trace zu {dest_label}: fehlgeschlagen."
    return f"Trace fehlgeschlagen: {err[:120]}"


def _result_is_failure(result: str) -> bool:
    """Heuristic: user-visible failure strings (not a successful route dump)."""
    if not result:
        return True
    markers = (
        "Zeitüberschreitung",
        "Routing-Fehler",
        "nicht erreicht",
        "unlesbar",
        "fehlgeschlagen",
        "leere Antwort",
        "keine Antwort",
        "nicht verbunden",
    )
    return any(m in result for m in markers)


def _record_job_outcome(
    job: _TraceJob,
    result: str,
    *,
    timed_out: bool = False,
    aborted: bool = False,
) -> None:
    now = time.monotonic()
    dest_label = _node_label(job.dest_id, job.node_int)
    failed = aborted or timed_out or _result_is_failure(result)
    with _STATE_LOCK:
        if failed:
            _STATS["completed_fail"] = int(_STATS.get("completed_fail") or 0) + 1
            if timed_out or aborted:
                _STATS["timeouts"] = int(_STATS.get("timeouts") or 0) + 1
            _STATS["last_fail_mono"] = now
            _STATS["last_fail_dest"] = dest_label
            _STATS["last_fail_reason"] = (result or "")[:160]
        else:
            _STATS["completed_ok"] = int(_STATS.get("completed_ok") or 0) + 1
            _STATS["last_success_mono"] = now
            _STATS["last_success_dest"] = dest_label
    status = "aborted" if aborted else ("fail" if failed else "ok")
    reason = _fail_reason_code(result, timed_out=timed_out, aborted=aborted)
    path_id = None
    if not failed:
        path_id = _lookup_recent_path_id(
            job.dest_id, _local_node_num(job.node_int)
        )
    _persist_job_update(
        job.db_job_id,
        status=status,
        ts_finished=time.time(),
        fail_reason=reason,
        result_text=(result or "")[:4000],
        path_id=path_id,
    )
    level = logger.info if failed else logger.debug
    level(
        f"Trace: done ok={not failed} timeout={timed_out} aborted={aborted} "
        f"dest={dest_label} requester={job.requester_id} "
        f"queued_total={_STATS.get('queued_total')} "
        f"ok={_STATS.get('completed_ok')} fail={_STATS.get('completed_fail')}"
    )


def _wait_interface_cooldown(node_int: int) -> None:
    """Block until ≥60s since last traceroute send on this interface (bot hard limit)."""
    while True:
        with _STATE_LOCK:
            last = _INTERFACE_LAST_TRACE_START.get(node_int, 0.0)
            remaining = _TRACE_INTERFACE_COOLDOWN_S - (time.monotonic() - last)
        if remaining <= 0:
            return
        time.sleep(min(remaining, 1.0))


def _mark_interface_trace_started(node_int: int) -> None:
    """Record traceroute send time for the inter-send cooldown."""
    with _STATE_LOCK:
        _INTERFACE_LAST_TRACE_START[node_int] = time.monotonic()


def _send_trace_result_dm(job: _TraceJob, result: str) -> None:
    """Send trace result via DM; split Hin/Zurück to avoid RATE_LIMIT on back-to-back DMs."""
    if not job.notify_dm:
        return
    import modules.settings as st

    split_delay = max(float(getattr(st, "splitDelay", 0) or 0), 2.0)
    back_idx = result.find("\nZurück:")
    if back_idx > 0:
        part1 = result[:back_idx].strip()
        part2 = result[back_idx + 1 :].strip()
        send_message(part1, job.channel, job.requester_id, job.node_int)
        time.sleep(split_delay)
        send_message(part2, job.channel, job.requester_id, job.node_int)
    else:
        send_message(result, job.channel, job.requester_id, job.node_int)


def _run_traceroute_with_hard_timeout(
    job: _TraceJob, dest_label: str
) -> Tuple[str, bool, Optional[threading.Thread]]:
    """
    Run run_traceroute with a hard wall-clock timeout.

    Returns (result_text, timed_out, lingering_worker).
    On timeout always returns a DE error string; caller must drain lingering_worker
    before the next traceroute so radio I/O never overlaps.
    """
    box: Dict[str, Any] = {}

    def worker() -> None:
        try:
            box["result"] = run_traceroute(job.dest_id, job.node_int, job.channel)
        except DecodeError as e:
            logger.debug(
                f"Trace: DecodeError dest={job.dest_id} requester={job.requester_id}: {e}"
            )
            box["result"] = (
                f"Trace zu {dest_label}: Antwort unlesbar "
                "(Protokoll/Firmware — bitte meshtastic-Lib und Node-FW prüfen)."
            )
        except Exception as e:
            logger.debug(
                f"Trace: failed dest={job.dest_id} requester={job.requester_id}: {e}"
            )
            box["result"] = _exception_to_trace_result(dest_label, e)

    t = threading.Thread(
        target=worker,
        daemon=True,
        name=f"trace-run-{job.dest_id:x}",
    )
    t.start()
    t.join(timeout=_TRACE_HARD_TIMEOUT_S)
    if t.is_alive():
        logger.warning(
            f"Trace: hard timeout after {_TRACE_HARD_TIMEOUT_S:.0f}s "
            f"dest={dest_label} requester={job.requester_id}"
        )
        _try_unblock_wait_for_traceroute(job.node_int)
        return (
            f"Trace zu {dest_label}: Zeitüberschreitung (keine Antwort).",
            True,
            t,
        )
    result = box.get("result")
    if not isinstance(result, str) or not result.strip():
        return (
            f"Trace zu {dest_label}: Zeitüberschreitung (keine Antwort).",
            True,
            None,
        )
    return result, False, None


def _drain_radio_worker(worker: Optional[threading.Thread], dest_label: str) -> None:
    """Join a timed-out radio worker before any later traceroute may send."""
    if worker is None:
        return
    # Library waitForTraceRoute can outlive the 45s cap. Do not return — and
    # therefore do not start the next queued send — while this wait is in flight.
    deadline = time.monotonic() + _TRACE_RADIO_DRAIN_S
    while worker.is_alive() and time.monotonic() < deadline:
        worker.join(timeout=min(0.05, _TRACE_RADIO_DRAIN_S))
    if worker.is_alive():
        logger.error(
            f"Trace: radio worker still alive after drain dest={dest_label}"
        )
        worker.join()


def _run_trace_job(job: _TraceJob, epoch: int) -> None:
    import modules.settings as st

    job_started = time.monotonic()
    dest_label = _node_label(job.dest_id, job.node_int)
    result, timed_out, lingering = _run_traceroute_with_hard_timeout(job, dest_label)
    try:
        with _STATE_LOCK:
            aborted = epoch != _JOB_EPOCH
        if aborted:
            logger.info(
                f"Trace: drop late result (epoch advanced) dest={dest_label} "
                f"requester={job.requester_id}"
            )
            return
        _record_job_outcome(job, result, timed_out=timed_out)
        min_gap = max(
            _TRACE_RESULT_MIN_GAP_S,
            float(getattr(st, "responseDelay", 0.7) or 0) + 3.0,
        )
        elapsed = time.monotonic() - job_started
        if elapsed < min_gap:
            time.sleep(min_gap - elapsed)
        with _STATE_LOCK:
            aborted = epoch != _JOB_EPOCH
        if aborted:
            return
        try:
            _send_trace_result_dm(job, result)
        except Exception as e:
            logger.error(f"Trace: DM send failed requester={job.requester_id}: {e}")
    finally:
        # After DM: hold the queue until radio I/O from a timed-out worker is gone.
        _drain_radio_worker(lingering, dest_label)


def _dispatcher_alive_unlocked() -> bool:
    t = _DISPATCHER_THREAD
    return bool(_DISPATCHER_STARTED and t is not None and t.is_alive())


def _drain_queue_unlocked() -> List[_TraceJob]:
    """Remove all queued jobs (caller holds _STATE_LOCK). Depth reset by caller."""
    global _QUEUE_DEPTH
    drained: List[_TraceJob] = []
    while True:
        try:
            drained.append(_TRACE_QUEUE.get_nowait())
        except queue.Empty:
            break
        try:
            _TRACE_QUEUE.task_done()
        except ValueError:
            pass
    _QUEUE_DEPTH = 0
    _QUEUED_JOBS.clear()
    return drained


def _notify_jobs_aborted(jobs: List[_TraceJob], reason: str) -> None:
    for job in jobs:
        dest_label = _node_label(job.dest_id, job.node_int)
        msg = f"Trace zu {dest_label}: {reason}"
        try:
            _send_trace_result_dm(job, msg)
        except Exception as e:
            logger.error(f"Trace: abort DM failed requester={job.requester_id}: {e}")
        _record_job_outcome(job, msg, timed_out=True, aborted=True)


def _schedule_abort_dms(jobs: List[_TraceJob], reason: str) -> None:
    """Send abort DMs off the mesh command path (M3) — never block handle_trace."""
    if not jobs:
        return

    def _runner() -> None:
        try:
            _notify_jobs_aborted(jobs, reason)
        except Exception as e:
            logger.error(f"Trace: abort DM thread failed: {e}")

    threading.Thread(
        target=_runner,
        daemon=True,
        name="trace-abort-dm",
    ).start()


def _retire_dispatcher_unlocked() -> None:
    """Mark dispatcher bookkeeping dead and bump gen so orphans exit (caller holds lock)."""
    global _DISPATCHER_STARTED, _DISPATCHER_THREAD, _DISPATCHER_GEN
    _DISPATCHER_GEN += 1
    _DISPATCHER_STARTED = False
    _DISPATCHER_THREAD = None


def _recover_stuck_queue(*, force: bool = False) -> bool:
    """
    Clear stuck running/queue state and restart dispatcher if needed.

    Returns True if recovery actions were taken.
    """
    global _TRACE_RUNNING, _TRACE_BUSY_HOLD, _JOB_STARTED_MONO, _CURRENT_JOB, _JOB_EPOCH
    global _DISPATCHER_STARTED, _DISPATCHER_THREAD, _QUEUE_DEPTH

    now = time.monotonic()
    with _STATE_LOCK:
        running = _TRACE_RUNNING
        started = _JOB_STARTED_MONO
        depth = _QUEUE_DEPTH
        dispatcher_ok = _dispatcher_alive_unlocked()
        current = _CURRENT_JOB
        stuck_running = (
            running
            and started is not None
            and (now - started) >= _TRACE_STUCK_AFTER_S
        )
        stuck_orphan = running and started is None and force
        dead_dispatcher = (running or depth > 0 or bool(_PENDING_REQUESTERS)) and not dispatcher_ok
        if not (force or stuck_running or stuck_orphan or dead_dispatcher):
            return False

        logger.warning(
            f"Trace: watchdog recovery force={force} stuck_running={stuck_running} "
            f"dead_dispatcher={dead_dispatcher} running={running} depth={depth} "
            f"pending={len(_PENDING_REQUESTERS)} age="
            f"{(now - started) if started is not None else None}"
        )
        _STATS["watchdog_recoveries"] = int(_STATS.get("watchdog_recoveries") or 0) + 1
        _JOB_EPOCH += 1

        aborted: List[_TraceJob] = []
        if current is not None:
            aborted.append(current)
            if current.node_int:
                # Best-effort unblock a hung waitForTraceRoute on the radio thread.
                node_int_unblock = current.node_int
            else:
                node_int_unblock = None
        else:
            node_int_unblock = None
        aborted.extend(_drain_queue_unlocked())

        pending_snapshot = {
            rid: (current.node_int if current and current.requester_id == rid else 1)
            for rid in _PENDING_REQUESTERS
        }
        # Prefer node_int/channel from known jobs when synthesizing notify jobs.
        job_by_requester = {j.requester_id: j for j in aborted}
        _PENDING_REQUESTERS.clear()
        _TRACE_RUNNING = False
        _TRACE_BUSY_HOLD = False
        _JOB_STARTED_MONO = None
        _CURRENT_JOB = None
        _QUEUE_DEPTH = 0
        # Retire bookkeeping / orphan threads when dispatcher looked dead or force-reset.
        if not dispatcher_ok or force:
            _retire_dispatcher_unlocked()

    if node_int_unblock is not None:
        _try_unblock_wait_for_traceroute(node_int_unblock)

    reason = "Zeitüberschreitung (Queue zurückgesetzt — bitte erneut !trace)."
    seen: set[int] = set()
    unique_jobs: List[_TraceJob] = []
    for job in aborted:
        if job.requester_id in seen:
            continue
        seen.add(job.requester_id)
        unique_jobs.append(job)
    for rid, fallback_node in pending_snapshot.items():
        if rid in seen:
            continue
        known = job_by_requester.get(rid)
        if known is not None:
            unique_jobs.append(known)
        else:
            unique_jobs.append(
                _TraceJob(
                    dest_id=rid,
                    requester_id=rid,
                    node_int=fallback_node,
                    channel=0,
                )
            )
        seen.add(rid)
    # Off-thread so command-path recover never blocks on send_message (M3).
    _schedule_abort_dms(unique_jobs, reason)

    _ensure_trace_dispatcher()
    return True


def _trace_dispatcher_loop(my_gen: int) -> None:
    """Single consumer for `_TRACE_QUEUE`. Exits when superseded by a newer gen."""
    global _TRACE_RUNNING, _TRACE_BUSY_HOLD, _JOB_STARTED_MONO, _CURRENT_JOB, _QUEUE_DEPTH
    while True:
        try:
            job = _TRACE_QUEUE.get(timeout=1.0)
        except queue.Empty:
            with _STATE_LOCK:
                if my_gen != _DISPATCHER_GEN:
                    logger.debug(f"Trace: dispatcher gen={my_gen} retiring (idle)")
                    return
            continue

        took_ownership = False
        requeue = False
        drop_aborted = False
        try:
            with _STATE_LOCK:
                if my_gen != _DISPATCHER_GEN:
                    # Superseded: put job back for the active dispatcher; keep depth.
                    # put under lock with depth (M1) — depth unchanged here.
                    _TRACE_QUEUE.put(job)
                    requeue = True
                else:
                    _QUEUE_DEPTH = max(0, _QUEUE_DEPTH - 1)
                    if _QUEUED_JOBS and _QUEUED_JOBS[0] is job:
                        _QUEUED_JOBS.pop(0)
                    elif job in _QUEUED_JOBS:
                        _QUEUED_JOBS.remove(job)
                    epoch = _JOB_EPOCH
                    # Hold the slot through the pre-send cooldown so a second
                    # request cannot look idle and start another radio wait.
                    _TRACE_BUSY_HOLD = True
                    _CURRENT_JOB = job
                    took_ownership = True
            if requeue:
                return

            _wait_interface_cooldown(job.node_int)
            with _STATE_LOCK:
                if my_gen != _DISPATCHER_GEN:
                    # Depth was decremented; restore + put atomically (M1).
                    _QUEUE_DEPTH += 1
                    _QUEUED_JOBS.insert(0, job)
                    if _CURRENT_JOB is job:
                        _CURRENT_JOB = None
                    _TRACE_BUSY_HOLD = False
                    _TRACE_QUEUE.put(job)
                    requeue = True
                elif epoch != _JOB_EPOCH:
                    # Watchdog aborted this epoch — drop (requester already notified).
                    _PENDING_REQUESTERS.discard(job.requester_id)
                    if _CURRENT_JOB is job:
                        _CURRENT_JOB = None
                    _TRACE_BUSY_HOLD = False
                    _TRACE_RUNNING = False
                    drop_aborted = True
                else:
                    _TRACE_RUNNING = True
                    _JOB_STARTED_MONO = time.monotonic()
                    _CURRENT_JOB = job
                    epoch = _JOB_EPOCH
            if requeue:
                return
            if drop_aborted:
                continue

            _persist_job_update(job.db_job_id, status="running", ts_started=time.time())
            # Send timestamp is marked inside run_traceroute (at sendData).
            logger.info(
                f"Trace: running dest={job.dest_id} requester={job.requester_id} "
                f"queue_depth={_QUEUE_DEPTH} gen={my_gen}"
            )
            _run_trace_job(job, epoch)
        finally:
            if took_ownership and not requeue:
                with _STATE_LOCK:
                    if _CURRENT_JOB is job:
                        _TRACE_RUNNING = False
                        _TRACE_BUSY_HOLD = False
                        _JOB_STARTED_MONO = None
                        _CURRENT_JOB = None
                    elif not _TRACE_RUNNING:
                        _TRACE_BUSY_HOLD = False
                    _PENDING_REQUESTERS.discard(job.requester_id)
            try:
                _TRACE_QUEUE.task_done()
            except ValueError:
                pass
            if requeue:
                logger.debug(f"Trace: dispatcher gen={my_gen} retiring (requeued)")
                return


def _ensure_trace_dispatcher() -> None:
    global _DISPATCHER_STARTED, _DISPATCHER_THREAD, _DISPATCHER_GEN
    with _STATE_LOCK:
        if _dispatcher_alive_unlocked():
            return
        # New generation so any orphaned loop (lost thread ref) exits on timeout/get.
        _DISPATCHER_GEN += 1
        my_gen = _DISPATCHER_GEN
        _DISPATCHER_STARTED = True
        t = threading.Thread(
            target=_trace_dispatcher_loop,
            args=(my_gen,),
            daemon=True,
            name=f"trace-dispatcher-{my_gen}",
        )
        _DISPATCHER_THREAD = t
        t.start()
        logger.debug(f"Trace: dispatcher started gen={my_gen}")


def _trace_watchdog_loop() -> None:
    while True:
        time.sleep(_TRACE_WATCHDOG_INTERVAL_S)
        try:
            _recover_stuck_queue()
        except Exception as e:
            logger.error(f"Trace: watchdog error: {e}")


def _ensure_trace_watchdog() -> None:
    global _WATCHDOG_STARTED
    with _STATE_LOCK:
        if _WATCHDOG_STARTED:
            return
        _WATCHDOG_STARTED = True
        threading.Thread(
            target=_trace_watchdog_loop,
            daemon=True,
            name="trace-watchdog",
        ).start()


def _cooldown_remaining_s(node_int: Optional[int] = None) -> float:
    """Seconds until the next traceroute send is allowed (0 if ready)."""
    now = time.monotonic()
    with _STATE_LOCK:
        if node_int is not None:
            last = _INTERFACE_LAST_TRACE_START.get(int(node_int), 0.0)
            return max(0.0, _TRACE_INTERFACE_COOLDOWN_S - (now - last))
        if not _INTERFACE_LAST_TRACE_START:
            return 0.0
        rem = 0.0
        for last in _INTERFACE_LAST_TRACE_START.values():
            rem = max(rem, _TRACE_INTERFACE_COOLDOWN_S - (now - last))
        return max(0.0, rem)


def get_trace_runtime_stats() -> Dict[str, Any]:
    """Snapshot of queue/running counters for ACP and !trace status."""
    with _STATE_LOCK:
        current = _CURRENT_JOB
        queued = list(_QUEUED_JOBS)
        last_starts = dict(_INTERFACE_LAST_TRACE_START)
        stats = {
            "running": bool(_TRACE_RUNNING or _TRACE_BUSY_HOLD),
            "queue_depth": _QUEUE_DEPTH,
            "pending_requesters": len(_PENDING_REQUESTERS),
            "dispatcher_alive": _dispatcher_alive_unlocked(),
            "job_started_mono": _JOB_STARTED_MONO,
            "queued_total": _STATS.get("queued_total"),
            "completed_ok": _STATS.get("completed_ok"),
            "completed_fail": _STATS.get("completed_fail"),
            "timeouts": _STATS.get("timeouts"),
            "watchdog_recoveries": _STATS.get("watchdog_recoveries"),
            "last_success_mono": _STATS.get("last_success_mono"),
            "last_fail_mono": _STATS.get("last_fail_mono"),
            "last_success_dest": _STATS.get("last_success_dest"),
            "last_fail_dest": _STATS.get("last_fail_dest"),
            "last_fail_reason": _STATS.get("last_fail_reason"),
            "current": None,
            "queued": [],
        }
    now = time.monotonic()
    if current is not None:
        stats["current"] = {
            "dest_id": current.dest_id,
            "dest_label": _node_label(current.dest_id, current.node_int),
            "requester_id": current.requester_id,
            "node_int": current.node_int,
            "channel": current.channel,
            "source": current.source,
            "db_job_id": current.db_job_id,
            "started_mono": stats["job_started_mono"],
        }
    stats["queued"] = [
        {
            "dest_id": j.dest_id,
            "dest_label": _node_label(j.dest_id, j.node_int),
            "requester_id": j.requester_id,
            "node_int": j.node_int,
            "channel": j.channel,
            "source": j.source,
            "db_job_id": j.db_job_id,
        }
        for j in queued
    ]
    cooldown = 0.0
    for last in last_starts.values():
        cooldown = max(cooldown, _TRACE_INTERFACE_COOLDOWN_S - (now - last))
    if current is not None:
        last = last_starts.get(current.node_int, 0.0)
        cooldown = max(0.0, _TRACE_INTERFACE_COOLDOWN_S - (now - last))
    stats["cooldown_remaining_s"] = max(0.0, cooldown)
    return stats


def is_bbs_trace_admin(node_id: int) -> bool:
    """True when node_id is listed in [bbs] bbs_admin_list."""
    import modules.settings as st

    admin_list = getattr(st, "bbs_admin_list", None) or []
    sid = str(node_id)
    for admin in admin_list:
        a = str(admin).strip()
        if not a or a in ("0",):
            continue
        if a == sid:
            return True
    return False


def format_trace_admin_status(node_int: int = 1) -> str:
    """Compact DE status for mesh admins (!trace status)."""
    stats = get_trace_runtime_stats()
    if stats.get("running") and stats.get("current"):
        dest = (stats["current"] or {}).get("dest_label") or "?"
        state = f"run→{dest}"
    else:
        state = "idle"
    q = int(stats.get("queue_depth") or 0)
    cd = int(round(float(stats.get("cooldown_remaining_s") or 0)))
    parts = [f"Trace: {state} Q={q}"]
    if cd > 0:
        parts[0] += f" cd={cd}s"

    since = time.time() - 86400.0
    counts = {"total": 0, "ok": 0, "fail": 0}
    top: List[tuple[int, int]] = []
    store = _mesh_store_for_jobs()
    if store is not None:
        try:
            counts = store.count_traceroute_jobs_since(since)
            top = store.top_traceroute_requesters_since(since, limit=3)
        except Exception:
            pass
    total = int(counts.get("total") or 0)
    ok_n = int(counts.get("ok") or 0)
    fail_n = int(counts.get("fail") or 0) + int(counts.get("aborted") or 0)
    parts.append(f"24h:{total} ok{ok_n}/fail{fail_n}")
    if top:
        labels = []
        for rid, n in top:
            if rid >= _ACP_REQUESTER_BASE:
                labels.append(f"ACP({n})")
            else:
                short = (_node_label(rid, node_int).split() or ["?"])[0]
                labels.append(f"{short}({n})")
        parts.append("Top:" + ",".join(labels))
    text = " | ".join(parts)
    if len(text) > 200:
        text = text[:199] + "…"
    return text


def _reset_trace_runtime_for_tests() -> None:
    """Clear queue/flags/stats between unit tests (does not stop live threads)."""
    global _TRACE_RUNNING, _TRACE_BUSY_HOLD, _JOB_STARTED_MONO, _CURRENT_JOB, _QUEUE_DEPTH, _JOB_EPOCH
    global _DISPATCHER_STARTED, _DISPATCHER_THREAD, _WATCHDOG_STARTED
    with _STATE_LOCK:
        _drain_queue_unlocked()
        _PENDING_REQUESTERS.clear()
        _QUEUED_JOBS.clear()
        _TRACE_RUNNING = False
        _TRACE_BUSY_HOLD = False
        _JOB_STARTED_MONO = None
        _CURRENT_JOB = None
        _QUEUE_DEPTH = 0
        _JOB_EPOCH += 1  # drop late DMs from prior test jobs still in flight
        # Retire any orphaned dispatcher refs so the next ensure starts a single loop.
        _retire_dispatcher_unlocked()
        _INTERFACE_LAST_TRACE_START.clear()
        for key in list(_STATS.keys()):
            if key.startswith("last_"):
                _STATS[key] = None
            else:
                _STATS[key] = 0


def _duplicate_trace_dm_unlocked(requester_id: int) -> Tuple[str, str]:
    """DM plus short DB note when this requester already has a trace. Caller holds the lock."""
    current = _CURRENT_JOB
    if current is not None and int(current.requester_id) == int(requester_id):
        return _DM_TRACE_STILL_RUNNING, "läuft noch"
    if any(int(j.requester_id) == int(requester_id) for j in _QUEUED_JOBS):
        return _DM_TRACE_ALREADY_QUEUED, "bereits in der Warteschlange"
    # Pending, already taken by the dispatcher (pre-send cooldown or in flight).
    return _DM_TRACE_STILL_RUNNING, "läuft noch"


def start_traceroute_to_requester(
    dest_id: int,
    requester_id: int,
    node_int: int,
    channel: int,
    *,
    source: str = "mesh",
    notify_dm: bool = True,
) -> str:
    """Queue a traceroute; result is sent via DM (unless notify_dm=False). Returns ack."""
    global _QUEUE_DEPTH

    _ensure_trace_watchdog()
    # Recover may schedule abort DMs off-thread (M3); never blocks on send_message.
    _recover_stuck_queue()

    throttled = api_throttle(requester_id, node_int, channel, apiName="trace")
    if throttled:
        return throttled if isinstance(throttled, str) else "⏱️ Bitte etwas langsamer mit !trace."

    dest_label = _node_label(dest_id, node_int)
    now = time.monotonic()
    src = "acp" if str(source).lower() == "acp" else "mesh"
    # Vor dem Anlegen prüfen: abgelehnte Anfragen (Duplikat, volle Warteschlange) bekommen
    # keine DB-Zeile. Sonst füllen gefälschte Absender Tabelle und Warteschlange.
    with _STATE_LOCK:
        if requester_id in _PENDING_REQUESTERS:
            dup_dm, _dup_note = _duplicate_trace_dm_unlocked(requester_id)
            return dup_dm
        if src == "mesh" and _QUEUE_DEPTH >= TRACE_QUEUE_MAX_WAITING:
            logger.warning(
                f"Trace: queue full ({_QUEUE_DEPTH} waiting) — request from {requester_id} refused"
            )
            return _DM_TRACE_QUEUE_FULL
    job = _TraceJob(
        dest_id=dest_id,
        requester_id=requester_id,
        node_int=node_int,
        channel=channel,
        enqueued_mono=now,
        source=src,
        notify_dm=bool(notify_dm),
    )
    db_id = _persist_job_create(job)
    if db_id is not None:
        job = _TraceJob(
            dest_id=job.dest_id,
            requester_id=job.requester_id,
            node_int=job.node_int,
            channel=job.channel,
            enqueued_mono=job.enqueued_mono,
            db_job_id=db_id,
            source=job.source,
            notify_dm=job.notify_dm,
        )

    with _STATE_LOCK:
        # Per user: at most one pending/queued/running request (reject, do not replace).
        if requester_id in _PENDING_REQUESTERS:
            dup_dm, dup_note = _duplicate_trace_dm_unlocked(requester_id)
            if db_id is not None:
                _persist_job_update(
                    db_id,
                    status="aborted",
                    ts_finished=time.time(),
                    fail_reason="duplicate",
                    result_text=dup_note,
                )
            return dup_dm
        # Honest busy: radio wait, pre-send hold, or another job already waiting.
        busy = _TRACE_RUNNING or _TRACE_BUSY_HOLD or _QUEUE_DEPTH > 0
        _PENDING_REQUESTERS.add(requester_id)
        _QUEUE_DEPTH += 1
        _QUEUED_JOBS.append(job)
        # M1: depth/pending/put atomic under the same lock (unbounded queue → put never blocks).
        _TRACE_QUEUE.put(job)
        depth_now = _QUEUE_DEPTH
        _STATS["queued_total"] = int(_STATS.get("queued_total") or 0) + 1
        queued_total = _STATS["queued_total"]

    _ensure_trace_dispatcher()
    logger.info(
        f"Trace: queued dest={dest_label} requester={requester_id} source={src} "
        f"busy={busy} depth={depth_now} total={queued_total} job_id={db_id}"
    )

    if busy:
        return (
            f"⏳ Trace zu {dest_label} in Warteschlange — "
            f"bitte ~{int(_TRACE_INTERFACE_COOLDOWN_S)}s Pause nach dem laufenden Trace warten."
        )
    return (
        f"🔍 Trace zu {dest_label} gestartet — "
        f"Bitte ~{int(_TRACE_HARD_TIMEOUT_S)}s warten."
    )


def start_traceroute_from_acp(
    dest_id: int,
    *,
    requester_id: int,
    node_int: int,
    channel: int,
) -> str:
    """Enqueue via the same serial queue; results stay in job history (no mesh DM)."""
    return start_traceroute_to_requester(
        dest_id,
        requester_id,
        node_int,
        channel,
        source="acp",
        notify_dm=False,
    )


def list_trace_job_history(*, days: int = 30, limit: int = 200) -> List[Dict[str, Any]]:
    """ACP history (ok/fail/aborted) for the retention window."""
    store = _mesh_store_for_jobs()
    if store is None:
        return []
    since = time.time() - (max(1, int(days)) * 86400.0)
    try:
        return store.list_traceroute_jobs(
            since_ts=since,
            statuses=["ok", "fail", "aborted", "queued", "running"],
            limit=limit,
        )
    except Exception:
        return []


def _transport_ui_label(kind: str) -> str:
    """Map lagebild classify label to ACP logo key (rf → lora)."""
    if kind == "rf":
        return "lora"
    if kind == "mqtt":
        return "mqtt"
    return "unknown"


def _transport_summary(edge_kinds: List[str]) -> Optional[str]:
    """Collapsed history badge: lora | mqtt | both | unknown."""
    has_lora = any(k == "rf" for k in edge_kinds)
    has_mqtt = any(k == "mqtt" for k in edge_kinds)
    if has_lora and has_mqtt:
        return "both"
    if has_mqtt:
        return "mqtt"
    if has_lora:
        return "lora"
    if edge_kinds:
        return "unknown"
    return None


def _acp_node_badge(node_id: int, node_int: int) -> Dict[str, Any]:
    short = get_name_from_number(int(node_id), "short", node_int) or "?"
    hex_id = decimal_to_hex(int(node_id))
    return {
        "id": int(node_id),
        "short": short,
        "hex": hex_id,
        "label": f"{short} {hex_id}",
    }


def _acp_leg_from_hops(
    hop_ids: List[int],
    *,
    route_ids: List[int],
    snr_raw: List[int],
    node_int: int,
) -> Dict[str, Any]:
    from modules.lagebild_lines import edge_transports_for_path

    transports = edge_transports_for_path(
        hop_ids, route_ids=route_ids, snr_raw=snr_raw
    )
    nodes: List[Dict[str, Any]] = [_acp_node_badge(n, node_int) for n in hop_ids]
    edges: List[Dict[str, Any]] = []
    for i, kind in enumerate(transports):
        raw = snr_raw[i] if i < len(snr_raw) else None
        edges.append(
            {
                "snr_raw": raw,
                "snr_db": _snr_db(raw) if raw is not None else "?",
                "transport": _transport_ui_label(kind),
            }
        )
    return {"nodes": nodes, "edges": edges, "transports": transports}


def build_acp_route_summary(
    path: Dict[str, Any],
    *,
    node_int: int,
) -> Dict[str, Any]:
    """Structured Hin/Zurück for ACP history/detail (badges, SNR, LoRa/MQTT)."""
    from modules.lagebild_lines import (
        parse_id_list,
        parse_snr_list,
        traceroute_hop_ids,
    )

    route = parse_id_list(path.get("route_json"))
    route_back = parse_id_list(path.get("route_back_json"))
    snr_t = parse_snr_list(path.get("snr_towards_json"))
    snr_b = parse_snr_list(path.get("snr_back_json"))
    from_id = path.get("from_id")
    to_id = path.get("to_id")
    my = _local_node_num(node_int)
    bots = {int(my)} if my is not None else set()

    fwd_ids, back_ids = traceroute_hop_ids(
        from_id=from_id,
        to_id=to_id,
        route=route,
        route_back=route_back,
        bot_ids=bots,
    )
    forward = _acp_leg_from_hops(
        fwd_ids, route_ids=route, snr_raw=snr_t, node_int=node_int
    )
    back = None
    all_transports: List[str] = list(forward.get("transports") or [])
    if back_ids:
        back = _acp_leg_from_hops(
            back_ids, route_ids=route_back, snr_raw=snr_b, node_int=node_int
        )
        all_transports.extend(back.get("transports") or [])

    # Match DM text: hop count is intermediate route length, not edge count.
    hop_count = max(len(route), len(route_back))
    return {
        "hop_count": hop_count,
        "transport": _transport_summary(all_transports),
        "forward": {
            "nodes": forward["nodes"],
            "edges": forward["edges"],
        },
        "back": (
            {"nodes": back["nodes"], "edges": back["edges"]} if back else None
        ),
    }


def enrich_trace_jobs_for_acp(jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach route summary from traceroute_paths when path_id is set.

    Re-resolves empty/TX-linked ``path_id`` rows (legacy bug) using the same
    hop-rich reply preference as ``_lookup_recent_path_id``.
    """
    store = _mesh_store_for_jobs()
    if store is None or not jobs:
        for j in jobs:
            j.setdefault("route", None)
            hop = _hop_count_from_result_text(j.get("result_text"))
            j.setdefault("hop_count", hop)
            j.setdefault("transport", None)
        return jobs
    path_ids = [
        int(j["path_id"])
        for j in jobs
        if j.get("path_id") is not None
    ]
    try:
        paths = store.get_traceroute_paths_by_ids(path_ids)
    except Exception:
        paths = {}

    def _summary_for_path(path: Dict[str, Any], node_int: int) -> Optional[Dict[str, Any]]:
        try:
            return build_acp_route_summary(path, node_int=node_int)
        except Exception:
            return None

    for j in jobs:
        route = None
        hop_count = None
        transport = None
        node_int = int(j.get("node_int") or 1)
        pid = j.get("path_id")
        path = None
        if pid is not None and int(pid) in paths:
            path = paths[int(pid)]
            if _path_route_score(path.get("route_json"), path.get("route_back_json")) == 0:
                # Linked TX request / empty path — try hop-rich reply near finish.
                better_id = _lookup_recent_path_id(
                    int(j.get("dest_id") or 0),
                    _local_node_num(node_int),
                    around_ts=j.get("ts_finished") or j.get("ts_enqueued"),
                )
                if better_id is not None and better_id != int(pid):
                    try:
                        better_map = store.get_traceroute_paths_by_ids([better_id])
                    except Exception:
                        better_map = {}
                    if better_id in better_map:
                        path = better_map[better_id]
                        j["path_id"] = better_id
        if path is None and j.get("dest_id") is not None:
            # No path_id or missing row: still try a timed lookup.
            better_id = _lookup_recent_path_id(
                int(j.get("dest_id") or 0),
                _local_node_num(node_int),
                around_ts=j.get("ts_finished") or j.get("ts_enqueued"),
            )
            if better_id is not None:
                try:
                    better_map = store.get_traceroute_paths_by_ids([better_id])
                except Exception:
                    better_map = {}
                path = better_map.get(better_id)
                if path is not None:
                    j["path_id"] = better_id
        if path is not None:
            route = _summary_for_path(path, node_int)
            if route is not None:
                hop_count = route.get("hop_count")
                transport = route.get("transport")
        if hop_count is None:
            hop_count = _hop_count_from_result_text(j.get("result_text"))
        j["route"] = route
        j["hop_count"] = hop_count
        j["transport"] = transport
    return jobs


def trace_help_text() -> str:
    return (
        "🔍 !trace — Traceroute zu dir (Ergebnis per DM).\n"
        "!trace MHH — Traceroute zu Kurzname MHH\n"
        "!trace !604f8594 — Traceroute per Hex-Node-ID\n"
        "!trace status — Queue/24h (nur Mesh-Admin)"
    )
