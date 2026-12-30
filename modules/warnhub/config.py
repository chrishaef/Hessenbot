"""Einstellungen des Warnspeichers, unabhängig von modules.settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

MODES = ("disabled", "shadow", "manual", "automatic")

# Quellen der Kanal-Übersicht: (Schlüssel, Beschriftung). Onlinequellen kommen über
# die NINA-Schnittstelle des Bundes; "nina" steht für alles, was dort nicht MoWaS,
# Katwarn oder DWD ist (BIWAPP, Hochwasserportal, Polizei).
ONLINE_SOURCES = (
    ("mowas", "MoWaS"),
    ("katwarn", "Katwarn"),
    ("nina", "NINA (übrige)"),
    ("dwd", "DWD Wetter"),
)
SOURCE_DAB = "dab"
SOURCE_DAB_TEST = "dab_test"
ROUTE_SOURCES = ONLINE_SOURCES + ((SOURCE_DAB, "DAB+"), (SOURCE_DAB_TEST, "DAB+ Testwarnungen"))
ROUTE_KEYS = tuple(key for key, _label in ROUTE_SOURCES)


# Warnstufen (einheitlich für DWD und CAP-Angaben) und die Auswahl je Kanal für Wetterwarnungen
SEVERITY_LABELS = {0: "unbekannt", 1: "Wetterwarnung", 2: "markantes Wetter", 3: "Unwetter",
                   4: "extremes Unwetter"}
DWD_MIN_CHOICES = ((0, "aus"), (1, "alle"), (2, "ab markantem Wetter"), (3, "ab Unwetter"),
                   (4, "nur extremes Unwetter"))


# Mehr Nachrichten je Kurztext lässt der Bot nie zu, gleich was eingestellt ist (Wert des Gateways: aux.max_parts)
MAX_PARTS = 4


def aux_method_key(processor_id, method, ruleset_version) -> str:
    """Schreibweise eines AUX-Verfahrens in allowedAuxMethods: processor_id/method@ruleset_version."""
    return f"{processor_id}/{method}@{ruleset_version}"


def split_aux_methods(entries) -> tuple:
    """Einträge aus allowedAuxMethods teilen: (gültige, Einträge in alter Form).

    Gültig ist nur processor_id/method@ruleset_version mit allen drei Angaben. Ein Eintrag in
    der früheren Form (method oder method@ruleset_version) gibt nichts mehr frei.
    """
    valid, legacy = [], []
    for entry in entries or []:
        entry = str(entry).strip()
        if not entry:
            continue
        processor_id, slash, rest = entry.partition("/")
        method, at, ruleset = rest.partition("@")
        if slash and at and processor_id.strip() and method.strip() and ruleset.strip():
            valid.append(aux_method_key(processor_id.strip(), method.strip(), ruleset.strip()))
        else:
            legacy.append(entry)
    return valid, legacy


def online_source_key(provider: str) -> str:
    """Anbieter einer Onlinewarnung → Spalte der Kanal-Übersicht."""
    name = (provider or "").strip().casefold()
    return name if name in ("mowas", "katwarn", "dwd") else "nina"


@dataclass
class HubConfig:
    enabled: bool = False
    db_path: str = "data/warnings.db"

    # --- Ingest ---
    ingest_enabled: bool = True      # False: keine Annahme, weder über das Portal noch am eigenen Port
    via_portal: bool = True          # Annahme über das Webportal (dessen Port)
    own_listener: bool = False       # zusätzlich ein eigener Listener an host:port
    host: str = "127.0.0.1"
    port: int = 8443
    tls_cert: str = ""
    tls_key: str = ""
    allow_insecure_http: bool = False
    max_request_bytes: int = 262144
    rate_limit_per_min: int = 600
    unauth_limit_per_min: int = 60
    max_bytes_per_day: int = 52428800   # gespeicherte Byte je Gateway und Tag (UTC); 0 = keine Grenze

    # --- Betrieb ---
    mode: str = "shadow"
    dispatcher: bool = True
    channels: List[int] = field(default_factory=list)
    interface: int = 1
    test_channel: Optional[int] = None
    max_bytes: int = 200
    min_interval_s: int = 60
    max_per_hour: int = 6
    gateway_auto_per_hour: int = 10     # automatische Freigaben je Gateway und Stunde; 0 = keine Grenze
    max_age_min: int = 60
    retry_limit: int = 2
    retry_delay_s: int = 120

    # --- Fachliche Regeln ---
    region_file: str = ""
    region_districts: List[str] = field(default_factory=list)
    online_poll_min: int = 10
    weather_gap_min: int = 60        # so lange nicht gelistet: gleiche Überschrift ist eine neue Wetterwarnung
    status_stale_s: int = 180
    active_hold_min: int = 120
    list_hours: int = 12
    incident_window_min: int = 720
    multi_gateway_window_s: int = 300
    duplicate_policy: str = "hold"
    allowed_aux_methods: List[str] = field(default_factory=list)
    # Kurztexte aus mehreren Funknachrichten (processor.parts)
    multipart: bool = False          # False: nur Ergebnisse mit einer Nachricht kommen für den Versand in Frage
    max_parts: int = 4               # höchstens so viele Nachrichten je Ergebnis (1 bis 4)
    part_delay_s: int = 10           # Abstand zwischen zwei Nachrichten eines Ergebnisses
    send_incomplete: bool = False    # unvollständige Ergebnisse automatisch senden (jede Nachricht mit „+“)
    auto_partial: bool = False
    auto_ensemble_scope: bool = False
    enrichment_park_min: int = 10
    retain_days: int = 365
    retain_irrelevant_days: int = 14
    retain_function_test_days: int = 2

    def normalized(self) -> "HubConfig":
        if self.mode not in MODES:
            self.mode = "shadow"
        if self.duplicate_policy not in ("hold", "send"):
            self.duplicate_policy = "hold"
        self.max_bytes = max(60, min(int(self.max_bytes), 228))
        self.max_parts = max(1, min(int(self.max_parts), MAX_PARTS))
        self.part_delay_s = max(0, min(int(self.part_delay_s), 600))
        self.max_request_bytes = max(16384, int(self.max_request_bytes))
        return self

    @property
    def tls(self) -> bool:
        return bool(self.tls_cert and self.tls_key)


def parse_int_list(raw: str) -> List[int]:
    out: List[int] = []
    for part in str(raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def from_settings(settings) -> HubConfig:
    """HubConfig aus modules.settings (Attribute warn_*)."""
    cfg = HubConfig()
    for name in cfg.__dataclass_fields__:
        attr = f"warn_{name}"
        if hasattr(settings, attr):
            setattr(cfg, name, getattr(settings, attr))
    return cfg.normalized()
