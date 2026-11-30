#!/usr/bin/env python3
# Admin Node Settings: lora.tx_power and the "Full gain" switch.
# Run: python -m pytest modules/test_admin_node_settings_tx_power.py -q

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from modules import admin_web_ops as ops
from modules import lora_fullpower


@pytest.mark.parametrize(
    "current,raw,full_gain,mode_changed,expected",
    [
        (14, "", False, False, (None, None)),
        (14, None, False, False, (None, None)),
        (14, "14", False, False, (None, None)),
        (14, "0", False, False, (0, None)),
        (14, "27", False, False, (27, None)),
        (14, "20", True, False, (20, None)),
        (14, "22", True, False, (22, None)),
        (14, "1", True, False, (1, None)),
        (30, "30", False, False, (None, None)),
        (20, "20", True, True, (None, None)),
    ],
)
def test_plan_tx_power_change_accepts_valid_values(current, raw, full_gain, mode_changed, expected):
    assert ops.plan_tx_power_change(current, raw, full_gain, mode_changed) == expected


@pytest.mark.parametrize(
    "current,raw,full_gain,mode_changed",
    [
        (14, "28", False, False),
        (14, "-1", False, False),
        (14, "23", True, False),
        (14, "0", True, False),
        (27, "27", True, True),
        (14, "abc", False, False),
        (14, "14.5", False, False),
    ],
)
def test_plan_tx_power_change_rejects_out_of_range(current, raw, full_gain, mode_changed):
    value, err = ops.plan_tx_power_change(current, raw, full_gain, mode_changed)
    assert value is None and err


class _FakeNode:
    def __init__(self, tx_power: int) -> None:
        self.localConfig = SimpleNamespace(
            device=SimpleNamespace(role=0, rebroadcast_mode=0, node_info_broadcast_secs=900),
            position=SimpleNamespace(
                position_broadcast_secs=900,
                position_broadcast_smart_enabled=False,
                gps_enabled=False,
                fixed_position=True,
            ),
            lora=SimpleNamespace(tx_power=tx_power, tx_enabled=True),
        )
        self.written: List[str] = []

    def writeConfig(self, name: str) -> None:
        self.written.append(name)

    def setOwner(self, **_kw: Any) -> None:
        raise AssertionError("owner unchanged")

    def setFixedPosition(self, *_a: Any) -> None:
        raise AssertionError("position unchanged")


def _settings(tx_power: int) -> Dict[str, Any]:
    return {
        "short_name": "HB",
        "long_name": "Hessenbot",
        "role": 0,
        "rebroadcast_mode": 0,
        "node_info_broadcast_secs": 900,
        "position_broadcast_secs": 900,
        "fixed_position": True,
        "latitude": 50.1,
        "longitude": 8.6,
        "altitude_m": None,
        "lora_tx_power": tx_power,
    }


def _form(**extra: str) -> Dict[str, str]:
    base = {
        "short_name": "HB",
        "long_name": "Hessenbot",
        "role": "0",
        "rebroadcast_mode": "0",
        "node_info_broadcast_secs": "900",
        "position_broadcast_secs": "900",
        "latitude": "50.1",
        "longitude": "8.6",
        "altitude_m": "",
    }
    base.update(extra)
    return base


def _apply(monkeypatch, node: _FakeNode, form: Dict[str, str]):
    monkeypatch.setattr(ops, "_local_node_for_iface", lambda _i: (node, None))
    monkeypatch.setattr(
        ops, "fetch_local_node_settings", lambda _i: (None, _settings(node.localConfig.lora.tx_power))
    )
    return ops.apply_local_node_settings(1, form)


def _status(monkeypatch, profile, helper=True):
    table = {
        "fullgain": lora_fullpower.FULLGAIN_TX_GAIN_LORA,
        "standard": lora_fullpower.OFFICIAL_TX_GAIN_LORA,
        "unknown": None,
    }[profile]
    monkeypatch.setattr(
        lora_fullpower, "detect_profile", lambda *_a, **_k: lora_fullpower.FullPowerStatus(profile, table, "x")
    )
    monkeypatch.setattr(lora_fullpower, "helper_available", lambda: helper)


def _form_fg(enable: bool, **extra: str) -> Dict[str, str]:
    form = _form(fullgain_present="1", **extra)
    if enable:
        form["fullgain_enable"] = "1"
    return form


def test_apply_tx_power_official_mode_range(monkeypatch):
    _status(monkeypatch, "standard")
    node = _FakeNode(14)
    ok, msg = _apply(monkeypatch, node, _form(tx_power="28"))
    assert not ok and "0–27" in msg and node.written == []
    ok, msg = _apply(monkeypatch, node, _form(tx_power="27"))
    assert ok, msg
    assert node.localConfig.lora.tx_power == 27 and node.written == ["lora"]


def test_apply_tx_power_without_field_leaves_lora_untouched(monkeypatch):
    _status(monkeypatch, "standard")
    node = _FakeNode(27)
    ok, msg = _apply(monkeypatch, node, _form())
    assert ok and msg == "Keine Änderungen." and node.written == []


def test_apply_enabling_full_gain_writes_chip_power_then_switches(monkeypatch):
    _status(monkeypatch, "standard")
    calls: List[bool] = []
    monkeypatch.setattr(lora_fullpower, "request_profile", lambda en, *a, **k: calls.append(en) or (True, "ok"))
    node = _FakeNode(27)
    ok, msg = _apply(monkeypatch, node, _form_fg(True, tx_power="20"))
    assert ok, msg
    assert node.localConfig.lora.tx_power == 20 and node.written == ["lora"]
    assert calls == [True] and "Full gain an" in msg


def test_apply_enabling_full_gain_rejects_value_above_chip_maximum(monkeypatch):
    _status(monkeypatch, "standard")
    calls: List[bool] = []
    monkeypatch.setattr(lora_fullpower, "request_profile", lambda en, *a, **k: calls.append(en) or (True, "ok"))
    node = _FakeNode(27)
    ok, msg = _apply(monkeypatch, node, _form_fg(True, tx_power="27"))
    assert not ok and "1–22" in msg and calls == [] and node.written == []


def test_apply_disabling_full_gain_needs_no_extra_confirmation(monkeypatch):
    _status(monkeypatch, "fullgain")
    calls: List[bool] = []
    monkeypatch.setattr(lora_fullpower, "request_profile", lambda en, *a, **k: calls.append(en) or (True, "ok"))
    node = _FakeNode(20)
    ok, msg = _apply(monkeypatch, node, _form_fg(False, tx_power="20"))
    assert ok, msg
    assert calls == [False] and "Full gain aus" in msg and node.written == []


def test_apply_unchanged_full_gain_does_not_call_helper(monkeypatch):
    _status(monkeypatch, "fullgain")
    monkeypatch.setattr(lora_fullpower, "request_profile", lambda *a, **k: pytest.fail("helper must not be called"))
    node = _FakeNode(20)
    ok, msg = _apply(monkeypatch, node, _form_fg(True, tx_power="20"))
    assert ok and msg == "Keine Änderungen."


def test_apply_full_gain_range_is_enforced_while_on(monkeypatch):
    _status(monkeypatch, "fullgain")
    node = _FakeNode(20)
    ok, msg = _apply(monkeypatch, node, _form_fg(True, tx_power="25"))
    assert not ok and "1–22" in msg


def test_apply_full_gain_helper_missing_blocks_switch(monkeypatch):
    _status(monkeypatch, "standard", helper=False)
    node = _FakeNode(14)
    ok, msg = _apply(monkeypatch, node, _form_fg(True, tx_power="14"))
    assert not ok and "Root-Helper" in msg and node.written == []


def test_apply_reports_helper_failure(monkeypatch):
    _status(monkeypatch, "standard")
    monkeypatch.setattr(lora_fullpower, "request_profile", lambda *a, **k: (False, "Timeout"))
    node = _FakeNode(14)
    ok, msg = _apply(monkeypatch, node, _form_fg(True, tx_power="14"))
    assert not ok and "Timeout" in msg


_FORM_SETTINGS = {
    "iface_type": "tcp",
    "node_num": 1,
    "node_id_hex": "!00000001",
    "config_latitude": 50.1,
    "config_longitude": 8.6,
    "lora_region": "EU_868",
    "lora_modem_preset": "SHORT_SLOW",
    "lora_channel_num": 0,
    "lora_tx_enabled": True,
}


def _render(tx_power: int) -> str:
    settings = {**_settings(tx_power), **_FORM_SETTINGS}
    return ops.build_node_settings_html(settings, iface_id=1, ifaces=[1], form_action="/node-settings")


def test_form_official_mode_is_minimal(monkeypatch):
    _status(monkeypatch, "standard")
    out = _render(14)
    assert 'name="tx_power"' in out and 'min="0" max="27"' in out and 'value="14"' in out
    assert 'name="fullgain_enable"' in out and "Full gain" in out and 'name="fullgain_present"' in out
    assert " checked" not in out.split('name="fullgain_enable"', 1)[1].split(">", 1)[0]
    assert 'id="ns-tx-est" hidden' in out
    assert out.count(ops.FULL_GAIN_WARNING_TEXT) == 1  # present in the DOM, shown by CSS only while the box is ticked
    assert "hb-fg-warn{display:none}" in out and ".form-check-input:checked~.hb-fg-warn{display:block}" in out
    assert 'name="tx_power_confirm"' not in out and "fullpower.sh" not in out and "sudo" not in out


def test_form_full_gain_mode_range_and_estimate(monkeypatch):
    _status(monkeypatch, "fullgain")
    out = _render(20)
    assert 'min="1" max="22"' in out and 'value="20"' in out
    assert "≈ 31 dBm am Anschluss" in out and 'id="ns-tx-est" hidden' not in out
    assert " checked" in out.split('name="fullgain_enable"', 1)[1].split(">", 1)[0]


def test_form_full_gain_clamps_stale_value_into_range(monkeypatch):
    _status(monkeypatch, "fullgain")
    assert 'value="22"' in _render(27)


def test_form_warning_text_is_exact():
    assert ops.FULL_GAIN_WARNING_TEXT == (
        "WARNUNG! Der Full Gain Modus lässt Sendeleistung bis ~33dBm zu! Antennengewinn, Leitungs- und "
        "Filterverluste beachten um zulässigen EIRP nicht zu überschreiten!"
    )


def test_form_without_helper_disables_switch_and_has_no_present_marker(monkeypatch):
    _status(monkeypatch, "standard", helper=False)
    out = _render(14)
    assert "disabled" in out.split('name="fullgain_enable"', 1)[1].split(">", 1)[0]
    assert 'name="fullgain_present"' not in out and "sudo" not in out


def test_form_without_yaml_has_no_switch(monkeypatch):
    _status(monkeypatch, "unknown")
    out = _render(14)
    assert 'name="tx_power"' in out and 'name="fullgain_enable"' not in out
