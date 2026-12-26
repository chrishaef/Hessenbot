"""Gemeinsame Helfer der Sicherheits-Regressionstests für die Funkseite (kein Funkgerät nötig).

Enthält selbst keine Tests. ``load_system()`` importiert ``modules.system`` ohne
Verbindungsversuch zu einem Node, ``FakeInterface`` verhält sich beim Senden wie die
Meshtastic-Bibliothek (Nutzlast über 233 Byte wird abgelehnt).
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

PAYLOAD_MAX = 233


def ensure_config() -> None:
    """config.ini aus der Vorlage anlegen, falls sie fehlt (CI kopiert sie selbst)."""
    cfg = os.path.join(REPO, "config.ini")
    if os.path.isfile(cfg):
        return
    shutil.copyfile(os.path.join(REPO, "config.template"), cfg)

    def _cleanup():
        try:
            os.remove(cfg)
        except OSError:
            pass

    atexit.register(_cleanup)


def load_system():
    """``modules.system`` laden, ohne dass beim Import eine TCP-Verbindung versucht wird."""
    if "modules.system" in sys.modules:
        return sys.modules["modules.system"]
    ensure_config()
    geo = sys.modules.get("geopy")
    if geo is not None and not getattr(geo, "__path__", None):
        # test_location_args ersetzt geopy durch eine Attrappe; hier wird das echte Paket gebraucht
        for key in list(sys.modules):
            if key == "geopy" or key.startswith("geopy."):
                del sys.modules[key]
    import meshtastic.tcp_interface as tcp

    original = tcp.TCPInterface

    class _NoRadio:
        def __init__(self, *args, **kwargs):
            raise ConnectionRefusedError("Test: kein Funkgerät")

    tcp.TCPInterface = _NoRadio
    try:
        import modules.system as sysmod
    finally:
        tcp.TCPInterface = original
    return sysmod


def load_bot():
    """``mesh_bot`` laden (zieht ``modules.system`` nach)."""
    load_system()
    if "mesh_bot" in sys.modules:
        return sys.modules["mesh_bot"]
    import mesh_bot

    return mesh_bot


class FakeInterface:
    """Sendeseite der Meshtastic-Schnittstelle: merkt sich Pakete, lehnt zu große ab."""

    def __init__(self):
        self.sent = []  # (payload: bytes, kwargs)
        self.nodes = {}

    def sendText(self, text, destinationId="^all", wantAck=False, channelIndex=0, **kwargs):
        return self.sendData(
            text.encode("utf-8"),
            destinationId=destinationId,
            wantAck=wantAck,
            channelIndex=channelIndex,
            **kwargs,
        )

    def sendData(self, data, **kwargs):
        if len(data) > PAYLOAD_MAX:
            raise Exception("Data payload too big")
        self.sent.append((bytes(data), kwargs))
        return {"id": len(self.sent)}

    @property
    def texts(self):
        return [payload.decode("utf-8") for payload, _ in self.sent]


class FakeRadio:
    """Kontextmanager: setzt ``interface1`` auf eine Attrappe und stellt den Zustand wieder her."""

    def __init__(self, sysmod, my_node_num=4242):
        self.sysmod = sysmod
        self.iface = FakeInterface()
        self.my_node_num = my_node_num
        self._saved = {}

    def __enter__(self):
        from unittest.mock import patch

        s = self.sysmod
        for name in ("interface1", "interface1_enabled", "retry_int1", "myNodeNum1"):
            self._saved[name] = getattr(s, name, None)
        s.interface1 = self.iface
        s.interface1_enabled = True
        s.retry_int1 = False
        s.myNodeNum1 = self.my_node_num
        self._sleep = patch("time.sleep", lambda *_a, **_k: None)
        self._sleep.start()
        return self.iface

    def __exit__(self, *exc):
        self._sleep.stop()
        for name, value in self._saved.items():
            setattr(self.sysmod, name, value)
        return False
