"""Verdrahtung: Speicher, Ingest, Verarbeitung, Versand — und der Start aus dem Bot."""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable, Dict, List, Optional

from . import TRANSPORT_ONLINE, geo
from .config import MODES, ONLINE_SOURCES, HubConfig, from_settings
from .contracts import Contracts
from .core import Processor
from .db import Store
from .dispatch import Dispatcher, SendFn
from .ingest import IngestService
from .listener import IngestListener
from .util import age_seconds, now_iso

logger = logging.getLogger("warnhub")

PRUNE_EVERY_S = 6 * 3600
IDLE_WAIT_S = 15.0          # Abstand der Durchläufe, wenn nichts ansteht
MIN_WAIT_S = 1.0            # kürzer wartet die Schleife nie, auch wenn eine Nachricht schon fällig ist


class WarnHub:
    def __init__(self, config: HubConfig, send_fn: Optional[SendFn] = None,
                 gate: Optional[Callable[[], bool]] = None, contracts_dir: Optional[str] = None) -> None:
        self.config = config.normalized()
        self.store = Store(self.config.db_path)
        # Ein im ACP gesetzter Betriebsmodus gilt über Neustarts hinweg, bis er dort zurückgesetzt wird.
        override = self.store.get_meta("mode_override")
        if override in MODES:
            self.config.mode = override
        self.contracts = Contracts(contracts_dir) if contracts_dir else Contracts()
        self.districts = geo.Districts()
        self.region_error = ""
        try:
            if self.config.region_districts:
                # Zielregion aus Kreisen (ARS oder Name); geht vor regionFile
                region = self.districts.region(self.config.region_districts)
                if region is None:
                    raise ValueError("regionDistricts nennt keinen bekannten Kreis")
                self.region = region
            else:
                self.region = geo.load_region(self.config.region_file)
        except (OSError, ValueError) as error:
            # Eine kaputte Angabe darf den Empfang nicht verhindern.
            self.region = geo.load_region("")
            self.region_error = f"Zielregion nicht nutzbar ({error}); es gilt der Umriss von Hessen"
            logger.error("warnhub: %s", self.region_error)
        self.places = geo.Places()
        self.dispatcher = Dispatcher(self.store, self.config, gate=gate)
        self.processor = Processor(self.store, self.config, self.region, self.places, self.dispatcher,
                                   districts=self.districts)
        self.dispatcher.area_label = self.processor.area_label
        self._wake = threading.Event()
        self.ingest = IngestService(self.store, self.contracts, self.config, on_stored=self._wake.set)
        self.listener = IngestListener(self.ingest, self.config, active_provider=self.active_page)
        self.send_fn = send_fn
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ Lauf

    def start(self, listen: bool = True) -> None:
        self.dispatcher.recover()
        self.tick()
        if listen:
            self.listener.start()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="warnhub_worker")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.listener.stop()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.store.close()

    def tick(self) -> None:
        """Ein Durchlauf: verarbeiten, senden, gelegentlich aufräumen."""
        self.ingest.flush_counts()
        self.processor.process_pending()
        if self.send_fn is not None:
            self.dispatcher.run_once(self.send_fn)
        if (age_seconds(self.store.get_meta("last_prune")) or 1e12) > PRUNE_EVERY_S:
            self.store.set_meta("last_prune", now_iso())
            self.processor.prune()

    def _idle_timeout(self) -> float:
        """So lange wartet die Schleife bis zum nächsten Durchlauf.

        Läuft ein Sendeauftrag aus mehreren Nachrichten, wacht sie auf, sobald dessen nächste
        Nachricht fällig ist, statt erst nach IDLE_WAIT_S: Der Abstand zwischen zwei Nachrichten
        (partDelaySec) soll gelten und nicht auf den nächsten Durchlauf aufgerundet werden.
        """
        if self.send_fn is None:
            return IDLE_WAIT_S
        try:
            due = self.dispatcher.seconds_until_due()
        except Exception:
            logger.exception("warnhub: Fälligkeit der nächsten Nachricht nicht bestimmbar")
            return IDLE_WAIT_S
        return IDLE_WAIT_S if due is None else min(IDLE_WAIT_S, max(MIN_WAIT_S, due + 0.05))

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=self._idle_timeout())
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self.tick()
            except Exception:
                logger.exception("warnhub: Durchlauf fehlgeschlagen")

    def wake(self) -> None:
        self._wake.set()

    # ------------------------------------------------------------ Sichten

    def gateway_views(self) -> List[Dict[str, Any]]:
        """Je Gateway: Zugang, letzter Empfängerstatus und daraus abgeleiteter Empfangszustand."""
        out = []
        for gateway in self.store.all("SELECT * FROM gateways ORDER BY gateway_id"):
            status_row = self.store.one("SELECT * FROM gateway_status WHERE gateway_id = ?",
                                        (gateway["gateway_id"],))
            report = json.loads(status_row["payload"]) if status_row else None
            age = age_seconds(status_row["received_at"]) if status_row else None
            stale = age is None or age > self.config.status_stale_s
            if report is None:
                reception, note = "receive_unknown", "noch kein Empfängerstatus"
            elif stale:
                reception, note = "receive_unknown", f"Empfängerstatus veraltet ({int(age)} s)"
            elif report.get("receiver_state") not in ("receiving", "degraded"):
                reception, note = "receive_unknown", f"Empfänger meldet {report.get('receiver_state')}"
            elif report.get("asa_state") == "unknown":
                reception, note = "receive_unknown", "ASA-Zustand unbekannt"
            else:
                reception, note = report.get("receiver_state"), f"ASA {report.get('asa_state')}"
            out.append({
                **gateway,
                "report": report,
                "status_received_at": status_row["received_at"] if status_row else None,
                "status_age_s": age,
                "stale": stale,
                "reception": reception,
                "reception_note": note,
                "pending_events": self.store.scalar(
                    "SELECT COUNT(*) FROM events WHERE gateway_id = ? AND processed_at IS NULL",
                    (gateway["gateway_id"],)),
            })
        return out

    def reception_summary(self) -> str:
        """Ein Satz zum Empfang über alle Gateways (für !warning)."""
        views = [v for v in self.gateway_views() if v["enabled"]]
        if not views:
            return "DAB: kein Gateway eingerichtet"
        ok = [v for v in views if v["reception"] != "receive_unknown"]
        if ok:
            snr = (ok[0]["report"] or {}).get("snr_db")
            extra = f", SNR {snr:.0f} dB" if isinstance(snr, (int, float)) else ""
            return f"DAB-Empfang ok ({len(ok)}/{len(views)} Gateway{extra})"
        latest = max((v["status_received_at"] or "" for v in views), default="")
        from .util import local_hm

        since = f" seit {local_hm(latest)}" if latest else ""
        return f"DAB-Empfang unbekannt{since}"

    def incident_view(self, incident: dict) -> Dict[str, Any]:
        sws = self.store.all("SELECT * FROM source_warnings WHERE incident_id = ? ORDER BY id", (incident["id"],))
        state, note = self.processor.incident_state(incident, sws)
        primary = next((s for s in reversed(sws) if s["text"]), sws[-1] if sws else None)
        return {
            **incident,
            "sources": sws,
            "state": state,
            "state_note": note,
            "primary": primary,
            "area_label": self.processor.area_label(primary) if primary else "",
            "source_label": self.processor.source_label(primary),
            "online": bool(sws) and all(s["transport"] == TRANSPORT_ONLINE for s in sws),
            "test": self.processor.is_test(sws),
            "mode": primary["mode"] if primary else "live",
            "relevance": _best_relevance(sws),
            "function_test": bool(sws) and all(s["function_test"] for s in sws),
            "last_observed_at": max((s["last_observed_at"] or "" for s in sws), default=""),
        }

    def incidents(self, *, scope: str = "relevant", limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        """scope: relevant (Zielregion berührt oder unklar), tests (Funktionstest), all."""
        where = {
            "relevant": "EXISTS (SELECT 1 FROM source_warnings s WHERE s.incident_id = i.id AND s.relevance != 'outside')",
            "outside": "NOT EXISTS (SELECT 1 FROM source_warnings s WHERE s.incident_id = i.id AND s.relevance != 'outside')"
                       " AND EXISTS (SELECT 1 FROM source_warnings s WHERE s.incident_id = i.id AND s.function_test = 0)",
            "tests": "NOT EXISTS (SELECT 1 FROM source_warnings s WHERE s.incident_id = i.id AND s.function_test = 0)",
            "all": "1 = 1",
        }.get(scope, "1 = 1")
        rows = self.store.all(
            f"SELECT i.* FROM incidents i WHERE {where} ORDER BY i.updated_at DESC, i.created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return [self.incident_view(r) for r in rows]

    def current_incidents(self) -> List[Dict[str, Any]]:
        """Echte Warnungen (live), die die Zielregion betreffen können und noch nicht abgeschlossen sind."""
        out = []
        for view in self.incidents(scope="relevant", limit=50):
            if view["mode"] != "live" or view["state"] in ("unknown", "expired"):
                continue
            hours = (age_seconds(view["last_observed_at"]) or 1e12) / 3600.0
            if hours <= self.config.list_hours:
                out.append(view)
        return out

    def online_sources_wanted(self) -> List[str]:
        """Onlinequellen, die in mindestens einem Kanal angehakt sind."""
        routed = self.dispatcher.routed_sources()
        return [key for key, _label in ONLINE_SOURCES if key in routed]

    def districts_touched(self, sw: Optional[dict]) -> List[str]:
        """Kreise, die das Gebiet einer Warninstanz berührt (für Anzeige und Abfrage nach Kreis)."""
        if not sw or not sw.get("geometry"):
            return []
        return [d.title for d in self.districts.touching(json.loads(sw["geometry"]))]

    def incident_by_short_id(self, short_id: str) -> Optional[Dict[str, Any]]:
        row = self.store.one("SELECT * FROM incidents WHERE short_id = ?", (short_id.strip().upper(),))
        return self.incident_view(row) if row else None

    def active_page(self, page: int = 1, size: int = 20) -> Dict[str, Any]:
        """Kompakte Liste für GET /api/v1/warnings/active (ohne Rohdaten und Interna)."""
        current = self.current_incidents()
        pages = max(1, (len(current) + size - 1) // size)
        items = []
        for view in current[(page - 1) * size: page * size]:
            primary = view["primary"] or {}
            items.append({
                "short_id": view["short_id"], "status": view["state"], "test": view["test"],
                "area": view["area_label"] or None, "text": primary.get("text"),
                "content_status": primary.get("content_status"),
                "last_observed_at": view["last_observed_at"] or None,
            })
        return {"items": items, "page": page, "pages": pages}


def _best_relevance(sws: List[dict]) -> str:
    order = [geo.INTERSECTS, geo.ENSEMBLE, geo.UNKNOWN, geo.OUTSIDE]
    found = {s["relevance"] for s in sws}
    return next((r for r in order if r in found), geo.UNKNOWN)


# --------------------------------------------------------------------------- Bot-Anbindung

_hub: Optional[WarnHub] = None
_hub_lock = threading.Lock()


def get_hub() -> Optional[WarnHub]:
    return _hub


def set_hub(hub: Optional[WarnHub]) -> None:
    global _hub
    _hub = hub


def start_from_settings(settings: Any, send_fn: Optional[SendFn] = None,
                        gate: Optional[Callable[[], bool]] = None) -> Optional[WarnHub]:
    """Vom Bot nach dem Laden der Einstellungen aufgerufen. None, wenn [warnings] aus ist."""
    global _hub
    with _hub_lock:
        if _hub is not None:
            return _hub
        config = from_settings(settings)
        if not config.enabled:
            return None
        hub = WarnHub(config, send_fn=send_fn, gate=gate)
        hub.start(listen=config.ingest_enabled and config.own_listener)
        _hub = hub
        logger.info("warnhub: Warnspeicher aktiv, Betriebsmodus %s, Zielregion %s", config.mode, hub.region.name)
        return hub
