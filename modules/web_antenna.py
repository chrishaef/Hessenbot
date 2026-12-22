#!/usr/bin/env python3
"""Öffentliche Portalseite /antenne: Antennendaten der eigenen Node pflegen.

Zugang wie bei Blitzwatch: Der Bot schickt per DM einen Einmal-Code (``ant web``),
der im Browser eine zeitlich begrenzte Sitzung für genau diese Node öffnet.
Diese Datei rendert nur HTML; Prüfung und Speicherung liegen in ``modules.antenna``.
"""

from __future__ import annotations

from datetime import datetime
from html import escape as html_escape
from typing import Any, Optional

from modules import antenna as ant


def _fmt_ts(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _num(value: Any) -> str:
    if value is None:
        return ""
    return ant._fmt_num(value)


def _csrf_field(csrf_token: str) -> str:
    return f'<input type="hidden" name="csrf_token" value="{html_escape(csrf_token, quote=True)}">'


def render_antenna_guide() -> str:
    """Erklärung der Felder und der Funk-Kurzform (unter dem Formular)."""
    return """
<div class="portal-card p-4 mt-4 mb-2" id="antenne-hilfe">
  <h2 class="h5 section-title mb-3">
    <i class="bi bi-info-circle text-success me-2"></i>Was wir brauchen — und wie du es ermittelst
  </h2>
  <div class="table-responsive mb-4">
    <table class="table table-sm table-hover cmd-help-table mb-0">
      <thead><tr><th>Angabe</th><th>Was wir brauchen</th><th>So ermittelst du es</th></tr></thead>
      <tbody>
        <tr><td class="cmd-help-cmd">Höhe über Grund</td>
            <td>Höhe der Antennenmitte über dem Erdboden am Fuß des Gebäudes oder Masts, in Metern</td>
            <td>Stockwerke mal 3&nbsp;m plus Mastlänge. Auf 2&nbsp;m genau reicht.</td></tr>
        <tr><td class="cmd-help-cmd">Antennengewinn</td>
            <td>Wert aus dem Datenblatt in dBi</td>
            <td>Steht dort dBd, rechne 2,15 dazu. Die mitgelieferte Stummelantenne hat etwa 2&nbsp;dBi.</td></tr>
        <tr><td class="cmd-help-cmd">Antennenart</td>
            <td>Rundstrahler oder Richtantenne</td>
            <td>Richtantenne ist alles mit Vorzugsrichtung: Yagi, Panel, Sektor.</td></tr>
        <tr><td class="cmd-help-cmd">Öffnungswinkel</td>
            <td>Nur bei Richtantenne: horizontaler Öffnungswinkel in Grad</td>
            <td>Datenblatt, Angabe „horizontal beamwidth“ oder „−3&nbsp;dB“.</td></tr>
        <tr><td class="cmd-help-cmd">Ausrichtung</td>
            <td>Nur bei Richtantenne: Himmelsrichtung der Hauptstrahlrichtung</td>
            <td>Mit dem Kompass am Handy vom Mast in Strahlrichtung peilen.</td></tr>
        <tr><td class="cmd-help-cmd">Platzierung</td>
            <td>Indoor oder Outdoor</td>
            <td>Outdoor heißt: Die Antenne steht im Freien. Ein Dachboden unter Ziegeln ist Indoor.</td></tr>
        <tr><td class="cmd-help-cmd">Zusatzinfo</td>
            <td>Kabeltyp und Kabellänge, Antennentyp, was die Sicht verstellt</td>
            <td>Beispiel: „5&nbsp;m H155, Hauswand im Norden“.</td></tr>
      </tbody>
    </table>
  </div>

  <h3 class="h6 mb-2">Worauf es ankommt</h3>
  <p class="text-muted small">
    <strong>Höhe über Grund, nicht über dem Meer.</strong> Das Gelände rechnet der Client selbst dazu.
    Wer 450&nbsp;m einträgt, weil der Berg so hoch ist, bekommt eine Antenne auf einem 450-m-Mast.
  </p>
  <p class="text-muted small">
    <strong>Ehrlicher Gewinn.</strong> Trag den Wert des Datenblatts ein, nicht den der Werbung.
    Hast du kein Datenblatt, schreib den Typ in die Zusatzinfo und kennzeichne den Gewinn dort als geschätzt.
  </p>
  <p class="text-muted small mb-2">
    <strong>Das Kabel gehört dazu.</strong> Ein langes dünnes Kabel frisst den Gewinn der Antenne wieder auf.
    Darum brauchen wir Typ und Länge. Grobe Richtwerte bei 868&nbsp;MHz:
  </p>
  <div class="table-responsive mb-3" style="max-width: 24rem;">
    <table class="table table-sm table-hover cmd-help-table mb-0">
      <thead><tr><th>Kabel</th><th>Verlust je Meter</th></tr></thead>
      <tbody>
        <tr><td class="cmd-help-cmd">RG174</td><td>1,0&nbsp;dB</td></tr>
        <tr><td class="cmd-help-cmd">RG58</td><td>0,5&nbsp;dB</td></tr>
        <tr><td class="cmd-help-cmd">H155, LMR-200</td><td>0,3&nbsp;dB</td></tr>
        <tr><td class="cmd-help-cmd">LMR-400, Ecoflex&nbsp;10</td><td>0,13&nbsp;dB</td></tr>
      </tbody>
    </table>
  </div>
  <p class="text-muted small mb-2">
    <strong>Die Position des Nodes.</strong> Sie ist die größte Fehlerquelle der Rechnung.
    Ab etwa 1,5&nbsp;km Unschärfe zählt das Gelände nicht mehr, dann bleibt nur die Entfernung.
    Wer es für seinen Standort vertreten kann, stellt die Positionsgenauigkeit des Nodes feiner ein.
    Das ist deine Entscheidung, denn die Position sieht dann jeder im Mesh.
  </p>
  <div class="table-responsive mb-3" style="max-width: 24rem;">
    <table class="table table-sm table-hover cmd-help-table mb-0">
      <thead><tr><th>Genauigkeit in Bit</th><th>Unschärfe etwa</th></tr></thead>
      <tbody>
        <tr><td class="cmd-help-cmd">13</td><td>2,9&nbsp;km</td></tr>
        <tr><td class="cmd-help-cmd">15</td><td>730&nbsp;m</td></tr>
        <tr><td class="cmd-help-cmd">16</td><td>365&nbsp;m</td></tr>
        <tr><td class="cmd-help-cmd">17</td><td>180&nbsp;m</td></tr>
        <tr><td class="cmd-help-cmd">18</td><td>90&nbsp;m</td></tr>
      </tbody>
    </table>
  </div>
  <p class="text-muted small">
    <strong>Aktuell halten.</strong> Antenne getauscht, Mast verlängert, Node umgezogen: Trag es nach.
    Ein veralteter Eintrag ist schlechter als keiner.
  </p>

  <h3 class="h6 mt-4 mb-2" id="antenne-funk">Ohne Browser: per Funk pflegen</h3>
  <p class="text-muted small mb-2">
    Alles geht auch als kurze <strong>Direktnachricht an den Bot</strong>. Der Eintrag gilt immer für
    die Node, von der die Nachricht kommt. Du schickst nur, was sich ändert; der Rest bleibt stehen.
  </p>
  <div class="table-responsive mb-0">
    <table class="table table-sm table-hover cmd-help-table mb-0">
      <tbody>
        <tr><td class="cmd-help-cmd"><code>ant h12 g5,5 o</code></td>
            <td>12&nbsp;m über Grund, 5,5&nbsp;dBi, Outdoor (<code>i</code> = Indoor)</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant w60 a270</code></td>
            <td>Richtantenne: 60° Öffnungswinkel, Hauptstrahlrichtung 270°.
                Statt Grad geht auch <code>aN</code>, <code>aNO</code>, <code>aO</code>, <code>aSO</code> …</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant r</code></td><td>Wieder Rundstrahler</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant g6dbd</code></td><td>Gewinn in dBd — der Bot rechnet 2,15 dazu</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant z 5 m H155, Hauswand im Norden</code></td>
            <td>Zusatzinfo, immer als letztes und nur zusätzlich zu einer Antennenangabe
                (<code>ant z-</code> leert sie)</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant</code></td><td>Zeigt deinen Eintrag</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant del</code></td><td>Löscht deinen Eintrag</td></tr>
        <tr><td class="cmd-help-cmd"><code>ant web</code></td><td>Schickt den Code für diese Seite</td></tr>
      </tbody>
    </table>
  </div>
</div>
"""


def _intro_text() -> str:
    return (
        "Der Meshhessen Client rechnet aus Standort, Antennenhöhe und Antennengewinn, wo ein Node "
        "voraussichtlich zu hören ist. Fehlen die Angaben, nimmt er eine Antenne in 8&nbsp;m Höhe mit "
        "2&nbsp;dBi an. Jede echte Angabe macht die Karte für alle genauer. "
        "Der Aufwand liegt bei fünf Minuten pro Node."
    )


def _locked_html(csrf_token: str) -> str:
    digits = ant.WEB_CODE_DIGITS
    mins = max(1, int(ant.WEB_CODE_TTL_SEC // 60))
    return f"""
<div class="portal-card p-4 mb-4">
  <h1 class="h3 section-title mb-3">
    <i class="bi bi-broadcast text-success me-2"></i>Antennendaten für deine Node eintragen
  </h1>
  <p class="text-muted">{_intro_text()}</p>
  <ol class="text-muted small mb-4">
    <li>In der Meshtastic-App eine <strong>DM an den Bot</strong> senden: <code>ant web</code></li>
    <li>Den <strong>{digits}-stelligen Code</strong> aus der Antwort unten eingeben
        ({mins} Minuten gültig, einmalig). Damit ist klar, dass die Node dir gehört.</li>
  </ol>
  <form method="post" class="row g-2 align-items-end" style="max-width: 22rem;">
    {_csrf_field(csrf_token)}
    <input type="hidden" name="action" value="unlock">
    <div class="col-8">
      <label class="form-label" for="antCode">Code</label>
      <input class="form-control form-control-lg text-center font-monospace bw-pin-input"
             id="antCode" name="code" inputmode="numeric" pattern="[0-9]{{{digits}}}"
             maxlength="{digits}" minlength="{digits}" autocomplete="one-time-code" required
             placeholder="{"•" * digits}">
    </div>
    <div class="col-4">
      <button class="btn btn-success w-100" type="submit">Öffnen</button>
    </div>
  </form>
  <p class="small text-muted mt-4 mb-0">
    Kein Browser zur Hand? Es geht auch direkt per Funk, zum Beispiel
    <code>ant h12 g5,5 o</code> — siehe <a href="#antenne-funk">unten</a>.
  </p>
</div>
{render_antenna_guide()}
"""


def _sync_status_html(entry: Optional[dict[str, Any]]) -> str:
    if entry is None:
        return (
            '<p class="alert alert-info small mb-3">Für diese Node ist noch nichts eingetragen.</p>'
        )
    parts = [f"Zuletzt geändert: {html_escape(_fmt_ts(entry['updated_ts']))}"]
    cls = "alert-secondary"
    if ant.sync_configured():
        state = entry.get("sync_state")
        if state == ant.SYNC_SYNCED:
            cls = "alert-success"
            parts.append(f"an Meshhessen übertragen ({html_escape(_fmt_ts(entry['sync_ts']))})")
        elif state == ant.SYNC_REJECTED:
            cls = "alert-danger"
            parts.append(
                "Meshhessen hat den Eintrag abgelehnt — bitte Angaben prüfen und erneut speichern"
            )
        else:
            cls = "alert-warning"
            parts.append(
                "Übertragung an Meshhessen steht noch aus, der Bot versucht es automatisch erneut"
            )
    extra = ""
    if entry.get("gateway_profile"):
        extra = (
            '<br><i class="bi bi-router me-1"></i>Deine Node ist bei Meshhessen auch als '
            "MQTT-Gateway registriert. Für Gateways zählen die Angaben aus dem Gateway-Profil dort."
        )
    return f'<p class="alert {cls} small mb-3">{" · ".join(parts)}.{extra}</p>'


def _editor_html(node_id: int, csrf_token: str, form: Optional[dict[str, Any]]) -> str:
    entry = ant.get_entry(node_id)
    # Nach einem abgelehnten Speichern die Eingaben des Nutzers zeigen, sonst den Bestand.
    if form is not None:
        values = {
            "height_m": str(form.get("height_m") or ""),
            "gain_dbi": str(form.get("gain_dbi") or ""),
            "kind": str(form.get("kind") or ant.KIND_OMNI),
            "beam_deg": str(form.get("beam_deg") or ""),
            "orientation": str(form.get("orientation") or ""),
            "placement": str(form.get("placement") or ""),
            "note": str(form.get("note") or ""),
        }
    else:
        e = entry or {}
        values = {
            "height_m": _num(e.get("height_m")),
            "gain_dbi": _num(e.get("gain_dbi")),
            "kind": e.get("kind") or ant.KIND_OMNI,
            "beam_deg": _num(e.get("beam_deg")),
            "orientation": e.get("orientation") or "",
            "placement": e.get("placement") or "",
            "note": e.get("note") or "",
        }

    def val(key: str) -> str:
        return html_escape(values[key], quote=True)

    directional = values["kind"] == ant.KIND_DIRECTIONAL
    orient_opts = ['<option value="">— bitte wählen —</option>']
    for code in ant.ORIENTATION_CODES:
        sel = " selected" if values["orientation"] == code else ""
        label = ant.ORIENTATION_LABELS_DE[code]
        deg = ant._fmt_num(ant.ORIENTATION_DEGREES[code])
        orient_opts.append(f'<option value="{code}"{sel}>{label} ({deg}°)</option>')

    def placement_opt(value: str, label: str) -> str:
        sel = " selected" if values["placement"] == value else ""
        return f'<option value="{value}"{sel}>{label}</option>'

    short, long_n = ant._node_names(node_id)
    caption = " · ".join(html_escape(x) for x in (short, long_n) if x)
    caption_html = f' <span class="text-muted">({caption})</span>' if caption else ""
    hex_id = html_escape(ant.node_hex(node_id))

    delete_form = ""
    if entry is not None:
        delete_form = f"""
  <form method="post" class="d-inline"
        onsubmit="return confirm('Antennendaten dieser Node wirklich löschen?');">
    {_csrf_field(csrf_token)}
    <input type="hidden" name="action" value="delete">
    <button class="btn btn-sm btn-outline-danger" type="submit">Eintrag löschen</button>
  </form>"""

    return f"""
<div class="mb-3">
  <h1 class="h3 section-title mb-2">
    <i class="bi bi-broadcast text-success me-2"></i>Antenne von <code>{hex_id}</code>{caption_html}
  </h1>
  <p class="small text-muted mb-0">Gilt nur für diese Node. Nach einer Stunde oder „Sitzung beenden“ ist der Zugang wieder zu.</p>
</div>
<div class="portal-card p-4 mb-4">
  {_sync_status_html(entry)}
  <form method="post" class="row g-3" id="antForm">
    {_csrf_field(csrf_token)}
    <input type="hidden" name="action" value="save">
    <div class="col-sm-6 col-lg-4">
      <label class="form-label" for="antHeight">Höhe über Grund (m)</label>
      <input class="form-control" id="antHeight" name="height_m" inputmode="decimal"
             maxlength="8" placeholder="z. B. 12" value="{val('height_m')}">
      <div class="form-text">Antennenmitte über dem Erdboden am Fuß des Gebäudes oder Masts —
        nicht über dem Meer. Auf 2&nbsp;m genau reicht.</div>
    </div>
    <div class="col-sm-6 col-lg-4">
      <label class="form-label" for="antGain">Antennengewinn (dBi)</label>
      <input class="form-control" id="antGain" name="gain_dbi" inputmode="decimal"
             maxlength="10" placeholder="z. B. 5,5" value="{val('gain_dbi')}">
      <div class="form-text">Wert aus dem Datenblatt. Bei dBd 2,15 dazurechnen
        (oder <code>6dBd</code> eintippen). Stummelantenne: etwa 2&nbsp;dBi.</div>
    </div>
    <div class="col-sm-6 col-lg-4">
      <label class="form-label" for="antPlacement">Platzierung</label>
      <select class="form-select" id="antPlacement" name="placement">
        <option value="">— keine Angabe —</option>
        {placement_opt("outdoor", "Outdoor (im Freien)")}
        {placement_opt("indoor", "Indoor (auch Dachboden unter Ziegeln)")}
      </select>
    </div>
    <div class="col-12">
      <span class="form-label d-block">Antennenart</span>
      <div class="form-check form-check-inline">
        <input class="form-check-input" type="radio" name="kind" id="antKindOmni"
               value="{ant.KIND_OMNI}"{"" if directional else " checked"}>
        <label class="form-check-label" for="antKindOmni">Rundstrahler</label>
      </div>
      <div class="form-check form-check-inline">
        <input class="form-check-input" type="radio" name="kind" id="antKindDir"
               value="{ant.KIND_DIRECTIONAL}"{" checked" if directional else ""}>
        <label class="form-check-label" for="antKindDir">Richtantenne (Yagi, Panel, Sektor)</label>
      </div>
    </div>
    <div class="col-sm-6 col-lg-4 ant-dir-only">
      <label class="form-label" for="antBeam">Öffnungswinkel (°)</label>
      <input class="form-control" id="antBeam" name="beam_deg" inputmode="decimal"
             maxlength="6" placeholder="z. B. 60" value="{val('beam_deg')}">
      <div class="form-text">Horizontal, laut Datenblatt („horizontal beamwidth“ oder „−3&nbsp;dB“).</div>
    </div>
    <div class="col-sm-6 col-lg-4 ant-dir-only">
      <label class="form-label" for="antOrient">Ausrichtung</label>
      <select class="form-select" id="antOrient" name="orientation">
        {"".join(orient_opts)}
      </select>
      <div class="form-text">Hauptstrahlrichtung. Mit dem Handy-Kompass vom Mast in Strahlrichtung peilen.</div>
    </div>
    <div class="col-12">
      <label class="form-label" for="antNote">Zusatzinfo</label>
      <input class="form-control" id="antNote" name="note" maxlength="{ant.NOTE_MAX_LEN}"
             placeholder="z. B. 5 m H155, Hauswand im Norden" value="{val('note')}">
      <div class="form-text">Kabeltyp und Kabellänge, Antennentyp, was die Sicht verstellt.
        <strong>Nichts Persönliches</strong>, also keine Namen und keine Adresse.
        Die Zusatzinfo wird nicht veröffentlicht.</div>
    </div>
    <div class="col-12">
      <button class="btn btn-success" type="submit">
        <i class="bi bi-check2 me-1"></i>Speichern
      </button>
    </div>
  </form>
  <hr class="my-4">
  <div class="d-flex flex-wrap gap-2">
    {delete_form}
    <form method="post" class="d-inline">
      {_csrf_field(csrf_token)}
      <input type="hidden" name="action" value="logout">
      <button class="btn btn-sm btn-outline-secondary" type="submit">Sitzung beenden</button>
    </form>
  </div>
</div>
<script>
(function () {{
  var omni = document.getElementById("antKindOmni");
  var dir = document.getElementById("antKindDir");
  if (!omni || !dir) return;
  function sync() {{
    var show = dir.checked;
    document.querySelectorAll(".ant-dir-only").forEach(function (el) {{
      el.hidden = !show;
    }});
  }}
  omni.addEventListener("change", sync);
  dir.addEventListener("change", sync);
  sync();
}})();
</script>
{render_antenna_guide()}
"""


def build_antenna_public_html(
    *,
    node_id: Optional[int],
    csrf_token: str,
    form: Optional[dict[str, Any]] = None,
) -> str:
    """Seiteninhalt für /antenne: Code-Eingabe oder Formular der freigeschalteten Node."""
    if not node_id:
        return _locked_html(csrf_token)
    return _editor_html(int(node_id), csrf_token, form)
