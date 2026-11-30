#!/usr/bin/env python3
# Run: python -m pytest modules/test_lora_fullpower.py -q

from __future__ import annotations

import re
from pathlib import Path

import pytest

from modules import lora_fullpower as fp

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "setting,licensed,official,full",
    [
        (14, False, None, None),
        (26, False, 14, 14),
        (27, False, 15, 22),
        (28, False, 15, 22),
        (30, False, 15, 22),
        (0, False, 15, 22),
        (30, True, 22, 22),
    ],
)
def test_chip_power_matches_firmware_logic(setting, licensed, official, full):
    if official is None:
        assert fp.chip_power(setting, fp.OFFICIAL_TX_GAIN_LORA) == fp.chip_power(setting, fp.FULLPOWER_TX_GAIN_LORA)
        return
    assert fp.chip_power(setting, fp.OFFICIAL_TX_GAIN_LORA, licensed) == official
    assert fp.chip_power(setting, fp.FULLPOWER_TX_GAIN_LORA, licensed) == full


def test_fullpower_curve_only_differs_at_the_region_maximum():
    for setting in range(0, 27):
        if setting == 0:
            continue
        assert fp.chip_power(setting, fp.FULLPOWER_TX_GAIN_LORA) == fp.chip_power(setting, fp.OFFICIAL_TX_GAIN_LORA)


def test_curves_fit_the_firmware_limit_of_22_points():
    assert len(fp.OFFICIAL_TX_GAIN_LORA) == len(fp.FULLPOWER_TX_GAIN_LORA) == 22


def test_connector_estimate_reaches_about_30_dbm_only_in_full_power():
    assert fp.connector_estimate(fp.chip_power(27, fp.OFFICIAL_TX_GAIN_LORA)) == 27
    assert fp.connector_estimate(fp.chip_power(27, fp.FULLPOWER_TX_GAIN_LORA)) == 30


def test_python_and_shell_tables_match():
    sh = (REPO / "script" / "install" / "fullpower.sh").read_text(encoding="utf-8")
    full = re.search(r'^FULL_TABLE="\[(.*?)\]"', sh, re.M).group(1)
    official = re.search(r'^OFFICIAL_TABLE="\[(.*?)\]"', sh, re.M).group(1)
    assert tuple(int(v) for v in full.split(",")) == fp.FULLPOWER_TX_GAIN_LORA
    assert tuple(int(v) for v in official.split(",")) == fp.OFFICIAL_TX_GAIN_LORA
    yaml = (REPO / "script" / "install" / "radios.d" / "lora-hat-rak-6421-pi-hat.yaml").read_text(encoding="utf-8")
    assert fp.read_tx_gain_table(str(REPO / "script" / "install" / "radios.d" / "lora-hat-rak-6421-pi-hat.yaml")) == (
        fp.OFFICIAL_TX_GAIN_LORA
    )
    assert "TX_GAIN_LORA" in yaml


@pytest.mark.parametrize(
    "table,profile",
    [
        (fp.OFFICIAL_TX_GAIN_LORA, "standard"),
        (fp.FULLPOWER_TX_GAIN_LORA, "fullpower"),
        ((5,), "custom"),
    ],
)
def test_detect_profile_reads_yaml(tmp_path: Path, table, profile):
    d = tmp_path / "available.d"
    d.mkdir()
    (d / fp.LORA_YAML_NAME).write_text(
        "Lora:\n  # TX_GAIN_LORA: [1]\n  TX_GAIN_LORA: [" + ", ".join(map(str, table)) + "]\n", encoding="utf-8"
    )
    status = fp.detect_profile(str(tmp_path))
    assert status.profile == profile and status.table == tuple(table)


def test_detect_profile_unknown_without_yaml(tmp_path: Path):
    assert fp.detect_profile(str(tmp_path)).profile == "unknown"
    assert fp.describe_setting(27, False, fp.detect_profile(str(tmp_path))) == ""


def test_describe_setting_mentions_chip_and_connector():
    status = fp.FullPowerStatus("fullpower", fp.FULLPOWER_TX_GAIN_LORA, "x")
    text = fp.describe_setting(30, False, status)
    assert "27 dBm" in text and "SX1262 22 dBm" in text and "30 dBm am Antennenanschluss" in text
