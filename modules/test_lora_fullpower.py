#!/usr/bin/env python3
# Run: python -m pytest modules/test_lora_fullpower.py -q

from __future__ import annotations

import re
from pathlib import Path

import pytest

from modules import lora_fullpower as fp

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "setting,official,full",
    [
        (1, -8, 1),
        (14, 5, 14),
        (20, 9, 20),
        (22, 10, 22),
        (26, 14, 22),
        (27, 15, 22),
        (0, 15, 22),
    ],
)
def test_chip_power_official_curve_vs_full_gain(setting, official, full):
    assert fp.chip_power(setting, fp.OFFICIAL_TX_GAIN_LORA) == official
    assert fp.chip_power(setting, fp.FULLGAIN_TX_GAIN_LORA) == full


def test_full_gain_chip_power_equals_setting_up_to_22():
    for setting in range(1, 23):
        assert fp.chip_power(setting, fp.FULLGAIN_TX_GAIN_LORA) == setting


def test_connector_estimate_adds_11_db_in_full_gain():
    assert fp.connector_estimate(20) == 31
    assert fp.connector_estimate(22) == 33


@pytest.mark.parametrize("full_gain,expected", [(False, (0, 27)), (True, (1, 22))])
def test_power_range(full_gain, expected):
    assert fp.power_range(full_gain) == expected


def test_curves_fit_the_firmware_limit_of_22_points():
    assert len(fp.OFFICIAL_TX_GAIN_LORA) == len(fp.LEGACY_FULLPOWER_TX_GAIN_LORA) == 22
    assert len(fp.FULLGAIN_TX_GAIN_LORA) == 1


def test_python_and_shell_tables_match():
    sh = (REPO / "script" / "install" / "fullpower.sh").read_text(encoding="utf-8")

    def table(name: str):
        return tuple(int(v) for v in re.search(rf'^{name}="\[(.*?)\]"', sh, re.M).group(1).split(","))

    assert table("FULLGAIN_TABLE") == fp.FULLGAIN_TX_GAIN_LORA
    assert table("OFFICIAL_TABLE") == fp.OFFICIAL_TX_GAIN_LORA
    assert table("LEGACY_TABLE") == fp.LEGACY_FULLPOWER_TX_GAIN_LORA
    yaml_path = REPO / "script" / "install" / "radios.d" / "lora-hat-rak-6421-pi-hat.yaml"
    assert fp.read_tx_gain_table(str(yaml_path)) == fp.OFFICIAL_TX_GAIN_LORA


@pytest.mark.parametrize(
    "table,profile",
    [
        (fp.OFFICIAL_TX_GAIN_LORA, "standard"),
        (fp.FULLGAIN_TX_GAIN_LORA, "fullgain"),
        (fp.LEGACY_FULLPOWER_TX_GAIN_LORA, "fullgain"),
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
    assert not ok and "Root-Helper" in msg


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
