#!/usr/bin/env python3
# Admin Node Settings: lora.tx_power (no hard cap, confirmation above the EU-safe level).
# Run: python -m pytest modules/test_admin_node_settings_tx_power.py -q

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from modules import admin_web_ops as ops
from modules import lora_fullpower


@pytest.mark.parametrize(
    "current,raw,confirmed,high,expected",
    [
        (14, "", False, False, (None, None)),
        (14, None, False, False, (None, None)),
        (14, "14", False, False, (None, None)),
        (22, "22", False, False, (None, None)),
        (14, "10", False, False, (10, None)),
        (14, "14", True, False, (None, None)),
        (14, "22", True, False, (22, None)),
        (14, "27", True, False, (27, None)),
        (14, "28", False, True, (28, None)),
        (14, "30", False, True, (30, None)),
        (14, "max", False, True, (30, None)),
        (30, "30", False, False, (None, None)),
        (14, "0", True, False, (0, None)),
        (0, "0", False, False, (None, None)),
        (0, "10", False, False, (10, None)),
        (30, "14", False, False, (14, None)),
        (30, "20", True, False, (20, None)),
    ],
)
def test_plan_tx_power_change_accepts_valid_values(current, raw, confirmed, high, expected):
    assert ops.plan_tx_power_change(current, raw, confirmed, high) == expected


@pytest.mark.parametrize("current,raw", [(14, "15"), (14, "22"), (14, "27"), (30, "20"), (14, "0"), (30, "0")])
def test_plan_tx_power_change_requires_confirmation_above_eu_safe(current, raw):
    value, err = ops.plan_tx_power_change(current, raw, False)
    assert value is None
    assert err and "bestätigen" in err and "ERP/EIRP" in err
    assert "illegal" not in err.lower() and "nicht legal" not in err.lower()


@pytest.mark.parametrize("raw", ["28", "30", "max"])
def test_plan_tx_power_change_above_region_max_needs_high_confirmation(raw):
    value, err = ops.plan_tx_power_change(14, raw, True, False)
    assert value is None and err and "27 dBm" in err and "Verantwortung" in err
    assert "illegal" not in err.lower() and "nicht legal" not in err.lower()


@pytest.mark.parametrize("raw", ["-1", "31", "abc", "14.5"])
def test_plan_tx_power_change_rejects_invalid(raw):
    value, err = ops.plan_tx_power_change(14, raw, True)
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


def test_apply_high_tx_power_needs_confirmation_and_writes_nothing(monkeypatch):
    node = _FakeNode(14)
    ok, msg = _apply(monkeypatch, node, _form(tx_power="30"))
    assert not ok and "Bestätigung" in msg
    assert node.localConfig.lora.tx_power == 14 and node.written == []


def test_apply_high_tx_power_with_confirmation_is_not_clamped(monkeypatch):
    node = _FakeNode(14)
    ok, msg = _apply(monkeypatch, node, _form(tx_power="30", tx_power_confirm="1"))
    assert not ok and "27 dBm" in msg and node.written == []
    ok, msg = _apply(monkeypatch, node, _form(tx_power="30", tx_power_high_confirm="1"))
    assert ok, msg
    assert node.localConfig.lora.tx_power == 30
    assert node.written == ["lora"]
    assert "30 dBm" in msg


def test_apply_tx_power_zero_is_region_max_and_needs_confirmation(monkeypatch):
    node = _FakeNode(14)
    ok, msg = _apply(monkeypatch, node, _form(tx_power="0"))
    assert not ok and "bestätigen" in msg and "Regions-Maximum" in msg
    assert node.localConfig.lora.tx_power == 14 and node.written == []
    ok, msg = _apply(monkeypatch, node, _form(tx_power="0", tx_power_confirm="1"))
    assert ok, msg
    assert node.localConfig.lora.tx_power == 0 and node.written == ["lora"]


def test_apply_lowering_tx_power_needs_no_confirmation(monkeypatch):
    node = _FakeNode(27)
    ok, msg = _apply(monkeypatch, node, _form(tx_power="14"))
    assert ok, msg
    assert node.localConfig.lora.tx_power == 14 and node.written == ["lora"]


def test_apply_without_tx_power_field_leaves_lora_untouched(monkeypatch):
    node = _FakeNode(27)
    ok, msg = _apply(monkeypatch, node, _form())
    assert ok and msg == "Keine Änderungen."
    assert node.written == []


def test_node_settings_form_shows_tx_power_field_and_warning():
    settings = {
        **_settings(22),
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
    out = ops.build_node_settings_html(settings, iface_id=1, ifaces=[1], form_action="/node-settings")
    assert 'name="tx_power"' in out and 'value="22"' in out and 'max="30"' in out
    assert 'name="tx_power_confirm"' in out and 'name="tx_power_high_confirm"' in out
    assert "ERP/EIRP" in out and "RAK13302" in out and "Filterverluste" in out
    assert "Regions-Maximum" in out and "HAM-Modus" in out
    assert "illegal" not in out.lower() and "nicht legal" not in out.lower()


def _status(monkeypatch, profile, table, helper):
    monkeypatch.setattr(
        lora_fullpower, "detect_profile", lambda *_a, **_k: lora_fullpower.FullPowerStatus(profile, table, "x")
    )
    monkeypatch.setattr(lora_fullpower, "helper_available", lambda: helper)


@pytest.mark.parametrize(
    "profile,table,checked",
    [
        ("fullpower", lora_fullpower.FULLPOWER_TX_GAIN_LORA, True),
        ("standard", lora_fullpower.OFFICIAL_TX_GAIN_LORA, False),
    ],
)
def test_overview_shows_fullpower_switch_when_helper_installed(monkeypatch, profile, table, checked):
    _status(monkeypatch, profile, table, True)
    out = ops._fullpower_status_html({"lora_tx_power": 30, "is_licensed": False})
    assert 'name="fullpower_enable"' in out and 'name="fullpower_present"' in out
    assert (" checked" in out.split('name="fullpower_enable"', 1)[1].split(">", 1)[0]) is checked
    assert "SX1262" in out and "illegal" not in out.lower() and "nicht legal" not in out.lower()


def test_overview_shows_install_hint_without_helper(monkeypatch):
    _status(monkeypatch, "standard", lora_fullpower.OFFICIAL_TX_GAIN_LORA, False)
    out = ops._fullpower_status_html({"lora_tx_power": 30, "is_licensed": False})
    assert 'name="fullpower_enable"' not in out and "fullpower.sh install-helper" in out


def _profile_form(monkeypatch, current_profile, *, enable, high_confirm, calls):
    table = (
        lora_fullpower.FULLPOWER_TX_GAIN_LORA if current_profile == "fullpower" else lora_fullpower.OFFICIAL_TX_GAIN_LORA
    )
    _status(monkeypatch, current_profile, table, True)
    monkeypatch.setattr(
        lora_fullpower, "request_profile", lambda en, *a, **k: calls.append(en) or (True, "ok")
    )
    form = _form(fullpower_present="1")
    if enable:
        form["fullpower_enable"] = "1"
    if high_confirm:
        form["tx_power_high_confirm"] = "1"
    return form


def test_apply_enabling_profile_needs_high_confirmation(monkeypatch):
    calls: List[bool] = []
    node = _FakeNode(27)
    form = _profile_form(monkeypatch, "standard", enable=True, high_confirm=False, calls=calls)
    ok, msg = _apply(monkeypatch, node, form)
    assert not ok and "Bestätigung" in msg and calls == []


def test_apply_enabling_profile_calls_helper(monkeypatch):
    calls: List[bool] = []
    node = _FakeNode(27)
    form = _profile_form(monkeypatch, "standard", enable=True, high_confirm=True, calls=calls)
    ok, msg = _apply(monkeypatch, node, form)
    assert ok and calls == [True] and "Volllast-Profil an" in msg


def test_apply_disabling_profile_needs_no_confirmation(monkeypatch):
    calls: List[bool] = []
    node = _FakeNode(27)
    form = _profile_form(monkeypatch, "fullpower", enable=False, high_confirm=False, calls=calls)
    ok, msg = _apply(monkeypatch, node, form)
    assert ok and calls == [False] and "Volllast-Profil aus" in msg


def test_apply_unchanged_profile_does_not_call_helper(monkeypatch):
    calls: List[bool] = []
    node = _FakeNode(27)
    form = _profile_form(monkeypatch, "fullpower", enable=True, high_confirm=False, calls=calls)
    ok, msg = _apply(monkeypatch, node, form)
    assert ok and calls == [] and msg == "Keine Änderungen."


def test_apply_reports_helper_failure(monkeypatch):
    node = _FakeNode(27)
    form = _profile_form(monkeypatch, "standard", enable=True, high_confirm=True, calls=[])
    monkeypatch.setattr(lora_fullpower, "request_profile", lambda *a, **k: (False, "Timeout"))
    ok, msg = _apply(monkeypatch, node, form)
    assert not ok and "Timeout" in msg


def test_overview_hides_fullpower_block_without_yaml(monkeypatch):
    monkeypatch.setattr(
        lora_fullpower, "detect_profile", lambda *_a, **_k: lora_fullpower.FullPowerStatus("unknown", None, "")
    )
    assert ops._fullpower_status_html({"lora_tx_power": 14, "is_licensed": False}) == ""
