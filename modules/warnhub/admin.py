"""Seiten der Warnungsverwaltung im ACP (reines HTML, ohne externe Abhängigkeiten).

render() liefert den Seiteninhalt, apply() führt eine Aktion aus einem Formular
aus. Alles, was von einem Gateway stammt, wird vor der Ausgabe maskiert.

Ein AUX-Kurztext aus mehreren Funknachrichten erscheint als ein Sendeauftrag: Original und
Nachrichten stehen nebeneinander; freigegeben, zurückgenommen oder verworfen wird immer das
Ergebnis als Ganzes.

Rechte: Ansehen = Lesezugriff auf den Bereich "Warnungen", Freigeben und
Bearbeiten = Schreibzugriff. Quellen, Tokens, Betriebsmodus und Sperre
verlangen zusätzlich den Bereich "Warnungen: Quellen & Sperre".
"""

from __future__ import annotations

import json
import logging
import re
from html import escape
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from . import geo
from .config import (DWD_MIN_CHOICES, MODES, ONLINE_SOURCES, ROUTE_KEYS, ROUTE_SOURCES, SEVERITY_LABELS,
                     split_aux_methods)
from .util import age_seconds, local_hm, utf8_len

logger = logging.getLogger("warnhub")

STATE_LABELS = {
    "active": ("aktiv", "danger"),
    "updated": ("aktualisiert", "danger"),
    "official_all_clear": ("amtliche Entwarnung", "success"),
    "expired": ("abgelaufen", "secondary"),
    "unknown": ("Stand unbekannt", "secondary"),
}
RELEVANCE_LABELS = {
    geo.INTERSECTS: "berührt die Zielregion",
    geo.OUTSIDE: "außerhalb der Zielregion",
    geo.ENSEMBLE: "ganzes Sendegebiet (Ausdehnung nicht übertragen)",
    geo.UNKNOWN: "Gebiet unbekannt",
}
CANDIDATE_STATES = {
    "shadow": "nur Vergleich (Test-/Replay-Daten)",
    "candidate": "berechnet (Schattenbetrieb)",
    "held": "wartet auf Prüfung",
    "approved": "freigegeben, wartet auf Versand",
    "attempted": "an Funk übergeben",
    "sending": "Versand läuft",
    "accepted_by_transport": "vom Funkzugang angenommen",
    "failed": "Übergabe fehlgeschlagen",
    "uncertain": "Ausgang unbekannt",
    "aborted": "abgebrochen",
    "superseded": "ersetzt",
    "cancelled": "verworfen",
}
REASONS = {
    "partial": "gekürzt (Teilinfo)",
    "critical_omission": "kritische Aussage fehlt in der Kurzfassung",
    "test": "Testwarnung",
    "test_status_unknown": "Teststatus unklar",
    "all_clear_needs_review": "Entwarnung (nach früherer Regel angehalten)",
    "kind_unknown": "Art der Meldung unbekannt",
    "area_ensemble_scope": "gilt fürs ganze Sendegebiet, Ausdehnung unbekannt",
    "area_unknown": "Gebiet unbekannt",
    "area_partial": "Gebiet unvollständig empfangen",
    "content_partial": "Text unvollständig",
    "content_unknown": "Vollständigkeit des Textes unbekannt",
    "content_absent": "kein Text",
    "time_uncertain": "Zeit des Gateways unsicher",
    "time_in_future": "Zeitstempel liegt in der Zukunft",
    "stale_event": "älter als maxAgeMin (nachgeliefert oder lief schon, als der Kanal angehakt wurde)",
    "approval_expired": "Freigabe abgelaufen",
    "no_channel": "kein Zielkanal konfiguriert",
    "possible_duplicate": "mögliche Dublette einer anderen Warnung",
    "already_broadcast_online": "über Onlinequelle bereits gesendet",
    "method_not_released": "Verfahren nicht für Automatik freigegeben",
    "over_budget": "über dem Bytebudget",
    "manual_edit": "vom Betreiber bearbeitet",
    "signal_info": "Hinweis auf Signal ohne Text",
    "newer_revision": "neuerer Stand liegt vor",
    "sibling_sent": "andere Fassung wurde gesendet",
    "facts_already_sent": "Inhalt wurde bereits gesendet",
    "revoked": "Freigabe zurückgenommen",
    "edited": "bearbeitet",
    "restart_during_send": "Neustart während der Übergabe",
    "mode_replay": "Replay-Daten",
    "mode_simulation": "Simulationsdaten",
    "channel_manual": "dieser Kanal sendet nur nach Freigabe",
    "channel_unrouted": "Quelle in diesem Kanal abgewählt",
    "already_sent_from_other_source": "dieselbe Warnung geht in diesem Kanal schon über eine andere Quelle raus",
    "all_clear_other_source": "Entwarnung aus anderer Quelle als die Warnung",
    "gateway_budget": "Gateway hat das Stundenkontingent für automatische Aussendungen erreicht",
    "gateway_disabled": "Gateway wurde gesperrt oder gelöscht",
    # Kurztexte (AUX) und Sendeaufträge aus mehreren Nachrichten
    "incomplete": "als unvollständig gemeldet",
    "status_over_budget": "Processor meldet: passt nicht in die erlaubten Nachrichten",
    "critical_omissions": "kritische Auslassungen gemeldet",
    "parts_needed": "mehr Nachrichten nötig als geliefert",
    "model_generated": "Sprachmodell beteiligt: nur nach Freigabe",
    "multipart_disabled": "Mehrteil-Versand ist ausgeschaltet ([warnings] multipart)",
    "parts_summary_mismatch": "erste Nachricht weicht von summary ab",
    "empty_part": "eine Nachricht ist leer",
    "too_many_parts": "mehr Nachrichten als erlaubt (maxParts)",
    "part_over_budget": "eine Nachricht passt mit dem Präfix des Bots nicht ins Bytebudget",
    "format": "unzulässige Zeichen oder Zeilenumbrüche",
    "no_summary": "kein Kurztext",
    "byte_count_wrong": "gemeldete Bytezahl stimmt nicht",
    "hash_mismatch": "Hash passt nicht zum gespeicherten Original",
    "revision_mismatch": "Revision passt nicht zum Ereignis",
    "stale_revision": "zu einer überholten Revision gerechnet",
    "evidence_span_out_of_range": "Belegstelle liegt außerhalb des Originals",
    "original_missing": "Original nicht eingetroffen",
    "text_changed": "Originaltext hat sich geändert",
    "kind_or_test_status_changed": "Art oder Teststatus der Warnung haben sich geändert",
    "all_clear_received": "Entwarnung liegt vor",
    "kill_switch": "Aussendung wurde gesperrt",
    "sending_disabled": "Betriebsmodus lässt keine Aussendung mehr zu",
    "mode_not_live": "Test-/Replay-Daten",
    "source_gone": "Warnung nicht mehr gespeichert",
    "part_already_handed_over": "Nachricht wurde schon einmal übergeben",
    "cancelled": "vom Betreiber abgebrochen",
}
ENRICHMENT_STATES = {
    "valid": "gültig, Verfahren freigegeben",
    "review": "formal gültig, nur manuell",
    "incomplete": "unvollständig",
    "unused": "nicht verwendet",
    "rejected": "abgelehnt",
    "stale": "überholt",
    "parked": "wartet auf Original",
}
LINK_REASONS = {
    "new": "eigener Vorfall",
    "same_transmission": "dieselbe Aussendung über ein weiteres Gateway",
    "incident_followup": "Folgemeldung (Update/Repeat) desselben Vorfalls",
    "identical_repeat": "Wiederholung mit gleichem Gebiet",
    "continuation_hint": "Fortsetzung laut Gateway",
    "split_text_differs": "abgetrennt: gleiche Signalisierung, anderer Text",
    "cap_identifier": "dieselbe amtliche Kennung, ähnlicher Text und überlappendes Gebiet",
    "split_cap_differs": "abgetrennt: gleiche amtliche Kennung, anderer Inhalt",
}


# Ein Vorfall kann sehr viele Meldungen sammeln (der ASA-Funktionstest wiederholt sich alle fünf Minuten).
MAX_SOURCES_SHOWN = 25
MAX_REVISION_SOURCES = 5


def _e(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def _badge(text: str, tone: str = "secondary") -> str:
    return f'<span class="badge text-bg-{tone}">{_e(text)}</span>'


def _reasons(raw: Optional[str]) -> str:
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        items = []
    return ", ".join(_e(REASONS.get(r, r)) for r in items) or "—"


def _form(url: str, csrf: str, action: str, fields: Dict[str, Any], label: str, tone: str = "outline-secondary",
          confirm: str = "") -> str:
    hidden = "".join(f'<input type="hidden" name="{_e(k)}" value="{_e(v)}">' for k, v in fields.items())
    onsubmit = f' onsubmit="return confirm(\'{_e(confirm)}\')"' if confirm else ""
    return (
        f'<form method="post" action="{_e(url)}" class="d-inline"{onsubmit}>'
        f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
        f'<input type="hidden" name="action" value="{_e(action)}">{hidden}'
        f'<button class="btn btn-sm btn-{tone}" type="submit">{_e(label)}</button></form>'
    )


def _section(name: str, build) -> str:
    """Einen datenabhängigen Abschnitt darstellen.

    Was ein Gateway liefert, kann die Darstellung zum Scheitern bringen. Das darf nie die
    ganze Seite kosten: Sperre, Betriebsmodus und Gateway-Verwaltung müssen erreichbar bleiben.
    """
    try:
        return build()
    except Exception:
        logger.exception("warnhub: ACP-Abschnitt „%s“ nicht darstellbar", name)
        return (f'<p class="alert alert-warning">Abschnitt nicht darstellbar: {_e(name)}. '
                "Einzelheiten stehen im Log des Bots.</p>")


def _nav(url: str, view: str) -> str:
    items = [("overview", "Übersicht"), ("channels", "Kanäle"), ("list", "Warnungen"),
             ("queue", "Sendeschlange"), ("logs", "Protokolle")]
    links = "".join(
        f'<a class="btn btn-sm {"btn-success" if key == view else "btn-outline-secondary"} me-1" '
        f'href="{_e(url)}?view={key}">{label}</a>' for key, label in items
    )
    return f'<div class="mb-3">{links}</div>'


def not_enabled_html() -> str:
    return (
        '<div class="p-4"><p class="alert alert-info">Der Warnspeicher ist ausgeschaltet. Einschalten mit '
        "<code>[warnings] enabled = True</code> in <code>config.ini</code>, danach den Bot neu starten. "
        "Einrichtung: <code>docs/dab-warnungen.md</code>.</p></div>"
    )


# --------------------------------------------------------------------------- Seiten


def render(hub, args: Dict[str, str], *, csrf: str, url: str, can_write: bool, can_admin: bool,
           notice: str = "", channels: Optional[List[Tuple[int, str]]] = None,
           hints: Optional[List[str]] = None, portal_url: str = "") -> str:
    """channels: (Nummer, Name) der Kanäle des Funkgeräts; hints: Hinweise des Bots zur Einrichtung;
    portal_url: Adresse, unter der das Webportal gerade aufgerufen wird (für die Anzeige des Ingest)."""
    view = args.get("view") or ("detail" if args.get("id") else "overview")
    channels = channels or [(i, f"Kanal {i}") for i in range(8)]
    parts = ['<div class="p-3">', _nav(url, view)]
    if notice:
        parts.append(notice)
    for hint in hints or []:
        parts.append(f'<p class="alert alert-warning">{_e(hint)}</p>')
    if view == "channels":
        parts.append(_section("Kanäle", lambda: _channels(hub, csrf, url, can_admin, channels)))
    elif view == "detail":
        parts.append(_section("Warnung", lambda: _detail(hub, args.get("id", ""), csrf, url, can_write)))
    elif view == "list":
        parts.append(_section("Warnungen", lambda: _list(hub, args, url)))
    elif view == "queue":
        parts.append(_section("Sendeschlange", lambda: _queue(hub, csrf, url, can_write)))
    elif view == "logs":
        parts.append(_section("Protokolle", lambda: _logs(hub)))
    else:
        parts.append(_overview(hub, csrf, url, can_admin, channels, portal_url))
    parts.append("</div>")
    return "".join(parts)


def _routes_summary(hub, channels: List[Tuple[int, str]]) -> str:
    names = dict(channels)
    labels = dict(ROUTE_SOURCES)
    routes, autos, levels = hub.dispatcher.routes(), hub.dispatcher.autos(), hub.dispatcher.dwd_mins()
    choices = dict(DWD_MIN_CHOICES)
    parts = []
    for channel in sorted(routes):
        sources = ", ".join(
            labels[k] + (f" {choices[levels[channel]]}" if k == "dwd" and levels.get(channel, 1) > 1 else "")
            for k in ROUTE_KEYS if k in routes[channel])
        mode = "ohne Freigabe" if channel in autos else "nach Freigabe"
        parts.append(f"{_e(names.get(channel, f'Kanal {channel}'))} ({channel}): {_e(sources)} "
                     f"<small class=\"text-muted\">{mode}</small>")
    return "<br>".join(parts) or "keiner — es wird nichts gesendet"


def _channels(hub, csrf: str, url: str, can_admin: bool, channels: List[Tuple[int, str]]) -> str:
    """Übersicht: welche Quelle in welchem Kanal ausgespielt wird."""
    routes, autos, levels = hub.dispatcher.routes(), hub.dispatcher.autos(), hub.dispatcher.dwd_mins()
    known = dict(channels)
    for channel in routes:  # angehakte Kanäle bleiben sichtbar, auch wenn das Funkgerät sie gerade nicht nennt
        known.setdefault(channel, f"Kanal {channel}")
    disabled = "" if can_admin else " disabled"
    head = "".join(f'<th class="text-center">{_e(label)}</th>' for _key, label in ROUTE_SOURCES)
    rows = []
    for channel in sorted(known):
        cells = ""
        for key, label in ROUTE_SOURCES:
            ticked = key in routes.get(channel, set())
            if key == "dwd":
                # Wetterwarnungen: statt eines Hakens die Mindeststufe
                current = levels.get(channel, 1) if ticked else 0
                options = "".join(
                    f'<option value="{value}"{" selected" if value == current else ""}>{_e(text)}</option>'
                    for value, text in DWD_MIN_CHOICES)
                cells += (f'<td class="text-center"><select class="form-select form-select-sm w-auto d-inline" '
                          f'name="dwd_{channel}" aria-label="{_e(label)} in {_e(known[channel])}"{disabled}>'
                          f"{options}</select></td>")
                continue
            cells += (f'<td class="text-center"><input class="form-check-input" type="checkbox" '
                      f'name="r_{channel}_{key}" aria-label="{_e(label)} in {_e(known[channel])}"'
                      f'{" checked" if ticked else ""}{disabled}></td>')
        rows.append(
            f"<tr><th>{_e(known[channel])} <small class=\"text-muted\">({channel})</small></th>{cells}"
            f'<td class="text-center"><input class="form-check-input" type="checkbox" name="auto_{channel}" '
            f'aria-label="ohne Freigabe in {_e(known[channel])}"'
            f'{" checked" if channel in autos else ""}{disabled}></td></tr>')
    wanted = hub.online_sources_wanted()
    poll = (f"Onlinequellen werden alle {hub.config.online_poll_min} Minuten abgefragt."
            if wanted and hub.config.online_poll_min > 0 else
            "Onlinequellen werden nicht laufend abgefragt, solange keine in einem Kanal angehakt ist.")
    out = [
        '<p>Ein Haken heißt: Warnungen dieser Quelle werden in diesem Kanal ausgespielt. Ohne Haken bleibt die '
        "Quelle für den Kanal stumm; gespeichert und angezeigt wird trotzdem alles.</p>",
        f'<form method="post" action="{_e(url)}">'
        f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
        '<input type="hidden" name="action" value="save_routes">'
        '<div class="table-responsive"><table class="table table-sm align-middle w-auto">'
        f'<thead><tr><th>Kanal</th>{head}<th class="text-center">ohne Freigabe senden</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>',
    ]
    if can_admin:
        out.append('<button class="btn btn-success" type="submit">Übersicht speichern</button>')
    else:
        out.append('<p class="small text-muted">Ändern darf, wer „Warnungen: Quellen &amp; Sperre“ schreiben darf.</p>')
    out.append("</form>")
    out.append(
        '<ul class="small text-muted mt-3">'
        f"<li>Betriebsmodus ist <strong>{_e(hub.config.mode)}</strong>: {_e(_mode_hint(hub.config.mode))}.</li>"
        "<li>„ohne Freigabe senden“ wirkt nur im Modus <code>automatic</code>. Dann geht in diesem Kanal alles "
        "von selbst raus, was für ihn angehakt ist, gleich welcher Art: Warnung, Update, Entwarnung, Testwarnung. "
        "Gehalten wird nur, was unklar, unvollständig, älter als maxAgeMin oder schon gesendet ist. Ohne den Haken "
        "wartet in diesem Kanal jede Meldung auf Freigabe.</li>"
        "<li>Zum Einführen: einen Testkanal anhaken und dort ohne Freigabe senden lassen; die öffentlichen "
        "Kanäle bleiben leer oder auf Freigabe.</li>"
        "<li>„DAB+ Testwarnungen“ sind Meldungen, die der Sender selbst als Test kennzeichnet. Sie gehen nur in "
        "Kanäle mit diesem Haken und tragen die Kennzeichnung TEST. Der bundesweite Funktionstest alle fünf "
        "Minuten hat keinen Text und erzeugt keine Funknachricht. Replay- und Simulationsdaten werden nie "
        "gesendet.</li>"
        "<li>„DWD Wetter“ hat statt eines Hakens eine Mindeststufe: Wetterwarnung (gelb), markantes Wetter "
        "(orange), Unwetter (rot), extremes Unwetter (violett). Hitze- und UV-Warnungen führt der DWD außerhalb "
        "dieser Stufen; sie gehen nur in Kanäle mit „alle“.</li>"
        "<li>„NINA (übrige)“ sind Meldungen der NINA-Schnittstelle, die nicht von MoWaS, Katwarn oder dem DWD "
        "stammen (zum Beispiel BIWAPP oder Hochwasserportale).</li>"
        f"<li>{_e(poll)}</li></ul>")
    return "".join(out)


def _overview(hub, csrf: str, url: str, can_admin: bool, channels: List[Tuple[int, str]],
              portal_url: str = "") -> str:
    """Übersicht. Die Schalter (Sperre, Modus, Gateways) hängen von keinem der Datenabschnitte ab."""
    out = [_section("Zustand", lambda: _overview_status(hub, url, channels, portal_url))]
    if can_admin:
        out.append(_overview_switches(hub, csrf, url))
    out.append('<h2 class="h5 mt-4">Gateways</h2>')
    out.append(_overview_gateways(hub, csrf, url, can_admin))
    if can_admin:
        out.append(
            f'<form method="post" action="{_e(url)}" class="row g-2 align-items-end mb-4">'
            f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
            '<input type="hidden" name="action" value="add_gateway">'
            '<div class="col-auto"><label class="form-label small mb-0">gateway_id</label>'
            '<input name="gateway_id" class="form-control form-control-sm" required pattern="[A-Za-z0-9][A-Za-z0-9._-]{1,62}"></div>'
            '<div class="col-auto"><label class="form-label small mb-0">Bezeichnung</label>'
            '<input name="label" class="form-control form-control-sm" maxlength="80"></div>'
            '<div class="col-auto"><button class="btn btn-sm btn-success" type="submit">Gateway anlegen</button></div>'
            "</form>"
        )
    out.append(_section("Zähler", lambda: _counters(hub)))
    return "".join(out)


def _counters(hub) -> str:
    counters = hub.store.counters()
    if not counters:
        return ""
    return ('<h2 class="h5 mt-4">Zähler</h2><p class="small">'
            + " · ".join(f"{_e(k)}: {v}" for k, v in counters.items()) + "</p>")


def _overview_status(hub, url: str, channels: List[Tuple[int, str]], portal_url: str) -> str:
    cfg = hub.config
    queue = hub.dispatcher.queue_info()
    out: List[str] = []
    if queue["blocked"]:
        out.append('<p class="alert alert-danger"><strong>Aussendung gesperrt.</strong> Empfang, Speicher und '
                   "Abfragen laufen weiter; freigegebene Meldungen bleiben liegen.</p>")
    if hub.listener.error:
        out.append(f'<p class="alert alert-danger">{_e(hub.listener.error)}</p>')
    if hub.region_error:
        out.append(f'<p class="alert alert-warning">{_e(hub.region_error)}</p>')
    released, legacy = split_aux_methods(cfg.allowed_aux_methods)
    if legacy:
        out.append('<p class="alert alert-warning"><code>allowedAuxMethods</code> enthält Einträge in der früheren '
                   f"Form: <code>{_e(', '.join(legacy))}</code>. Sie geben nichts mehr frei. Nötig ist "
                   "<code>processor_id/method@ruleset_version</code>, zum Beispiel "
                   "<code>mh-warning-shortener/block_table@0.1.0</code>.</p>")
    if cfg.multipart:
        parts_info = (f"aus mehreren Nachrichten: an, höchstens {cfg.max_parts} je Kurztext, Abstand "
                      f"{cfg.part_delay_s} s; unvollständige "
                      + ("gehen mit „+“ am Zähler raus" if cfg.send_incomplete else "warten auf Freigabe"))
    else:
        parts_info = "aus mehreren Nachrichten: aus (werden gespeichert und angezeigt, nicht gesendet)"
    out.append(
        '<table class="table table-sm w-auto"><tbody>'
        f"<tr><th>Betriebsmodus</th><td>{_badge(cfg.mode, 'primary')} "
        f"<small class=\"text-muted\">{_e(_mode_hint(cfg.mode))}</small></td></tr>"
        f"<tr><th>Sendende Instanz</th><td>{'ja' if cfg.dispatcher else 'nein (diese Instanz sendet nie)'}</td></tr>"
        f"<tr><th>Kanäle</th><td>{_routes_summary(hub, channels)}<br>"
        f"<small><a href=\"{_e(url)}?view=channels\">Übersicht ändern</a> · Budget {cfg.max_bytes} Byte je "
        f"Funknachricht</small></td></tr>"
        f"<tr><th>Zielregion</th><td>{_e(hub.region.name)} "
        f"<small class=\"text-muted\">{_e(hub.region.source)}, Toleranz {hub.region.tolerance_km:g} km</small></td></tr>"
        f"<tr><th>Onlinequellen</th><td>{_e(_online_status(hub))}</td></tr>"
        f"<tr><th>Ingest</th><td>{_ingest_info(hub, portal_url)}</td></tr>"
        f"<tr><th>Kurztexte (AUX)</th><td>ohne Freigabe: "
        f"{_e(', '.join(released)) if released else 'kein Verfahren zugelassen'}<br>"
        f"<small>{_e(parts_info)}</small></td></tr>"
        f"<tr><th>Sendeschlange</th><td>{queue['held']} zur Prüfung · {queue['approved']} freigegeben · "
        f"{queue['sending']} läuft · {queue['failed']} fehlgeschlagen · {queue['uncertain']} unklar · "
        f"{queue['sent_last_hour']} gesendet in der letzten Stunde, davon {queue['weather_last_hour']} "
        f"Wetterwarnungen (Grenze {cfg.max_per_hour or 'keine'})</td></tr>"
        "</tbody></table>"
    )
    return "".join(out)


def _overview_switches(hub, csrf: str, url: str) -> str:
    """Sperre und Betriebsmodus. Liest nur die beiden Schalter selbst, keine Daten aus Quellen."""
    cfg = hub.config
    out = ['<div class="mb-3">']
    if hub.dispatcher.blocked():
        out.append(_form(url, csrf, "unblock", {}, "Sperre aufheben", "success",
                         "Aussendung wieder zulassen?"))
    else:
        out.append(_form(url, csrf, "block", {}, "Aussendung sofort sperren", "danger"))
    options = "".join(f'<option value="{m}"{" selected" if m == cfg.mode else ""}>{m}</option>' for m in MODES)
    out.append(
        f' <form method="post" action="{_e(url)}" class="d-inline ms-3">'
        f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
        '<input type="hidden" name="action" value="set_mode">'
        f'<select name="mode" class="form-select form-select-sm d-inline w-auto">{options}</select> '
        '<button class="btn btn-sm btn-outline-secondary" type="submit">Modus setzen</button></form>'
    )
    override = hub.store.get_meta("mode_override")
    if override:
        out.append(f' <small class="text-muted">im ACP gesetzt; config.ini wird überschrieben</small> '
                   + _form(url, csrf, "reset_mode", {}, "auf config.ini zurücksetzen"))
    out.append("</div>")
    return "".join(out)


def _gateway_actions(gateway_id: str, enabled: Any, csrf: str, url: str) -> str:
    gid = {"gateway_id": gateway_id}
    return (
        _form(url, csrf, "rotate_token", gid, "Token erneuern", confirm="Der alte Token gilt sofort nicht mehr. Fortfahren?")
        + " " + (_form(url, csrf, "disable_gateway", gid, "Sperren") if enabled
                 else _form(url, csrf, "enable_gateway", gid, "Entsperren", "outline-success"))
        + " " + _form(url, csrf, "remove_gateway", gid, "Löschen", "outline-danger",
                      "Zugang löschen? Gespeicherte Warnungen bleiben erhalten.")
    )


def _gateway_cells(gw: dict) -> str:
    """Empfangszustand eines Gateways: alles hier stammt aus dessen Statusmeldung."""
    report = gw["report"] or {}
    tone = "success" if gw["reception"] == "receiving" else "warning" if gw["reception"] == "degraded" else "secondary"
    label = {"receive_unknown": "unbekannt"}.get(gw["reception"], gw["reception"])
    uptime = report.get("uptime_s")
    return (
        f"<td>{_badge(label, tone)}<br><small>{_e(gw['reception_note'])}</small></td>"
        f"<td>{_e(local_hm(gw['status_received_at'])) if gw['status_received_at'] else '—'}"
        f"{' ' + _badge('veraltet', 'warning') if gw['stale'] and gw['status_received_at'] else ''}</td>"
        f"<td>{_e(report.get('channel') or '—')} <small>{_e(report.get('ensemble_id') or '')}</small></td>"
        f"<td>{_e(report.get('snr_db') if report.get('snr_db') is not None else '—')}</td>"
        f"<td>{_e(local_hm(report.get('last_valid_fib_at')) if report.get('last_valid_fib_at') else '—')} / "
        f"{_e(local_hm(report.get('last_asa_signal_at')) if report.get('last_asa_signal_at') else '—')}</td>"
        f"<td>{_e(local_hm(gw['last_function_test_at'])) if gw.get('last_function_test_at') else '—'}</td>"
        f"<td>{_e(_duration(uptime)) if uptime is not None else '—'}</td>"
        f"<td>{_e(report.get('outbox_pending') if report.get('outbox_pending') is not None else '—')}</td>"
        f"<td><small>{_e(report.get('software_version') or '—')}</small></td>"
    )


def _overview_gateways(hub, csrf: str, url: str, can_admin: bool) -> str:
    """Tabelle der Gateways. Sperren, Löschen und Token erneuern stehen auch dann da, wenn sich

    der Zustand eines Gateways nicht darstellen lässt: Gerade dann werden sie gebraucht.
    """
    broken = '<td colspan="9"><small class="text-warning">Abschnitt nicht darstellbar (siehe Log des Bots)</small></td>'
    try:
        views = hub.gateway_views()
    except Exception:
        logger.exception("warnhub: ACP-Abschnitt „Gateways“ nicht darstellbar")
        views = [dict(row, report=None) for row in hub.store.all(
            "SELECT gateway_id, label, enabled FROM gateways ORDER BY gateway_id")]
    if not views:
        return '<p class="text-muted">Noch kein Gateway eingerichtet.</p>'
    out = ['<div class="table-responsive"><table class="table table-sm align-middle"><thead><tr>'
           "<th>Gateway</th><th>Empfang</th><th>Status vom</th><th>Kanal</th><th>SNR</th>"
           "<th>letzter FIB / ASA</th><th>Funktionstest</th><th>Laufzeit</th><th>offen beim Gateway</th>"
           "<th>Software</th><th></th></tr></thead><tbody>"]
    for gw in views:
        actions = _gateway_actions(gw["gateway_id"], gw["enabled"], csrf, url) if can_admin else ""
        try:
            cells = _gateway_cells(gw)
        except Exception:
            logger.exception("warnhub: Zustand des Gateways %s nicht darstellbar", gw["gateway_id"])
            cells = broken
        out.append(
            f"<tr><td><strong>{_e(gw['gateway_id'])}</strong><br><small>{_e(gw['label'])}"
            f"{'' if gw['enabled'] else ' · ' + _badge('gesperrt', 'danger')}</small></td>"
            f"{cells}<td>{actions}</td></tr>"
        )
    out.append("</tbody></table></div>")
    out.append('<p class="small text-muted">Ein aktueller Status heißt nur: Der Empfänger läuft. Er sagt nichts '
               "darüber, ob gerade eine Warnung vorliegt oder Warntext mitgesendet wird. Ein verstummtes "
               "Gateway ist keine Entwarnung.</p>")
    return "".join(out)


def _ingest_info(hub, portal_url: str) -> str:
    """Wo ein Gateway seine Meldungen abliefern kann (Wert für bot.url am Gateway)."""
    cfg = hub.config
    if not cfg.ingest_enabled:
        return 'aus <small class="text-muted">([warnIngest] enabled = False)</small>'
    lines: List[str] = []
    if cfg.via_portal:
        line = "über das Webportal"
        if portal_url:
            line += f': <code>{_e(portal_url)}</code> <small class="text-muted">dieselbe Adresse wie diese Seite</small>'
            parts = urlsplit(portal_url)
            if parts.scheme == "http" and parts.port:
                line += (f'<br><small class="text-muted">Gateway im Docker-Container auf demselben Gerät: '
                         f"<code>http://host.docker.internal:{parts.port}</code></small>")
        if not cfg.allow_insecure_http:
            line += ('<br><small class="text-muted">Ohne HTTPS nur von diesem Gerät und aus privaten Netzen; '
                     "aus dem Internet nur über HTTPS.</small>")
        lines.append(line)
    if hub.listener.running:
        lines.append(f'eigener Listener: <code>{_e(hub.listener.url)}</code> '
                     f'<small class="text-muted">{"TLS" if cfg.tls else "ohne TLS"}</small>')
    elif cfg.own_listener:
        lines.append("eigener Listener: nicht gestartet")
    if not lines:
        return ('nirgends erreichbar <small class="text-muted">([warnIngest] portal = False und kein '
                "eigener Port)</small>")
    return "<br>".join(lines) + '<br><small class="text-muted">Diese Adresse am Gateway als bot.url eintragen.</small>'


def _online_status(hub) -> str:
    labels = dict(ONLINE_SOURCES)
    wanted = hub.online_sources_wanted()
    if not wanted:
        return "in keinem Kanal angehakt; keine laufende Abfrage"
    if hub.config.online_poll_min <= 0:
        return "angehakt, aber die Abfrage ist abgeschaltet (onlinePollMin = 0)"
    ok, error = hub.store.get_meta("online_last_ok"), hub.store.get_meta("online_last_error")
    state = (f"nicht erreichbar seit {local_hm(error)}" if error and error > ok
             else f"zuletzt abgefragt {local_hm(ok)}" if ok else "noch keine Abfrage")
    return f"{', '.join(labels[k] for k in wanted)} · alle {hub.config.online_poll_min} min · {state}"


def _mode_hint(mode: str) -> str:
    return {
        "disabled": "Ereignisse werden gespeichert, aber nicht verarbeitet",
        "shadow": "annehmen, speichern, Kandidaten berechnen — keine Aussendung",
        "manual": "Aussendung nur nach Freigabe durch den Betreiber",
        "automatic": "Aussendung nach Regel; alles andere wartet auf Prüfung",
    }.get(mode, "")


def _duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds >= 86400:
        return f"{seconds // 86400} d {seconds % 86400 // 3600} h"
    if seconds >= 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60} min"
    return f"{seconds // 60} min"


def _list(hub, args: Dict[str, str], url: str) -> str:
    scope = args.get("scope") or "relevant"
    try:
        page = max(1, int(args.get("page") or 1))
    except ValueError:
        page = 1
    size = 50
    views = hub.incidents(scope=scope, limit=size + 1, offset=(page - 1) * size)
    scopes = [("relevant", "Zielregion berührt oder unklar"), ("outside", "außerhalb"),
              ("tests", "ASA-Funktionstest"), ("all", "alle")]
    out = ['<div class="mb-2">' + "".join(
        f'<a class="btn btn-sm {"btn-secondary" if key == scope else "btn-outline-secondary"} me-1" '
        f'href="{_e(url)}?view=list&scope={key}">{label}</a>' for key, label in scopes) + "</div>"]
    if not views:
        out.append('<p class="text-muted">Keine Einträge.</p>')
        return "".join(out)
    out.append('<div class="table-responsive"><table class="table table-sm align-middle"><thead><tr><th>ID</th>'
               "<th>Zustand</th><th>Gebiet</th><th>Text</th><th>Quelle</th><th>zuletzt</th></tr></thead><tbody>")
    for view in views[:size]:
        primary = view["primary"] or {}
        label, tone = STATE_LABELS.get(view["state"], (view["state"], "secondary"))
        flags = ""
        if view["mode"] != "live":
            flags += " " + _badge(view["mode"], "info")
        if view["test"]:
            flags += " " + _badge("Test", "info")
        if view["function_test"]:
            flags += " " + _badge("Funktionstest", "info")
        text = (primary.get("headline") if view["online"] else primary.get("text")) or ""
        out.append(
            f'<tr><td><a href="{_e(url)}?id={_e(view["short_id"])}"><strong>{_e(view["short_id"])}</strong></a></td>'
            f"<td>{_badge(label, tone)}{flags}<br><small>{_e(view['state_note'])}</small></td>"
            f"<td>{_e(view['area_label'] or 'unbekannt')}<br><small>{_e(RELEVANCE_LABELS.get(view['relevance'], ''))}</small></td>"
            f"<td>{_e(text[:140]) + ('…' if len(text) > 140 else '') if text else '<em>Signal ohne Text</em>'}</td>"
            f"<td>{_e(view['source_label'])}{' ×' + str(len(view['sources'])) if len(view['sources']) > 1 else ''}"
            f"</td><td>{_e(local_hm(view['last_observed_at']))}</td></tr>"
        )
    out.append("</tbody></table></div>")
    pager = []
    if page > 1:
        pager.append(f'<a href="{_e(url)}?view=list&scope={_e(scope)}&page={page - 1}">« neuer</a>')
    if len(views) > size:
        pager.append(f'<a href="{_e(url)}?view=list&scope={_e(scope)}&page={page + 1}">älter »</a>')
    out.append('<p class="small">' + " · ".join(pager) + "</p>")
    return "".join(out)


def _detail(hub, short_id: str, csrf: str, url: str, can_write: bool) -> str:
    view = hub.incident_by_short_id(short_id)
    if view is None:
        return f'<p class="alert alert-warning">Warnung {_e(short_id)} ist nicht bekannt.</p>'
    label, tone = STATE_LABELS.get(view["state"], (view["state"], "secondary"))
    out = [f'<h2 class="h4">{_e(view["short_id"])} {_badge(label, tone)}'
           + (" " + _badge(view["mode"], "info") if view["mode"] != "live" else "")
           + (" " + _badge("Test", "info") if view["test"] else "")
           + (" " + _badge("ASA-Funktionstest", "info") if view["function_test"] else "") + "</h2>",
           f'<p>{_e(view["state_note"])} · Gebiet: <strong>{_e(view["area_label"] or "unbekannt")}</strong> · '
           f'{_e(RELEVANCE_LABELS.get(view["relevance"], ""))}</p>']
    if view["mode"] != "live":
        out.append('<p class="alert alert-info">Test-/Replay-Daten: werden gespeichert und verglichen, aber nie '
                   "gesendet.</p>")

    # --- Quellen
    out.append('<h3 class="h5 mt-3">Quellen</h3><div class="table-responsive"><table class="table table-sm">'
               "<thead><tr><th>Gateway / Warninstanz</th><th>Rev.</th><th>Aussendung</th><th>Inhalt</th>"
               "<th>Gebiet</th><th>Zuordnung</th><th>beobachtet</th></tr></thead><tbody>")
    sources = view["sources"]
    if len(sources) > MAX_SOURCES_SHOWN:
        out.append(f'<tr><td colspan="7" class="text-muted">{len(sources) - MAX_SOURCES_SHOWN} ältere Meldungen '
                   "dieses Vorfalls sind gespeichert und hier nicht aufgeführt.</td></tr>")
        sources = sources[-MAX_SOURCES_SHOWN:]
    for sw in sources:
        ended = "—"
        if sw["ended_at"]:
            ended = f"beendet {local_hm(sw['ended_at'])}" + ("" if sw["end_observed"] else " (Ende nicht beobachtet)")
        out.append(
            f"<tr><td>{_e(sw['gateway_id'])}<br><small><code>{_e(sw['alert_id'])}</code></small></td>"
            f"<td>{sw['revision']}</td>"
            f"<td>Phase {_e(sw['phase'])}, Stage {_e(sw['stage_raw'] if sw['stage_raw'] is not None else '?')}"
            f"<br><small>{_e(sw['channel'] or '')} {_e(sw['ensemble_id'] or '')} "
            f"IId {_e(sw['incident_iid'] if sw['incident_iid'] is not None else '?')} · {_e(ended)}</small></td>"
            f"<td>{_e(sw['kind'])} / Test: {_e(sw['test_status'])}<br><small>Text: {_e(sw['content_status'])} "
            f"({_e(sw['text_origin'])})"
            f"{' · Stufe: ' + _e(SEVERITY_LABELS.get(sw['severity'], '?')) if sw['transport'] == 'online' else ''}"
            f"</small></td>"
            f"<td>{_e(RELEVANCE_LABELS.get(sw['relevance'], sw['relevance']))}<br><small>{_e(sw['relevance_note'])}"
            f" · Status {_e(sw['area_status'])}</small></td>"
            f"<td>{_e(LINK_REASONS.get(sw['link_reason'], sw['link_reason']))}</td>"
            f"<td>{_e(local_hm(sw['first_observed_at']))} – {_e(local_hm(sw['last_observed_at']))}"
            f"<br><small>Zeit: {_e(sw['time_quality'])}</small></td></tr>"
        )
    out.append("</tbody></table></div>")

    primary = view["primary"]
    # --- Originaltext
    out.append('<h3 class="h5 mt-3">Originaltext</h3>')
    texts = [s for s in view["sources"] if s["text"]]
    if not texts:
        out.append('<p><em>Kein Text empfangen. Es liegt nur die Signalisierung vor; der Inhalt der Warnung ist '
                   "nicht bekannt.</em></p>")
    distinct = {s["text_sha256"] for s in texts}
    if len(distinct) > 1:
        out.append('<p class="alert alert-warning">Die Quellen tragen unterschiedliche Texte. Beide Fassungen '
                   "stehen unten; keine wird als „die richtige“ behandelt.</p>")
    shown = set()
    for sw in texts:
        if sw["text_sha256"] in shown:
            continue
        shown.add(sw["text_sha256"])
        out.append(f'<blockquote class="border-start ps-3"><p style="white-space:pre-wrap">{_e(sw["text"])}</p>'
                   f'<footer class="small text-muted">{_e(sw["gateway_id"])}, Rev. {sw["revision"]}, '
                   f'{len(sw["text"].encode("utf-8"))} Byte, SHA-256 {_e(sw["text_sha256"][:16])}…</footer></blockquote>')

    # --- Gebiet
    if primary is not None:
        codes = json.loads(primary["area_codes"] or "[]")
        out.append('<h3 class="h5 mt-3">Gebiet</h3>')
        out.append(f"<p>Signalisiert: {_e(primary['area_scope'])}, Status {_e(primary['area_status'])}"
                   + (f" · {len(codes)} Location Code(s): <code>{_e(', '.join(codes[:12]))}"
                      f"{' …' if len(codes) > 12 else ''}</code>" if codes else "") + "</p>")
        geometry = json.loads(primary["geometry"]) if primary["geometry"] else None
        touched = hub.districts_touched(primary)
        if touched:
            out.append(f"<p>Berührte Kreise: {_e(', '.join(touched))}</p>")
        if geometry:
            out.append(_section("Karte", lambda: area_svg(hub.region, geometry, districts=hub.districts)))
            out.append('<p class="small text-muted">Dargestellt sind die signalisierten Zellen, keine '
                       "Verwaltungsgrenzen. Die Ortsangabe nennt die größten Orte in diesen Zellen.</p>")
        else:
            out.append('<p class="small text-muted">Keine Fläche empfangen — es wird keine gezeichnet.</p>')
        notes = json.loads(primary["notes"] or "[]")
        if notes:
            out.append("<p class=\"small\">Hinweise des Gateways: " + "; ".join(_e(n) for n in notes) + "</p>")

    # --- Mögliche Dubletten
    correlations = hub.store.all(
        "SELECT c.* FROM correlations c WHERE c.other_kind = 'incident' AND c.source_warning_id IN"
        " (SELECT id FROM source_warnings WHERE incident_id = ?) ORDER BY c.id", (view["id"],))
    if correlations:
        out.append('<h3 class="h5 mt-3">Mögliche Dubletten</h3><table class="table table-sm"><thead><tr>'
                   "<th>Andere Warnung</th><th>Übereinstimmung</th><th>Stand</th><th></th></tr></thead><tbody>")
        for c in correlations:
            row = hub.store.one("SELECT * FROM incidents WHERE id = ?", (c["other_id"],))
            if row is None:
                continue
            other_view = hub.incident_view(row)
            headline = ((other_view["primary"] or {}).get("headline") or (other_view["primary"] or {}).get("text")
                        or "")
            other = (f'<a href="{_e(url)}?id={_e(row["short_id"])}">{_e(other_view["source_label"])} '
                     f'{_e(row["short_id"])}</a> <small>{_e(headline[:90])}</small>')
            state = {"possible": "offen", "confirmed": "bestätigt: dieselbe Warnung",
                     "rejected": "verworfen: andere Warnung"}.get(c["state"], c["state"])
            actions = ""
            if can_write and c["state"] == "possible":
                fields = {"correlation_id": c["id"], "id": view["short_id"]}
                actions = (_form(url, csrf, "confirm_correlation", fields, "dieselbe Warnung")
                           + " " + _form(url, csrf, "reject_correlation", fields, "andere Warnung"))
            out.append(f"<tr><td>{other}</td><td>{_e(c['reason'])}, {float(c['score'] or 0):.0%}</td>"
                       f"<td>{_e(state)}</td><td>{actions}</td></tr>")
        out.append("</tbody></table><p class=\"small text-muted\">Ähnliche Warnungen werden nie automatisch "
                   "zusammengeführt. Solange eine Zuordnung offen ist, wartet eine Aussendung auf Prüfung.</p>")

    # --- AUX-Ergebnisse
    enrichments = hub.store.all(
        "SELECT * FROM enrichments WHERE source_warning_id IN (SELECT id FROM source_warnings WHERE incident_id = ?)"
        " ORDER BY received_at", (view["id"],))
    if enrichments:
        out.append('<h3 class="h5 mt-3">Aufbereitung (AUX)</h3><p class="small text-muted">Links das Original, '
                   "rechts die Nachrichten des Kurztextes, wie der Processor sie geliefert hat. Freigegeben wird "
                   "unten unter „Funknachricht“ immer das Ergebnis als Ganzes, nie eine einzelne Nachricht.</p>")
        for en in enrichments:
            out.append(_section("AUX-Ergebnis", lambda en=en: _enrichment_block(hub, en)))

    # --- Funknachrichten
    out.append('<h3 class="h5 mt-3">Funknachricht</h3>')
    candidates = hub.store.all("SELECT * FROM dispatch_candidates WHERE incident_id = ? ORDER BY id", (view["id"],))
    if not candidates:
        out.append(f"<p class=\"text-muted\">Keine Funknachricht vorgesehen. {_e(_why_none(hub, view))}</p>")
    for c in candidates:
        out.append(_candidate_card(hub, c, csrf, url, can_write, view["short_id"]))
    if can_write and primary is not None and not texts and view["mode"] == "live" \
            and view["relevance"] != geo.OUTSIDE and hub.config.mode in ("manual", "automatic"):
        out.append('<p class="mt-2">' + _form(
            url, csrf, "signal_info", {"sw_id": primary["id"], "id": view["short_id"]},
            "Neutrale Signal-Info vorbereiten") + ' <small class="text-muted">Erzeugt einen Entwurf „Warnsignal ohne '
            "Text empfangen“. Gesendet wird erst nach Freigabe.</small></p>")

    # --- Revisionen
    out.append('<h3 class="h5 mt-4">Revisionen (unverändert gespeichert)</h3>')
    if len(view["sources"]) > MAX_REVISION_SOURCES:
        out.append(f'<p class="small text-muted">Gezeigt werden die Revisionen der letzten {MAX_REVISION_SOURCES} '
                   "Meldungen.</p>")
    for sw in view["sources"][-MAX_REVISION_SOURCES:]:
        events = hub.store.all(
            "SELECT * FROM events WHERE gateway_id = ? AND alert_id = ? ORDER BY revision, seq",
            (sw["gateway_id"], sw["alert_id"]))
        for ev in events:
            pretty = json.dumps(json.loads(ev["payload"]), ensure_ascii=False, indent=1, sort_keys=True)
            if len(pretty) > 20000:
                pretty = pretty[:20000] + "\n… (gekürzte Anzeige)"
            out.append(
                f"<details><summary>{_e(sw['gateway_id'])} · Rev. {ev['revision']} · {_e(ev['event_type'])} · "
                f"empfangen {_e(local_hm(ev['received_at']))} · {_e(ev['outcome'] or 'noch nicht verarbeitet')}"
                f"</summary><pre class=\"small\" style=\"max-height:24em;overflow:auto\">{_e(pretty)}</pre></details>")
    return "".join(out)


_OMISSION_SPAN = re.compile(r"^(?P<label>[^@\s]{1,40})@\[(?P<start>\d{1,7}),(?P<end>\d{1,7})\)$")


def _enrichment_block(hub, en: dict) -> str:
    """Ein AUX-Ergebnis: Original und Nachrichten nebeneinander, dazu Verfahren, Regeln und was fehlt.

    Alles hier stammt vom Gateway bzw. vom Processor und wird maskiert ausgegeben.
    """
    event = hub.store.one("SELECT payload FROM events WHERE event_id = ?", (en["event_id"],))
    processor: Dict[str, Any] = {}
    if event is not None:
        loaded = json.loads(event["payload"]).get("processor")
        processor = loaded if isinstance(loaded, dict) else {}
    original_row = hub.store.one(
        "SELECT e.payload FROM revisions r JOIN events e ON e.event_id = r.event_id"
        " WHERE r.gateway_id = ? AND r.alert_id = ? AND r.revision = ?",
        (en["gateway_id"], en["alert_id"], en["revision"]))
    original = ""
    if original_row is not None:
        original = (json.loads(original_row["payload"]).get("warning") or {}).get("original_text") or ""
    messages = json.loads(en.get("parts") or "[]") or ([en["summary"]] if en["summary"] else [])
    needed = en.get("parts_needed")
    reasons = json.loads(en["reasons"] or "[]")
    incomplete = any(r in ("status_over_budget", "incomplete", "critical_omissions", "parts_needed") for r in reasons)
    tone = {"valid": "success", "review": "warning", "incomplete": "warning", "rejected": "danger"}.get(
        en["state"], "secondary")

    head = (f'{_badge(ENRICHMENT_STATES.get(en["state"], en["state"]), tone)} · Verfahren '
            f'<strong>{_e(en["method"])}</strong> · Processor {_e(en["processor_id"])} '
            f'{_e(processor.get("processor_version") or "")} · Regelversion {_e(en["ruleset_version"] or "—")}')
    if en.get("model_id") is not None:
        head += (f' · {_badge("Sprachmodell", "warning")} {_e(en["model_id"])} '
                 f'{_e(processor.get("model_version") or "")}')
    head += f' · Rev. {en["revision"]} · Prüfung: {_reasons(en["reasons"])}'

    if messages:
        listed = "".join(
            f'<li><code style="white-space:pre-wrap">{_e(part)}</code> '
            f'<small class="text-muted">{utf8_len(part)} Byte</small></li>' for part in messages)
        right = [f'<ol class="mb-2 ps-3">{listed}</ol>']
    else:
        right = ['<p><em>Kein Kurztext geliefert.</em></p>']
    count = f"{len(messages)} Nachricht{'en' if len(messages) != 1 else ''}"
    if needed is not None and needed > len(messages):
        right.append(f'<p class="mb-1"><strong>Unvollständig: {len(messages)} von {int(needed)} Nachrichten.'
                     "</strong> Das vollständige Ergebnis bräuchte mehr Nachrichten, als erlaubt sind.</p>")
    elif incomplete:
        right.append('<p class="mb-1"><strong>Als unvollständig gemeldet.</strong></p>')
    omissions = processor.get("critical_omissions") or []
    if omissions:
        items = []
        for omission in omissions[:50]:
            match = _OMISSION_SPAN.match(str(omission))
            passage = ""
            if match and 0 <= int(match["start"]) < int(match["end"]) <= len(original):
                passage = original[int(match["start"]):int(match["end"])]
            items.append(f"<li><code>{_e(omission)}</code>"
                         + (f" „{_e(passage)}“" if passage else "") + "</li>")
        right.append(f'<p class="mb-0">Es fehlt (critical_omissions):</p><ul class="mb-2">{"".join(items)}</ul>')
    rules = processor.get("applied_rules") or []
    if rules:
        right.append('<p class="mb-1">Verwendete Regeln: '
                     + ", ".join(f"<code>{_e(rule)}</code>" for rule in rules[:100]) + "</p>")
    notes = (processor.get("diagnostics") or {}).get("notes") if isinstance(processor.get("diagnostics"), dict) else None
    if notes:
        right.append('<p class="mb-0">Weggelassen und Hinweise des Processors:</p><ul class="mb-0">'
                     + "".join(f"<li>{_e(note)}</li>" for note in list(notes)[:50]) + "</ul>")
    left = (f'<p style="white-space:pre-wrap" class="mb-1">{_e(original)}</p>'
            f'<div class="text-muted">{utf8_len(original)} Byte</div>' if original
            else "<p><em>Original zu dieser Revision nicht gespeichert.</em></p>")
    return (
        '<div class="border rounded p-2 mb-2">'
        f'<div class="small mb-2">{head}</div>'
        '<div class="row g-3 small">'
        f'<div class="col-md-6"><div class="text-muted">Original (Rev. {en["revision"]})</div>{left}</div>'
        f'<div class="col-md-6"><div class="text-muted">Kurztext: {_e(count)}</div>{"".join(right)}</div>'
        "</div></div>"
    )


def _why_none(hub, view: dict) -> str:
    primary = view["primary"] or {}
    if hub.config.mode == "disabled":
        return "Die Quelle ist deaktiviert."
    if view["relevance"] == geo.OUTSIDE:
        return "Das Gebiet berührt die Zielregion nicht."
    if view.get("online"):
        return "Diese Quelle ist in keinem Kanal angehakt, oder die Warnstufe liegt unter der gewählten Mindeststufe."
    if not primary.get("text"):
        return "Es liegt kein Text vor; aus einem Signal allein wird keine Warnmeldung gebildet."
    if primary.get("content_status") == "partial" and not primary.get("ended_at"):
        return "Der Text läuft noch ein."
    return ""


def _candidate_card(hub, c: dict, csrf: str, url: str, can_write: bool, short_id: str) -> str:
    origin = {"builder": "Originaltext (regelbasiert)", "enrichment": "AUX-Kurztext",
              "manual_edit": "vom Betreiber bearbeitet", "signal_info": "Signal-Info"}.get(c["origin"], c["origin"])
    channel = "kein Kanal" if c["channel"] < 0 else f"Kanal {c['channel']}"
    attempts = hub.store.all("SELECT * FROM dispatch_attempts WHERE candidate_id = ? ORDER BY id", (c["id"],))
    # Kurztext aus mehreren Nachrichten: ein Sendeauftrag, dessen Nachrichten einzeln aufgeführt sind
    parts: List[str] = json.loads(c["parts"]) if c.get("parts") else []
    done = c.get("parts_sent") or 0
    tries = "".join(
        f"<li>{_e(local_hm(a['started_at']))}: "
        f"{'Nachricht ' + _e(a['part']) + '/' + _e(a['parts_total']) + ' · ' if parts and a['part'] else ''}"
        f"{_e(a['result'] or 'läuft')}"
        f"{' · Paket ' + _e(a['packet_ids']) if a['packet_ids'] and a['packet_ids'] != '[]' else ''}"
        f"{' · ' + _e(a['error']) if a['error'] else ''}</li>" for a in attempts)
    tries_html = f'<ul class="small mb-0">{tries}</ul>' if tries else ""
    started = bool(parts) and done > 0
    actions = ""
    if can_write:
        fields = {"candidate_id": c["id"], "id": short_id}
        if c["state"] == "held":
            if parts:
                actions += _form(url, csrf, "approve", {**fields, "text_sha256": c["text_sha256"]},
                                 f"Alle {len(parts)} Nachrichten freigeben für {channel}", "success",
                                 f"Diese {len(parts)} Nachrichten genau so und in dieser Reihenfolge über Funk senden?")
            else:
                actions += _form(url, csrf, "approve", {**fields, "text_sha256": c["text_sha256"]},
                                 f"Freigeben für {channel}", "success",
                                 "Diese Meldung genau so über Funk senden?")
        if c["state"] in ("approved", "failed") and not started:
            actions += " " + _form(url, csrf, "revoke", fields, "Freigabe zurücknehmen", "warning")
        if c["state"] in ("sending", "failed") and started:
            actions += " " + _form(url, csrf, "revoke", fields, "Auftrag abbrechen", "warning",
                                   "Die übrigen Nachrichten nicht mehr senden?")
        if c["state"] in ("held", "candidate", "approved", "uncertain", "shadow") \
                or (c["state"] == "failed" and not started):
            actions += " " + _form(url, csrf, "cancel", fields, "Verwerfen", "outline-danger")
        if parts and c["state"] in ("held", "candidate"):
            actions += (' <small class="text-muted">Freigegeben oder verworfen wird das Ergebnis als Ganzes. '
                        "Die Nachrichten lassen sich nicht bearbeiten.</small>")
        if c["state"] in ("held", "candidate") and not parts:
            actions += (
                f'<form method="post" action="{_e(url)}" class="mt-2">'
                f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
                '<input type="hidden" name="action" value="edit">'
                f'<input type="hidden" name="candidate_id" value="{c["id"]}">'
                f'<input type="hidden" name="id" value="{_e(short_id)}">'
                f'<textarea name="text" class="form-control form-control-sm" rows="2" maxlength="400">{_e(c["text"])}</textarea>'
                '<button class="btn btn-sm btn-outline-secondary mt-1" type="submit">Als bearbeitete Fassung speichern</button>'
                f' <small class="text-muted">höchstens {hub.config.max_bytes} Byte; Quelle, Kurz-ID und Kennzeichnung '
                "bleiben Pflicht. Das Original wird nicht verändert.</small></form>"
            )
    tone = {"approved": "success", "accepted_by_transport": "success", "held": "warning", "failed": "danger",
            "uncertain": "danger", "sending": "primary", "aborted": "danger"}.get(c["state"], "secondary")
    state_label = CANDIDATE_STATES.get(c["state"], c["state"])
    if parts:
        # Der Auftrag als Ganzes: Zustand mit Fortschritt, darunter jede Nachricht mit ihrer Bytezahl
        if started and c["state"] in ("failed", "uncertain"):
            state_label = f"teilweise gesendet, {state_label}"
        if started or c["state"] in ("sending", "aborted"):
            state_label += f" – {done} von {len(parts)} Nachrichten gesendet"
        body = "".join(
            f'<div><code style="white-space:pre-wrap">{_e(part)}</code> '
            f'<small class="text-muted">{utf8_len(part)} Byte{" · gesendet" if number <= done else ""}</small></div>'
            for number, part in enumerate(parts, 1))
        size = f"{len(parts)} Nachrichten, zusammen {c['bytes']} Byte"
        completeness = (" · vollständig" if c["complete"]
                        else " · unvollständig (jede Nachricht trägt „+“; Volltext über !warning "
                             + _e(short_id) + ")")
    else:
        body = f'<div><code style="white-space:pre-wrap">{_e(c["text"])}</code></div>'
        size = f"{c['bytes']} Byte"
        completeness = " · vollständig" if c["complete"] else " · gekürzt"
    return (
        '<div class="border rounded p-2 mb-2">'
        f'{body}'
        f'<div class="small mt-1">{_badge(state_label, tone)} · {_e(origin)} · '
        f'{size} · {_e(channel)} · Rev. {c["revision"]}'
        f'{completeness}'
        f'{" · freigegeben von " + _e(c["approved_by"]) + " " + _e(local_hm(c["approved_at"])) if c["approved_by"] else ""}'
        f'<br>Hinweise: {_reasons(c["reasons"])}</div>'
        f'{tries_html}'
        f'<div class="mt-2">{actions}</div></div>'
    )


def _queue(hub, csrf: str, url: str, can_write: bool) -> str:
    rows = hub.store.all(
        "SELECT c.*, i.short_id FROM dispatch_candidates c JOIN incidents i ON i.id = c.incident_id"
        " WHERE c.state NOT IN ('superseded', 'cancelled', 'shadow') ORDER BY c.id DESC LIMIT 100")
    out = ['<p class="small text-muted">Angenommen vom Funkzugang heißt nicht empfangen: Ein Broadcast wird nie als '
           "zugestellt gemeldet. Bei unbekanntem Ausgang wird nicht von selbst erneut gesendet.</p>"]
    if not rows:
        out.append('<p class="text-muted">Die Sendeschlange ist leer.</p>')
    for c in rows:
        out.append(f'<p class="mb-1"><a href="{_e(url)}?id={_e(c["short_id"])}"><strong>{_e(c["short_id"])}</strong></a></p>')
        out.append(_candidate_card(hub, c, csrf, url, can_write, c["short_id"]))
    return "".join(out)


def _logs(hub) -> str:
    out = ['<h2 class="h5">Konflikte</h2>']
    conflicts = hub.store.all("SELECT * FROM conflicts ORDER BY id DESC LIMIT 50")
    out.append(_table(["Zeit", "Gateway", "event_id", "Grund"],
                      [[local_hm(c["at"]), c["gateway_id"], c["event_id"], c["reason"]] for c in conflicts]))
    out.append('<h2 class="h5 mt-4">Zustellung</h2>')
    # Je übergebener Funknachricht eine Zeile. Einträge von vor Schema 4 tragen Text und Kanal nur am Kandidaten.
    attempts = hub.store.all(
        "SELECT a.id, a.started_at, a.result, a.packet_ids, a.part, a.parts_total, a.bytes, a.alert_id,"
        " a.revision, a.job_id, a.input_sha256, a.text_sha256, COALESCE(a.text, c.text) AS sent_text,"
        " COALESCE(a.channel, c.channel) AS sent_channel FROM dispatch_attempts a"
        " JOIN dispatch_candidates c ON c.id = a.candidate_id ORDER BY a.id DESC LIMIT 50")
    out.append(_table(
        ["Zeit", "Kanal", "Teil", "Ergebnis", "Paket", "Byte", "Text", "Warninstanz / Rev.", "Auftrag",
         "Original (SHA-256)", "Text (SHA-256)"],
        [[local_hm(a["started_at"]), a["sent_channel"],
          f"{a['part']}/{a['parts_total']}" if a["part"] else "—", a["result"] or "läuft", a["packet_ids"],
          a["bytes"] if a["bytes"] is not None else "—", a["sent_text"],
          f"{a['alert_id']} / {a['revision']}" if a["alert_id"] else "—", a["job_id"] or "—",
          (a["input_sha256"] or "—")[:16], (a["text_sha256"] or "—")[:16]] for a in attempts]))
    out.append('<h2 class="h5 mt-4">Eingang (letzte 100 Ereignisse)</h2>')
    events = hub.store.all(
        "SELECT seq, received_at, gateway_id, event_type, mode, revision, alert_id, outcome FROM events"
        " ORDER BY seq DESC LIMIT 100")
    out.append(_table(["Zeit", "Gateway", "Ereignis", "Modus", "Rev.", "Warninstanz", "Verarbeitung"],
                      [[local_hm(e["received_at"]), e["gateway_id"], e["event_type"], e["mode"], e["revision"],
                        e["alert_id"], e["outcome"] or "offen"] for e in events]))
    out.append('<h2 class="h5 mt-4">Audit</h2>')
    audit = hub.store.all("SELECT * FROM audit ORDER BY id DESC LIMIT 100")
    out.append(_table(["Zeit", "Wer", "Aktion", "Betrifft", "Details"],
                      [[local_hm(a["at"]), a["actor"], a["action"], a["subject"], a["detail"]] for a in audit]))
    return "".join(out)


def _table(head: List[str], rows: List[List[Any]]) -> str:
    if not rows:
        return '<p class="text-muted">Keine Einträge.</p>'
    body = "".join("<tr>" + "".join(f"<td><small>{_e(v)}</small></td>" for v in row) + "</tr>" for row in rows)
    return ('<div class="table-responsive"><table class="table table-sm"><thead><tr>'
            + "".join(f"<th>{_e(h)}</th>" for h in head) + f"</tr></thead><tbody>{body}</tbody></table></div>")


def area_svg(region: geo.Region, geometry: dict, width: int = 420, districts=None) -> str:
    """Kleine Karte: Zielregion als Umriss, Kreisgrenzen dünn, Warngebiet gefüllt. Nur lokale Daten."""
    rings = [r for r in geo.rings_of(geometry) if len(r) >= 4][:400]
    if not rings:
        return ""
    points = geo.all_points(rings) + geo.all_points(region.rings)
    west, south = min(p[0] for p in points), min(p[1] for p in points)
    east, north = max(p[0] for p in points), max(p[1] for p in points)
    pad_x, pad_y = (east - west) * 0.05 + 0.01, (north - south) * 0.05 + 0.01
    west, east, south, north = west - pad_x, east + pad_x, south - pad_y, north + pad_y
    import math

    k = math.cos(math.radians((south + north) / 2.0))  # Längengrade stauchen
    height = max(120, min(900, int(width * (north - south) / max(1e-6, (east - west) * k))))

    def path(ring) -> str:
        coords = " ".join(
            f"{(x - west) / (east - west) * width:.1f},{(north - y) / (north - south) * height:.1f}" for x, y in ring)
        return f"M{coords}Z".replace(" ", " L")

    region_paths = "".join(
        f'<path d="{path(r)}" fill="none" stroke="currentColor" stroke-width="1.2" opacity="0.7"/>'
        for r in region.rings)
    if districts is not None:
        region_paths += "".join(
            f'<path d="{path(r)}" fill="none" stroke="currentColor" stroke-width="0.5" opacity="0.35"/>'
            for d in districts.items for r in d.rings)
    area_paths = "".join(
        f'<path d="{path(r)}" fill="#dc3545" fill-opacity="0.35" stroke="#dc3545" stroke-width="1"/>' for r in rings)
    return (f'<svg viewBox="0 0 {width} {height}" width="{width}" style="max-width:100%;height:auto" role="img" '
            f'aria-label="Signalisiertes Gebiet und Zielregion {_e(region.name)}">{region_paths}{area_paths}</svg>')


# --------------------------------------------------------------------------- Aktionen

ADMIN_ACTIONS = ("save_routes", "block", "unblock", "set_mode", "reset_mode", "add_gateway", "rotate_token",
                 "disable_gateway",
                 "enable_gateway", "remove_gateway")


def apply(hub, form: Dict[str, str], actor: str, can_admin: bool,
          can_write: bool = False) -> Tuple[bool, str, Dict[str, str], str]:
    """Aktion ausführen. Gibt (ok, Meldung, Ziel-Parameter, einmaliger Hinweis als HTML) zurück."""
    action = (form.get("action") or "").strip()
    back = {"id": form["id"]} if form.get("id") else {}
    if action and not can_write:
        return False, "Dafür fehlt die Schreibberechtigung „Warnungen“.", back, ""
    if action in ADMIN_ACTIONS and not can_admin:
        return False, "Dafür fehlt die Berechtigung „Warnungen: Quellen & Sperre“.", back, ""
    try:
        if action == "save_routes":
            matrix: Dict[int, List[str]] = {}
            autos: List[int] = []
            dwd_min: Dict[int, int] = {}
            for name in form:
                parts = name.split("_", 2)
                if parts[0] == "r" and len(parts) == 3 and parts[1].isdigit() and parts[2] in ROUTE_KEYS:
                    matrix.setdefault(int(parts[1]), []).append(parts[2])
                elif parts[0] == "auto" and len(parts) == 2 and parts[1].isdigit():
                    autos.append(int(parts[1]))
                elif parts[0] == "dwd" and len(parts) == 2 and parts[1].isdigit():
                    level = str(form.get(name) or "0")
                    if level in ("1", "2", "3", "4"):       # 0 = aus
                        matrix.setdefault(int(parts[1]), []).append("dwd")
                        dwd_min[int(parts[1])] = int(level)
            hub.dispatcher.save_routes(matrix, autos, actor, dwd_min)
            hub.dispatcher.reevaluate_open()
            hub.wake()
            return True, "Kanal-Übersicht gespeichert.", {"view": "channels"}, ""
        if action == "block":
            hub.dispatcher.set_blocked(True, actor)
            return True, "Aussendung gesperrt.", back, ""
        if action == "unblock":
            hub.dispatcher.set_blocked(False, actor)
            hub.wake()
            return True, "Sperre aufgehoben.", back, ""
        if action == "set_mode":
            mode = form.get("mode", "")
            if mode not in MODES:
                return False, "Unbekannter Betriebsmodus.", back, ""
            hub.config.mode = mode
            hub.store.set_meta("mode_override", mode)
            hub.store.audit(actor, "mode_set", mode)
            return True, f"Betriebsmodus ist jetzt „{mode}“.", back, ""
        if action == "reset_mode":
            hub.store.set_meta("mode_override", "")
            hub.store.audit(actor, "mode_reset")
            return True, "Ab dem nächsten Start gilt wieder der Modus aus config.ini.", back, ""
        if action == "add_gateway":
            token = hub.ingest.add_gateway(form.get("gateway_id", ""), form.get("label", ""), actor)
            return True, "Gateway angelegt.", back, _token_notice(form.get("gateway_id", ""), token)
        if action == "rotate_token":
            token = hub.ingest.rotate_token(form.get("gateway_id", ""), actor)
            return True, "Token erneuert.", back, _token_notice(form.get("gateway_id", ""), token)
        if action in ("disable_gateway", "enable_gateway"):
            hub.ingest.set_gateway_enabled(form.get("gateway_id", ""), action == "enable_gateway", actor)
            return True, "Gateway gesperrt." if action == "disable_gateway" else "Gateway entsperrt.", back, ""
        if action == "remove_gateway":
            hub.ingest.remove_gateway(form.get("gateway_id", ""), actor)
            return True, "Zugang gelöscht.", back, ""

        if action in ("approve", "revoke", "cancel", "edit"):
            candidate_id = int(form.get("candidate_id") or 0)
            if action == "approve":
                problems = hub.dispatcher.approve(candidate_id, actor, form.get("text_sha256", ""))
                if problems:
                    return False, "Nicht freigegeben: " + "; ".join(problems), back, ""
                hub.wake()
                return True, "Freigegeben. Die Meldung wird gesendet, sobald Sperre und Grenzen es erlauben.", back, ""
            if action in ("revoke", "cancel"):
                ok = hub.dispatcher.revoke(candidate_id, actor) if action == "revoke"                     else hub.dispatcher.cancel(candidate_id, actor)
                row = hub.store.one("SELECT state FROM dispatch_candidates WHERE id = ?", (candidate_id,))
                if ok and row is not None and row["state"] == "aborted":
                    # Von einem Auftrag aus mehreren Nachrichten war schon ein Teil raus
                    return True, "Auftrag abgebrochen. Die übrigen Nachrichten werden nicht gesendet.", back, ""
                if action == "revoke":
                    return ok, "Freigabe zurückgenommen." if ok else "Nicht mehr möglich (schon übergeben?).", back, ""
                return ok, "Verworfen." if ok else "In diesem Zustand nicht möglich.", back, ""
            problems = hub.dispatcher.edit(candidate_id, form.get("text", ""), actor)
            if problems:
                return False, "Nicht gespeichert: " + "; ".join(problems), back, ""
            return True, "Bearbeitete Fassung gespeichert. Sie muss eigens freigegeben werden.", back, ""
        if action == "signal_info":
            problems = hub.dispatcher.create_signal_info(int(form.get("sw_id") or 0), actor)
            if problems:
                return False, "Nicht angelegt: " + "; ".join(problems), back, ""
            return True, "Entwurf angelegt. Gesendet wird erst nach Freigabe.", back, ""
        if action in ("confirm_correlation", "reject_correlation"):
            state = "confirmed" if action == "confirm_correlation" else "rejected"
            with hub.store.tx():
                hub.store.execute(
                    "UPDATE correlations SET state = ?, decided_by = ?, decided_at = datetime('now') WHERE id = ?",
                    (state, actor, int(form.get("correlation_id") or 0)))
                hub.store.audit(actor, f"correlation_{state}", form.get("correlation_id", ""))
            return True, "Zuordnung gespeichert.", back, ""
    except (ValueError, KeyError) as error:
        return False, str(error), back, ""
    return False, "Unbekannte Aktion.", back, ""


def _token_notice(gateway_id: str, token: str) -> str:
    return (
        '<div class="alert alert-warning"><strong>Token für '
        f"{_e(gateway_id)}</strong> — wird nur dieses eine Mal angezeigt:<br>"
        f'<code style="user-select:all">{_e(token)}</code><br>'
        "<small>In die Secret-Datei des Gateways eintragen. Gespeichert ist hier nur der Hash.</small></div>"
    )
