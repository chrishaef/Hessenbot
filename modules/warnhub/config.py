"""Einstellungen des Warnspeichers, unabhängig von modules.settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

MODES = ("disabled", "shadow", "manual", "automatic")


@dataclass
class HubConfig:
    enabled: bool = False
    db_path: str = "data/warnings.db"

    # --- Ingest-Listener (eigener Port, getrennt vom Webportal) ---
    host: str = "127.0.0.1"
    port: int = 8443
    tls_cert: str = ""
    tls_key: str = ""
    allow_insecure_http: bool = False
    max_request_bytes: int = 262144
    rate_limit_per_min: int = 600
    unauth_limit_per_min: int = 60

    # --- Betrieb ---
    mode: str = "shadow"
    dispatcher: bool = True
    channels: List[int] = field(default_factory=list)
    interface: int = 1
    test_channel: Optional[int] = None
    max_bytes: int = 200
    min_interval_s: int = 60
    max_per_hour: int = 6
    max_age_min: int = 60
    retry_limit: int = 2
    retry_delay_s: int = 120

    # --- Fachliche Regeln ---
    region_file: str = ""
    status_stale_s: int = 180
    active_hold_min: int = 120
    list_hours: int = 12
    incident_window_min: int = 720
    multi_gateway_window_s: int = 300
    duplicate_policy: str = "hold"
    allowed_aux_methods: List[str] = field(default_factory=list)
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
