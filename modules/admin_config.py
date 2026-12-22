#!/usr/bin/env python3
# Web-Admin: config.ini als Formular bearbeiten (alle Sektionen/Keys).

from __future__ import annotations

import html
import os
import re
from configparser import ConfigParser
from typing import Dict, List, Optional, Tuple

from modules.admin_config_tooltips import field_tooltip

SECTION_ORDER = [
    "general",
    "interface",
    "emergencyHandler",
    "sentry",
    "bbs",
    "polls",
    "location",
    "checklist",
    "inventory",
    "qrz",
    "repeater",
    "scheduler",
    "motdBroadcast",
    "newsBroadcast",
    "radioMon",
    "fileMon",
    "smtp",
    "messagingSettings",
    "dataPersistence",
    "meshStore",
    "mqttListener",
    "warnings",
    "warnIngest",
    "lagebild",
    "antenna",
    "webAdmin",
]

SECTION_TITLES = {
    "general": "Allgemein",
    "interface": "Radio Interface 1",
    "emergencyHandler": "Notfall-Handler",
    "sentry": "Sentry / Nähe",
    "bbs": "Bulletin Board",
    "polls": "Umfragen",
    "location": "Standort & Warnungen",
    "checklist": "Checkliste",
    "inventory": "Inventar",
    "qrz": "QRZ-Begrüßung",
    "repeater": "Repeater",
    "scheduler": "Scheduler",
    "motdBroadcast": "MOTD-Versand",
    "newsBroadcast": "News-Versand",
    "radioMon": "Funk-Monitor",
    "fileMon": "Datei-Monitor",
    "smtp": "E-Mail",
    "messagingSettings": "Nachrichten",
    "dataPersistence": "Datenspeicher",
    "meshStore": "Mesh-Store (Lagebild/Telemetrie)",
    "lagebild": "Lagebild (Radar)",
    "mqttListener": "MQTT-Mithörer (Lagebild)",
    "warnings": "Warnspeicher (DAB+)",
    "warnIngest": "Warn-Ingest (Listener für Gateways)",
    "antenna": "Antennenpflege",
    "webAdmin": "Web-Admin",
}

FIELD_LABELS = {
    ("location", "enableDEalerts"): "NINA/Katwarn/DWD (!warning Standort, !dealert Hessen)",
    ("location", "deAlertAutoBroadcast"): "Hessen-Warnungen automatisch in Kanäle",
    ("location", "myRegionalKeysDE"): "Legacy (ungenutzt; !dealert = Hessen)",
    ("location", "eAlertBroadcastCh"): "Zusätzliche Kanäle (kommagetrennt)",
    ("location", "alertDuration"): "Abfrage-Intervall (Minuten)",
    ("location", "metar_enabled"): "METAR !metar (nächster Flugplatz)",
    ("location", "wxExtraCommands"): "Kurz-Wetter !uv !regen !blitz (Open-Meteo)",
    ("location", "blitzLiveData"): "Live-Blitzdaten für !blitz (DMI/Blitzortung)",
    ("location", "blitzRadiusKm"): "Suchradius Live-Blitze (km)",
    ("location", "blitzortungUser"): "Blitzortung.org Benutzer (optional)",
    ("location", "blitzortungPassword"): "Blitzortung.org Passwort (optional)",
    ("location", "blitzWatchEnabled"): "Blitzwatch Auto-Warnung (DM + Kanal)",
    ("location", "blitzWatchDefaultRadiusKm"): "Blitzwatch Standard-Radius (km)",
    ("location", "blitzWatchMaxRadiusKm"): "Blitzwatch Max-Radius (km)",
    ("location", "blitzWatchCooldownMin"): "Blitzwatch Cooldown (Minuten)",
    ("location", "blitzWatchPollMin"): "Blitzwatch Abfrage-Intervall (Minuten)",
    ("location", "blitzWatchChannel"): "Blitzwatch Kanal (leer = defaultChannel)",
    ("location", "UseMeteoWxAPI"): "Wetter !wx (Open-Meteo statt NOAA)",
    ("general", "packetDedupEnabled"): "Doppelte Pakete verwerfen (MQTT+UDP)",
    ("general", "packetDedupTtlSeconds"): "Dedup-Speicher (Sekunden)",
    ("general", "packetDedupMaxEntries"): "Dedup-Cache Größe",
    ("general", "respond_by_dm_only"): "Antworten nur per DM",
    ("general", "spaceWeather"): "Weltraumwetter (sun, satpass, …)",
    ("mqttListener", "enabled"): "MQTT-Mithörer aktiv (Traceroutes fürs Lagebild)",
    ("mqttListener", "fromNode"): "Broker-Zugang vom Funk-Node übernehmen",
    ("mqttListener", "host"): "Broker (Host oder Host:Port)",
    ("mqttListener", "port"): "Port (leer = 1883 bzw. 8883 mit TLS)",
    ("mqttListener", "username"): "Benutzername",
    ("mqttListener", "password"): "Passwort",
    ("mqttListener", "tls"): "TLS verwenden",
    ("mqttListener", "rootTopic"): "Root-Topic (vor /2/e/…)",
    ("mqttListener", "clientId"): "Client-ID (leer = automatisch)",
    ("antenna", "enabled"): "Antennenpflege aktiv (ant + /antenne)",
    ("antenna", "antenna_db"): "Antennen-Datenbank (SQLite)",
    ("antenna", "apiUrl"): "MQTT-Webadmin: Basis-URL",
    ("antenna", "apiToken"): "MQTT-Webadmin: API-Token",
    ("antenna", "syncIntervalMin"): "Wiederholversuch alle (Minuten)",
    ("webAdmin", "publicUrl"): "Öffentliche Portal-URL",
    ("webAdmin", "users_db"): "ACP-Benutzer-Datenbank (SQLite)",
    ("webAdmin", "log_dir"): "Log-Ordner (Admin)",
    ("webAdmin", "alert_file"): "Alert-Datei (Pfad)",
    ("webAdmin", "news_file"): "News-Datei (Pfad)",
    ("webAdmin", "trustCloudflareHeaders"): "Cloudflare-Header hinter Loopback vertrauen",
    ("webAdmin", "securityHeaders"): "Security-Header senden",
    ("webAdmin", "authFailLog"): "Login-Fehlversuche loggen (fail2ban)",
    ("webAdmin", "impressumOperator"): "Impressum: Betreiber / Name",
    ("webAdmin", "impressumAddress"): "Impressum: Anschrift",
    ("webAdmin", "impressumEmail"): "Impressum: E-Mail",
    ("webAdmin", "impressumPhone"): "Impressum: Telefon (optional)",
    ("webAdmin", "impressumExtra"): "Impressum: Zusatztext (optional)",
    ("webAdmin", "datenschutzExtra"): "Datenschutz: Zusatztext (optional)",
    ("webAdmin", "api_enabled"): "Service-API aktiv (besser im Tab „API“ steuern)",
    ("messagingSettings", "cmdRateLimitEnabled"): "Befehls-Rate-Limit aktiv",
    ("messagingSettings", "cmdRateLimitMax"): "Max. Befehle / Fenster",
    ("messagingSettings", "cmdRateLimitWindow"): "Rate-Limit-Fenster (Sekunden)",
    ("messagingSettings", "cmdRateLimitNotifyOnce"): "Nur 1 Hinweis-DM / Fenster",
    ("messagingSettings", "cmdExpensiveCooldownSec"): "Cooldown teure Befehle (Sekunden)",
    ("messagingSettings", "cmdExpensiveCommands"): "Teure Befehle (Komma-Liste)",
    ("general", "sysloglevel"): "Syslog-Level",
    ("bbs", "bbsGroupDmMaxRecipients"): "Group-DM Max. Empfänger",
    ("bbs", "bbsGroupDmSendGapSeconds"): "Group-DM Sendepause (Sekunden)",
}

# Explicit <select> options for known enum-like config keys (value == label).
SELECT_CHOICES: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("general", "sysloglevel"): ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
}

PASSWORD_KEYS = frozenset(
    {
        "password",
        "SMTP_PASSWORD",
        "IMAP_PASSWORD",
        "openWebUIAPIKey",
        "n2yoAPIKey",
        "newsAPI_KEY",
        "secret_key",
        "api_token",
        "api_token_hash",
        "apiToken",
    }
)

# Nur über Admin-Tab „API“ pflegen — nicht im generischen Einstellungsformular.
SETTINGS_SKIP_KEYS = frozenset(
    {
        ("webAdmin", "api_token"),
        ("webAdmin", "api_token_hash"),
        ("webAdmin", "api_enabled"),
    }
)

_BOOL_RE = re.compile(r"^(true|false|yes|no)$", re.I)

_PASSWORD_KEYS_LOWER = frozenset(k.lower() for k in PASSWORD_KEYS)
_SETTINGS_SKIP_LOWER = frozenset((s, k.lower()) for s, k in SETTINGS_SKIP_KEYS)


def field_name(section: str, key: str) -> str:
    return f"cfg__{section}__{key}"


def parse_field_name(name: str) -> Optional[Tuple[str, str]]:
    if not name.startswith("cfg__"):
        return None
    parts = name[5:].split("__", 1)
    if len(parts) != 2:
        return None
    return parts[0], parts[1]


def is_bool_value(value: str) -> bool:
    return bool(_BOOL_RE.match((value or "").strip()))


def is_password_key(key: str) -> bool:
    return key in PASSWORD_KEYS or key.lower() in _PASSWORD_KEYS_LOWER


def is_settings_skip_key(section: str, key: str) -> bool:
    return (section, key) in SETTINGS_SKIP_KEYS or (
        section,
        key.lower(),
    ) in _SETTINGS_SKIP_LOWER


def field_select_choices(section: str, key: str) -> Optional[Tuple[str, ...]]:
    """Return fixed select options for a config key, or None for free text."""
    key_l = key.lower()
    for (sec, opt), choices in SELECT_CHOICES.items():
        if sec == section and opt.lower() == key_l:
            return choices
    return None


def find_existing_option(section_proxy, key: str) -> Optional[str]:
    """Return the stored option name matching key case-insensitively, if any."""
    if key in section_proxy:
        return key
    key_l = key.lower()
    for existing in section_proxy:
        if existing.lower() == key_l:
            return existing
    return None


def _template_path(config_file: str) -> str:
    base = os.path.dirname(os.path.abspath(config_file)) or "."
    candidate = os.path.join(base, "config.template")
    if os.path.isfile(candidate):
        return candidate
    # Fallback when cwd ≠ bot root (tests / alternate layouts).
    here = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "config.template"))
    return here if os.path.isfile(here) else candidate


def canonical_option_case_map(config_file: str) -> Dict[str, Dict[str, str]]:
    """section → {lowercase_key: CanonicalCase} from config.template (+ live file)."""
    out: Dict[str, Dict[str, str]] = {}

    def _ingest(path: str, *, overwrite: bool) -> None:
        if not path or not os.path.isfile(path):
            return
        parser = ConfigParser()
        parser.optionxform = str  # type: ignore[method-assign]
        parser.read(path, encoding="utf-8")
        for section in parser.sections():
            bucket = out.setdefault(section, {})
            for key in parser[section]:
                low = key.lower()
                if overwrite or low not in bucket:
                    bucket[low] = key

    # Live file seeds unknown/custom keys; template overwrites with camelCase.
    _ingest(config_file, overwrite=False)
    _ingest(_template_path(config_file), overwrite=True)
    return out


def write_config_file(config, config_file: str) -> None:
    """Write config.ini preserving canonical key case from template/live file.

    Default ConfigParser.optionxform lowercases options on read; a raw
    ``config.write()`` would permanently flatten camelCase keys (and drop
    comments). This helper restores template casing on write while keeping
    every in-memory section/key (including keys absent from the admin form).
    """
    canon = canonical_option_case_map(config_file)
    out = ConfigParser()
    out.optionxform = str  # type: ignore[method-assign]
    for section in config.sections():
        out[section] = {}
        section_canon = canon.get(section, {})
        for key in config[section]:
            out_key = section_canon.get(key.lower(), key)
            out[section][out_key] = config[section][key]
    with open(config_file, "w", encoding="utf-8") as fh:
        out.write(fh)


def ordered_sections(config) -> List[str]:
    seen = set(config.sections())
    out = [s for s in SECTION_ORDER if s in seen]
    for s in sorted(seen):
        if s.startswith("interface") and s != "interface" and s not in out:
            out.append(s)
    for s in sorted(seen):
        if s not in out:
            out.append(s)
    return out


def section_title(section: str) -> str:
    if section in SECTION_TITLES:
        return SECTION_TITLES[section]
    if section.startswith("interface"):
        n = section.replace("interface", "") or "1"
        return f"Radio Interface {n}"
    return section


def field_label(section: str, key: str) -> str:
    if (section, key) in FIELD_LABELS:
        return FIELD_LABELS[(section, key)]
    key_l = key.lower()
    for (sec, opt), label in FIELD_LABELS.items():
        if sec == section and opt.lower() == key_l:
            return label
    return key


def _tooltip_attr(section: str, key: str) -> str:
    tip = field_tooltip(section, key).strip()
    if not tip:
        return ""
    return (
        f' data-bs-toggle="tooltip" data-bs-placement="top" '
        f'data-bs-title="{html.escape(tip, quote=True)}"'
    )


SETTINGS_TOOLTIP_SCRIPT = """
<script>
(function () {
  function initCfgTooltips() {
    if (typeof bootstrap === 'undefined') return;
    document.querySelectorAll('#admin-settings-form [data-bs-toggle="tooltip"]').forEach(function (el) {
      var existing = bootstrap.Tooltip.getInstance(el);
      if (existing) existing.dispose();
      new bootstrap.Tooltip(el, {
        delay: { show: 250, hide: 80 },
        trigger: 'hover focus',
        customClass: 'cfg-field-tooltip'
      });
    });
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initCfgTooltips);
  } else {
    initCfgTooltips();
  }
})();
</script>
"""


def build_settings_form_html(config) -> str:
    chunks: List[str] = [
        '<p class="text-muted small">'
        "Alle Werte aus <code>config.ini</code>. Viele Einstellungen gelten sofort nach Speichern; "
        "Interface- oder Log-Level-Änderungen ggf. Bot neu starten. "
        "Fahre mit der Maus über einen Feldnamen (ⓘ) für eine Kurzerklärung."
        "</p>",
        '<form method="post" id="admin-settings-form">',
        '<div id="settingsAccordion" class="accordion">',
    ]

    for idx, section in enumerate(ordered_sections(config)):
        sec_title = html.escape(section_title(section))
        collapse_id = f"cfgSec{idx}"
        btn_cls = "accordion-button" if idx == 0 else "accordion-button collapsed"
        collapse_cls = "accordion-collapse collapse show" if idx == 0 else "accordion-collapse collapse"
        chunks.append('<div class="accordion-item">')
        chunks.append(
            f'<h2 class="accordion-header">'
            f'<button class="{btn_cls}" type="button" data-bs-toggle="collapse" '
            f'data-bs-target="#{collapse_id}">{sec_title}</button></h2>'
        )
        chunks.append(
            f'<div id="{collapse_id}" class="{collapse_cls}" data-bs-parent="#settingsAccordion">'
            f'<div class="accordion-body"><div class="row g-3">'
        )

        for key in config[section]:
            if is_settings_skip_key(section, key):
                continue
            raw = config[section][key]
            fname = field_name(section, key)
            label = html.escape(field_label(section, key))
            tip_attr = _tooltip_attr(section, key)
            label_html = (
                f'<label class="form-label small mb-1 cfg-field-label"{tip_attr}>'
                f'<span class="cfg-field-label__text">{label}</span>'
                f'<i class="bi bi-info-circle cfg-field-label__icon" aria-hidden="true"></i>'
                f"</label>"
            )

            if is_password_key(key):
                inp = (
                    f'<input type="password" class="form-control form-control-sm" '
                    f'name="{html.escape(fname)}" autocomplete="new-password" '
                    f'placeholder="(leer = unverändert)">'
                )
            elif field_select_choices(section, key) is not None:
                choices = list(field_select_choices(section, key) or ())
                current = (raw or "").strip()
                cur_up = current.upper()
                known = {c.upper() for c in choices}
                if current and cur_up not in known:
                    choices = [current] + choices
                opts: List[str] = []
                for opt in choices:
                    sel = " selected" if opt.upper() == cur_up else ""
                    opts.append(
                        f'<option value="{html.escape(opt, quote=True)}"{sel}>'
                        f"{html.escape(opt)}</option>"
                    )
                inp = (
                    f'<select class="form-select form-select-sm" name="{html.escape(fname)}">'
                    f"{''.join(opts)}</select>"
                )
            elif is_bool_value(raw):
                low = raw.strip().lower()
                sel_true = "selected" if low in ("true", "yes") else ""
                sel_false = "selected" if low in ("false", "no") else ""
                inp = (
                    f'<select class="form-select form-select-sm" name="{html.escape(fname)}">'
                    f'<option value="True" {sel_true}>True</option>'
                    f'<option value="False" {sel_false}>False</option>'
                    f"</select>"
                )
            elif len(raw) > 80 or "\n" in raw:
                inp = (
                    f'<textarea class="form-control form-control-sm font-monospace" '
                    f'name="{html.escape(fname)}" rows="3">{html.escape(raw)}</textarea>'
                )
            else:
                inp = (
                    f'<input type="text" class="form-control form-control-sm" '
                    f'name="{html.escape(fname)}" value="{html.escape(raw)}">'
                )

            chunks.append(f'<div class="col-md-6 col-lg-4">{label_html}{inp}</div>')

        chunks.append("</div></div></div>")

    chunks.append("</div>")
    chunks.append(
        '<div class="mt-4">'
        '<button type="submit" class="btn btn-success">Einstellungen speichern</button>'
        "</div></form>"
    )
    chunks.append(SETTINGS_TOOLTIP_SCRIPT)
    return "".join(chunks)


def apply_form_to_config(config, form, *, config_file: str) -> None:
    """Merge submitted cfg__* fields into config.ini; keep all non-form keys.

    Only keys present in the POST update existing options (matched
    case-insensitively so ``cfg__location__blitzwatchenabled`` updates
    ``blitzWatchEnabled``). Keys absent from the form are left untouched —
    the save must not rebuild the INI from form fields alone. Password
    fields left blank stay unchanged. The file is rewritten with canonical
    camelCase from ``config.template`` where known.
    """
    for name, value in form.items():
        parsed = parse_field_name(name)
        if not parsed:
            continue
        section, key = parsed
        if is_settings_skip_key(section, key):
            continue
        if section not in config:
            config[section] = {}
        if is_password_key(key) and not (value or "").strip():
            continue
        existing = find_existing_option(config[section], key)
        dest_key = existing if existing is not None else key
        new_val = (value or "").strip()
        allowed = field_select_choices(section, key)
        if allowed is not None:
            allowed_up = {a.upper() for a in allowed}
            if new_val.upper() not in allowed_up:
                continue
            # Canonical casing from SELECT_CHOICES
            for opt in allowed:
                if opt.upper() == new_val.upper():
                    new_val = opt
                    break
        if existing is not None and config[section][existing] == new_val:
            continue
        config[section][dest_key] = new_val

    write_config_file(config, config_file)
