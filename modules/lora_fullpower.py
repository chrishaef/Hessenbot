#!/usr/bin/env python3
# RAK13302 PA curve (TX_GAIN_LORA) as meshtasticd uses it: what a lora.tx_power setting really means at the chip,
# and whether the Hessenbot full-power profile (script/install/fullpower.sh) is active in the LoRa YAML.
# Mirrors RadioInterface::applyModemConfig/limitPower from meshtastic/firmware (Portduino, region EU_868).
# Run: python -m pytest modules/test_lora_fullpower.py -q

from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

OFFICIAL_TX_GAIN_LORA: Tuple[int, ...] = (9, 9, 10, 11, 9, 8, 9, 10, 10, 10, 11, 12, 12, 12, 12, 12, 12, 12, 12, 10, 9, 8)
FULLPOWER_TX_GAIN_LORA: Tuple[int, ...] = (9, 9, 10, 11, 9, 8, 9, 10, 10, 10, 11, 12, 12, 12, 12, 12, 11, 10, 9, 8, 7, 5)

REGION_POWER_LIMIT_DBM = 27  # EU_868 powerLimit; applies unless the node is in HAM mode (is_licensed)
SX126X_MAX_POWER_DBM = 22  # meshtasticd default for SX126x (YAML SX126X_MAX_POWER must stay unset on the RAK13302)
PA_TYPICAL_GAIN_AT_MAX_DB = 8  # SKY66122 gain at 22 dBm drive (last official curve point): about 30 dBm at the connector

LORA_YAML_NAME = "lora-hat-rak-6421-pi-hat.yaml"
_TX_GAIN_RE = re.compile(r"^\s*TX_GAIN_LORA:\s*(.*?)\s*(?:#.*)?$")


def firmware_setting(tx_power: int, licensed: bool = False) -> int:
    """lora.tx_power after the region limit (0 = region maximum, above the limit = limit, HAM mode = no limit)."""
    power = int(tx_power)
    if power == 0 or (power > REGION_POWER_LIMIT_DBM and not licensed):
        power = REGION_POWER_LIMIT_DBM
    return power


def chip_power(tx_power: int, table: Sequence[int], licensed: bool = False) -> int:
    """SX1262 output (dBm) the firmware programs for a lora.tx_power setting with the given TX_GAIN_LORA curve."""
    power = firmware_setting(tx_power, licensed)
    gains: List[int] = list(table)
    if not licensed:
        if len(gains) == 1:
            power -= gains[0]
        elif gains:
            for radio_dbm, gain in enumerate(gains):
                if radio_dbm + gain > power or radio_dbm == len(gains) - 1:
                    power -= gain
                    break
    return min(power, SX126X_MAX_POWER_DBM)


def connector_estimate(chip_dbm: int) -> int:
    """Rough power at the RAK13302 antenna connector (chip dBm + official PA gain); not measured, antenna gain excluded."""
    index = max(0, min(chip_dbm, len(OFFICIAL_TX_GAIN_LORA) - 1))
    return chip_dbm + OFFICIAL_TX_GAIN_LORA[index]


def read_tx_gain_table(path: str) -> Optional[Tuple[int, ...]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                match = _TX_GAIN_RE.match(line)
                if match and not line.lstrip().startswith("#"):
                    values = re.findall(r"-?\d+", match.group(1))
                    return tuple(int(v) for v in values) if values else None
    except OSError:
        return None
    return None


@dataclass(frozen=True)
class FullPowerStatus:
    profile: str  # "fullpower" | "standard" | "custom" | "unknown"
    table: Optional[Tuple[int, ...]]
    path: str


def detect_profile(meshtasticd_etc: Optional[str] = None) -> FullPowerStatus:
    base = meshtasticd_etc or os.environ.get("MESHTASTICD_ETC", "/etc/meshtasticd")
    for sub in ("available.d", "config.d"):
        path = os.path.join(base, sub, LORA_YAML_NAME)
        table = read_tx_gain_table(path)
        if table is None:
            continue
        if table == FULLPOWER_TX_GAIN_LORA:
            return FullPowerStatus("fullpower", table, path)
        if table == OFFICIAL_TX_GAIN_LORA:
            return FullPowerStatus("standard", table, path)
        return FullPowerStatus("custom", table, path)
    return FullPowerStatus("unknown", None, "")


def describe_setting(tx_power: int, licensed: bool, status: FullPowerStatus) -> str:
    """One German line: what the current setting does at the chip (empty when the curve is unknown)."""
    if status.table is None:
        return ""
    setting = firmware_setting(tx_power, licensed)
    chip = chip_power(tx_power, status.table, licensed)
    note = f"Firmware-Setting {setting} dBm → SX1262 {chip} dBm"
    if status.profile in ("fullpower", "standard"):
        note += f" → ca. {connector_estimate(chip)} dBm am Antennenanschluss (Schätzung, ohne Antennengewinn)"
    return note


# --- Web admin switch: request file for the root helper (script/install/fullpower.sh install-helper) -----------------

def _request_dir() -> str:
    return os.environ.get("HB_FULLPOWER_REQUEST_DIR", "/var/lib/hessenbot-fullpower")


def _result_path() -> str:
    return os.path.join(os.environ.get("HB_FULLPOWER_RESULT_DIR", "/run/hessenbot-fullpower"), "result")


def _path_unit() -> str:
    return os.path.join(os.environ.get("SYSTEMD_DIR", "/etc/systemd/system"), "hessenbot-fullpower.path")


def helper_available() -> bool:
    """True when the root helper is installed and the bot may drop a request into its directory."""
    request_dir = _request_dir()
    return os.path.isfile(_path_unit()) and os.path.isdir(request_dir) and os.access(request_dir, os.W_OK | os.X_OK)


def _read_result() -> Optional[dict]:
    try:
        with open(_result_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def request_profile(enable: bool, timeout: float = 20.0, poll: float = 0.25) -> Tuple[bool, str]:
    """Ask the root helper to switch the full-power profile and wait for its result (it restarts meshtasticd)."""
    if not helper_available():
        return False, "Root-Helper nicht installiert (einmalig: sudo bash script/install/fullpower.sh install-helper)."
    action = "on" if enable else "off"
    nonce = secrets.token_hex(8)
    request_path = os.path.join(_request_dir(), "request")
    tmp_path = os.path.join(_request_dir(), f".request.{nonce}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(f"{action} {nonce}\n")
        os.replace(tmp_path, request_path)
    except OSError as e:
        return False, f"Anfrage konnte nicht geschrieben werden: {e!s}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = _read_result()
        if result and result.get("nonce") == nonce:
            return bool(result.get("ok")), str(result.get("message") or "")
        time.sleep(poll)
    return False, "Keine Rückmeldung des Root-Helpers (Anfrage abgelegt; Status unten prüfen, ggf. journalctl -u hessenbot-fullpower)."
