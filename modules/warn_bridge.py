"""Anbindung des Warnspeichers (modules/warnhub) an den Bot.

Hier steht alles, was Bot-Einstellungen, den Funkzugang oder die bestehenden
Onlinequellen braucht. Das Paket warnhub selbst bleibt davon frei.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

from modules.log import logger

_poll_thread: Optional[threading.Thread] = None
_poll_lock = threading.Lock()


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
    """Im Cluster sendet nur die handelnde Instanz. Ohne Cluster: keine Bedingung.

    Ist der Cluster eingeschaltet, das Modul aber nicht ladbar, sendet diese Instanz gar
    nicht: Sonst sendeten bei einem solchen Fehler alle Instanzen zugleich.
    """
    import modules.settings as st

    if not getattr(st, "cluster_enabled", False):
        return None
    try:
        from modules import cluster

        return cluster.is_acting_node
    except Exception as error:
        logger.error("System: Warnspeicher sendet nicht: Der Cluster ist eingeschaltet, aber das "
                     f"Cluster-Modul ist nicht ladbar ({error})")
        return lambda: False


def start():
    """Warnspeicher starten, wenn [warnings] enabled = True. Fehler halten den Bot nicht auf."""
    global _poll_thread
    import modules.settings as st

    if not getattr(st, "warn_enabled", False):
        return None
    try:
        from modules.paths import path_in_repo
        from modules.warnhub.hub import start_from_settings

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
        _log_ingest(hub, st)
        try:
            from modules import globalalert

            if _observe_online not in globalalert.item_observers:
                globalalert.item_observers.append(_observe_online)
        except Exception as error:  # Onlinequellen aus oder nicht ladbar: DAB läuft trotzdem
            logger.debug(f"System: Warnspeicher ohne Onlinequellen: {error}")
        if _poll_thread is None or not _poll_thread.is_alive():
            _poll_thread = threading.Thread(target=_poll_loop, daemon=True, name="warnhub_online")
            _poll_thread.start()
    return hub


def _log_ingest(hub, st) -> None:
    """Beim Start sagen, wo ein Gateway abliefern kann – oder dass es das nirgends kann."""
    cfg = hub.config
    if not cfg.ingest_enabled:
        logger.info("System: Warn-Ingest aus ([warnIngest] enabled = False)")
        return
    ways = []
    if cfg.via_portal and getattr(st, "web_admin_enabled", False):
        ways.append(f"Webportal (Port {getattr(st, 'web_admin_port', '?')})")
    if hub.listener.running:
        ways.append(f"eigener Listener {hub.listener.url}")
    if ways:
        logger.info("System: Warn-Ingest erreichbar über " + " und ".join(ways))
    elif cfg.via_portal and not cfg.own_listener:
        logger.warning("System: Warn-Ingest nicht erreichbar: Das Webportal ist aus ([webAdmin] enabled). "
                       "Portal einschalten oder in [warnIngest] einen eigenen port setzen.")
    else:
        logger.warning("System: Warn-Ingest nicht erreichbar (siehe Meldung des Ingest-Listeners)")


# --------------------------------------------------------------------------- Onlinequellen


def _poll_loop() -> None:
    while True:
        time.sleep(30)
        if get_hub() is None:
            return
        try:
            poll_online_once()
        except Exception as error:
            logger.debug(f"System: Abfrage der Onlinequellen fehlgeschlagen: {error}")


def poll_online_once(force: bool = False) -> Optional[Dict[str, int]]:
    """Onlinequellen für alle Kreise abfragen und in den Warnspeicher übernehmen.

    Läuft nur, wenn mindestens eine Onlinequelle in der Kanal-Übersicht angehakt
    ist, und höchstens alle onlinePollMin Minuten. Gibt die Zählung zurück oder
    None, wenn nichts zu tun war.
    """
    hub = get_hub()
    if hub is None:
        return None
    wanted = hub.online_sources_wanted()
    interval = int(hub.config.online_poll_min)
    if not wanted or interval <= 0:
        return None
    from modules.warnhub.config import online_source_key
    from modules.warnhub.util import age_seconds, now_iso

    with _poll_lock:
        if not force and (age_seconds(hub.store.get_meta("online_poll_at")) or 1e12) < interval * 60:
            return None
        hub.store.set_meta("online_poll_at", now_iso())
        from concurrent.futures import ThreadPoolExecutor

        from modules import globalalert

        want_dwd = "dwd" in wanted

        def fetch(ars: str):
            items = [i for i in globalalert.fetch_nina_dashboard(ars) if isinstance(i, dict)]
            if want_dwd:
                items += globalalert.fetch_dwd_alerts_for_ars(ars)
            return items

        merged: Dict[Tuple[str, str], dict] = {}
        raw: Dict[Tuple[str, str], dict] = {}
        failed = 0
        if want_dwd:
            try:
                globalalert.fetch_dwd_warnapp_warnings()  # einmal vorab, dann aus dem Zwischenspeicher
            except Exception as error:
                logger.debug(f"System: DWD-Abruf fehlgeschlagen: {error}")
        with ThreadPoolExecutor(max_workers=globalalert.HESSEN_DEALERT_FETCH_WORKERS) as pool:
            futures = {ars: pool.submit(fetch, ars) for ars in globalalert.HESSEN_KREIS_ARS}
        for ars, future in futures.items():
            try:
                items = future.result()
            except Exception as error:
                failed += 1
                logger.debug(f"System: NINA-Abruf für {ars} fehlgeschlagen: {error}")
                continue
            for item in items:
                summary = globalalert.online_item_summary(item)
                if not summary["id"] or online_source_key(summary["provider"]) not in wanted:
                    continue
                key = (summary["provider"], summary["id"])
                entry = merged.setdefault(key, dict(summary, ars=[]))
                entry["ars"].append(ars[:5])
                if not entry.get("description") and summary.get("description"):
                    entry["description"] = summary["description"]
                # dieselbe Warnlage in mehreren Kreisen: die höchste gemeldete Stufe zählt
                entry["severity"] = max(entry.get("severity") or 0, summary.get("severity") or 0)
                raw.setdefault(key, item)
        if failed == len(globalalert.HESSEN_KREIS_ARS):
            hub.processor.record_online_failure()
            return {"failed": failed}
        # Beschreibung einmalig nachladen, wenn eine neue Warnung keine mitbringt
        for key, entry in merged.items():
            if entry.get("description") or entry["provider"] == "DWD":
                continue
            if hub.store.one("SELECT 1 FROM source_warnings WHERE transport = 'online' AND gateway_id = ?"
                             " AND alert_id = ?", key):
                # schon bekannt: gespeicherte Beschreibung behalten, sonst wechselt der Inhalt bei jeder Abfrage
                stored = hub.store.one("SELECT text, headline FROM source_warnings WHERE transport = 'online'"
                                       " AND gateway_id = ? AND alert_id = ?", key)
                text, headline = stored["text"] or "", stored["headline"] or ""
                entry["description"] = text[len(headline):].strip() if text.startswith(headline) else ""
                continue
            try:
                entry["description"] = globalalert._fetch_warning_description(raw[key])
            except Exception:
                entry["description"] = ""
        stats = hub.processor.sync_online(list(merged.values()), complete=(failed == 0))
        stats["failed"] = failed
        hub.wake()
        return stats


def _observe_online(ok: bool, items: list) -> None:
    """Von globalalert nach jeder Abfrage aufgerufen (Befehl oder Sammel-Aussendung)."""
    hub = get_hub()
    if hub is None:
        return
    if not ok:
        hub.processor.record_online_failure()
        return
    hub.processor.record_online_ok()
    if hub.online_sources_wanted():
        return  # die laufende Abfrage hält den Bestand vollständig, mit Kreisen
    # Ohne laufende Abfrage: Meldungen nur zum Vergleich mit DAB+ spiegeln (ohne Gebiet, ohne Aussendung)
    from modules import globalalert

    try:
        hub.processor.sync_online(
            [globalalert.online_item_summary(i) for i in items if isinstance(i, dict)], complete=False)
    except Exception as error:
        logger.debug(f"System: Onlinewarnungen nicht gespiegelt: {error}")


def mark_online_broadcast() -> None:
    """Die bestehende Sammel-Aussendung der Onlinewarnungen ist gerade über Funk gegangen."""
    hub = get_hub()
    if hub is None:
        return
    try:
        from modules.warnhub.util import now_iso

        hub.store.set_meta("legacy_online_broadcast_at", now_iso())
    except Exception as error:
        logger.debug(f"System: Warnspeicher mark_online_broadcast: {error}")


# --------------------------------------------------------------------------- ACP


def channel_list(interface: int = 1) -> List[Tuple[int, str]]:
    """(Nummer, Name) der Kanäle des Funkgeräts; leer, wenn (noch) nicht bekannt."""
    system = sys.modules.get("modules.system")
    builder = getattr(system, "build_channel_cache", None)
    if not callable(builder):
        return []
    out: Dict[int, str] = {}
    try:
        for device in builder() or []:
            if device.get("interface_id") != interface:
                continue
            for name, info in (device.get("channels") or {}).items():
                if not isinstance(info, dict) or not str(info.get("number", "")).isdigit():
                    continue
                number = int(info["number"])
                if 0 <= number <= 7:
                    out[number] = str(info.get("label") or name or "").strip() or f"Kanal {number}"
    except Exception as error:
        logger.debug(f"System: Kanalliste für Warnungen nicht lesbar: {error}")
    return sorted(out.items())


def acp_hints() -> List[str]:
    """Hinweise zur Einrichtung, die im ACP über der Seite stehen."""
    import modules.settings as st

    hub = get_hub()
    hints: List[str] = []
    if hub is None:
        return hints
    if hub.online_sources_wanted() and getattr(st, "enableDEalerts", False) \
            and getattr(st, "deAlertAutoBroadcast", False):
        hints.append(
            "Die Sammel-Aussendung der Onlinewarnungen ([location] deAlertAutoBroadcast) ist zusätzlich an. "
            "Onlinewarnungen gehen dadurch doppelt raus: einzeln nach der Kanal-Übersicht und als Sammelmeldung. "
            "Für die Steuerung je Kanal die Sammel-Aussendung ausschalten."
        )
    return hints


# --------------------------------------------------------------------------- !warning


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


def district_reply(message: str, is_dm: bool) -> Optional[List[str]]:
    """Antwortteile für !warning <Kreis>; None, wenn die Angabe kein Kreis ist.

    Als Kreis gilt die Angabe mit Vorsatz ("Kreis Offenbach", "Landkreis Kassel")
    oder ein Kreisname, der nicht zugleich ein Ort ist ("Wetteraukreis").
    """
    hub = get_hub()
    if hub is None:
        return None
    import modules.settings as st
    from modules.warnhub import commands

    query = commands.strip_command(message)
    district = hub.districts.lookup(query)
    if district is None:
        return None
    explicit = query.strip().casefold().startswith(("kreis ", "landkreis ", "lkr ", "lkr. ", "stadt ",
                                                    "kreisfreie stadt "))
    if not explicit and hub.places.lookup(query) is not None:
        return None
    parts: List[str] = []
    if getattr(st, "enableDEalerts", False):
        try:
            from modules import globalalert

            # NINA führt Hanau weiter unter dem Main-Kinzig-Kreis
            ars = "06435" if district.ars == "06415" else district.ars
            parts = globalalert.build_warning_messages_for_ars(
                f"{ars}0000000", district.title, include_detail=is_dm)
        except Exception as error:
            logger.error(f"System: Onlinewarnungen für {district.title} fehlgeschlagen: {error}")
    try:
        parts = list(parts) + commands.district_lines(hub, district)
    except Exception as error:
        logger.error(f"System: lokale Warnungen für {district.title} fehlgeschlagen: {error}")
    return parts or None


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
