"""Anbindung des Warnspeichers (modules/warnhub) an den Bot.

Hier steht alles, was Bot-Einstellungen, den Funkzugang oder die bestehenden
Onlinequellen braucht. Das Paket warnhub selbst bleibt davon frei.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from modules.log import logger


def get_hub():
    from modules.warnhub.hub import get_hub as _get

    return _get()


def active() -> bool:
    return get_hub() is not None


def _send(text: str, channel: int, interface: int, packet_ids: list) -> bool:
    """Eine Funknachricht als Broadcast in einen Kanal, in einem Stück."""
    from modules.system import send_message

    return bool(send_message(text, int(channel), 0, int(interface), bypassChuncking=True,
                             packet_ids_out=packet_ids))


def _cluster_gate():
    """Im Cluster sendet nur die handelnde Instanz. Ohne Cluster: keine Bedingung."""
    import modules.settings as st

    if not getattr(st, "cluster_enabled", False):
        return None
    try:
        from modules import cluster

        return cluster.is_acting_node
    except Exception:
        return None


def start():
    """Warnspeicher starten, wenn [warnings] enabled = True. Fehler halten den Bot nicht auf."""
    import modules.settings as st

    if not getattr(st, "warn_enabled", False):
        return None
    try:
        from modules.warnhub.hub import start_from_settings

        from modules.paths import path_in_repo

        # Relative Pfade gelten ab dem Verzeichnis des Bots, nicht ab dem Arbeitsverzeichnis.
        st.warn_db_path = path_in_repo(st.warn_db_path)
        for name in ("warn_region_file", "warn_tls_cert", "warn_tls_key"):
            if getattr(st, name, ""):
                setattr(st, name, path_in_repo(getattr(st, name)))
        # Eine Funknachricht darf nie länger sein als das, was der Bot in einem Paket sendet.
        st.warn_max_bytes = min(int(getattr(st, "warn_max_bytes", 200)), int(getattr(st, "maxBuffer", 200)))
        hub = start_from_settings(st, send_fn=_send, gate=_cluster_gate())
    except Exception as error:
        logger.error(f"System: Warnspeicher nicht gestartet: {error}")
        return None
    if hub is not None:
        try:
            from modules import globalalert

            if _observe_online not in globalalert.item_observers:
                globalalert.item_observers.append(_observe_online)
        except Exception as error:  # Onlinequellen aus oder nicht ladbar: DAB läuft trotzdem
            logger.debug(f"System: Warnspeicher ohne Onlinequellen: {error}")
    return hub


def _observe_online(ok: bool, items: list) -> None:
    """Von globalalert nach jeder Abfrage aufgerufen: Stand und Meldungen spiegeln."""
    hub = get_hub()
    if hub is None:
        return
    if not ok:
        hub.processor.record_online_failure()
        return
    from modules import globalalert

    hub.processor.record_online([globalalert.online_item_summary(i) for i in items if isinstance(i, dict)])


def mark_online_broadcast() -> None:
    """Die gerade abgefragten Onlinewarnungen gelten als über Funk gesendet."""
    hub = get_hub()
    if hub is None:
        return
    try:
        with hub.store.tx():
            hub.store.execute(
                "UPDATE online_warnings SET broadcast_at = datetime('now') WHERE broadcast_at IS NULL"
                " AND last_seen_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-5 minutes')"
            )
    except Exception as error:
        logger.debug(f"System: Warnspeicher mark_online_broadcast: {error}")


def warning_command(message: str, is_dm: bool) -> Optional[str]:
    """Antwort auf !warning status / <ID> / details <ID>; None = Standort- oder Ortsabfrage."""
    hub = get_hub()
    if hub is None:
        return None
    from modules.warnhub import commands

    try:
        return commands.handle(hub, commands.strip_command(message), is_dm)
    except Exception as error:
        logger.error(f"System: !warning lokal fehlgeschlagen: {error}")
        return None


def location_lines(lat, lon) -> List[str]:
    hub = get_hub()
    if hub is None:
        return []
    from modules.warnhub import commands

    try:
        return commands.location_lines(hub, float(lat), float(lon))
    except Exception as error:
        logger.error(f"System: lokale Warnungen für Standort fehlgeschlagen: {error}")
        return []


def offline_place(message: str) -> Optional[Tuple[float, float, str]]:
    """Ortsangabe ohne Internet auflösen (mitgelieferte Ortsliste, Hessen und Umgebung)."""
    hub = get_hub()
    if hub is None:
        return None
    from modules.warnhub import commands

    found = hub.places.lookup(commands.strip_command(message))
    if found is None:
        return None
    name, lat, lon = found
    return lat, lon, f"{name} (Ortsliste)"


def help_text() -> str:
    from modules.warnhub import commands

    return commands.HELP
