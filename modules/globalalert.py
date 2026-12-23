# helper functions to use location data for data outside US/north america
# K7MHI Kelly Keeton 2024

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
import requests
import bs4 as bs
from modules.log import logger
from modules.settings import (
    urlTimeoutSeconds,
    NO_ALERTS,
    MESSAGE_CHUNK_SIZE,
)

WARNING_NONE_MSG = "Keine Aktiven Nina oder Katwarn Meldungen"
# Wenn die Abfrage scheitert, darf die Antwort nicht nach "keine Warnung" klingen.
WARNING_OFFLINE_MSG = "NINA/DWD nicht erreichbar - keine Aussage zu Online-Warnungen"

# Stand der letzten Online-Abfrage (ok: True/False/None = noch keine) und
# Beobachter, die ihn samt den gelieferten Meldungen erhalten (Warnspeicher).
ONLINE_STATE = {"ok": None, "at": 0.0}
item_observers: list = []
_GEMEINDEN_RETRY_SEC = 300
_gemeinden_failed_at = 0.0


def _note_online(ok: bool, items=None) -> None:
    ONLINE_STATE["ok"] = bool(ok)
    ONLINE_STATE["at"] = time.time()
    for observer in list(item_observers):
        try:
            observer(bool(ok), list(items or []))
        except Exception as exc:
            logger.debug(f"NINA: Beobachter fehlgeschlagen: {exc}")


# Warnstufe einheitlich: 1 Wetterwarnung, 2 markantes Wetter, 3 Unwetter, 4 extremes Unwetter, 0 unbekannt.
_DWD_LEVELS = {2: 1, 3: 2, 4: 3, 5: 4}
_CAP_SEVERITIES = {"minor": 1, "moderate": 2, "severe": 3, "extreme": 4}


def _severity_level(data: dict) -> int:
    """Warnstufe aus dem DWD-Feld level oder dem CAP-Feld severity; 0, wenn keines verwertbar ist.

    Hitze- und UV-Warnungen des DWD tragen eigene Stufen außerhalb dieser Skala und gelten als unbekannt.
    """
    try:
        level = _DWD_LEVELS.get(int(data.get("level")), 0)
    except (TypeError, ValueError):
        level = 0
    return level or _CAP_SEVERITIES.get(str(data.get("severity") or "").strip().casefold(), 0)


def online_item_summary(item: dict) -> dict:
    """Kennung, Herausgeber, Titel, Beschreibung, Art, Stufe und Zeiten einer Meldung (ohne Abruf)."""
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    provider = _alert_provider(item)
    title = _alert_title(item)
    warning_id = _warning_id_from_item(item)
    if provider == "DWD":
        # Der DWD vergibt je Kreis eine eigene Kennung für dieselbe Warnlage: nach Titel zusammenfassen
        warning_id = "dwd:" + hashlib.sha1(title.casefold().encode("utf-8")).hexdigest()[:20]
    raw_type = f"{data.get('msgType') or ''} {payload.get('type') or ''}".casefold()
    msg_type = "cancel" if "cancel" in raw_type else "update" if "update" in raw_type else "alert"
    return {
        "id": warning_id,
        "provider": provider,
        "title": title,
        "description": _description_from_payload(item),
        "area": _area_from_payload(item),
        "msg_type": msg_type,
        "severity": _severity_level(data),
        "sent": item.get("sent") or item.get("effective") or None,
        "expires": item.get("expires") or None,
    }


def build_warning_messages_for_ars(ars: str, label: str, max_alerts: int = 5,
                                   include_detail: bool = False) -> list[str]:
    """Mesh-taugliche Antwortteile für einen Kreis (!warning <Kreis>)."""
    items = fetch_alerts_for_ars(normalize_nina_ars(ars))
    header = f"📍 {label}"
    if not items:
        none_msg = WARNING_OFFLINE_MSG if ONLINE_STATE["ok"] is False else WARNING_NONE_MSG
        return _split_mesh_chunks(f"{header}\n{none_msg}")
    blocks = [header]
    for item in items[:max_alerts]:
        blocks.append(_format_warning_block(item, include_detail=include_detail))
    if len(items) > max_alerts:
        blocks.append(f"+{len(items) - max_alerts} weitere")
    return _pack_mesh_blocks(blocks)


def _clean_html(text: str) -> str:
    """Convert <br> variants to newlines, strip all remaining HTML tags."""
    if not text:
        return text
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    # Collapse more than two consecutive newlines
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

trap_list_location_de = ("dealert", "warning")

# Official NINA API (nina.api.proxy.bund.dev no longer resolves).
NINA_API_BASE = "https://warnung.bund.de/api31"
GEMEINDEN_JSON_URL = "https://warnung.bund.de/assets/json/converted_gemeinden.json"
# DWD weather warnings (documented at https://dwd.api.bund.dev/) — same WarnWetter cells
# as the app CDN. Used when the NINA Kreis-dashboard omits active weather alerts.
DWD_API_WARNINGS_URL = (
    "https://s3.eu-central-1.amazonaws.com/app-prod-static.warnwetter.de/v16/warnings.json"
)
# Legacy JSONP mirror (same cell map); fallback if the CDN JSON is unavailable.
DWD_WARNAPP_URL = "https://www.dwd.de/DWD/warnungen/warnapp/json/warnings.json"
DWD_WARNAPP_CACHE_TTL_SEC = 180
_HTTP_HEADERS = {
    "User-Agent": "Hessenbot/1.0 (+https://github.com/chrishaef/Hessenbot; Meshtastic)",
    "Accept": "application/json,text/javascript,*/*;q=0.8",
}

# Amtlicher Regionalschlüssel Kreise/kreisfreie Städte in Hessen (Bundesland 06).
# !dealert aggregates NINA + DWD for this fixed set — not bot GPS / myRegionalKeysDE.
HESSEN_KREIS_CODES: tuple[str, ...] = (
    "06411",  # Darmstadt
    "06412",  # Frankfurt am Main
    "06413",  # Offenbach am Main
    "06414",  # Wiesbaden
    "06431",  # Bergstraße
    "06432",  # Darmstadt-Dieburg
    "06433",  # Groß-Gerau
    "06434",  # Hochtaunuskreis
    "06435",  # Main-Kinzig-Kreis
    "06436",  # Main-Taunus-Kreis
    "06437",  # Odenwaldkreis
    "06438",  # Offenbach
    "06439",  # Rheingau-Taunus-Kreis
    "06440",  # Wetteraukreis
    "06531",  # Gießen
    "06532",  # Lahn-Dill-Kreis
    "06533",  # Limburg-Weilburg
    "06534",  # Marburg-Biedenkopf
    "06535",  # Vogelsbergkreis
    "06611",  # Kassel (Stadt)
    "06631",  # Fulda
    "06632",  # Hersfeld-Rotenburg
    "06633",  # Kassel (Land)
    "06634",  # Schwalm-Eder-Kreis
    "06635",  # Waldeck-Frankenberg
    "06636",  # Werra-Meißner-Kreis
)
HESSEN_KREIS_ARS: tuple[str, ...] = tuple(f"{code}0000000" for code in HESSEN_KREIS_CODES)
HESSEN_DEALERT_MAX_GROUPS = 8
HESSEN_DEALERT_FETCH_WORKERS = 8

_gemeinden_points = None  # type: Optional[list]
# warning_id -> {"area": str, "description": str}
_warning_detail_cache: dict = {}
# Cached DWD warnings payload: {"ts": float, "warnings": dict}
_dwd_warnapp_cache: dict = {"ts": 0.0, "warnings": {}}


def _warning_id_from_item(item: dict) -> str:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    return str(payload.get("id") or item.get("id") or "").strip()


def _load_warning_detail(warning_id: str) -> dict:
    """Fetch and cache NINA warning detail. Returns dict with 'area' and 'description'."""
    if warning_id in _warning_detail_cache:
        return _warning_detail_cache[warning_id]
    result = {"area": "", "description": ""}
    try:
        url = f"{NINA_API_BASE}/warnings/{warning_id}.json"
        resp = requests.get(url, timeout=urlTimeoutSeconds, headers=_HTTP_HEADERS)
        resp.raise_for_status()
        detail = resp.json()
        info = detail.get("info") or []
        if isinstance(info, list) and info:
            info0 = info[0]
            areas = info0.get("area") or []
            if isinstance(areas, list) and areas:
                result["area"] = areas[0].get("areaDesc", "")
            desc = _clean_html(str(info0.get("description") or ""))
            instr = _clean_html(str(info0.get("instruction") or ""))
            if desc and instr:
                result["description"] = f"{desc}\nℹ️ {instr}"
            else:
                result["description"] = desc or instr
    except Exception as exc:
        logger.debug(f"NINA detail fetch failed for {warning_id}: {exc}")
    _warning_detail_cache[warning_id] = result
    return result


def _area_from_payload(item: dict) -> str:
    """Extract area directly from dashboard payload.data (no extra HTTP call)."""
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    area = data.get("area") or data.get("areaDesc") or ""
    # DWD encodes affected Gemeinden as {"type": "ZGEM", "data": "3415,..."} — not human-readable
    if isinstance(area, dict):
        return ""
    return str(area).strip()


def _description_from_payload(item: dict) -> str:
    """Extract description + instruction directly from dashboard payload.data."""
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    desc = _clean_html(str(data.get("description") or ""))
    instr = _clean_html(str(data.get("instruction") or ""))
    if desc and instr:
        return f"{desc}\nℹ️ {instr}"
    return desc or instr


def _is_dwd_sourced_warning_id(warning_id: str) -> bool:
    wid = (warning_id or "").lower()
    return wid.startswith("dwd") or ".dwd." in wid


def _fetch_warning_area(item: dict) -> str:
    """Return short areaDesc (max 60 chars). Uses payload.data first, detail API as fallback."""
    area = _area_from_payload(item)
    if not area:
        warning_id = _warning_id_from_item(item)
        # DWD CDN/warnapp IDs are not NINA detail documents — skip the 404 round-trip.
        if warning_id and not _is_dwd_sourced_warning_id(warning_id):
            area = _load_warning_detail(warning_id).get("area", "")
    if len(area) > 60:
        area = area[:59] + "…"
    return area


def _fetch_warning_description(item: dict) -> str:
    """Return full description text. Uses payload.data first, detail API as fallback."""
    desc = _description_from_payload(item)
    if not desc:
        warning_id = _warning_id_from_item(item)
        if warning_id and not _is_dwd_sourced_warning_id(warning_id):
            desc = _load_warning_detail(warning_id).get("description", "")
    return desc


def normalize_nina_ars(regional_key: str) -> str:
    """NINA dashboard data is only available at Kreisebene (last 7 ARS digits zeroed)."""
    key = (regional_key or "").strip()
    if not key.isdigit():
        return key
    if len(key) < 12:
        key = key.zfill(12)
    elif len(key) > 12:
        key = key[:12]
    if len(key) >= 7:
        return key[:-7] + "0000000"
    return key


def kreis_code_from_ars(ars: str) -> str:
    """Five-digit AGS/ARS Kreis code from a (normalized) 12-digit ARS."""
    key = normalize_nina_ars(ars)
    digits = "".join(ch for ch in key if ch.isdigit())
    if len(digits) >= 5:
        return digits[:5]
    return digits


def dwd_cell_ids_for_ars(ars: str) -> list[str]:
    """
    Candidate DWD warn-cell IDs for a Kreis ARS.

    Common Landkreis/Stadt pattern: ``1`` + 5-digit Kreis + ``000``.
    Combined Stadt+Kreis cells often use ``9`` + Kreis + ``999``.
    """
    kreis = kreis_code_from_ars(ars)
    if len(kreis) != 5:
        return []
    return [f"1{kreis}000", f"9{kreis}999"]


def is_hessen_dwd_cell(cell_id: str) -> bool:
    """True if a DWD warn-cell ID belongs to Bundesland Hessen (AGS 06)."""
    cid = str(cell_id or "").strip()
    if len(cid) < 6 or cid[0] not in "19":
        return False
    return cid[1:3] == "06"


def _parse_dwd_warnings_payload(raw: str) -> dict:
    """Parse DWD warnings JSON or legacy warnWetter JSONP into a dict."""
    text = (raw or "").strip()
    prefix = "warnWetter.loadWarnings("
    if text.startswith(prefix):
        text = text[len(prefix) :]
        if text.endswith(");"):
            text = text[:-2]
        elif text.endswith(")"):
            text = text[:-1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"unexpected DWD warnings type {type(data).__name__}")
    return data


def _extract_dwd_warnings_map(data: dict) -> dict:
    warnings = data.get("warnings") or {}
    if not isinstance(warnings, dict):
        raise ValueError(f"unexpected DWD warnings map type {type(warnings).__name__}")
    return warnings


def _fetch_dwd_warnings_from_url(url: str) -> dict:
    response = requests.get(url, timeout=urlTimeoutSeconds, headers=_HTTP_HEADERS)
    response.raise_for_status()
    return _extract_dwd_warnings_map(_parse_dwd_warnings_payload(response.text))


def fetch_dwd_warnapp_warnings(force_refresh: bool = False) -> dict:
    """
    Return ``warnings`` map (cell_id -> list[dict]) from the DWD WarnWetter feed.

    Prefers the documented CDN JSON (https://dwd.api.bund.dev/), falls back to the
    legacy JSONP mirror. Cached briefly across ARS lookups.
    """
    now = time.monotonic()
    cached = _dwd_warnapp_cache.get("warnings") or {}
    ts = float(_dwd_warnapp_cache.get("ts") or 0.0)
    if not force_refresh and cached and (now - ts) < DWD_WARNAPP_CACHE_TTL_SEC:
        return cached

    errors: list[str] = []
    warnings: dict = {}
    for url in (DWD_API_WARNINGS_URL, DWD_WARNAPP_URL):
        try:
            warnings = _fetch_dwd_warnings_from_url(url)
            break
        except Exception as exc:
            errors.append(f"{url}: {exc}")
            warnings = {}
    if not warnings and errors:
        raise RuntimeError("; ".join(errors))

    _dwd_warnapp_cache["warnings"] = warnings
    _dwd_warnapp_cache["ts"] = now
    return warnings


def _dwd_item_to_dashboard(cell_id: str, item: dict, index: int = 0) -> dict:
    """Normalize a DWD WarnWetter entry into the NINA dashboard item shape."""
    headline = str(
        item.get("headline")
        or item.get("headLine")
        or item.get("event")
        or "DWD Warnung"
    ).strip()
    region = str(item.get("regionName") or "").strip()
    desc = _clean_html(
        str(item.get("description") or item.get("descriptionText") or "")
    )
    instr = _clean_html(str(item.get("instruction") or ""))
    start = item.get("start")
    end = item.get("end")
    warn_id = str(item.get("warnId") or "").strip()
    warning_id = warn_id or f"dwd.warnapp.{cell_id}.{start}.{end}.{index}"
    if warn_id and not warning_id.lower().startswith("dwd"):
        warning_id = f"dwd.{warning_id}"
    return {
        "id": warning_id,
        "i18nTitle": {"de": headline},
        "payload": {
            "id": warning_id,
            "data": {
                "area": region,
                "areaDesc": region,
                "description": desc,
                "instruction": instr,
                "provider": "DWD",
                # Warnstufe des DWD (2 Wetterwarnung, 3 markantes Wetter, 4 Unwetter, 5 extremes Unwetter)
                "level": item.get("level"),
            },
        },
    }


def fetch_dwd_alerts_for_ars(ars: str, *, raise_on_error: bool = False) -> list[dict]:
    """Active DWD weather alerts for the Kreis, as NINA-shaped dashboard items."""
    cell_ids = dwd_cell_ids_for_ars(ars)
    if not cell_ids:
        return []
    try:
        warnings = fetch_dwd_warnapp_warnings()
    except Exception as exc:
        logger.warning(f"DWD warnings fetch failed for ARS {ars}: {exc}")
        if raise_on_error:
            raise
        return []

    kreis = kreis_code_from_ars(ars)
    # Prefer canonical cell IDs; also accept any cell that embeds the Kreis code.
    candidate_cells = list(cell_ids)
    for cell_id in warnings.keys():
        cid = str(cell_id)
        if kreis and kreis in cid and cid not in candidate_cells:
            candidate_cells.append(cid)

    out: list[dict] = []
    seen_keys: set[str] = set()
    for cell_id in candidate_cells:
        items = warnings.get(cell_id) or warnings.get(str(cell_id)) or []
        if not isinstance(items, list):
            continue
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            # Dedup identical headline+region within one Kreis (e.g. 1…000 vs 9…999).
            key = (
                str(item.get("headline") or "").strip().casefold(),
                str(item.get("regionName") or "").strip().casefold(),
                str(item.get("start") or ""),
                str(item.get("end") or ""),
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)
            out.append(_dwd_item_to_dashboard(str(cell_id), item, index=idx))
    return out


def _alert_dedupe_key(item: dict) -> str:
    """Stable key so NINA dashboard and DWD warnapp copies of the same alert collapse."""
    title = _short_alert_title(_alert_title(item)).casefold()
    area = (_area_from_payload(item) or "").strip().casefold()
    if title or area:
        return f"title:{title}|area:{area}"
    warning_id = _warning_id_from_item(item)
    return f"id:{warning_id or id(item)}"


def merge_alert_items(*groups: list) -> list[dict]:
    """Merge dashboard-shaped alert lists; keep first occurrence per id/title."""
    merged: list[dict] = []
    seen: set[str] = set()
    for group in groups:
        if not group:
            continue
        for item in group:
            if not isinstance(item, dict):
                continue
            key = _alert_dedupe_key(item)
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
    return merged


def fetch_alerts_for_ars(ars: str) -> list[dict]:
    """NINA Kreis-dashboard plus DWD warnapp fallback for the same Kreis."""
    nina_items: list[dict] = []
    nina_ok = True
    try:
        data = fetch_nina_dashboard(ars)
        nina_items = [item for item in data if isinstance(item, dict)]
    except Exception as exc:
        nina_ok = False
        logger.warning(f"NINA DE alerts for ARS {ars}: {exc}")
    dwd_ok = True
    try:
        dwd_items = fetch_dwd_alerts_for_ars(ars, raise_on_error=True)
    except Exception:
        dwd_ok = False
        dwd_items = []
    merged = merge_alert_items(nina_items, dwd_items)
    _note_online(nina_ok and dwd_ok, merged)
    return merged


def _alert_title(item: dict) -> str:
    title_obj = item.get("i18nTitle") or {}
    if isinstance(title_obj, dict):
        title = title_obj.get("de") or title_obj.get("en")
    else:
        title = None
    return (title or item.get("title") or "Warnung").strip()


def _alert_provider(item: dict) -> str:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    provider_field = str(data.get("provider") or "").strip().upper()
    alert_id = str(payload.get("id") or item.get("id") or "").lower()
    if (
        provider_field == "MOWAS"
        or alert_id.startswith("mow.")
        or "mowas" in alert_id
    ):
        return "MoWaS"
    if provider_field == "KATWARN" or "katwarn" in alert_id:
        return "Katwarn"
    if provider_field == "BIWAPP" or "biwapp" in alert_id:
        return "BIWAPP"
    if provider_field == "LHP" or alert_id.startswith("lhp."):
        return "LHP"
    if (
        provider_field in ("DWD", "DWD.ALERT")
        or alert_id.startswith("dwd")
        or ".dwd." in alert_id
    ):
        return "DWD"
    return "NINA"


def _load_gemeinden_points() -> list[tuple[float, float, str]]:
    global _gemeinden_points, _gemeinden_failed_at
    if _gemeinden_points is not None:
        return _gemeinden_points
    # Nach einem Fehlschlag (z. B. Start ohne Internet) nicht bei jedem Befehl
    # neu laden, aber auch nicht bis zum Neustart aufgeben.
    if _gemeinden_failed_at and time.time() - _gemeinden_failed_at < _GEMEINDEN_RETRY_SEC:
        return []
    try:
        response = requests.get(
            GEMEINDEN_JSON_URL, timeout=urlTimeoutSeconds, headers=_HTTP_HEADERS
        )
        response.raise_for_status()
        raw = response.json()
    except Exception as exc:
        logger.warning(f"NINA gemeinden lookup failed: {exc}")
        _gemeinden_failed_at = time.time()
        _note_online(False)
        return []
    points: list[tuple[float, float, str]] = []
    entries = raw.values() if isinstance(raw, dict) else raw
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rs = (entry.get("RS") or "").strip()
        pkt = entry.get("PKT") or ""
        if not rs or not pkt:
            continue
        try:
            glon, glat = (float(x) for x in pkt.split(",", 1))
        except (TypeError, ValueError):
            continue
        points.append((glat, glon, rs))
    _gemeinden_points = points
    logger.debug(f"NINA: loaded {len(points)} gemeinden for ARS lookup")
    return _gemeinden_points


def lat_lon_to_ars_kreis(lat, lon) -> Optional[str]:
    """Map coordinates to Kreis-level ARS via nearest Gemeinde centroid."""
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    points = _load_gemeinden_points()
    if not points:
        return None
    import geopy.distance

    best_rs = None
    best_m = None
    for glat, glon, rs in points:
        dist = geopy.distance.geodesic((lat_f, lon_f), (glat, glon)).m
        if best_m is None or dist < best_m:
            best_m = dist
            best_rs = rs
    if not best_rs:
        return None
    return normalize_nina_ars(best_rs)


def fetch_nina_dashboard(ars: str) -> list:
    url = f"{NINA_API_BASE}/dashboard/{ars}.json"
    response = requests.get(
        url, timeout=urlTimeoutSeconds, headers=_HTTP_HEADERS
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        raise ValueError(f"unexpected response type {type(data).__name__}")
    return data


def format_nina_dashboard_alerts(
    data: list, max_alerts: int = 3, max_chars: int = 190
) -> str:
    lines: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        provider = _alert_provider(item)
        title = _alert_title(item)
        lines.append(f"🚨 {provider}: {title}")
        if len(lines) >= max_alerts:
            break
    if not lines:
        return NO_ALERTS
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def get_nina_alerts_for_location(lat, lon, max_alerts: int = 3) -> str:
    """NINA/Katwarn/DWD warnings for the Kreis at the given coordinates."""
    ars = lat_lon_to_ars_kreis(lat, lon)
    if not ars:
        logger.warning(f"NINA: could not resolve ARS for {lat}, {lon}")
        return NO_ALERTS
    try:
        data = fetch_alerts_for_ars(ars)
        return format_nina_dashboard_alerts(data, max_alerts=max_alerts)
    except requests.RequestException as exc:
        logger.warning(f"NINA DE alerts for {lat},{lon} (ARS {ars}): {exc}")
        return NO_ALERTS
    except Exception as exc:
        logger.warning(f"NINA DE alerts for {lat},{lon}: {exc}")
        return NO_ALERTS


def get_warnings_for_location(lat, lon) -> str:
    parts = build_warning_messages(lat, lon, from_gps=True)
    return parts[0] if parts else WARNING_NONE_MSG


def _short_coord(lat, lon, digits: int = 2) -> str:
    return f"{float(lat):.{digits}f},{float(lon):.{digits}f}"


def _split_event_and_place(title: str) -> tuple[str, str]:
    """Split MoWaS/Katwarn headlines ``Event - Ort`` into event + place."""
    text = (title or "").strip()
    if " - " not in text:
        return text, ""
    left, right = text.split(" - ", 1)
    left, right = left.strip(), right.strip()
    # Avoid splitting weather titles that use dashes for other reasons.
    if len(left) < 3 or len(right) < 2:
        return text, ""
    return left, right


def _shorten_regional_event(title: str) -> str:
    """Compress long MoWaS/Katwarn event names without dropping the topic."""
    text = (title or "").strip()
    text = re.sub(r"^\d+\.\s*AKTUALISIERUNG:\s*", "", text, flags=re.IGNORECASE)
    replacements = (
        (r"\bwegen einer Verunreinigung des Trinkwassers\b", "Trinkwasser"),
        (r"\bwegen Verunreinigung des Trinkwassers\b", "Trinkwasser"),
        (r"\bfür die zentrale Trinkwasserversorgung\b", "Trinkwasser"),
        (r"\bBakteriologische Beeinträchtigung des Trinkwassers\b", "Trinkwasser"),
        (r"\bKampfmittelbeseitigung\b", "Kampfmittelbeseitigung"),
        (r"\bBombenfund\b", "Bombenfund"),
        (r"\bStromausfall\b", "Stromausfall"),
    )
    for pattern, repl in replacements:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text).strip(" -:")
    return text


def _short_alert_title(title: str, max_len: int = 52) -> str:
    for prefix in (
        "Amtliche WARNUNG vor ",
        "Amtliche UNWETTERWARNUNG vor ",
        "Amtliche WARNSCHWELLENWERT ",
        "Entwarnung: ",
    ):
        if title.startswith(prefix):
            title = title[len(prefix):]
            break
    # Prefer bare event words (GLÄTTE) when still prefixed.
    for prefix in ("WARNUNG vor ", "UNWETTERWARNUNG vor "):
        if title.startswith(prefix):
            title = title[len(prefix):]
            break
    title = _shorten_regional_event(title)
    title = title.strip()
    if len(title) > max_len:
        return title[: max_len - 1] + "…"
    return title


def _split_mesh_chunks(text: str, max_len: int = None) -> list[str]:
    if max_len is None:
        max_len = MESSAGE_CHUNK_SIZE
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break
        split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    return chunks


def _pack_mesh_blocks(blocks: list[str], max_len: int = None) -> list[str]:
    """Join alert blocks into as few mesh messages as possible."""
    if max_len is None:
        max_len = MESSAGE_CHUNK_SIZE
    parts: list[str] = []
    current = ""
    for block in blocks:
        block = (block or "").strip()
        if not block:
            continue
        if len(block) > max_len:
            if current:
                parts.append(current)
                current = ""
            parts.extend(_split_mesh_chunks(block, max_len))
            continue
        candidate = block if not current else f"{current}\n{block}"
        if len(candidate) <= max_len:
            current = candidate
        else:
            parts.append(current)
            current = block
    if current:
        parts.append(current)
    return parts


def _warning_location_line(lat, lon, from_gps=None, *, source=None, label=None) -> str:
    """Only emit a location note when it adds information (not bare GPS)."""
    from modules.system import format_location_source_note

    # Node GPS is the default for !warning — saying "Standort bekannt" wastes a packet.
    if source == "gps" or (source is None and from_gps is True):
        return ""
    if source in ("arg-coords", "arg-grid", "arg-place"):
        note = format_location_source_note(from_gps, source=source, label=label)
        return note or "📍 Standort (Angabe)"
    if source in ("bot", "missing") or from_gps is False:
        note = format_location_source_note(from_gps, source=source, label=label)
        if note:
            return f"{note} ({_short_coord(lat, lon)})"
        return f"📍 Fallback {_short_coord(lat, lon)}"
    return ""


def _compact_warning_detail(item: dict, *, max_len: int = 120) -> str:
    """
    Short DM detail: description only, drop Hinweis-/Handlungs-boilerplate.

    Keeps altitude/speed facts; prefers a fact-dense rewrite when the raw
    DWD sentence would otherwise truncate mid-way (e.g. Windböen + exponiert).
    """
    raw = _fetch_warning_description(item) or ""
    # Payload often joins description + "ℹ️ …" + instruction.
    if "ℹ️" in raw:
        raw = raw.split("ℹ️", 1)[0]
    for marker in (
        "Handlungsempfehlungen:",
        "Handlungsempfehlung:",
        "Hinweis auf:",
        "Hinweise:",
    ):
        idx = raw.lower().find(marker.lower())
        if idx >= 0:
            raw = raw[:idx]
    raw = _clean_html(raw)
    raw = re.sub(r"\s+", " ", raw).strip(" .;")
    if not raw:
        return ""
    # Drop redundant unit triples like "(17 m/s, 33 kn, Bft 7)" to save chars.
    raw = re.sub(
        r"\s*\(\s*\d+\s*m/s\s*,\s*\d+\s*kn\s*,\s*Bft\s*\d+\s*\)",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    raw = re.sub(r"\s{2,}", " ", raw).strip()
    for lead in (
        "Es besteht ",
        "Es treten ",
        "Es tritt ",
        "Es kommt zu ",
        "Es kommt ",
    ):
        if raw.startswith(lead):
            raw = raw[len(lead) :]
            if raw:
                raw = raw[0].upper() + raw[1:]
            break

    # Fact-dense rewrite for wind: keep both base and exposed gust speeds.
    speeds = re.findall(r"(\d+)\s*km/h", raw, flags=re.IGNORECASE)
    direction = ""
    mdir = re.search(
        r"aus\s+([a-zäöüß\-]+(?:\s+[a-zäöüß\-]+)?)\s+Richtung",
        raw,
        flags=re.IGNORECASE,
    )
    if mdir:
        direction = mdir.group(1).strip()
    if len(speeds) >= 2 and re.search(r"böen|sturm", raw, flags=re.IGNORECASE):
        dense = f"Böen bis {speeds[0]} km/h"
        if direction:
            dense += f" aus {direction} Richtung"
        dense += f", exponiert bis {speeds[1]} km/h"
        raw = dense
    else:
        # Regional MoWaS/Katwarn: prefer the actionable clause.
        low = raw.casefold()
        if re.search(r"ab\w*koch", low):
            raw = "Leitungswasser vor Verzehr abkochen"
        elif "stromausfall" in low or "keine stromversorgung" in low:
            raw = "Keine Stromversorgung — Angaben vor Ort beachten"
        elif (
            "kampfmittel" in low
            or "bombenfund" in low
            or "blindgänger" in low
            or "spreng" in low
        ):
            raw = "Sperrgebiet meiden bis Freigabe"
        elif "evaku" in low:
            raw = "Evakuierungshinweise beachten"
        else:
            # Drop leading bullet noise; keep first sentence.
            raw = re.sub(r"^(?:[-•*]\s*)+", "", raw)
            sentence_end = raw.find(". ")
            if sentence_end > 20:
                raw = raw[: sentence_end + 1].strip()
        if len(raw) > max_len:
            sentence_end = max(raw.rfind(". ", 0, max_len), raw.rfind("; ", 0, max_len))
            if sentence_end >= max_len // 3:
                raw = raw[: sentence_end + 1].strip()
            else:
                cut = raw.rfind(" ", 0, max_len - 1)
                if cut < max_len // 2:
                    cut = max_len - 1
                raw = raw[:cut].rstrip(" ,;") + "…"
    return raw


def _format_warning_block(item: dict, *, include_detail: bool) -> str:
    provider = _alert_provider(item)
    full_title = _alert_title(item)
    event, place = _split_event_and_place(full_title)
    title = _short_alert_title(event)
    area = (_fetch_warning_area(item) or place or "").strip()
    if len(area) > 48:
        area = area[:47] + "…"
    head = f"🚨 {provider}: {title}"
    if not include_detail:
        if area:
            return f"{head} · {area}"
        return head
    detail = _compact_warning_detail(item)
    # Regional alerts: keep place visible; weather usually has empty area.
    if area and detail:
        return f"{head}\n📍 {area} — {detail}"
    if detail:
        return f"{head} — {detail}"
    if area:
        return f"{head} · {area}"
    return head


def _fetch_warning_items(lat, lon) -> list[dict]:
    ars = lat_lon_to_ars_kreis(lat, lon)
    if not ars:
        return []
    return fetch_alerts_for_ars(ars)


def build_warning_messages(
    lat,
    lon,
    from_gps=None,
    max_alerts: int = 5,
    include_detail: bool = False,
    *,
    source=None,
    label=None,
) -> list[str]:
    """
    Mesh-sized reply parts for !warning.

    Packs alerts into few chunks. GPS location notes are omitted; explicit
    place/coords and missing-GPS fallbacks stay. DM detail is a short clause
    per alert (no Handlungsempfehlungen walls).
    """
    header = _warning_location_line(lat, lon, from_gps, source=source, label=label)
    items = _fetch_warning_items(lat, lon)

    if not items:
        none_msg = WARNING_OFFLINE_MSG if ONLINE_STATE["ok"] is False else WARNING_NONE_MSG
        body = f"{header}\n{none_msg}".strip() if header else none_msg
        return _split_mesh_chunks(body)

    blocks: list[str] = []
    if header:
        blocks.append(header)
    for item in items[:max_alerts]:
        blocks.append(_format_warning_block(item, include_detail=include_detail))
    if len(items) > max_alerts:
        blocks.append(f"+{len(items) - max_alerts} weitere")

    return _pack_mesh_blocks(blocks)


def format_hessen_alert_summary(
    items: list[dict],
    *,
    max_groups: int = HESSEN_DEALERT_MAX_GROUPS,
    max_chars: int = 400,
) -> str:
    """
    Mesh-friendly statewide summary: group identical headlines across Kreise.

    Example::
        ⚠️ Hessen:
        🚨 DWD: WARNUNG vor WINDBÖEN (18 Gebiete)
        🚨 DWD: WARNUNG vor GLÄTTE (8 Gebiete)
    """
    groups: dict[tuple[str, str], dict] = {}
    order: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        provider = _alert_provider(item)
        title = _short_alert_title(_alert_title(item))
        key = (provider, title.casefold())
        if key not in groups:
            groups[key] = {
                "provider": provider,
                "title": title,
                "areas": [],
                "count": 0,
            }
            order.append(key)
        groups[key]["count"] += 1
        area = (_fetch_warning_area(item) or "").strip()
        if area and area not in groups[key]["areas"]:
            groups[key]["areas"].append(area)

    if not order:
        return NO_ALERTS

    lines: list[str] = ["⚠️ Hessen:"]
    shown = 0
    for key in order:
        if shown >= max_groups:
            lines.append(f"+{len(order) - max_groups} weitere")
            break
        g = groups[key]
        n_areas = len(g["areas"])
        n = max(g["count"], n_areas, 1)
        if n > 1:
            lines.append(f"🚨 {g['provider']}: {g['title']} ({n} Gebiete)")
        else:
            line = f"🚨 {g['provider']}: {g['title']}"
            if n_areas == 1:
                line += f"\n📍 {g['areas'][0]}"
            lines.append(line)
        shown += 1

    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def fetch_hessen_alert_items() -> list[dict]:
    """NINA + DWD alerts for every Hessen Kreis.

    Keeps one row per (warning, Kreis) so statewide grouping can show Gebiet counts.
    Identical copies inside the same Kreis still collapse.
    """
    # Warm DWD cache once before parallel NINA dashboard fetches.
    try:
        fetch_dwd_warnapp_warnings()
    except Exception as exc:
        logger.warning(f"DWD Hessen pre-fetch failed: {exc}")

    items: list[dict] = []
    seen: set[str] = set()
    with ThreadPoolExecutor(max_workers=HESSEN_DEALERT_FETCH_WORKERS) as pool:
        futures = {
            pool.submit(fetch_alerts_for_ars, ars): ars for ars in HESSEN_KREIS_ARS
        }
        for fut in as_completed(futures):
            ars = futures[fut]
            try:
                batch = fut.result()
            except Exception as exc:
                logger.warning(f"Hessen alert fetch failed for {ars}: {exc}")
                continue
            for item in batch:
                # Per-Kreis instance key: same DWD event in Fulda + Frankfurt counts twice.
                key = f"{_alert_dedupe_key(item)}|{ars}"
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
    return items


def get_nina_alerts():
    """Statewide Hessen alerts for !dealert / auto-broadcast (not bot GPS)."""
    try:
        items = fetch_hessen_alert_items()
        return format_hessen_alert_summary(items)
    except Exception as e:
        logger.warning("Error getting Hessen DE alerts: " + str(e))
        return NO_ALERTS

def get_wxUKgov():
    # get UK weather warnings, these look icky
    url = 'https://www.metoffice.gov.uk/weather/guides/rss'
    url = 'https://www.metoffice.gov.uk/public/data/PWSCache/WarningsRSS/Region/nw'
    try:
        # get UK weather warnings
        url = 'https://www.metoffice.gov.uk/weather/guides/rss'
        response = requests.get(url, timeout=urlTimeoutSeconds)
        soup = bs.BeautifulSoup(response.content, 'xml')
        
        items = soup.find_all('item')
        alerts = []
        
        for item in items:
            title = item.find('title').get_text(strip=True)
            description = item.find('description').get_text(strip=True)
            alerts.append(f"🚨 {title}: {description}")
        
        return "\n".join(alerts) if alerts else NO_ALERTS
    except Exception as e:
        logger.warning("Error getting UK weather warnings: " + str(e))
        return NO_ALERTS
    
    
def get_floodUKgov():
    # get UK flood warnings, there is so much I need a locals help
    url = 'https://environment.data.gov.uk/flood-widgets/rss/feed-England.xml'
    
    return NO_ALERTS

def get_crimeUKgov(lat, lon):
    """
    Fetches recent street crime data from UK Police API for given lat/lon.
    Returns a summary string or NO_ALERTS. -- pay for use?
    """
    date = datetime.datetime.now().strftime("%Y-%m")
    url = f'https://data.police.uk/api/crimes-street/all-crime?date={date}&lat={lat}&lng={lon}'
    try:
        response = requests.get(url, timeout=urlTimeoutSeconds)
        if not response.ok or not response.text.strip():
            return NO_ALERTS
        crimes = response.json()
        if not crimes:
            return NO_ALERTS
        # Summarize the first few crimes
        summaries = []
        for crime in crimes[:3]:
            category = crime.get("category", "Unknown")
            outcome = crime.get("outcome_status", {}).get("category", "No outcome")
            location = crime.get("location", {}).get("street", {}).get("name", "Unknown location")
            summaries.append(f"{category.title()} at {location} ({outcome})")
        return "\n".join(summaries)
    except Exception as e:
        logger.warning(f"Error fetching UK crime data: {e}")
        return NO_ALERTS

def get_crime_stopsUKgov(lat, lon):
    """
    Fetches recent stop-and-search data from UK Police API for given lat/lon.
    Returns a summary string or NO_ALERTS. -- pay for use?
    """
    date = datetime.datetime.now().strftime("%Y-%m")
    url = f'https://data.police.uk/api/stops-street?date={date}&lat={lat}&lng={lon}'
    try:
        response = requests.get(url, timeout=urlTimeoutSeconds)
        if not response.ok or not response.text.strip():
            return NO_ALERTS
        stops = response.json()
        if not stops:
            return NO_ALERTS
        # Summarize the first few stops
        summaries = []
        for stop in stops[:3]:  # Limit to first 3 stops for brevity
            summary = (
                f"Date: {stop.get('datetime', 'N/A')}, "
                f"Outcome: {stop.get('outcome', 'N/A')}, "
                f"Ethnicity: {stop.get('self_defined_ethnicity', 'N/A')}, "
                f"Gender: {stop.get('gender', 'N/A')}, "
                f"Location: {stop.get('location', {}).get('street', {}).get('name', 'N/A')}"
            )
            summaries.append(summary)
        return "\n".join(summaries)
    except Exception as e:
        return NO_ALERTS
