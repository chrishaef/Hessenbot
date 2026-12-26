"""Antworten für !warning aus dem lokalen Bestand.

Alles hier kommt ohne Internet aus. Keine Antwort behauptet, es gebe keine
Warnung, wenn der Empfang unbekannt oder die Daten alt sind: Der Stand der
Quelle steht immer dabei.
"""

from __future__ import annotations

import json
import re
from typing import List, Optional

from . import geo, message
from .core import SHORT_ID_PATTERN
from .util import local_hm, utf8_len

STATE_WORDS = {
    "active": "aktiv",
    "updated": "aktualisiert",
    "official_all_clear": "Entwarnung",
    "expired": "abgelaufen",
    "unknown": "Stand unbekannt",
}
DETAIL_PAGE_BYTES = 170
# Die Kurzfassung nennt höchstens so viele Byte des Textes; der Rest steht in !warning details <ID>.
SUMMARY_BODY_BYTES = 300

HELP = (
    "🤖 !warning — Warnungen für den Standort (NINA/Katwarn/DWD und lokal empfangene DAB+-Warnungen).\n"
    "!warning Friedberg · !warning Wetteraukreis · !warning 50.34 8.76 · !warning JO40AA\n"
    "!warning <ID> — Kurzfassung · !warning details <ID> — Originaltext (DM)\n"
    "!warning status — Zustand der Quellen"
)


def parse(args: str):
    """(aktion, kurz_id, seite) oder None, wenn es eine Orts-/Standortabfrage ist."""
    words = (args or "").replace("?", " ").split()
    if not words:
        return None
    first = words[0].casefold()
    if first == "status" and len(words) == 1:
        return "status", "", 1
    if first in ("details", "detail") and len(words) >= 2 and SHORT_ID_PATTERN.match(words[1].upper()):
        page = int(words[2]) if len(words) > 2 and words[2].isdigit() else 1
        return "details", words[1].upper(), max(1, page)
    if len(words) == 1 and SHORT_ID_PATTERN.match(words[0].upper()):
        return "short", words[0].upper(), 1
    return None


def handle(hub, args: str, is_dm: bool) -> Optional[str]:
    """Antworttext oder None, wenn der Befehl keine lokale Abfrage ist."""
    parsed = parse(args)
    if parsed is None:
        return None
    action, short_id, page = parsed
    if action == "status":
        return status_text(hub)
    view = hub.incident_by_short_id(short_id)
    # Über Funk gibt es nur echte Warnungen. Replay- und Simulationsdaten stehen allein im ACP.
    if view is None or view["mode"] != "live":
        return None if action == "short" else f"Warnung {short_id} ist lokal nicht bekannt."
    if action == "short":
        return summary_text(hub, view)
    if not is_dm:
        return f"Originaltext nur per DM: !warning details {short_id}"
    return details_text(view, page)


def district_lines(hub, district) -> List[str]:
    """Lokal empfangene DAB+-Warnungen, deren Gebiet einen Kreis berührt."""
    lines: List[str] = []
    for view in hub.current_incidents():
        primary = view["primary"] or {}
        if view["online"]:
            continue
        geometry = json.loads(primary["geometry"]) if primary.get("geometry") else None
        if primary.get("area_scope") == "coded" and geometry:
            # Reicht der Aufwand nicht, wird die Warnung genannt statt verschwiegen.
            effort = geo.Effort(geo.MAX_OVERLAP_EFFORT)
            if not any(district.touches(ring, effort=effort) for ring in geo.rings_of(geometry) if len(ring) >= 4):
                continue
            where = view["area_label"]
        elif primary.get("area_scope") == "ensemble":
            where = f"{view['area_label']} (Ausdehnung nicht übertragen)"
        else:
            where = "Gebiet unbekannt"
        lines.append(_local_line(view, where))
    reception = hub.reception_summary()
    if lines:
        lines.append(f"Details: !warning <ID>. {reception}.")
    else:
        lines.append(f"Keine DAB+-Warnung für {district.title} im lokalen Bestand. {reception}.")
    return lines


def _local_line(view: dict, where: str) -> str:
    primary = view["primary"] or {}
    text = message.normalize_text(primary.get("text")) or "Warnsignal ohne Text"
    if utf8_len(text) > 90:
        text = paginate(text, 86)[0] + " …"
    return (f"📻 {view['source_label']} {view['short_id']}{_flags(view)}: {text} [{where}] "
            f"Stand {local_hm(view['last_observed_at'])}")


def _flags(view: dict) -> str:
    flags = []
    if view["mode"] != "live":
        flags.append("TESTDATEN")
    primary = view["primary"] or {}
    if view["test"]:
        flags.append("TEST")
    elif primary.get("test_status") == "unknown":
        flags.append("Teststatus unklar")
    return (" " + " ".join(f"[{f}]" for f in flags)) if flags else ""


def summary_body(text: str, short_id: str, max_bytes: int = SUMMARY_BODY_BYTES) -> str:
    """Anfang eines Textes für die Kurzfassung: ganze Sätze bis max_bytes, dann der Verweis auf die Details.

    Ein Text, der passt, bleibt unverändert. Die Antwort auf !warning <ID> geht über Funk;
    ihr Umfang darf nicht von der Länge des gespeicherten Textes abhängen.
    """
    if utf8_len(text) <= max_bytes:
        return text
    kept: List[str] = []
    for sentence in message.split_sentences(text):
        if utf8_len(" ".join(kept + [sentence])) > max_bytes:
            break
        kept.append(sentence)
    start = " ".join(kept) if kept else paginate(text, max_bytes)[0]    # kein Satz passt: an einer Wortgrenze
    return f"{start} … weiter: !warning details {short_id}"


def summary_text(hub, view: dict) -> str:
    primary = view["primary"] or {}
    area = view["area_label"] or "Gebiet unbekannt"
    head = f"{view['source_label']} {view['short_id']}{_flags(view)}: {STATE_WORDS.get(view['state'], view['state'])}"
    text = message.normalize_text(primary.get("text"))
    if not text:
        body = "Warnsignal ohne Text empfangen, Inhalt nicht bekannt."
    else:
        body = summary_body(text, view["short_id"])
        if primary.get("content_status") != "complete":
            body += " (Text evtl. unvollständig)"
    foot = f"{area} · Stand {local_hm(view['last_observed_at'])} · {view['state_note']}"
    return f"{head}\n{body}\n{foot}"


def details_text(view: dict, page: int) -> str:
    primary = view["primary"] or {}
    text = message.normalize_text(primary.get("text"))
    if not text:
        return f"{view['short_id']}: kein Text empfangen (nur Warnsignal). Mehr im lokalen Portal."
    pages = paginate(text, DETAIL_PAGE_BYTES)
    page = min(page, len(pages))
    more = f" · weiter: !warning details {view['short_id']} {page + 1}" if page < len(pages) else ""
    origin = {"dls": "DLS", "journaline": "Journaline", "audio_transcript": "Audio-Transkript"}.get(
        primary.get("text_origin") or "", view["source_label"] if view.get("online") else "DAB")
    return f"{view['short_id']} {page}/{len(pages)} ({origin}): {pages[page - 1]}{more}"


def paginate(text: str, max_bytes: int) -> List[str]:
    """Text an Wortgrenzen in Seiten mit höchstens max_bytes teilen."""
    pages: List[str] = []
    current = ""
    for word in text.split(" "):
        attempt = f"{current} {word}".strip()
        if utf8_len(attempt) <= max_bytes:
            current = attempt
            continue
        if current:
            pages.append(current)
        while utf8_len(word) > max_bytes:  # sehr langes Wort: hart teilen, aber zeichenweise
            cut = len(word)
            while utf8_len(word[:cut]) > max_bytes:
                cut -= 1
            pages.append(word[:cut])
            word = word[cut:]
        current = word
    if current:
        pages.append(current)
    return pages or [""]


def online_text(hub) -> str:
    ok = hub.store.get_meta("online_last_ok")
    error = hub.store.get_meta("online_last_error")
    if error and error > ok:
        return f"Online (NINA/DWD) nicht erreichbar seit {local_hm(error)}"
    if ok:
        return f"Online (NINA/DWD) zuletzt ok {local_hm(ok)}"
    return "Online (NINA/DWD): noch keine Abfrage"


def status_text(hub) -> str:
    current = hub.current_incidents()
    tests = [g for g in hub.gateway_views() if g.get("last_function_test_at")]
    chain = ""
    if tests:
        latest = max(g["last_function_test_at"] for g in tests)
        chain = f" Letzter ASA-Funktionstest {local_hm(latest)}."
    blocked = " Aussendung gesperrt." if hub.dispatcher.blocked() else ""
    return (
        f"Warnquellen: {hub.reception_summary()}.{chain} {online_text(hub)}. "
        f"Lokal {len(current)} Warnung(en) im Bestand. Modus {hub.config.mode}.{blocked}"
    )


def location_lines(hub, lat: float, lon: float) -> List[str]:
    """Lokal empfangene Warnungen für einen Standort, mit Stand der Quelle.

    Eine Warnung zählt, wenn der Standort im signalisierten Gebiet liegt. Ist
    das Gebiet nicht bekannt (ganzes Sendegebiet, unbekannt), wird sie mit
    diesem Hinweis genannt statt verschwiegen.
    """
    lines: List[str] = []
    for view in hub.current_incidents():
        primary = view["primary"] or {}
        if view["online"]:
            continue  # Onlinewarnungen nennt die bestehende Abfrage für den Standort
        geometry = json.loads(primary["geometry"]) if primary.get("geometry") else None
        if primary.get("area_scope") == "coded" and geometry:
            if not geo.point_in_geometry(lat, lon, geometry):
                continue
            where = view["area_label"]
        elif primary.get("area_scope") == "ensemble":
            where = f"{view['area_label']} (Ausdehnung nicht übertragen)"
        else:
            where = "Gebiet unbekannt"
        lines.append(_local_line(view, where))
    reception = hub.reception_summary()
    if lines:
        lines.append(f"Details: !warning <ID>. {reception}.")
    else:
        lines.append(f"Keine DAB+-Warnung für den Standort im lokalen Bestand. {reception}.")
    return lines


def strip_command(text: str, tokens=("warning",)) -> str:
    """Den Teil nach dem Befehlswort zurückgeben ("!warning W7F2" → "W7F2")."""
    pattern = r"(?:^|\s)[!/]?(?:" + "|".join(re.escape(t) for t in tokens) + r")\b[?]?(.*)$"
    match = re.search(pattern, text or "", flags=re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""
