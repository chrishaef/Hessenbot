#!/usr/bin/env python3
# Web-Admin: config.ini als Formular bearbeiten (alle Sektionen/Keys).

from __future__ import annotations

import html
import os
import re
from configparser import ConfigParser
from typing import Dict, List, Optional, Tuple

from modules.admin_config_labels import DESCRIPTIONS, LABELS, SECTION_GROUPS, SECTION_INTROS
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
    "interface": "Funkgerät 1",
    "emergencyHandler": "Notfall-Handler",
    "sentry": "Nähe & Höhe (Sentry)",
    "bbs": "Bulletin Board (BBS)",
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
    "meshStore": "Mesh-Store",
    "channelTest": "Channel-Test",
    "lagebild": "Lagebild",
    "mqttListener": "MQTT-Mithörer",
    "warnings": "Warnspeicher",
    "warnIngest": "Warn-Ingest",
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
    ("webAdmin", "sessionHours"): "Sitzungsdauer (Stunden)",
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
    ("general", "sort_by"): ("relevancy", "popularity", "publishedAt"),
    ("interface", "type"): ("serial", "tcp", "ble"),
    ("interface2", "type"): ("serial", "tcp", "ble"),
    ("lagebild", "access"): ("public", "users"),
    ("webAdmin", "proxyMode"): ("cloudflare", "forwarded", "none"),
    ("lagebild", "viewCenter"): ("region", "bot"),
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

# Schalter und Skriptpfade, über die der Bot Befehle auf dem Host ausführt.
# Im Web nur Anzeige: Wer einen ACP-Zugang mit Einstellungsrecht übernimmt, soll
# damit nicht zu einer Shell auf dem Host kommen.
CONFIG_ONLY_KEYS = frozenset(
    {
        ("fileMon", "allowXcmd"),
        ("fileMon", "enable_runShellCmd"),
        ("sentry", "cmdShellSentryAlerts"),
        ("sentry", "sentryAlertNear"),
        ("sentry", "sentryAlertAway"),
        # Die Rückfrage vor x:-Befehlen: nicht aus dem Web abschaltbar.
        ("fileMon", "twoFactor_enabled"),
        ("fileMon", "twoFactor_timeout"),
    }
)
CONFIG_ONLY_HINT = "nur in config.ini änderbar"

# Dateien und Ordner, die der Bot anlegt, beschreibt, leert oder im ACP anzeigt.
# Aus dem Web nur unter data/ oder logs/ im Bot-Verzeichnis.
PATH_KEYS = frozenset(
    {
        ("fileMon", "file_path"),
        ("fileMon", "news_file_path"),
        ("webAdmin", "alert_file"),
        ("webAdmin", "news_file"),
        ("webAdmin", "log_dir"),
        ("webAdmin", "users_db"),
        ("meshStore", "db"),
        ("warnings", "db"),
        ("lagebild", "tileCacheDir"),
        ("bbs", "bbsdb"),
        ("location", "locations_db"),
        ("location", "blitzwatch_db"),
        ("checklist", "checklist_db"),
        ("inventory", "inventory_db"),
        ("qrz", "qrz_db"),
        ("antenna", "antenna_db"),
    }
)
# Altbestand: alert.txt direkt im Bot-Verzeichnis bleibt für die Alert-Datei gültig.
_LEGACY_ALERT_KEYS = frozenset({("fileMon", "file_path"), ("webAdmin", "alert_file")})

# Zugangsdaten des Portals selbst: nur Administratoren, auch wenn der Bereich
# „Einstellungen“ an andere Rollen delegiert ist.
ADMIN_ONLY_KEYS = frozenset(
    {
        ("webAdmin", "password"),
        ("webAdmin", "secret_key"),
        ("webAdmin", "username"),
        ("webAdmin", "users_db"),
    }
)

_BOOL_RE = re.compile(r"^(true|false|yes|no)$", re.I)
# Alles, was nach Zugangsdaten klingt, wird als Passwortfeld gezeigt (nie vorbelegt).
_SECRET_NAME_RE = re.compile(r"pass|token|secret|psk", re.I)

_PASSWORD_KEYS_LOWER = frozenset(k.lower() for k in PASSWORD_KEYS)
_SETTINGS_SKIP_LOWER = frozenset((s, k.lower()) for s, k in SETTINGS_SKIP_KEYS)
_CONFIG_ONLY_LOWER = frozenset((s, k.lower()) for s, k in CONFIG_ONLY_KEYS)
_PATH_KEYS_LOWER = frozenset((s, k.lower()) for s, k in PATH_KEYS)
_LEGACY_ALERT_LOWER = frozenset((s, k.lower()) for s, k in _LEGACY_ALERT_KEYS)
_ADMIN_ONLY_LOWER = frozenset((s, k.lower()) for s, k in ADMIN_ONLY_KEYS)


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
    return (
        key in PASSWORD_KEYS
        or key.lower() in _PASSWORD_KEYS_LOWER
        or bool(_SECRET_NAME_RE.search(key))
    )


def is_config_only_key(section: str, key: str) -> bool:
    """Schlüssel, der im Web nur angezeigt wird (siehe CONFIG_ONLY_KEYS)."""
    return (section, key.lower()) in _CONFIG_ONLY_LOWER


def is_admin_only_key(section: str, key: str) -> bool:
    """Schlüssel, den nur Administratoren sehen und ändern (siehe ADMIN_ONLY_KEYS)."""
    return (section, key.lower()) in _ADMIN_ONLY_LOWER


def is_path_key(section: str, key: str) -> bool:
    return (section, key.lower()) in _PATH_KEYS_LOWER


def path_is_inside(path: str, *bases: str) -> bool:
    """True, wenn ``path`` (Links aufgelöst) eines der Verzeichnisse ist oder darin liegt."""
    target = os.path.realpath(path)
    for base in bases:
        root = os.path.realpath(base)
        if target == root or target.startswith(root + os.sep):
            return True
    return False


def config_path_error(section: str, key: str, value: str) -> Optional[str]:
    """Fehlertext, wenn ein Pfad-Wert aus dem Web nicht erlaubt ist, sonst None.

    Erlaubt: leer (Standard) und relative Pfade, die unter data/ oder logs/ im
    Bot-Verzeichnis landen. Abgelehnt: absolute Pfade, ``..`` und alles, was
    (auch über Links) außerhalb davon liegt.
    """
    from modules.paths import path_in_repo

    text = (value or "").strip()
    if not text:
        return None
    if (section, key.lower()) in _LEGACY_ALERT_LOWER and text == "alert.txt":
        return None
    norm = text.replace("\\", "/")
    bad = (
        os.path.isabs(text)
        or norm.startswith(("/", "~"))
        or bool(re.match(r"^[A-Za-z]:", text))
        or ".." in norm.split("/")
    )
    if not bad:
        bad = not path_is_inside(
            path_in_repo(text), path_in_repo("data"), path_in_repo("logs")
        )
    if bad:
        return (
            f"{field_label(section, key)} ([{section}] {key}): Der Pfad muss unter data/ oder "
            "logs/ im Bot-Verzeichnis liegen (kein absoluter Pfad, kein „..“). "
            "Andere Orte lassen sich nur direkt in config.ini eintragen."
        )
    return None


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


# Abschnitts- und Schlüsselnamen, die das Web-Formular setzen darf.
_CONFIG_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
# Steuerzeichen außer Tab und Zeilenumbruch, dazu die Unicode-Zeilentrenner.
_CONFIG_CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029]")


def is_config_name(name: str) -> bool:
    """True für Abschnitts-/Schlüsselnamen aus Buchstaben, Ziffern und Unterstrich."""
    return bool(_CONFIG_NAME_RE.match(name or ""))


def clean_config_value(value, *, multiline: bool = True) -> str:
    """Wert für config.ini säubern.

    CR LF und ein einzelnes CR werden zu LF: ConfigParser.write schützt nur LF,
    beim Einlesen beendet aber auch ein einzelnes CR die Zeile, so dass sich über
    einen Wert Schlüssel und Abschnitte einschleusen ließen. Übrige Steuerzeichen
    fallen weg. ``multiline=False`` macht aus Zeilenumbrüchen Leerzeichen.
    """
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONFIG_CTRL_RE.sub("", text)
    if not multiline:
        text = text.replace("\n", " ")
    return text


def _ini_safe_name(name: str, *, section: bool) -> bool:
    """Name lässt sich schreiben, ohne die Struktur der INI-Datei zu verändern."""
    if not name or name != name.strip() or _CONFIG_CTRL_RE.search(name) or "\n" in name or "\r" in name:
        return False
    if section:
        return "[" not in name and "]" not in name
    return not any(ch in name for ch in "=:[]") and name[0] not in "#;"


def write_config_file(config, config_file: str) -> None:
    """Write config.ini preserving canonical key case from template/live file.

    Default ConfigParser.optionxform lowercases options on read; a raw
    ``config.write()`` would permanently flatten camelCase keys (and drop
    comments). This helper restores template casing on write while keeping
    every in-memory section/key (including keys absent from the admin form).

    Werte laufen durch clean_config_value; Namen, die die Dateistruktur
    verändern würden, werden nicht geschrieben.
    """
    canon = canonical_option_case_map(config_file)
    # Roh lesen und ohne Interpolation schreiben: ``%%`` und ``%(…)s`` bleiben, wie
    # sie in der Datei stehen (sonst würde der ersetzte Wert festgeschrieben).
    out = ConfigParser(interpolation=None)
    out.optionxform = str  # type: ignore[method-assign]
    for section in config.sections():
        if not _ini_safe_name(section, section=True):
            continue
        out[section] = {}
        section_canon = canon.get(section, {})
        for key in config[section]:
            if not _ini_safe_name(key, section=False):
                continue
            out_key = section_canon.get(key.lower(), key)
            out[section][out_key] = clean_config_value(config.get(section, key, raw=True))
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
        return f"Funkgerät {n}"
    return section


def _label_section(section: str) -> str:
    """interface3 … interface9 tragen dieselben Felder wie interface2."""
    if section.startswith("interface") and section not in ("interface", "interface2"):
        return "interface2"
    return section


def humanize_key(key: str) -> str:
    """Notlösung für Schlüssel ohne hinterlegten Namen: aus camelCase/snake_case lesbare Wörter machen."""
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key.replace("_", " ")).split()
    text = " ".join(w if w.isupper() else w.lower() for w in words)
    return text[:1].upper() + text[1:] if text else key


def field_label(section: str, key: str) -> str:
    """Lesbarer Name einer Einstellung (nie der rohe Schlüssel, wenn es sich vermeiden lässt)."""
    section = _label_section(section)
    key_l = key.lower()
    for table in (FIELD_LABELS, LABELS):
        if (section, key) in table:
            return table[(section, key)]
        for (sec, opt), label in table.items():
            if sec == section and opt.lower() == key_l:
                return label
    return humanize_key(key)


def field_description(section: str, key: str, *, is_bool: bool = False) -> str:
    """Was die Einstellung bewirkt — Text, der auf der Seite direkt unter dem Namen steht."""
    lookup = _label_section(section)
    key_l = key.lower()
    # DESCRIPTIONS vor dem Tooltip: field_tooltip liefert sonst immer einen Fallback-Text.
    text = next((d for (sec, opt), d in DESCRIPTIONS.items() if sec == lookup and opt.lower() == key_l), "")
    if not text:
        text = field_tooltip(lookup, key).strip()
    if is_bool and text:
        # Die Beschreibungen stammen aus der Zeit der True/False-Auswahl; der Schalter kennt An und Aus.
        text = re.sub(r"\bTrue\b", "An", text)
        text = re.sub(r"\bFalse\b", "Aus", text)
    return text


def grouped_sections(config) -> List[Tuple[str, List[str]]]:
    """Abschnitte der Konfiguration in den Gruppen der Navigation; Unbekanntes unter „Weitere“."""
    present = ordered_sections(config)
    out: List[Tuple[str, List[str]]] = []
    used: set = set()
    for group, names in SECTION_GROUPS:
        members = [n for n in names if n in present]
        if members:
            out.append((group, members))
            used.update(members)
    rest = [n for n in present if n not in used]
    if rest:
        out.append(("Weitere", rest))
    return out


_template_defaults_cache: Optional[Dict[Tuple[str, str], str]] = None


def template_defaults() -> Dict[Tuple[str, str], str]:
    """Auslieferungswerte aus config.template: (Abschnitt, schlüssel kleingeschrieben) → Wert."""
    global _template_defaults_cache
    if _template_defaults_cache is None:
        parser = ConfigParser(interpolation=None)
        parser.optionxform = str
        try:
            parser.read(_template_path(""), encoding="utf-8")
        except Exception:
            pass
        _template_defaults_cache = {
            (sec, key.lower()): (parser[sec][key] or "").strip() for sec in parser.sections() for key in parser[sec]
        }
    return _template_defaults_cache


SETTINGS_PAGE_SCRIPT = """
<script>
(function () {
  var form = document.getElementById('admin-settings-form');
  if (!form) return;
  var sections = [].slice.call(form.querySelectorAll('[data-cfg-section]'));
  var links = [].slice.call(form.querySelectorAll('[data-cfg-nav]'));
  var rows = [].slice.call(form.querySelectorAll('.cfg-row'));
  var search = document.getElementById('cfgSearch');
  var info = document.getElementById('cfgSearchInfo');
  var changedInfo = document.getElementById('cfgChanged');
  form.classList.add('cfg-page--js');

  function controlOf(row) { return row.querySelector('input:not([type=hidden]), select, textarea'); }
  function valueOf(el) { return el.type === 'checkbox' ? (el.checked ? 'True' : 'False') : el.value; }
  rows.forEach(function (row) { var el = controlOf(row); if (el) row.dataset.initial = valueOf(el); });

  function current() {
    var id = (location.hash || '').replace('#cfg-', '');
    return sections.some(function (s) { return s.dataset.cfgSection === id; }) ? id : sections[0].dataset.cfgSection;
  }

  function render() {
    var q = (search && search.value || '').trim().toLowerCase();
    var active = current();
    var hits = 0;
    sections.forEach(function (sec) {
      var name = sec.dataset.cfgSection;
      var count = 0;
      [].forEach.call(sec.querySelectorAll('.cfg-row'), function (row) {
        var match = !q || row.dataset.cfgSearch.indexOf(q) !== -1;
        row.hidden = !match;
        if (match) count++;
      });
      sec.hidden = q ? count === 0 : name !== active;
      hits += q ? count : 0;
      links.forEach(function (a) {
        if (a.dataset.cfgNav !== name) return;
        a.classList.toggle('acp-subnav__link--active', !q && name === active);
        a.classList.toggle('acp-subnav__link--dim', !!q && count === 0);
        var badge = a.querySelector('[data-cfg-count]');
        if (badge) badge.textContent = q && count ? count : '';
        if (!q && name === active) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      });
    });
    var nav = form.querySelector('.acp-subnav');
    var on = nav && nav.querySelector('.acp-subnav__link--active');
    if (on && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = Math.max(0, on.offsetLeft - nav.offsetLeft - 24);
    if (info) {
      info.hidden = !q;
      info.textContent = q ? (hits ? hits + ' Treffer für „' + search.value.trim() + '“' : 'Keine Einstellung passt zu „' + search.value.trim() + '“.') : '';
    }
  }

  function track() {
    var n = 0;
    rows.forEach(function (row) {
      var el = controlOf(row);
      if (!el) return;
      var changed = valueOf(el) !== row.dataset.initial && !(el.type === 'password' && !el.value);
      row.classList.toggle('cfg-row--changed', changed);
      if (changed) n++;
      var state = row.querySelector('[data-cfg-switch-label]');
      if (state) state.textContent = el.checked ? 'An' : 'Aus';
    });
    if (changedInfo) changedInfo.textContent = n ? (n === 1 ? '1 Änderung noch nicht gespeichert' : n + ' Änderungen noch nicht gespeichert') : '';
  }

  links.forEach(function (a) {
    a.addEventListener('click', function () { if (search) search.value = ''; setTimeout(render, 0); });
  });
  window.addEventListener('hashchange', render);
  if (search) search.addEventListener('input', render);
  form.addEventListener('input', track);
  form.addEventListener('change', track);
  render();
  track();
})();
</script>
"""


def _control_html(section: str, key: str, raw: str, fname: str, ident: str) -> Tuple[str, bool]:
    """Eingabeelement einer Einstellung. Gibt (HTML, ist_schalter) zurück."""
    name = html.escape(fname, quote=True)
    if is_config_only_key(section, key):
        # Nur Anzeige, ohne name-Attribut: Der Wert wird nicht gesendet und beim
        # Speichern ohnehin ignoriert.
        return (
            f'<input type="text" class="form-control form-control-sm" id="{ident}" '
            f'value="{html.escape(raw)}" disabled>'
            f'<div class="form-text cfg-row__locked">{html.escape(CONFIG_ONLY_HINT)}</div>'
        ), False
    if is_password_key(key):
        return (
            f'<input type="password" class="form-control form-control-sm" id="{ident}" '
            f'name="{name}" autocomplete="new-password" placeholder="(leer = unverändert)">'
        ), False
    choices = field_select_choices(section, key)
    if choices is not None:
        options = list(choices)
        current = (raw or "").strip()
        if current and current.upper() not in {c.upper() for c in options}:
            options = [current] + options
        opts = "".join(
            f'<option value="{html.escape(opt, quote=True)}"{" selected" if opt.upper() == current.upper() else ""}>'
            f"{html.escape(opt)}</option>" for opt in options
        )
        return f'<select class="form-select form-select-sm" id="{ident}" name="{name}">{opts}</select>', False
    if is_bool_value(raw):
        on = raw.strip().lower() in ("true", "yes")
        # Ein nicht gesetzter Haken wird vom Browser nicht gesendet: Das versteckte Feld liefert dann "False".
        return (
            '<div class="form-check form-switch cfg-switch">'
            f'<input type="hidden" name="{name}" value="False">'
            f'<input class="form-check-input" type="checkbox" role="switch" id="{ident}" name="{name}" '
            f'value="True"{" checked" if on else ""}>'
            f'<span class="cfg-switch__state" data-cfg-switch-label>{"An" if on else "Aus"}</span></div>'
        ), True
    if len(raw) > 60 or "\n" in raw:
        return (
            f'<textarea class="form-control form-control-sm font-monospace" id="{ident}" '
            f'name="{name}" rows="3">{html.escape(raw)}</textarea>'
        ), False
    return (
        f'<input type="text" class="form-control form-control-sm" id="{ident}" '
        f'name="{name}" value="{html.escape(raw)}">'
    ), False


def _row_html(section: str, key: str, raw: str, index: int) -> str:
    fname = field_name(section, key)
    ident = f"cfg-f-{index}"
    is_bool = (
        not is_config_only_key(section, key)
        and not is_password_key(key)
        and field_select_choices(section, key) is None
        and is_bool_value(raw)
    )
    title = field_label(section, key)
    description = field_description(section, key, is_bool=is_bool)
    control, _ = _control_html(section, key, raw, fname, ident)
    default = template_defaults().get((_label_section(section), key.lower()))
    default_html = ""
    if default is not None and not is_password_key(key) and default != (raw or "").strip():
        shown = {"true": "An", "false": "Aus"}.get(default.lower(), default) if is_bool else default
        shown = shown if len(shown) <= 40 else shown[:39] + "…"
        default_html = f'<span class="cfg-row__default">Standard: {html.escape(shown) if shown else "leer"}</span>'
    haystack = html.escape(f"{title} {description} {key} {section}".lower(), quote=True)
    desc_html = f'<p class="cfg-row__desc">{html.escape(description)}</p>' if description else ""
    return (
        f'<div class="cfg-row" data-cfg-search="{haystack}">'
        '<div class="cfg-row__text">'
        f'<label class="cfg-row__title" for="{ident}">{html.escape(title)}</label>'
        f"{desc_html}"
        f'<div class="cfg-row__meta"><code class="cfg-row__key" title="Schlüssel in config.ini, Abschnitt '
        f'[{html.escape(section, quote=True)}]">{html.escape(key)}</code>{default_html}</div>'
        "</div>"
        f'<div class="cfg-row__control">{control}</div>'
        "</div>"
    )


def build_settings_form_html(config, *, is_admin: bool = True) -> str:
    """Seite „Einstellungen“: links die Abschnitte, rechts je Einstellung Name, Erklärung und Eingabe.

    Werte werden roh gezeigt (ohne ``%(…)s``-Ersetzung des Parsers), damit ein Wert
    nicht den Inhalt eines anderen Schlüssels, etwa eines Passworts, sichtbar macht.
    ``is_admin=False`` lässt die Zugangsdaten des Portals (ADMIN_ONLY_KEYS) weg.
    """
    groups = grouped_sections(config)
    nav: List[str] = [
        '<nav class="acp-subnav" aria-label="Abschnitte der Einstellungen">',
        '<div class="cfg-search"><input type="search" id="cfgSearch" class="form-control form-control-sm" '
        'placeholder="Einstellung suchen …" aria-label="Einstellung suchen" autocomplete="off"></div>',
    ]
    body: List[str] = [
        '<p class="cfg-page__lead">Gespeichert wird in <code>config.ini</code>. Die meisten Werte gelten sofort '
        "nach dem Speichern; Änderungen am Funkgerät-Anschluss oder am Log-Level ggf. erst nach einem Neustart "
        "des Bots.</p>",
        '<p class="cfg-page__search-info" id="cfgSearchInfo" role="status" hidden></p>',
    ]
    index = 0
    for group, sections in groups:
        nav.append(f'<div class="acp-subnav__group">{html.escape(group)}</div>')
        for section in sections:
            title = html.escape(section_title(section))
            anchor = html.escape(f"cfg-{section}", quote=True)
            nav.append(
                f'<a class="acp-subnav__link" href="#{anchor}" data-cfg-nav="{html.escape(section, quote=True)}">'
                f'<span>{title}</span><span class="acp-subnav__count" data-cfg-count></span></a>'
            )
            intro = SECTION_INTROS.get(_label_section(section), "")
            body.append(
                f'<section class="cfg-section" id="{anchor}" data-cfg-section="{html.escape(section, quote=True)}">'
                f'<h2 class="cfg-section__title">{title}</h2>'
            )
            if intro:
                body.append(f'<p class="cfg-section__intro">{html.escape(intro)}</p>')
            body.append('<div class="cfg-rows">')
            for key in config[section]:
                if is_settings_skip_key(section, key):
                    continue
                if not is_admin and is_admin_only_key(section, key):
                    continue
                index += 1
                body.append(_row_html(section, key, config.get(section, key, raw=True) or "", index))
            body.append("</div></section>")
    nav.append("</nav>")
    body.append(
        '<div class="cfg-savebar">'
        '<button type="submit" class="btn btn-success">Einstellungen speichern</button>'
        '<span class="cfg-savebar__info" id="cfgChanged" role="status"></span>'
        "</div>"
    )
    return (
        '<form method="post" id="admin-settings-form" class="acp-split cfg-page">'
        + "".join(nav)
        + '<div class="acp-split__main">' + "".join(body) + "</div></form>"
        + SETTINGS_PAGE_SCRIPT
    )


def apply_form_to_config(config, form, *, config_file: str, is_admin: bool = True) -> None:
    """Merge submitted cfg__* fields into config.ini; keep all non-form keys.

    Only keys present in the POST update existing options (matched
    case-insensitively so ``cfg__location__blitzwatchenabled`` updates
    ``blitzWatchEnabled``). Keys absent from the form are left untouched —
    the save must not rebuild the INI from form fields alone. Password
    fields left blank stay unchanged. The file is rewritten with canonical
    camelCase from ``config.template`` where known.

    Nicht aus dem Web änderbar: CONFIG_ONLY_KEYS (Befehlsausführung) und, ohne
    ``is_admin``, ADMIN_ONLY_KEYS. Ein geänderter Pfad-Wert außerhalb von data/
    und logs/ bricht das Speichern mit ValueError ab; es wird dann nichts
    übernommen.
    """
    # Schalter senden ein verstecktes "False" und, wenn gesetzt, zusätzlich "True": Der letzte Wert zählt.
    if hasattr(form, "getlist"):
        pairs = [(name, form.getlist(name)[-1]) for name in form.keys()]
    else:
        pairs = list(form.items())
    # Abschnitte, die es gibt: in der Datei oder in config.template. Der Feldname
    # kommt vom Client; neue Abschnitte legt das Formular nicht an.
    known_sections = set(config.sections()) | set(canonical_option_case_map(config_file))
    changes: List[Tuple[str, str, str]] = []
    errors: List[str] = []
    for name, value in pairs:
        parsed = parse_field_name(name)
        if not parsed:
            continue
        section, key = parsed
        if not (is_config_name(section) and is_config_name(key)):
            continue
        if section not in known_sections:
            continue
        if is_settings_skip_key(section, key) or is_config_only_key(section, key):
            continue
        if not is_admin and is_admin_only_key(section, key):
            continue
        if is_password_key(key) and not (value or "").strip():
            continue
        existing = find_existing_option(config[section], key) if section in config else None
        dest_key = existing if existing is not None else key
        new_val = clean_config_value(value).strip()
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
        # Roh vergleichen: das Formular zeigt die Werte ohne %(…)s-Ersetzung.
        if existing is not None and (config.get(section, existing, raw=True) or "") == new_val:
            continue
        if is_path_key(section, key):
            err = config_path_error(section, key, new_val)
            if err:
                errors.append(err)
                continue
        changes.append((section, dest_key, new_val))

    if errors:
        raise ValueError(" ".join(errors))
    for section, dest_key, new_val in changes:
        if section not in config:
            config[section] = {}
        config[section][dest_key] = new_val

    write_config_file(config, config_file)
