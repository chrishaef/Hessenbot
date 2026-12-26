#!/usr/bin/env python3
"""PKI-Fehlersuche für die öffentliche FAQ (Node-ID prüfen)."""

from __future__ import annotations

import glob
import os
import re
import time
from html import escape as html_escape
from typing import Any, Dict, List, Optional, Tuple

from markupsafe import Markup

from modules.paths import path_in_repo

# Log-Zeilen, die auf PKI- oder DM-Zustellprobleme hinweisen (inkl. wantAckOnDm-Auswertung).
SCAN_MARKERS = (
    "PKI Routing Error",
    "PKI_SEND_FAIL",
    "PKI_UNKNOWN_PUBKEY",
    "PKI_FAILED",
    "Reason:PKI_",
    "DM delivery failed",
)

GUIDANCE = {
    "PKI_SEND_FAIL_PUBLIC_KEY": (
        "Der Bot konnte die DM vermutlich nicht verschlüsseln (fehlender Schlüssel deiner Node). "
        "Auf <strong>deinem Gerät</strong>: Bot-Kontakt löschen und neu hinzufügen oder als Favorit setzen."
    ),
    "PKI_UNKNOWN_PUBKEY": (
        "Dein Gerät konnte die Antwort vermutlich nicht entschlüsseln (fehlender Bot-Schlüssel). "
        "Bot in der Kontaktliste <strong>löschen</strong> und <strong>neu hinzufügen</strong>, dann erneut testen."
    ),
    "PKI_FAILED": (
        "PKI-Versand ist fehlgeschlagen. Firmware aktuell halten und Kontakt zum Bot erneuern."
    ),
    "DM_DELIVERY": (
        "Eine Bot-DM wurde nicht quittiert oder mit Routing-Fehler zurückgewiesen. "
        "Bei <strong>PKI</strong> in der Meldung: Kontakt zum Bot auf dem Gerät löschen und neu hinzufügen. "
        "Sonst: Erreichbarkeit/Hops prüfen und später erneut testen."
    ),
}


def parse_node_id_input(raw: str) -> Tuple[Optional[int], Optional[str]]:
    """Dezimal-ID oder !xxxxxxxx → (node_num, Fehlertext)."""
    token = (raw or "").strip()
    if not token:
        return None, "Bitte eine Node-ID eingeben (dezimal oder !xxxxxxxx)."
    if token.startswith("!"):
        hexpart = token[1:].strip()
        if len(hexpart) != 8:
            return None, "Ungültige !hex-ID — erwartet z. B. !12ab34cd (8 Hex-Zeichen)."
        try:
            return int(hexpart, 16), None
        except ValueError:
            return None, "Ungültige !hex-ID."
    if not token.isdigit():
        return None, "Nur Dezimal-ID oder !xxxxxxxx (kein Kurzname)."
    try:
        num = int(token)
    except ValueError:
        return None, "Ungültige Dezimal-ID."
    if num <= 0 or num > 0xFFFFFFFF:
        return None, "Node-ID außerhalb des gültigen Bereichs."
    return num, None


def decimal_to_hex(node_id: int) -> str:
    return f"!{node_id:08x}"


def resolve_meshbot_log_paths(log_dir: str) -> List[str]:
    if log_dir and os.path.isabs(log_dir):
        base = log_dir
    else:
        base = path_in_repo(log_dir or "logs")
    paths: List[str] = []
    primary = os.path.join(base, "meshbot.log")
    if os.path.isfile(primary):
        paths.append(primary)
    for p in sorted(glob.glob(os.path.join(base, "meshbot.log.*")), key=os.path.getmtime, reverse=True)[:2]:
        if p not in paths and os.path.isfile(p):
            paths.append(p)
    if not paths:
        fallback = path_in_repo("logs/meshbot.log")
        if os.path.isfile(fallback):
            paths.append(fallback)
    return paths


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _tail_lines(path: str, max_bytes: int = 4_000_000) -> List[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            chunk = f.read()
    except OSError:
        return []
    text = chunk.decode("utf-8", errors="replace")
    if size > max_bytes and "\n" in text:
        text = text.split("\n", 1)[-1]
    return text.splitlines()


# Felder, in denen der Bot eine Node nennt. Verglichen wird der ganze Wert, nicht
# eine Teilzeichenkette der Zeile: sonst träfe „1“ jede Zeile mit einer 1 darin.
_NODE_NUM_FIELD_RE = re.compile(r"\b(RequesterNode|TargetNode|Node):\s*(\d+)\b")
_NODE_HEX_FIELD_RE = re.compile(r"\b(RequesterID|To):\s*(![0-9a-fA-F]{8})\b")
_FIELD_ROLES = {
    "TargetNode": "Ziel",
    "Node": "Ziel (DM)",
    "To": "Ziel (DM)",
    "RequesterNode": "Absender",
    "RequesterID": "Absender",
}
_LINE_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):\d{2}")


def _node_role_in_line(line: str, node_id: int, hex_id: str) -> Optional[str]:
    """Rolle der Node in dieser Zeile, oder None, wenn kein Node-Feld sie nennt."""
    plain = _strip_ansi(line)
    for m in _NODE_NUM_FIELD_RE.finditer(plain):
        try:
            if int(m.group(2)) == node_id:
                return _FIELD_ROLES[m.group(1)]
        except ValueError:
            continue
    for m in _NODE_HEX_FIELD_RE.finditer(plain):
        if m.group(2).lower() == hex_id.lower():
            return _FIELD_ROLES[m.group(1)]
    return None


def _line_mentions_node(line: str, node_id: int, hex_id: str) -> bool:
    return _node_role_in_line(line, node_id, hex_id) is not None


def _line_time_display(line: str) -> str:
    """Zeitstempel der Logzeile als TT.MM.JJJJ HH:MM (leer, wenn keiner am Zeilenanfang steht)."""
    m = _LINE_TS_RE.match(_strip_ansi(line).strip())
    if not m:
        return ""
    year, month, day, hour, minute = m.groups()
    return f"{day}.{month}.{year} {hour}:{minute}"


def _extract_problem_reason(line: str) -> str:
    m = re.search(r"Reason:([A-Z0-9_]+)", line)
    if m:
        return m.group(1)
    if "DM delivery failed (PKI)" in line:
        return "DM delivery (PKI)"
    if "DM delivery failed" in line:
        return "DM delivery failed"
    for marker in ("PKI_SEND_FAIL_PUBLIC_KEY", "PKI_UNKNOWN_PUBKEY", "PKI_FAILED"):
        if marker in line:
            return marker
    return "PKI"


def _hit_role(line: str, node_id: int) -> str:
    return _node_role_in_line(line, node_id, decimal_to_hex(node_id)) or "erwähnt"


def _is_problem_line(line: str) -> bool:
    plain = _strip_ansi(line)
    return any(m in plain for m in SCAN_MARKERS)


def _guidance_for_reason(reason: str) -> List[str]:
    out: List[str] = []
    if reason.startswith("PKI_") or "PKI" in reason or reason == "DM delivery (PKI)":
        for key, text in GUIDANCE.items():
            if key == "DM_DELIVERY":
                continue
            if key in reason and text not in out:
                out.append(text)
    if reason.startswith("DM delivery") or reason.startswith("PKI_"):
        dm_text = GUIDANCE["DM_DELIVERY"]
        if dm_text not in out:
            out.append(dm_text)
    return out


def scan_pki_log_for_node(
    node_input: str,
    log_dir: str,
    *,
    max_bytes_per_file: int = 4_000_000,
    max_hits: int = 25,
) -> Dict[str, Any]:
    node_id, err = parse_node_id_input(node_input)
    if err:
        return {"ok": False, "error": err}

    assert node_id is not None
    hex_id = decimal_to_hex(node_id)
    paths = resolve_meshbot_log_paths(log_dir)
    if not paths:
        return {
            "ok": False,
            "error": "Keine Bot-Protokolldatei verfügbar — Prüfung derzeit nicht möglich.",
            "node_id": node_id,
            "node_hex": hex_id,
        }

    hits: List[Dict[str, str]] = []
    lines_scanned = 0
    for path in paths:
        for line in _tail_lines(path, max_bytes=max_bytes_per_file):
            lines_scanned += 1
            if not _is_problem_line(line):
                continue
            role = _node_role_in_line(line, node_id, hex_id)
            if role is None:
                continue
            # Nur Grund, Rolle und Zeit: die Logzeile selbst (mit Namen und IDs
            # anderer Nodes) verlässt den Bot nicht.
            hits.append(
                {
                    "reason": _extract_problem_reason(_strip_ansi(line)),
                    "role": role,
                    "time": _line_time_display(line),
                }
            )
            if len(hits) >= max_hits:
                break
        if len(hits) >= max_hits:
            break

    reasons = sorted({h["reason"] for h in hits})
    guidance: List[str] = []
    for r in reasons:
        for text in _guidance_for_reason(r):
            if text not in guidance:
                guidance.append(text)

    if hits:
        summary = "problems_found"
    else:
        summary = "no_hits"

    return {
        "ok": True,
        "summary": summary,
        "node_id": node_id,
        "node_hex": hex_id,
        "lines_scanned": lines_scanned,
        "hits": hits,
        "guidance": guidance,
    }


def render_pki_checker_html(result: Optional[Dict[str, Any]] = None) -> str:
    """Formular + Ergebnis oben auf der FAQ-Seite."""
    node_val = html_escape((result or {}).get("node_input", ""))
    result_block = ""
    if result is not None:
        if not result.get("ok"):
            result_block = f"""
<div class="alert alert-danger mt-3 mb-0" role="alert">
  <i class="bi bi-exclamation-triangle me-1"></i>{html_escape(result.get("error", "Unbekannter Fehler"))}
</div>"""
        else:
            hits = result.get("hits") or []
            alert_cls = "alert-warning" if result.get("summary") == "problems_found" else "alert-success"
            icon = "exclamation-triangle" if result.get("summary") == "problems_found" else "check-circle"
            nid = html_escape(str(result.get("node_id", "")))
            nhex = html_escape(str(result.get("node_hex", "")))
            if result.get("summary") == "problems_found":
                msg_html = (
                    f"Für Node <code>{nid}</code> (<code>{nhex}</code>) wurden "
                    f"<strong>{len(hits)}</strong> PKI- oder Zustell-Hinweise im Bot-Protokoll gefunden."
                )
            else:
                lines = result.get("lines_scanned", 0)
                msg_html = (
                    f"Keine PKI- oder DM-Zustell-Einträge für <code>{nid}</code> (<code>{nhex}</code>) "
                    f"im geprüften Protokoll-Ausschnitt ({lines:,} Zeilen). "
                    "Das schließt Probleme nicht aus — oft hilft: "
                    "Bot-Kontakt auf dem Gerät löschen und neu hinzufügen; "
                    "bei aktivem <code>wantAckOnDm</code> erscheinen Fehler als "
                    "„DM delivery failed“ im Log."
                )
            hit_rows = ""
            if hits:
                items = []
                for h in hits[:12]:
                    when = html_escape(h.get("time") or "Zeit unbekannt")
                    items.append(
                        '<li class="mb-2">'
                        f'<span class="badge text-bg-secondary me-1">{html_escape(h["role"])}</span>'
                        f'<span class="badge text-bg-warning me-1">{html_escape(h["reason"])}</span>'
                        f'<span class="text-muted">{when}</span>'
                        "</li>"
                    )
                hit_rows = f'<ul class="list-unstyled small mb-2 mt-2">{"".join(items)}</ul>'
                if len(hits) > 12:
                    hit_rows += f'<p class="small text-muted mb-0">… und {len(hits) - 12} weitere Treffer.</p>'
            guidance_html = "".join(f'<p class="small mb-2">{Markup(g)}</p>' for g in result.get("guidance") or [])
            result_block = f"""
<div class="alert {alert_cls} mt-3 mb-0" role="alert">
  <i class="bi bi-{icon} me-1"></i>{msg_html}
  {hit_rows}
  {guidance_html}
</div>"""

    return f"""
<div class="portal-card p-4 mb-4 faq-pki-check">
  <h2 class="h5 section-title mb-2">
    <i class="bi bi-shield-lock text-success me-2"></i>PKI-Check (Node-ID)
  </h2>
  <p class="text-muted small mb-3">
    Wenn DMs vom Bot nicht ankommen, kann ein <strong>Schlüsselproblem (PKI)</strong> vorliegen.
    Trage deine <strong>dezimale Node-ID</strong> oder <code>!hex</code> ein — wir prüfen, ob der Bot
    kürzlich <strong>PKI-</strong> oder <strong>DM-Zustellfehler</strong> zu dieser Node protokolliert hat
    (u. a. <code>PKI Routing Error</code> und <code>DM delivery failed</code>). Die ID findest du in der Meshtastic-App
    unter Node-Info (oder als !xxxxxxxx).
  </p>
  <form method="post" action="/faq/pki-check" class="row g-2 align-items-end">
    <div class="col-sm-8 col-md-6">
      <label for="faqNodeId" class="form-label small mb-1">Node-ID</label>
      <input type="text" class="form-control form-control-sm" id="faqNodeId" name="node_id"
             placeholder="z. B. 2813308004 oder !a7b8c9d0"
             value="{node_val}"
             pattern="[0-9!a-fA-F]+" autocomplete="off" required>
    </div>
    <div class="col-auto">
      <button type="submit" class="btn btn-success btn-sm">
        <i class="bi bi-search me-1"></i>Prüfen
      </button>
    </div>
  </form>
  {result_block}
</div>"""
