# Admin overview: quick toggles for LoRa TX and MQTT module on the local node.

from __future__ import annotations

from typing import Any, Optional, Tuple


def _first_connected_iface_id(system_mod: Any = None) -> Tuple[Optional[int], Optional[str]]:
    if system_mod is None:
        import modules.system as system_mod
    for i in range(1, 10):
        if not getattr(system_mod, f"interface{i}_enabled", False):
            continue
        iface = getattr(system_mod, f"interface{i}", None)
        if iface is None:
            continue
        ev = getattr(iface, "isConnected", None)
        if ev is not None:
            is_set = getattr(ev, "is_set", None)
            if callable(is_set) and not is_set():
                continue
        if getattr(iface, "myInfo", None) is None:
            continue
        return i, None
    return None, "Kein verbundenes Interface."


def _write_bool_field(
    *,
    iface_id: int,
    kind: str,
    section: str,
    field: str,
    enabled: bool,
    label: str,
) -> Tuple[bool, str]:
    """Clone section, set one bool, write via Node-Settings admin path (session key)."""
    from modules.admin_node_config import write_section
    from modules.admin_web_ops import _local_node_for_iface

    node, err = _local_node_for_iface(iface_id)
    if err:
        return False, err
    store = node.localConfig if kind == "config" else node.moduleConfig
    if store is None:
        return False, "Konfiguration der Node wurde noch nicht gelesen."
    try:
        current = getattr(store, section)
        candidate = current.__class__()
        candidate.CopyFrom(current)
        setattr(candidate, field, bool(enabled))
        write_section(node, kind, section, candidate)
    except Exception as exc:
        return False, f"{label} konnte nicht gesetzt werden: {exc!s}"
    state = "an" if enabled else "aus"
    return True, f"{label} {state} (Interface {iface_id})."


def set_lora_tx_enabled(enabled: bool, *, iface_id: Optional[int] = None) -> Tuple[bool, str]:
    """Write config.lora.tx_enabled on the local node (blocks all LoRa TX / PA RF)."""
    if iface_id is None:
        iface_id, err = _first_connected_iface_id()
        if err:
            return False, err
    assert iface_id is not None
    return _write_bool_field(
        iface_id=iface_id,
        kind="config",
        section="lora",
        field="tx_enabled",
        enabled=enabled,
        label="LoRa TX",
    )


def set_mqtt_enabled(enabled: bool, *, iface_id: Optional[int] = None) -> Tuple[bool, str]:
    """Write moduleConfig.mqtt.enabled on the local node."""
    if iface_id is None:
        iface_id, err = _first_connected_iface_id()
        if err:
            return False, err
    assert iface_id is not None
    return _write_bool_field(
        iface_id=iface_id,
        kind="module",
        section="mqtt",
        field="enabled",
        enabled=enabled,
        label="MQTT",
    )
