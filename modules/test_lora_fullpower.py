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


def _helper_dirs(tmp_path, monkeypatch):
    req = tmp_path / "request"
    run = tmp_path / "run"
    sysd = tmp_path / "systemd"
    for d in (req, run, sysd):
        d.mkdir()
    monkeypatch.setenv("HB_FULLPOWER_REQUEST_DIR", str(req))
    monkeypatch.setenv("HB_FULLPOWER_RESULT_DIR", str(run))
    monkeypatch.setenv("SYSTEMD_DIR", str(sysd))
    return req, run, sysd


def test_helper_available_needs_unit_and_writable_request_dir(tmp_path, monkeypatch):
    req, _run, sysd = _helper_dirs(tmp_path, monkeypatch)
    assert not fp.helper_available()
    (sysd / "hessenbot-fullpower.path").write_text("x")
    assert fp.helper_available()


def test_request_profile_without_helper_fails_fast(tmp_path, monkeypatch):
    _helper_dirs(tmp_path, monkeypatch)
    ok, msg = fp.request_profile(True, timeout=0.2)
    assert not ok and "install-helper" in msg


def test_request_profile_writes_request_and_reads_matching_result(tmp_path, monkeypatch):
    import json
    import threading
    import time

    req, run, sysd = _helper_dirs(tmp_path, monkeypatch)
    (sysd / "hessenbot-fullpower.path").write_text("x")

    def fake_root_helper():
        for _ in range(100):
            path = req / "request"
            if path.exists():
                action, nonce = path.read_text().split()
                path.unlink()
                (run / "result").write_text(json.dumps({"action": "old", "nonce": "stale", "ok": False, "message": "stale"}))
                time.sleep(0.1)
                (run / "result").write_text(json.dumps({"action": action, "nonce": nonce, "ok": True, "message": "done " + action}))
                return
            time.sleep(0.05)

    t = threading.Thread(target=fake_root_helper)
    t.start()
    ok, msg = fp.request_profile(True, timeout=5, poll=0.05)
    t.join()
    assert ok and msg == "done on"


def test_request_profile_times_out_without_result(tmp_path, monkeypatch):
    _req, _run, sysd = _helper_dirs(tmp_path, monkeypatch)
    (sysd / "hessenbot-fullpower.path").write_text("x")
    ok, msg = fp.request_profile(False, timeout=0.3, poll=0.05)
    assert not ok and "Rückmeldung" in msg
