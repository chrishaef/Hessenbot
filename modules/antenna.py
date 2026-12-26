# Antennenpflege: Node-Besitzer pflegen Höhe, Gewinn, Art und Platzierung ihrer
# Antenne per DM (ant …) oder im Portal (/antenne). Der Bot speichert den Stand
# lokal und überträgt ihn an den Meshhessen-MQTT-Webadmin (Service-API
# /api/v1/node-antennas). Der Meshhessen Client rechnet daraus die Reichweite.
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from modules.log import logger
from modules.paths import ensure_parent_dir, path_in_repo

trap_list_antenna = ("ant",)

KIND_OMNI = "rundstrahler"
KIND_DIRECTIONAL = "richtantenne"
PLACEMENTS = ("indoor", "outdoor")

HEIGHT_MIN_M = 0.0
HEIGHT_MAX_M = 300.0
# Ab hier Hinweis: gemeint ist die Höhe über Grund, nicht über dem Meer.
HEIGHT_HINT_ABOVE_M = 60.0
GAIN_MIN_DBI = -10.0
GAIN_MAX_DBI = 40.0
DBD_TO_DBI = 2.15
NOTE_MAX_LEN = 120

WEB_CODE_TTL_SEC = 15 * 60
WEB_CODE_MIN_INTERVAL_SEC = 25
# Nur Ziffern (wird aus einer Funk-DM abgetippt). Fehlversuche bremst
# modules/web_code_brake.py über alle Codes gemeinsam.
WEB_CODE_DIGITS = 8
PUBLIC_PAGE_PATH = "/antenne"

SYNC_PENDING = "pending"
SYNC_SYNCED = "synced"
SYNC_REJECTED = "rejected"
SYNC_HTTP_TIMEOUT_SEC = 10
SYNC_MAX_BACKOFF_SEC = 6 * 3600
SYNC_BATCH = 25

# 16 Kompasskürzel wie im Webadmin (public/js/antenna.js), jeweils 22,5° Raster.
ORIENTATION_CODES = (
    "n", "nne", "ne", "ene", "e", "ese", "se", "sse",
    "s", "ssw", "sw", "wsw", "w", "wnw", "nw", "nnw",
)
ORIENTATION_DEGREES = {code: i * 22.5 for i, code in enumerate(ORIENTATION_CODES)}
ORIENTATION_LABELS_DE = {
    "n": "N", "nne": "NNO", "ne": "NO", "ene": "ONO",
    "e": "O", "ese": "OSO", "se": "SO", "sse": "SSO",
    "s": "S", "ssw": "SSW", "sw": "SW", "wsw": "WSW",
    "w": "W", "wnw": "WNW", "nw": "NW", "nnw": "NNW",
}
# Deutsche Kürzel und Himmelswörter → Kürzel. Englische Kürzel gelten direkt.
_ORIENTATION_ALIASES = {
    "o": "e", "no": "ne", "so": "se",
    "nno": "nne", "ono": "ene", "oso": "ese", "sso": "sse",
    "nord": "n", "norden": "n", "north": "n",
    "ost": "e", "osten": "e", "east": "e",
    "sued": "s", "sueden": "s", "south": "s",
    "west": "w", "westen": "w",
    "nordost": "ne", "nordosten": "ne", "northeast": "ne",
    "suedost": "se", "suedosten": "se", "southeast": "se",
    "suedwest": "sw", "suedwesten": "sw", "southwest": "sw",
    "nordwest": "nw", "nordwesten": "nw", "northwest": "nw",
}

_NUM = r"-?\d+(?:[.,]\d+)?"
_HEIGHT_RE = re.compile(rf"h[=:]?({_NUM})m?")
_GAIN_RE = re.compile(rf"g[=:]?({_NUM})(dbi|dbd|db)?")
_BEAM_RE = re.compile(rf"w[=:]?({_NUM})°?")
_ORIENT_RE = re.compile(r"a[=:]?(.+)")
_CMD_RE = re.compile(r"(?:^|\s)!?ant(\?)?(?=\s|$)", re.IGNORECASE)

_OMNI_TOKENS = frozenset({"r", "rund", "rundstrahler", "omni"})
_OUTDOOR_TOKENS = frozenset({"o", "out", "outdoor", "aussen", "außen", "draussen", "draußen"})
_INDOOR_TOKENS = frozenset({"i", "in", "indoor", "innen", "drinnen"})
_HELP_TOKENS = frozenset({"?", "help", "hilfe"})
_WEB_TOKENS = frozenset({"web", "code", "pin", "set"})
_DELETE_TOKENS = frozenset({"del", "delete", "rm", "remove", "lösche", "loesche", "löschen", "loeschen"})
_VALUE_KEYS = frozenset({"h", "g", "w", "a"})

_sync_lock = threading.Lock()
_sync_thread: Optional[threading.Thread] = None
# Zustand des Hintergrund-Syncs (unter _kick_lock): läuft gerade / währenddessen neu angestoßen.
_kick_lock = threading.Lock()
_sync_running = False
_sync_again = False
_last_tick_ts = 0.0


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------


def _settings():
    import modules.settings as st

    return st


def is_enabled() -> bool:
    return bool(getattr(_settings(), "antenna_enabled", False))


def _db_path() -> str:
    rel = getattr(_settings(), "antenna_db", "data/antenna.db") or "data/antenna.db"
    return path_in_repo(rel)


def _api_url() -> str:
    url = (getattr(_settings(), "antenna_api_url", "") or "").strip().rstrip("/")
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return url


def _api_token() -> str:
    return (getattr(_settings(), "antenna_api_token", "") or "").strip()


def sync_configured() -> bool:
    return bool(_api_url() and _api_token())


def _sync_interval_sec() -> int:
    try:
        return max(60, int(getattr(_settings(), "antenna_sync_interval_sec", 300) or 300))
    except (TypeError, ValueError):
        return 300


def node_hex(node_id: int) -> str:
    return f"!{int(node_id) & 0xFFFFFFFF:08x}"


# ---------------------------------------------------------------------------
# Datenbank
# ---------------------------------------------------------------------------


def _connect() -> sqlite3.Connection:
    path = _db_path()
    ensure_parent_dir(path)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_antenna_database() -> bool:
    try:
        conn = _connect()
        conn.execute(
            """CREATE TABLE IF NOT EXISTS antenna (
                node_id INTEGER PRIMARY KEY,
                height_m REAL,
                gain_dbi REAL,
                kind TEXT NOT NULL DEFAULT 'rundstrahler',
                beam_deg REAL,
                orientation TEXT,
                placement TEXT,
                note TEXT,
                source TEXT NOT NULL DEFAULT 'rf',
                updated_ts REAL NOT NULL,
                deleted INTEGER NOT NULL DEFAULT 0,
                sync_state TEXT NOT NULL DEFAULT 'pending',
                sync_ts REAL NOT NULL DEFAULT 0,
                sync_try_ts REAL NOT NULL DEFAULT 0,
                sync_attempts INTEGER NOT NULL DEFAULT 0,
                sync_error TEXT,
                gateway_profile INTEGER NOT NULL DEFAULT 0
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS antenna_web_codes (
                code_hash TEXT PRIMARY KEY,
                node_id INTEGER NOT NULL UNIQUE,
                expires_ts REAL NOT NULL,
                fails INTEGER NOT NULL DEFAULT 0,
                created_ts REAL NOT NULL
            )"""
        )
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"Antenna: DB init failed: {e}")
        return False


def _row_to_entry(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    return {
        "node_id": int(row["node_id"]),
        "height_m": row["height_m"],
        "gain_dbi": row["gain_dbi"],
        "kind": row["kind"] or KIND_OMNI,
        "beam_deg": row["beam_deg"],
        "orientation": row["orientation"],
        "placement": row["placement"],
        "note": row["note"],
        "source": row["source"] or "rf",
        "updated_ts": float(row["updated_ts"] or 0),
        "deleted": bool(row["deleted"]),
        "sync_state": row["sync_state"] or SYNC_PENDING,
        "sync_ts": float(row["sync_ts"] or 0),
        "sync_try_ts": float(row["sync_try_ts"] or 0),
        "sync_attempts": int(row["sync_attempts"] or 0),
        "sync_error": row["sync_error"],
        "gateway_profile": bool(row["gateway_profile"]),
    }


def _get_row(node_id: int) -> Optional[dict[str, Any]]:
    initialize_antenna_database()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM antenna WHERE node_id=?", (int(node_id),)).fetchone()
    finally:
        conn.close()
    return _row_to_entry(row)


def get_entry(node_id: int) -> Optional[dict[str, Any]]:
    """Aktueller Eintrag der Node oder None (gelöschte zählen nicht)."""
    entry = _get_row(node_id)
    if entry is None or entry["deleted"]:
        return None
    return entry


def list_entries() -> list[dict[str, Any]]:
    initialize_antenna_database()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM antenna WHERE deleted=0 ORDER BY updated_ts DESC"
        ).fetchall()
    finally:
        conn.close()
    return [e for e in (_row_to_entry(r) for r in rows) if e]


def save_entry(node_id: int, fields: dict[str, Any], *, source: str = "rf") -> dict[str, Any]:
    """Vollständigen, bereits geprüften Stand speichern und zur Übertragung vormerken."""
    initialize_antenna_database()
    now = time.time()
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO antenna
               (node_id, height_m, gain_dbi, kind, beam_deg, orientation, placement, note,
                source, updated_ts, deleted, sync_state, sync_try_ts, sync_attempts, sync_error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'pending', 0, 0, NULL)
               ON CONFLICT(node_id) DO UPDATE SET
                 height_m=excluded.height_m, gain_dbi=excluded.gain_dbi, kind=excluded.kind,
                 beam_deg=excluded.beam_deg, orientation=excluded.orientation,
                 placement=excluded.placement, note=excluded.note, source=excluded.source,
                 updated_ts=excluded.updated_ts, deleted=0, sync_state='pending',
                 sync_try_ts=0, sync_attempts=0, sync_error=NULL""",
            (
                int(node_id),
                fields.get("height_m"),
                fields.get("gain_dbi"),
                fields.get("kind") or KIND_OMNI,
                fields.get("beam_deg"),
                fields.get("orientation"),
                fields.get("placement"),
                fields.get("note"),
                "web" if source == "web" else "rf",
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    entry = get_entry(node_id)
    assert entry is not None
    return entry


def delete_entry(node_id: int) -> bool:
    """Eintrag löschen. War er schon übertragen, bleibt ein Löschvermerk bis zur Übertragung."""
    existing = get_entry(node_id)
    if existing is None:
        return False
    conn = _connect()
    try:
        if existing["sync_ts"] > 0:
            conn.execute(
                """UPDATE antenna SET deleted=1, updated_ts=?, sync_state='pending',
                   sync_try_ts=0, sync_attempts=0, sync_error=NULL WHERE node_id=?""",
                (time.time(), int(node_id)),
            )
        else:
            conn.execute("DELETE FROM antenna WHERE node_id=?", (int(node_id),))
        conn.commit()
    finally:
        conn.close()
    return True


# ---------------------------------------------------------------------------
# Eingaben prüfen
# ---------------------------------------------------------------------------


def _to_float(raw: Any) -> Optional[float]:
    text = str(raw if raw is not None else "").strip().replace(",", ".")
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_height(raw: Any) -> tuple[Optional[float], Optional[str]]:
    text = re.sub(r"\s*m$", "", str(raw if raw is not None else "").strip().lower())
    value = _to_float(text)
    if value is None or value < HEIGHT_MIN_M or value > HEIGHT_MAX_M:
        return None, f"Höhe über Grund: {HEIGHT_MIN_M:g}–{HEIGHT_MAX_M:g} m"
    return round(value, 1), None


def parse_gain(raw: Any) -> tuple[Optional[float], Optional[str]]:
    text = str(raw if raw is not None else "").strip().lower().replace(" ", "")
    offset = 0.0
    if text.endswith("dbd"):
        text, offset = text[:-3], DBD_TO_DBI
    elif text.endswith("dbi"):
        text = text[:-3]
    elif text.endswith("db"):
        text = text[:-2]
    value = _to_float(text)
    if value is not None:
        value += offset
    if value is None or value < GAIN_MIN_DBI or value > GAIN_MAX_DBI:
        return None, f"Gewinn: {GAIN_MIN_DBI:g} bis {GAIN_MAX_DBI:g} dBi"
    return round(value, 2), None


def parse_beam(raw: Any) -> tuple[Optional[float], Optional[str]]:
    text = re.sub(r"\s*(°|grad|deg)$", "", str(raw if raw is not None else "").strip().lower())
    value = _to_float(text)
    if value is None or value < 1 or value > 360:
        return None, "Öffnungswinkel: 1–360°"
    return round(value, 1), None


def _fold(text: str) -> str:
    return (
        text.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    )


def parse_orientation(raw: Any) -> tuple[Optional[str], Optional[str]]:
    """Gradzahl, Kürzel (N/NO/O/… oder n/ne/e/…) oder Himmelswort → eines der 16 Kürzel."""
    err = "Richtung: Grad (0–360) oder N, NO, O, SO, S, SW, W, NW"
    text = re.sub(r"\s*(°|grad|deg)$", "", str(raw if raw is not None else "").strip().lower())
    if not text:
        return None, err
    deg = _to_float(text)
    if deg is not None:
        if deg < 0 or deg > 360:
            return None, err
        idx = int((deg % 360) / 22.5 + 0.5) % 16
        return ORIENTATION_CODES[idx], None
    word = re.sub(r"[^a-z]", "", _fold(text))
    # Deutsche Kürzel zuerst: "o" ist Ost, "so" Südost, "no" Nordost.
    if word in _ORIENTATION_ALIASES:
        return _ORIENTATION_ALIASES[word], None
    if word in ORIENTATION_DEGREES:
        return word, None
    return None, err


def clean_note(raw: Any) -> tuple[Optional[str], Optional[str]]:
    text = str(raw if raw is not None else "")
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text == "-":
        return None, None
    if len(text) > NOTE_MAX_LEN:
        return None, f"Zusatzinfo höchstens {NOTE_MAX_LEN} Zeichen (jetzt {len(text)})"
    return text, None


def _empty_fields() -> dict[str, Any]:
    return {
        "height_m": None,
        "gain_dbi": None,
        "kind": KIND_OMNI,
        "beam_deg": None,
        "orientation": None,
        "placement": None,
        "note": None,
    }


def _fields_of(entry: Optional[dict[str, Any]]) -> dict[str, Any]:
    fields = _empty_fields()
    if entry:
        for key in fields:
            fields[key] = entry.get(key)
        fields["kind"] = fields["kind"] or KIND_OMNI
    return fields


def fields_are_empty(fields: dict[str, Any]) -> bool:
    """True, wenn keine Angabe zur Antenne selbst drinsteht.

    Eine Zusatzinfo allein zählt nicht: Die Reichweiten-Karte kann damit nichts rechnen.
    """
    return (
        fields.get("height_m") is None
        and fields.get("gain_dbi") is None
        and fields.get("placement") is None
        and (fields.get("kind") or KIND_OMNI) == KIND_OMNI
    )


def merge_changes(
    existing: Optional[dict[str, Any]], changes: dict[str, Any]
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Teiländerung (Funk-Befehl) auf den gespeicherten Stand anwenden."""
    fields = _fields_of(existing)
    directional_given = "beam_deg" in changes or "orientation" in changes
    if changes.get("omni"):
        if directional_given:
            return None, "r (Rundstrahler) und w/a (Richtantenne) schließen sich aus"
        fields.update(kind=KIND_OMNI, beam_deg=None, orientation=None)
    elif directional_given:
        beam = changes.get("beam_deg", fields["beam_deg"])
        orientation = changes.get("orientation", fields["orientation"])
        if beam is None or orientation is None:
            return None, "Richtantenne braucht Öffnungswinkel und Richtung, z. B. w60 a270"
        fields.update(kind=KIND_DIRECTIONAL, beam_deg=beam, orientation=orientation)
    for key in ("height_m", "gain_dbi", "placement", "note"):
        if key in changes:
            fields[key] = changes[key]
    if fields_are_empty(fields):
        if fields.get("note"):
            return None, "Zusatzinfo allein reicht nicht. Erst Antenne angeben, z. B. ant h12 g5 o"
        return None, "Keine Antennenangabe enthalten"
    return fields, None


# ---------------------------------------------------------------------------
# Funk-Befehl
# ---------------------------------------------------------------------------


def parse_command_args(rest: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Kurzform parsen: ``h12 g5,5 o`` · ``w60 a270`` · ``r`` · ``z Freitext``."""
    changes: dict[str, Any] = {}
    tokens = list(re.finditer(r"\S+", rest or ""))
    idx = 0
    while idx < len(tokens):
        match = tokens[idx]
        raw = match.group(0)
        tok = raw.lower()
        idx += 1

        # Zusatzinfo: alles nach "z" gehört dazu (Groß-/Kleinschreibung bleibt).
        if tok == "z" or tok.startswith(("z:", "z=")):
            start = match.end() if tok == "z" else match.start() + 2
            note, err = clean_note(rest[start:])
            if err:
                return None, err
            changes["note"] = note
            break
        if tok == "z-":
            changes["note"] = None
            continue

        if tok in _OMNI_TOKENS:
            changes["omni"] = True
            continue
        if tok in _OUTDOOR_TOKENS:
            changes["placement"] = "outdoor"
            continue
        if tok in _INDOOR_TOKENS:
            changes["placement"] = "indoor"
            continue

        # "h 12" statt "h12": Wert steht im nächsten Wort.
        if tok in _VALUE_KEYS:
            if idx >= len(tokens):
                return None, f"Wert fehlt nach {raw}"
            tok = tok + tokens[idx].group(0).lower()
            idx += 1

        m = _HEIGHT_RE.fullmatch(tok)
        if m:
            value, err = parse_height(m.group(1))
            if err:
                return None, err
            changes["height_m"] = value
            continue
        m = _GAIN_RE.fullmatch(tok)
        if m:
            value, err = parse_gain(m.group(1) + (m.group(2) or ""))
            if err:
                return None, err
            changes["gain_dbi"] = value
            continue
        m = _BEAM_RE.fullmatch(tok)
        if m:
            value, err = parse_beam(m.group(1))
            if err:
                return None, err
            changes["beam_deg"] = value
            continue
        m = _ORIENT_RE.fullmatch(tok)
        if m:
            code, err = parse_orientation(m.group(1))
            if err:
                return None, err
            changes["orientation"] = code
            continue
        return None, f"Unbekannt: {raw[:20]}"
    if not changes:
        return None, "Keine Angabe erkannt"
    return changes, None


def _fmt_num(value: Any) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def describe_fields(fields: dict[str, Any]) -> str:
    """Einzeilige Zusammenfassung für Funk-Antworten."""
    parts = []
    if fields.get("height_m") is not None:
        parts.append(f"{_fmt_num(fields['height_m'])} m ü. Grund")
    if fields.get("gain_dbi") is not None:
        parts.append(f"{_fmt_num(fields['gain_dbi'])} dBi")
    if (fields.get("kind") or KIND_OMNI) == KIND_DIRECTIONAL:
        label = ORIENTATION_LABELS_DE.get(str(fields.get("orientation") or ""), "?")
        parts.append(f"Richtantenne {_fmt_num(fields.get('beam_deg') or 0)}° nach {label}")
    else:
        parts.append("Rundstrahler")
    if fields.get("placement") == "outdoor":
        parts.append("Outdoor")
    elif fields.get("placement") == "indoor":
        parts.append("Indoor")
    return " · ".join(parts)


def _missing_hint(fields: dict[str, Any]) -> str:
    missing = []
    if fields.get("height_m") is None:
        missing.append("h Höhe")
    if fields.get("gain_dbi") is None:
        missing.append("g Gewinn")
    if fields.get("placement") is None:
        missing.append("o/i Platzierung")
    return ("Fehlt noch: " + ", ".join(missing)) if missing else ""


def usage() -> str:
    return (
        "📡 Antenne pflegen (per DM):\n"
        "ant h12 g5,5 o\n"
        "h Höhe ü. Grund (m) · g Gewinn (dBi) · o/i Outdoor/Indoor\n"
        "Richtantenne: w60 a270 (Öffnung °, Richtung ° oder N/NO/O/SO…)\n"
        "r Rundstrahler · z Text = Zusatzinfo\n"
        "ant = Status · ant del = löschen · ant web = Web-Code"
    )


def format_status(node_id: int) -> str:
    entry = get_entry(node_id)
    hex_id = node_hex(node_id)
    if entry is None:
        return (
            f"📡 Für {hex_id} sind keine Antennendaten hinterlegt.\n"
            "Eintragen per DM, z. B.: ant h12 g5 o\n"
            "Hilfe: ant ? · Web: ant web"
        )
    lines = [f"📡 Antenne {hex_id}:", describe_fields(entry)]
    if entry.get("note"):
        lines.append(f"Info: {entry['note']}")
    missing = _missing_hint(entry)
    if missing:
        lines.append(missing)
    lines.append("Ändern: ant h.. g.. · Hilfe: ant ?")
    return "\n".join(lines)


def _saved_message(node_id: int, fields: dict[str, Any]) -> str:
    lines = [f"✅ Antenne {node_hex(node_id)} gespeichert:", describe_fields(fields)]
    if fields.get("note"):
        lines.append(f"Info: {fields['note']}")
    height = fields.get("height_m")
    if height is not None and float(height) > HEIGHT_HINT_ABOVE_M:
        lines.append(f"⚠️ {_fmt_num(height)} m: gemeint ist die Höhe über Grund, nicht über NN.")
    missing = _missing_hint(fields)
    if missing:
        lines.append(missing)
    return "\n".join(lines)


def public_page_url() -> str:
    base = (getattr(_settings(), "web_admin_public_url", "") or "").strip().rstrip("/")
    if not base:
        return ""
    return f"{base}{PUBLIC_PAGE_PATH}"


def handle_antenna_command(
    message: str,
    message_from_id: int,
    deviceID: int = 1,
    *,
    is_dm: bool = True,
) -> str:
    """``ant`` für die sendende Node auswerten. Änderungen nur per DM."""
    if not is_enabled():
        return "🤖 Antennenpflege ist deaktiviert."
    initialize_antenna_database()
    nid = int(message_from_id)
    text = (message or "").strip()

    m = _CMD_RE.search(text)
    rest = text[m.end():].strip() if m else ""
    if m and m.group(1) and not rest:
        return usage()
    if not rest:
        return format_status(nid)

    first = rest.split()[0].lower()
    if first in _HELP_TOKENS:
        return usage()
    if first == "status":
        return format_status(nid)

    if not is_dm:
        return "Antennenpflege nur per DM — schreib mir direkt:\nant ?"

    if first in _WEB_TOKENS:
        code, err = issue_web_code(nid)
        if err:
            return err
        mins = max(1, int(WEB_CODE_TTL_SEC // 60))
        lines = [
            f"Antennen-Code: {code}",
            f"{mins} Min., einmalig.",
            "Webseite → Menü Antenne",
        ]
        url = public_page_url()
        if url:
            lines.append(url)
        return "\n".join(lines)

    if first in _DELETE_TOKENS:
        if delete_entry(nid):
            kick_sync()
            return f"🗑️ Antennendaten für {node_hex(nid)} gelöscht."
        return f"Für {node_hex(nid)} sind keine Antennendaten hinterlegt."

    changes, err = parse_command_args(rest)
    if err:
        return f"❌ {err}\nHilfe: ant ?"
    fields, err = merge_changes(get_entry(nid), changes or {})
    if err or fields is None:
        return f"❌ {err}\nHilfe: ant ?"
    save_entry(nid, fields, source="rf")
    kick_sync()
    return _saved_message(nid, fields)


# ---------------------------------------------------------------------------
# Portal: Formular
# ---------------------------------------------------------------------------


def apply_web_form(node_id: int, form: dict[str, Any]) -> tuple[bool, str]:
    """Vollständiges Formular aus /antenne prüfen und speichern."""
    errors: list[str] = []
    fields = _empty_fields()

    raw = str(form.get("height_m") or "").strip()
    if raw:
        fields["height_m"], err = parse_height(raw)
        if err:
            errors.append(err)
    raw = str(form.get("gain_dbi") or "").strip()
    if raw:
        fields["gain_dbi"], err = parse_gain(raw)
        if err:
            errors.append(err)

    kind = str(form.get("kind") or KIND_OMNI).strip().lower()
    if kind not in (KIND_OMNI, KIND_DIRECTIONAL):
        errors.append("Antennenart: Rundstrahler oder Richtantenne")
    elif kind == KIND_DIRECTIONAL:
        fields["kind"] = KIND_DIRECTIONAL
        fields["beam_deg"], err = parse_beam(form.get("beam_deg"))
        if err:
            errors.append("Richtantenne braucht einen " + err)
        fields["orientation"], err = parse_orientation(form.get("orientation"))
        if err:
            errors.append("Richtantenne braucht eine Ausrichtung")

    placement = str(form.get("placement") or "").strip().lower()
    if placement:
        if placement not in PLACEMENTS:
            errors.append("Platzierung: Indoor oder Outdoor")
        else:
            fields["placement"] = placement

    fields["note"], err = clean_note(form.get("note"))
    if err:
        errors.append(err)

    if errors:
        return False, " · ".join(errors)
    if fields_are_empty(fields):
        return False, (
            "Bitte mindestens Höhe, Gewinn, Platzierung oder eine Richtantenne eintragen. "
            "Eine Zusatzinfo allein reicht nicht."
        )
    save_entry(int(node_id), fields, source="web")
    kick_sync()
    return True, "Antennendaten gespeichert."


# ---------------------------------------------------------------------------
# Portal: Web-Code (per DM, einmalig)
# ---------------------------------------------------------------------------


def _web_code_hmac_key() -> bytes:
    secret = (getattr(_settings(), "web_admin_secret_key", "") or "").strip()
    if not secret:
        secret = "hessenbot-antenna-web"
    return secret.encode("utf-8")


def hash_web_code(code: str) -> str:
    return hmac.new(_web_code_hmac_key(), str(code).encode("ascii"), hashlib.sha256).hexdigest()


def issue_web_code(node_id: int) -> tuple[Optional[str], Optional[str]]:
    """Einmal-Code für /antenne erzeugen. Rückgabe (code, fehler)."""
    initialize_antenna_database()
    nid = int(node_id)
    now = time.time()
    conn = _connect()
    try:
        conn.execute("DELETE FROM antenna_web_codes WHERE expires_ts < ?", (now,))
        row = conn.execute(
            "SELECT created_ts FROM antenna_web_codes WHERE node_id=?", (nid,)
        ).fetchone()
        if row and (now - float(row[0])) < WEB_CODE_MIN_INTERVAL_SEC:
            conn.commit()
            wait = int(WEB_CODE_MIN_INTERVAL_SEC - (now - float(row[0]))) + 1
            return None, f"Bitte {wait}s warten, dann ant web erneut senden."
        code = None
        digest = None
        for _ in range(48):
            candidate = f"{secrets.randbelow(10 ** WEB_CODE_DIGITS):0{WEB_CODE_DIGITS}d}"
            digest = hash_web_code(candidate)
            if not conn.execute(
                "SELECT 1 FROM antenna_web_codes WHERE code_hash=?", (digest,)
            ).fetchone():
                code = candidate
                break
        if not code or not digest:
            conn.commit()
            return None, "Kein freier Code, später erneut versuchen."
        conn.execute("DELETE FROM antenna_web_codes WHERE node_id=?", (nid,))
        conn.execute(
            """INSERT INTO antenna_web_codes (code_hash, node_id, expires_ts, fails, created_ts)
               VALUES (?, ?, ?, 0, ?)""",
            (digest, nid, now + WEB_CODE_TTL_SEC, now),
        )
        conn.commit()
        return code, None
    finally:
        conn.close()


def consume_web_code(raw: str) -> tuple[Optional[int], Optional[str]]:
    """Code einlösen. Rückgabe (node_id, fehler)."""
    from modules import web_code_brake as brake

    digits = re.sub(r"\D", "", raw or "")
    if len(digits) != WEB_CODE_DIGITS:
        return None, f"Bitte den {WEB_CODE_DIGITS}-stelligen Code aus der Bot-DM eingeben."
    if brake.redemption_paused():
        return None, brake.PAUSED_MESSAGE
    initialize_antenna_database()
    now = time.time()
    digest = hash_web_code(digits)
    invalid = "Code ungültig oder abgelaufen. Neu anfordern: ant web"
    conn = _connect()
    try:
        conn.execute("DELETE FROM antenna_web_codes WHERE expires_ts < ?", (now,))
        row = conn.execute(
            "SELECT node_id FROM antenna_web_codes WHERE code_hash=?", (digest,)
        ).fetchone()
        if not row:
            conn.commit()
            brake.record_failure()
            return None, invalid
        conn.execute("DELETE FROM antenna_web_codes WHERE code_hash=?", (digest,))
        conn.commit()
        return int(row[0]), None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Übertragung an den MQTT-Webadmin
# ---------------------------------------------------------------------------


def _node_names(node_id: int) -> tuple[Optional[str], Optional[str]]:
    """Kurz- und Langname aus der persistenten NodeDB (ohne Hex-Fallback)."""
    try:
        from modules import nodedb as ndb

        ndb._ensure_nodedb_loaded()
        short = (ndb.get_node_short_name(int(node_id)) or "").strip() or None
        long_n = (ndb.get_node_long_name(int(node_id)) or "").strip() or None
        return short, long_n
    except Exception:
        return None, None


def build_payload(entry: dict[str, Any]) -> dict[str, Any]:
    """JSON-Body für PUT /api/v1/node-antennas/:nodeId (immer der vollständige Stand)."""
    directional = (entry.get("kind") or KIND_OMNI) == KIND_DIRECTIONAL
    short, long_n = _node_names(entry["node_id"])
    updated = datetime.fromtimestamp(float(entry["updated_ts"]), tz=timezone.utc)
    return {
        "height_m": entry.get("height_m"),
        "gain_dbi": entry.get("gain_dbi"),
        "type": KIND_DIRECTIONAL if directional else KIND_OMNI,
        "beam_angle": entry.get("beam_deg") if directional else None,
        "orientation": entry.get("orientation") if directional else None,
        "placement": entry.get("placement"),
        "note": entry.get("note"),
        "short_name": short,
        "long_name": long_n,
        "source": "web" if entry.get("source") == "web" else "rf",
        "updated_at": updated.strftime("%Y-%m-%dT%H:%M:%S.") + f"{updated.microsecond // 1000:03d}Z",
    }


def _http_request(method: str, node_id: int, payload: Optional[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    """Ein Aufruf der Webadmin-API. Rückgabe (HTTP-Status, JSON). Netzfehler werfen."""
    import requests

    url = f"{_api_url()}/api/v1/node-antennas/{int(node_id) & 0xFFFFFFFF:08x}"
    response = requests.request(
        method,
        url,
        json=payload,
        headers={
            "Authorization": f"Bearer {_api_token()}",
            "Accept": "application/json",
            "User-Agent": "hessenbot-antenna",
        },
        timeout=SYNC_HTTP_TIMEOUT_SEC,
        allow_redirects=False,
    )
    try:
        data = response.json()
    except ValueError:
        data = {}
    return int(response.status_code), data if isinstance(data, dict) else {}


def _mark_sync(node_id: int, updated_ts: float, **cols: Any) -> None:
    """Sync-Spalten setzen — nur wenn der Eintrag seit dem Lesen nicht geändert wurde."""
    sets = ", ".join(f"{name}=?" for name in cols)
    conn = _connect()
    try:
        conn.execute(
            f"UPDATE antenna SET {sets} WHERE node_id=? AND updated_ts=?",
            (*cols.values(), int(node_id), float(updated_ts)),
        )
        conn.commit()
    finally:
        conn.close()


def _remove_tombstone(node_id: int, updated_ts: float) -> None:
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM antenna WHERE node_id=? AND deleted=1 AND updated_ts=?",
            (int(node_id), float(updated_ts)),
        )
        conn.commit()
    finally:
        conn.close()


def sync_entry(node_id: int) -> bool:
    """Einen Eintrag (oder Löschvermerk) übertragen. True = Webadmin ist auf diesem Stand."""
    if not sync_configured():
        return False
    row = _get_row(node_id)
    if row is None or row["sync_state"] != SYNC_PENDING:
        return row is not None and row["sync_state"] == SYNC_SYNCED
    now = time.time()
    hex_id = node_hex(node_id)
    try:
        if row["deleted"]:
            status, data = _http_request("DELETE", node_id, None)
        else:
            status, data = _http_request("PUT", node_id, build_payload(row))
    except Exception as e:
        _mark_sync(
            node_id, row["updated_ts"],
            sync_try_ts=now, sync_attempts=row["sync_attempts"] + 1,
            sync_error=f"{type(e).__name__}"[:120],
        )
        logger.warning(f"Antenna: Übertragung {hex_id} fehlgeschlagen ({type(e).__name__})")
        return False

    if status in (200, 201) and data.get("ok"):
        if row["deleted"]:
            _remove_tombstone(node_id, row["updated_ts"])
        else:
            _mark_sync(
                node_id, row["updated_ts"],
                sync_state=SYNC_SYNCED, sync_ts=now, sync_try_ts=now, sync_error=None,
                gateway_profile=1 if data.get("gateway_profile") else 0,
            )
        logger.info(f"Antenna: {hex_id} an Webadmin übertragen")
        return True

    detail = str(data.get("message") or data.get("error") or "")[:100]
    if status == 422:
        # Webadmin lehnt die Daten ab: nicht endlos wiederholen.
        _mark_sync(
            node_id, row["updated_ts"],
            sync_state=SYNC_REJECTED, sync_try_ts=now,
            sync_attempts=row["sync_attempts"] + 1, sync_error=f"422 {detail}"[:120],
        )
        logger.error(f"Antenna: Webadmin lehnt {hex_id} ab (422 {detail})")
        return False
    _mark_sync(
        node_id, row["updated_ts"],
        sync_try_ts=now, sync_attempts=row["sync_attempts"] + 1,
        sync_error=f"HTTP {status} {detail}".strip()[:120],
    )
    logger.warning(f"Antenna: Übertragung {hex_id} fehlgeschlagen (HTTP {status} {detail})")
    return False


def _retry_due(row: dict[str, Any], now: float) -> bool:
    attempts = int(row["sync_attempts"] or 0)
    if attempts <= 0:
        return True
    wait = min(_sync_interval_sec() * (2 ** min(attempts - 1, 8)), SYNC_MAX_BACKOFF_SEC)
    return (now - float(row["sync_try_ts"] or 0)) >= wait


def sync_pending(max_items: int = SYNC_BATCH) -> int:
    """Alle fälligen offenen Einträge übertragen. Rückgabe: Anzahl erfolgreicher."""
    if not sync_configured():
        return 0
    initialize_antenna_database()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM antenna WHERE sync_state='pending' ORDER BY updated_ts ASC LIMIT ?",
            (int(max_items),),
        ).fetchall()
    finally:
        conn.close()
    now = time.time()
    done = 0
    with _sync_lock:
        for raw in rows:
            row = _row_to_entry(raw)
            if not row or not _retry_due(row, now):
                continue
            if sync_entry(row["node_id"]):
                done += 1
    return done


def kick_sync() -> None:
    """Übertragung im Hintergrund anstoßen (blockiert weder Funk-Antwort noch Web-Request)."""
    global _sync_thread, _sync_running, _sync_again
    if not sync_configured():
        return
    with _kick_lock:
        if _sync_running:
            # Der laufende Durchgang hat seine Liste schon gelesen: danach direkt noch einer,
            # sonst wartet diese Änderung bis zum nächsten sync_tick.
            _sync_again = True
            return
        _sync_running = True
        _sync_again = False
        thread = threading.Thread(target=_sync_worker, name="antenna-sync", daemon=True)
        _sync_thread = thread
    try:
        thread.start()
    except RuntimeError as e:
        with _kick_lock:
            _sync_running = False
        logger.error(f"Antenna: Sync-Thread nicht gestartet: {e}")


def _sync_worker() -> None:
    """Offene Einträge übertragen; wiederholen, solange währenddessen neu angestoßen wurde."""
    global _sync_running, _sync_again
    while True:
        try:
            sync_pending()
        except Exception as e:
            logger.error(f"Antenna: Sync-Lauf abgebrochen: {e}")
        with _kick_lock:
            if not _sync_again:
                _sync_running = False
                return
            _sync_again = False


def wait_for_sync(timeout: float = 2.0) -> None:
    """Kurz auf einen laufenden Sync warten (Portal: Status direkt nach dem Speichern)."""
    thread = _sync_thread
    if thread is not None and thread.is_alive():
        thread.join(max(0.0, float(timeout)))


def sync_tick() -> None:
    """Aus der Watchdog-Schleife: offene Einträge im konfigurierten Takt erneut versuchen."""
    global _last_tick_ts
    if not is_enabled() or not sync_configured():
        return
    now = time.time()
    if now - _last_tick_ts < _sync_interval_sec():
        return
    _last_tick_ts = now
    kick_sync()
