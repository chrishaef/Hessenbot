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


def set_lora_tx_enabled(enabled: bool, *, iface_id: Optional[int] = None) -> Tuple[bool, str]:
    """Write config.lora.tx_enabled on the local node (blocks all LoRa TX / PA RF)."""
    from modules.admin_web_ops import _local_node_for_iface

    if iface_id is None:
        iface_id, err = _first_connected_iface_id()
        if err:
            return False, err
    assert iface_id is not None
    node, err = _local_node_for_iface(iface_id)
    if err:
        return False, err
    try:
        node.localConfig.lora.tx_enabled = bool(enabled)
        node.writeConfig("lora")
    except Exception as exc:
        return False, f"LoRa TX konnte nicht gesetzt werden: {exc!s}"
    state = "an" if enabled else "aus"
    return True, f"LoRa TX {state} (Interface {iface_id})."


def set_mqtt_enabled(enabled: bool, *, iface_id: Optional[int] = None) -> Tuple[bool, str]:
    """Write moduleConfig.mqtt.enabled on the local node."""
    from modules.admin_web_ops import _local_node_for_iface

    if iface_id is None:
        iface_id, err = _first_connected_iface_id()
        if err:
            return False, err
    assert iface_id is not None
    node, err = _local_node_for_iface(iface_id)
    if err:
        return False, err
    try:
        has = getattr(node.moduleConfig, "HasField", None)
        if callable(has) and not has("mqtt"):
            # Ensure mqtt section exists in local cache before write.
            _ = node.moduleConfig.mqtt
        node.moduleConfig.mqtt.enabled = bool(enabled)
        node.writeConfig("mqtt")
    except Exception as exc:
        return False, f"MQTT konnte nicht gesetzt werden: {exc!s}"
    state = "an" if enabled else "aus"
    return True, f"MQTT {state} (Interface {iface_id})."
