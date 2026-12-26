#!/usr/bin/env python3
"""Public Mesh-Befehls-Hilfe für das Web-Portal (Nutzer-Dokumentation)."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape as html_escape
from typing import Any, Callable, Dict, List, Optional, Tuple

import modules.settings as st


@dataclass(frozen=True)
class CommandEntry:
    cmd: str
    description: str
    example: str = ""
    enabled: Optional[Callable[[], bool]] = None


@dataclass(frozen=True)
class CommandSection:
    title: str
    icon: str
    intro: str
    commands: tuple[CommandEntry, ...]
    section_enabled: Optional[Callable[[], bool]] = None
    intro_html: bool = False


def _prefix() -> str:
    return "!" if getattr(st, "cmdBang", False) else ""


def _cmd(
    cmd: str,
    description: str,
    *,
    enabled: Optional[Callable[[], bool]] = None,
) -> CommandEntry:
    """Eine Tabellenzeile pro Befehl oder Syntax-Variante."""
    return CommandEntry(cmd, description, enabled=enabled)


def _sections() -> List[CommandSection]:
    p = _prefix()

    return [
        CommandSection(
            "Grundlagen",
            "bi-lightning-charge",
            "Diese Befehle sind fast immer verfügbar. Sende sie im Mesh-Kanal oder per DM an den Bot.",
            (
                _cmd(f"{p}cmd", "Kurze Liste der auf deinem Bot aktivierten Befehle."),
                _cmd(
                    f"{p}cmd?",
                    "Hilfe zu einem Befehl (ersetze cmd durch den Befehlsnamen, z. B. metar?).",
                ),
                _cmd(
                    f"{p}ping",
                    "Gehört-Bestätigung: Name, Standort des Bots, SNR/RSSI oder MQTT-Hops.",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}test",
                    "Testantwort: Absender, Standort des Bots, MQTT/Funk mit Hops, SNR/RSSI (nur mit Messwerten).",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}cq",
                    "Alias für ping.",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}ack",
                    "Alias für ping. Bei wartender BBS-DM mit Lesebestätigung: Nutzer-ACK "
                    "(nacktes ack nur wenn genau eine Mail wartet; sonst ack <id>).",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}trace",
                    "Meshtastic-Traceroute zu dir. Kurze Bestätigung sofort, Route (Hops, SNR) per DM.",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}trace MHH",
                    "Traceroute zur Station mit Kurznamen (z. B. MHH). Ergebnis per DM.",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}trace !604f8594",
                    "Traceroute per Hex-Node-ID (! + 8 Hex-Zeichen). Ergebnis per DM.",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}trace?",
                    "Kurzhilfe zu trace.",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}trace status",
                    "Queue/Runtime und Traces der letzten 24 h (nur Mesh-Admin).",
                    enabled=lambda: getattr(st, "ping_enabled", True),
                ),
                _cmd(
                    f"{p}echo",
                    "Echo-Test: Text nach dem Befehl wird zurückgesendet.",
                    enabled=lambda: getattr(st, "enableEcho", False),
                ),
                _cmd(
                    f"{p}echo Hallo",
                    "Beispiel für echo mit beliebigem Text.",
                    enabled=lambda: getattr(st, "enableEcho", False),
                ),
                _cmd(
                    f"{p}motd",
                    "Message of the Day — Begrüßungstext des Bots.",
                    enabled=lambda: getattr(st, "motd_enabled", True),
                ),
            ),
        ),
        CommandSection(
            "Knoten & Position",
            "bi-geo-alt",
            (
                "Die Position kommt aus der Meshtastic-NodeDB (GPS deiner Node) oder der regionalen Mesh-Karte.\n\n"
                "Wetter- und Standort-Befehle nehmen auch einen Ort, Koordinaten oder ein Maidenhead-Grid: "
                f"<code>{p}wx Fulda</code>, <code>{p}wx 50.34 8.76</code>, <code>{p}wx JO40AA</code>.\n\n"
                "Ist deine Position unbekannt und du gibst keinen Ort an, fragt der Bot deine Node per Mesh nach GPS "
                "(<em>Standort angefragt – kurz warten…</em>) und führt den Befehl danach automatisch aus. "
                "Kommt keine Position an, bittet er dich, einen Ort oder Koordinaten mitzuschicken – "
                "einen Bot-Standort nutzt er nicht stillschweigend.\n\n"
                f"Entfernungen: <code>{p}map &lt;Name&gt;</code> zeigt mit GPS Richtung und Distanz zu einem "
                f"gespeicherten Ort. <code>{p}howfar</code> summiert die Strecke seit dem letzten Aufruf, "
                f"<code>{p}howfar reset</code> setzt sie zurück.\n\n"
                f"Orte speichern: <code>{p}map save &lt;Name&gt;</code> (privat), "
                f"<code>{p}map save public &lt;Name&gt;</code> (öffentlich), "
                f"<code>{p}map list</code> und <code>{p}map delete &lt;Name&gt;</code>."
            ),
            (
                _cmd(
                    f"{p}whoami",
                    "Infos zu deiner Node: ID, Name, Signal, ggf. letzte GPS-Koordinaten.",
                    enabled=lambda: getattr(st, "whoami_enabled", True),
                ),
                _cmd(
                    f"{p}whois",
                    "Infos zu einer anderen Node (ohne Argument: Kurzinfo).",
                    enabled=lambda: getattr(st, "whoami_enabled", True),
                ),
                _cmd(
                    f"{p}whois Kurzname",
                    "Infos zu einer bestimmten Node (Name, Dezimal-ID oder !hex). Admins sehen mehr.",
                    enabled=lambda: getattr(st, "whoami_enabled", True),
                ),
                _cmd(
                    f"{p}loc",
                    "Letzte Position inkl. übertragener Höhe (m/ft), aus NodeDB oder Mesh-Karten-JSON.",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}loc Kurzname",
                    "Position einer anderen Node (Name/ID).",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}whereami",
                    "Ortstext zu deiner Position (Geocoding), plus Höhe falls übertragen. "
                    "Ohne GPS: Positionsanfrage, sonst Hinweis.",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}map save Name",
                    "Aktuelle Position privat speichern (optional Beschreibung).",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}map save public Name",
                    "Aktuelle Position öffentlich speichern (für alle sichtbar).",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}map list",
                    "Gespeicherte Orte auflisten.",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}map Name",
                    "Entfernung und Richtung zu einem gespeicherten Ort (von deiner GPS-Position).",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}map public Name",
                    "Öffentlichen Ort abfragen (Entfernung/Richtung).",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}map delete Name",
                    "Eigenen gespeicherten Ort löschen.",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}howfar",
                    "Zurückgelegte Strecke seit dem letzten Aufruf (erneuter Aufruf aktualisiert den Zähler).",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
                _cmd(
                    f"{p}howfar reset",
                    "Startpunkt für die Streckenmessung zurücksetzen.",
                    enabled=lambda: getattr(st, "location_enabled", False),
                ),
            ),
            section_enabled=lambda: getattr(st, "location_enabled", False)
            or getattr(st, "whoami_enabled", True),
            intro_html=True,
        ),
        CommandSection(
            "Wetter & Warnungen (DE/EU)",
            "bi-cloud-lightning-rain",
            "Wetter über Open-Meteo. Warnungen über NINA/Katwarn (warnung.bund.de) und DWD WarnWetter. "
            "<strong>!warning</strong> = Standort der Node bzw. optional Ort/Coords "
            "(sonst Positionsanfrage). "
            "<strong>!dealert</strong> = immer ganz Hessen, ohne GPS/Bot-Position. "
            "Blitzwatch: !blitzwatch (Status), !blitzwatch? (Einstellen), "
            "!blitzwatch web / set (Web-Code per DM). "
            'Ausführliche Erklärung: <a href="/mein-blitzwatch#blitzwatch">'
            "Blitzwatch — so funktioniert’s</a>.",
            (
                _cmd(
                    f"{p}wx",
                    "Wettervorhersage (Open-Meteo). Optional Ort/Coords/Grid; ohne GPS: Positionsanfrage. "
                    "Beispiele: !wx Friedberg · !wx 50.34 8.76 · !wx JO40AA",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "use_meteo_wxApi", True),
                ),
                _cmd(
                    f"{p}wx?",
                    "Kurzhilfe zu !wx (inkl. Ort/Koordinaten).",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "use_meteo_wxApi", True),
                ),
                _cmd(
                    f"{p}metar",
                    "METAR des nächsten Flugplatzes zu deinem Standort (ohne ICAO: GPS bzw. Positionsanfrage).",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "metar_enabled", True),
                ),
                _cmd(
                    f"{p}metar EDDF",
                    "METAR für einen ICAO-Flugplatz (4 Buchstaben, z. B. EDDF, ETHF).",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "metar_enabled", True),
                ),
                _cmd(
                    f"{p}metar?",
                    "Erklärung des Aufbaus einer METAR-Meldung.",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "metar_enabled", True),
                ),
                _cmd(
                    f"{p}uv",
                    "UV-Index. Optional Ort/Coords; ohne GPS: Positionsanfrage. "
                    "Beispiele: !uv Friedberg · !uv 50.34 8.76",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "use_meteo_wxApi", True)
                    and getattr(st, "wx_extra_commands", True),
                ),
                _cmd(
                    f"{p}regen",
                    "Stündlicher Regen. Optional Ort/Coords; ohne GPS: Positionsanfrage.",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "use_meteo_wxApi", True)
                    and getattr(st, "wx_extra_commands", True),
                ),
                _cmd(
                    f"{p}blitz",
                    "Live-Blitze + Gewitter-Vorhersage. Optional Ort/Coords; ohne GPS: Positionsanfrage.",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "use_meteo_wxApi", True)
                    and getattr(st, "wx_extra_commands", True),
                ),
                _cmd(
                    f"{p}blitzwatch",
                    "Status: Warnung AN/AUS, Home und Zusatzorte. Einstellen: !blitzwatch?",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "blitz_watch_enabled", True),
                ),
                _cmd(
                    f"{p}blitzwatch?",
                    "Hilfe zum Einstellen (Home-Radius, Ort, Zusatzorte).",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "blitz_watch_enabled", True),
                ),
                _cmd(
                    f"{p}blitzwatch on · off",
                    "Warnung für deine Node ein- bzw. ausschalten.",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "blitz_watch_enabled", True),
                ),
                _cmd(
                    f"{p}blitzwatch web · set",
                    "Nur per DM: 5-stelligen Code für /mein-blitzwatch (Menü Blitzwatch).",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and getattr(st, "blitz_watch_enabled", True),
                ),
                _cmd(
                    f"{p}warning",
                    "Kompakte NINA/Katwarn/DWD-Warnungen für deinen Standort (Kreis); per DM mit Kurzdetail. "
                    "Optional Ort/Coords/Grid: !warning Friedberg · !warning 50.34 8.76 · !warning JO40AA. "
                    "Bei Warnspeicher zusätzlich lokale Warnungen, Kreis (!warning Wetteraukreis) und Kennung. "
                    "Schlägt die Online-Abfrage fehl: „NINA/DWD nicht erreichbar - keine Aussage zu Online-Warnungen“.",
                    enabled=lambda: getattr(st, "enableDEalerts", False) or getattr(st, "warn_enabled", False),
                ),
                _cmd(
                    f"{p}warning?",
                    "Kurzhilfe zu !warning (Standort, Ort, bei Warnspeicher auch Kreis, Kennung und Status).",
                    enabled=lambda: getattr(st, "enableDEalerts", False) or getattr(st, "warn_enabled", False),
                ),
                _cmd(
                    f"{p}warning <ID> · details <ID>",
                    "Lokal empfangene DAB+-Warnung: Kurzfassung zur ID aus der Funkmeldung (z. B. W7F2); "
                    "mit details den Originaltext seitenweise (nur per DM). Geht ohne Internet.",
                    enabled=lambda: getattr(st, "warn_enabled", False),
                ),
                _cmd(
                    f"{p}warning status",
                    "Zustand der Warnquellen: DAB+-Empfang, Onlinequellen, Zahl der lokalen Warnungen.",
                    enabled=lambda: getattr(st, "warn_enabled", False),
                ),
                _cmd(
                    f"{p}warning <Kreis>",
                    "Warnungen für einen ganzen Kreis: !warning Wetteraukreis · !warning Kreis Offenbach · "
                    "!warning Landkreis Kassel.",
                    enabled=lambda: getattr(st, "warn_enabled", False),
                ),
                _cmd(
                    f"{p}dealert",
                    "Aktive NINA/Katwarn/DWD-Warnungen für ganz Hessen (alle Kreise), "
                    "ohne Node-GPS und ohne Bot-Position. Gleiche Titel werden zusammengefasst.",
                    enabled=lambda: getattr(st, "enableDEalerts", False),
                ),
                _cmd(
                    f"{p}dealert?",
                    "Kurzhilfe zu !dealert (Scope: Bundesland Hessen).",
                    enabled=lambda: getattr(st, "enableDEalerts", False),
                ),
            ),
            section_enabled=lambda: getattr(st, "location_enabled", False)
            or getattr(st, "enableDEalerts", False)
            or getattr(st, "warn_enabled", False),
            intro_html=True,
        ),
        CommandSection(
            "Repeater & Himmel",
            "bi-broadcast",
            "",
            (
                CommandEntry(
                    f"{p}rlist",
                    "Repeater in der Nähe. Optional: !rlist Friedberg · !rlist 50.34 8.76 · !rlist JO40AA",
                    enabled=lambda: getattr(st, "location_enabled", False)
                    and bool(getattr(st, "repeater_lookup", False)),
                ),
                CommandEntry(
                    f"{p}sun",
                    "Sonnenauf-/untergang. Optional: !sun Frankfurt · !sun 50.34 8.76 · !sun JO40AA",
                    enabled=lambda: getattr(st, "solar_conditions_enabled", False),
                ),
                CommandEntry(
                    f"{p}moon",
                    "Mondphase. Optional: !moon Frankfurt · !moon 50.34 8.76 · !moon JO40AA",
                    enabled=lambda: getattr(st, "solar_conditions_enabled", False),
                ),
                CommandEntry(
                    f"{p}solar",
                    "Weltraumwetter / Sonnenaktivität.",
                    enabled=lambda: getattr(st, "solar_conditions_enabled", False),
                ),
                CommandEntry(
                    f"{p}hfcond",
                    "HF-Bandenbedingungen.",
                    enabled=lambda: getattr(st, "solar_conditions_enabled", False),
                ),
                CommandEntry(
                    f"{p}satpass",
                    "Satellitenüberflug. Optional Ort/Grid: !satpass Frankfurt · !satpass JO40AA · !satpass 25544 Frankfurt",
                    enabled=lambda: getattr(st, "solar_conditions_enabled", False)
                    and bool(getattr(st, "n2yoAPIKey", "")),
                ),
            ),
            section_enabled=lambda: getattr(st, "location_enabled", False)
            or getattr(st, "solar_conditions_enabled", False),
        ),
        CommandSection(
            "Bulletin Board (BBS)",
            "bi-inboxes",
            (
                "Öffentliches BBS (bbsdb) und private BBS-DMs (bbsdm, Store-and-Forward). "
                "DMs werden zugestellt, sobald die Ziel-Node wieder im Mesh aktiv ist (Präfix „Mail:“)."
            ),
            (
                _cmd(f"{p}bbshelp", "Kurzliste aller BBS-Befehle (auch im Mesh)."),
                _cmd(f"{p}bbslist", "Öffentliche Beiträge mit Nummern [#1], [#2], …"),
                _cmd(
                    f"{p}bbspost $Betreff #Text",
                    "Öffentlichen Beitrag schreiben ($ = Betreff, # = Text).",
                ),
                _cmd(
                    f"{p}bbspost @Empfänger #Text",
                    "Private BBS-DM an eine Node (Empfänger: Kurzname, Dezimal-ID oder !hex).",
                ),
                _cmd(
                    f"{p}bbspost ack @Empfänger #Text",
                    "BBS-DM mit Nutzer-Lesebestätigung (Empfänger antwortet mit ack <id>). "
                    "Nur wenn bbsDmUserAckEnabled=True.",
                    enabled=lambda: getattr(st, "bbs_dm_user_ack_enabled", False),
                ),
                _cmd(
                    f"{p}ack <id>",
                    "Lesebestätigung für eine ACK-pflichtige BBS-DM (getrennt von Mesh-/Node-ACK).",
                    enabled=lambda: getattr(st, "bbs_dm_user_ack_enabled", False),
                ),
                _cmd(
                    f"{p}bbsread #Nr",
                    "Öffentlichen Beitrag anhand der Nummer aus bbslist lesen.",
                ),
                _cmd(
                    f"{p}bbsdelete #Nr",
                    "Eigenen öffentlichen Beitrag löschen (Admins: alle Beiträge).",
                ),
                _cmd(
                    f"{p}bbsinfo",
                    "Anzahl öffentlicher Beiträge und wartender BBS-DMs.",
                ),
                _cmd(
                    f"{p}ping @Kurzname",
                    "Kurze BBS-DM an eine Node (wenn BBS aktiv; gleiche Queue wie bbspost @…).",
                ),
                _cmd(
                    f"{p}bbslink",
                    "Bot-zu-Bot-Sync: öffentliche Beiträge anfragen (Whitelist, bbslink_enabled).",
                    enabled=lambda: getattr(st, "bbs_link_enabled", False),
                ),
                _cmd(
                    f"{p}bbslink 0",
                    "Sync ab Beitrags-ID 0 (alle öffentlichen Beiträge vom Peer-Bot).",
                    enabled=lambda: getattr(st, "bbs_link_enabled", False),
                ),
                _cmd(
                    f"{p}bbsack",
                    "Bestätigung beim bbslink-Sync (Antwort auf die nächste Nachricht vom Peer-Bot).",
                    enabled=lambda: getattr(st, "bbs_link_enabled", False),
                ),
            ),
            section_enabled=lambda: getattr(st, "bbs_enabled", False),
        ),
        CommandSection(
            "Umfragen",
            "bi-bar-chart-steps",
            "Abstimmungen im Mesh. Anlegen und Auswertung im Admin-Backend unter „Umfragen“.",
            (
                _cmd(
                    f"{p}poll",
                    "Aktive Umfragen anzeigen.",
                    enabled=lambda: getattr(st, "polls_enabled", False),
                ),
                _cmd(
                    f"{p}poll liste",
                    "Alle Umfragen (auch geschlossene).",
                    enabled=lambda: getattr(st, "polls_enabled", False),
                ),
                _cmd(
                    f"{p}poll 1",
                    "Frage, Optionen und Stimmenzahlen der Umfrage Nr. 1.",
                    enabled=lambda: getattr(st, "polls_enabled", False),
                ),
                _cmd(
                    f"{p}poll 1 2",
                    "Für Umfrage 1 Option 2 wählen (eine Stimme pro Knoten).",
                    enabled=lambda: getattr(st, "polls_enabled", False),
                ),
            ),
            section_enabled=lambda: getattr(st, "polls_enabled", False),
        ),
        CommandSection(
            "Antenne (Reichweiten-Karte)",
            "bi-broadcast",
            "Trag Höhe über Grund, Gewinn, Art und Platzierung deiner Antenne ein — der Meshhessen Client "
            "rechnet daraus, wo deine Node voraussichtlich zu hören ist. "
            "Ändern geht <strong>nur per DM</strong> an den Bot; der Eintrag gilt für die Node, von der die "
            "Nachricht kommt. Du schickst nur, was sich ändert. "
            'Bequemer im Browser: <a href="/antenne">Antenne</a> (Code per <code>ant web</code>).',
            (
                _cmd(f"{p}ant", "Zeigt die hinterlegten Antennendaten deiner Node."),
                _cmd(
                    f"{p}ant h12 g5,5 o",
                    "12 m über Grund (nicht über dem Meer), 5,5 dBi Gewinn, Outdoor. "
                    "i = Indoor. Gewinn in dBd: g6dbd (der Bot rechnet 2,15 dazu).",
                ),
                _cmd(
                    f"{p}ant w60 a270",
                    "Richtantenne: 60° Öffnungswinkel, Hauptstrahlrichtung 270°. "
                    "Statt Grad auch aN, aNO, aO, aSO, aS, aSW, aW, aNW.",
                ),
                _cmd(f"{p}ant r", "Rundstrahler (löscht Öffnungswinkel und Richtung)."),
                _cmd(
                    f"{p}ant z 5 m H155, Hauswand im Norden",
                    "Zusatzinfo, immer als letztes: Kabeltyp und -länge, Antennentyp, Sichthindernisse. "
                    "Nichts Persönliches. Allein reicht sie nicht, erst Höhe, Gewinn oder Platzierung eintragen. "
                    "ant z- leert sie.",
                ),
                _cmd(f"{p}ant del", "Löscht die Antennendaten deiner Node."),
                _cmd(f"{p}ant web", "Schickt den 5-stelligen Code für /antenne (Menü Antenne)."),
                _cmd(f"{p}ant?", "Kurzhilfe per Funk."),
            ),
            section_enabled=lambda: getattr(st, "antenna_enabled", False),
            intro_html=True,
        ),
        CommandSection(
            "Nachrichten & Feeds",
            "bi-newspaper",
            "",
            (
                CommandEntry(
                    f"{p}readnews",
                    "Text aus der News-Datei des Bots.",
                    enabled=lambda: getattr(st, "read_news_enabled", False),
                ),
                CommandEntry(
                    f"{p}readrss",
                    "RSS-Feed-Auszug.",
                    enabled=lambda: getattr(st, "rssEnable", False),
                ),
                CommandEntry(
                    f"{p}latest",
                    "Schlagzeilen (NewsAPI.org, API-Key nötig).",
                    enabled=lambda: getattr(st, "enableNewsAPI", False),
                ),
            ),
        ),
        CommandSection(
            "Netz & Status",
            "bi-hdd-network",
            "",
            (
                _cmd(
                    f"{p}sysinfo",
                    "Kompakte Systeminfos (ChUtil, Host, Portal-URL).",
                    enabled=lambda: getattr(st, "sitrep_enabled", False),
                ),
                _cmd(
                    f"{p}sitrep",
                    "Zuletzt gehörte Knoten / Lagebild.",
                    enabled=lambda: getattr(st, "sitrep_enabled", False),
                ),
                _cmd(
                    f"{p}lheard",
                    "Knoten-Liste (ähnlich Sitrep).",
                    enabled=lambda: getattr(st, "sitrep_enabled", False),
                ),
                _cmd(
                    f"{p}leaderboard",
                    "Extremwerte aus dem Mesh (Temperatur, Akku, Höhe; optional regionale Karten-JSON).",
                    enabled=lambda: getattr(st, "sitrep_enabled", False),
                ),
                _cmd(
                    f"{p}leaderboard reset",
                    "Leaderboard-Liste löschen (nur Admins).",
                    enabled=lambda: getattr(st, "sitrep_enabled", False),
                ),
                _cmd(
                    f"{p}messages",
                    "Letzte Nachrichten von Kanal 1 (Meshhessen, messagesChannel), ohne Bot-Befehle.",
                ),
                _cmd(
                    f"{p}history",
                    "Verlauf deiner letzten Befehle.",
                    enabled=lambda: getattr(st, "enableCmdHistory", False),
                ),
            ),
        ),
        CommandSection(
            "DX-Cluster",
            "bi-antenna",
            "",
            (
                _cmd(
                    f"{p}dx",
                    "DX-Spots abfragen (alle oder gefiltert).",
                    enabled=lambda: getattr(st, "dxspotter_enabled", True),
                ),
                _cmd(
                    f"{p}dx band=20m",
                    "DX-Spots nur für ein Band (z. B. band=20m, band=40m).",
                    enabled=lambda: getattr(st, "dxspotter_enabled", True),
                ),
            ),
            section_enabled=lambda: getattr(st, "dxspotter_enabled", True),
        ),
        CommandSection(
            "KI-Assistent",
            "bi-robot",
            "Benötigt lokalen Ollama-Server.",
            (
                _cmd(f"{p}ask:", "Frage an das lokale LLM (Text direkt nach dem Doppelpunkt)."),
                _cmd(
                    f"{p}ask: Was ist Meshtastic?",
                    "Beispiel: Frage an Ollama mit freiem Text.",
                ),
                _cmd(f"{p}askai", "Alternative Trigger für dasselbe LLM."),
            ),
            section_enabled=lambda: getattr(st, "llm_enabled", False),
        ),
        CommandSection(
            "Inventar & Checkliste",
            "bi-clipboard-check",
            "Optionale Module für Veranstaltungen / Lagerverwaltung.",
            (
                _cmd(
                    f"{p}checkin",
                    "Check-in (Checklisten-Modul).",
                    enabled=lambda: getattr(st, "checklist_enabled", False),
                ),
                _cmd(
                    f"{p}checkout",
                    "Check-out (Checklisten-Modul).",
                    enabled=lambda: getattr(st, "checklist_enabled", False),
                ),
                _cmd(
                    f"{p}checklist",
                    "Checklisten-Status anzeigen.",
                    enabled=lambda: getattr(st, "checklist_enabled", False),
                ),
                _cmd(
                    f"{p}approvecl",
                    "Checkliste genehmigen (Admin/Moderation).",
                    enabled=lambda: getattr(st, "checklist_enabled", False),
                ),
                _cmd(
                    f"{p}denycl",
                    "Checkliste ablehnen.",
                    enabled=lambda: getattr(st, "checklist_enabled", False),
                ),
                _cmd(
                    f"{p}itemlist",
                    "Inventarliste anzeigen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}item",
                    "Artikel-Details abfragen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}itemloan",
                    "Artikel ausleihen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}itemreturn",
                    "Ausgeliehenen Artikel zurückgeben.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}itemsell",
                    "Artikel verkaufen (Mini-POS).",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}itemadd",
                    "Artikel zum Inventar hinzufügen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}itemremove",
                    "Artikel aus dem Inventar entfernen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}cartadd",
                    "Artikel in den Warenkorb legen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}cartlist",
                    "Warenkorb anzeigen.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}cartbuy",
                    "Warenkorb kaufen (Mini-POS).",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
                _cmd(
                    f"{p}cartclear",
                    "Warenkorb leeren.",
                    enabled=lambda: getattr(st, "inventory_enabled", False),
                ),
            ),
            section_enabled=lambda: getattr(st, "checklist_enabled", False)
            or getattr(st, "inventory_enabled", False),
        ),
        CommandSection(
            "Notfall-Stichworte",
            "bi-exclamation-triangle",
            "Löst eine Notfall-Antwort aus — nur in echten Notfällen verwenden.",
            (
                CommandEntry(f"{p}112", "Notfall-Hinweis (EU)."),
                CommandEntry(f"{p}emergency", "Notfall-Hinweis."),
                CommandEntry(f"{p}police", "Notfall-Hinweis."),
                CommandEntry(f"{p}fire", "Notfall-Hinweis."),
                CommandEntry(f"{p}ambulance", "Notfall-Hinweis."),
            ),
            section_enabled=lambda: getattr(st, "emergency_responder_enabled", False),
        ),
    ]


def _entry_enabled(entry: CommandEntry) -> bool:
    if entry.enabled is None:
        return True
    try:
        return bool(entry.enabled())
    except Exception:
        return False


def _section_visible(section: CommandSection) -> bool:
    if section.section_enabled is not None:
        try:
            if not section.section_enabled():
                return False
        except Exception:
            return False
    return any(_entry_enabled(e) for e in section.commands)


def _render_entry_row(entry: CommandEntry) -> str:
    if not _entry_enabled(entry):
        return ""
    cmd = html_escape(entry.cmd)
    desc = html_escape(entry.description)
    ex = ""
    if entry.example:
        ex = f' <code class="cmd-help-example">{html_escape(entry.example)}</code>'
    return f"<tr><td class=\"cmd-help-cmd\"><code>{cmd}</code></td><td>{desc}{ex}</td></tr>"


def _blitzwatch_enabled() -> bool:
    try:
        return bool(getattr(st, "location_enabled", False)) and bool(
            getattr(st, "blitz_watch_enabled", True)
        )
    except Exception:
        return False


def render_blitzwatch_guide() -> str:
    """Ausführliche Nutzerhilfe (für /mein-blitzwatch; nur wenn Blitzwatch aktiv)."""
    if not _blitzwatch_enabled():
        return ""
    p = html_escape(_prefix())
    return f"""
<div class="portal-card p-4 mt-4 mb-2" id="blitzwatch">
  <h2 class="h4 section-title mb-3">
    <i class="bi bi-lightning-charge text-success me-2"></i>Blitzwatch — so funktioniert’s
  </h2>
  <p class="text-muted mb-3">
    <strong>Blitzwatch</strong> warnt dich automatisch, wenn Live-Blitze in der Nähe eines
    überwachten Standorts einschlagen. Anders als <code>{p}blitz</code> (einmalige Abfrage)
    läuft die Überwachung im Hintergrund. Standardmäßig ist sie für deine Node
    <strong>an</strong> (Opt-out mit <code>{p}blitzwatch off</code>).
  </p>

  <h3 class="h6 text-success mt-3 mb-2">Was wird überwacht?</h3>
  <ul class="text-muted small mb-3">
    <li>
      <strong>Home</strong> — dein eigener Standort: standardmäßig die
      <strong>frische GPS-Position</strong> deiner Node (≤ 24 h alt), oder ein
      <strong>fester Ort</strong>, den du setzt.
    </li>
    <li>
      <strong>Bis zu 3 Zusatzorte</strong> — z. B. Relais, Antennenstandorte oder Equipment,
      unabhängig von deinem aktuellen GPS.
    </li>
    <li>
      Jeder Punkt hat einen <strong>eigenen Radius</strong> (typisch 1–10 km) und einen
      <strong>eigenen Cooldown</strong> (ca. 60 Min.), damit eine Warnung am Home die
      Anlagen-Orte nicht blockiert.
    </li>
  </ul>

  <h3 class="h6 text-success mt-3 mb-2">Standortangaben</h3>
  <p class="text-muted small mb-2">
    Wie bei Wetter und <code>{p}blitz</code> akzeptiert Blitzwatch:
  </p>
  <ul class="text-muted small mb-3">
    <li>Ortsname — z. B. <code>Friedberg</code>, <code>Frankfurt</code></li>
    <li>Koordinaten — z. B. <code>50.34 8.76</code></li>
    <li>Maidenhead-Grid — z. B. <code>JO40</code> oder <code>JO40AA</code></li>
  </ul>

  <h3 class="h6 text-success mt-3 mb-2">Steuerung (Mesh-Befehle)</h3>
  <p class="text-muted small mb-2">
    <code>{p}blitzwatch</code> zeigt den Status.
    <code>{p}blitzwatch?</code> listet die Einstell-Befehle.
  </p>
  <div class="table-responsive mb-3">
    <table class="table table-sm table-hover cmd-help-table mb-0">
      <thead><tr><th>Gruppe</th><th>Beispiele</th></tr></thead>
      <tbody>
        <tr>
          <td>Ein / Aus</td>
          <td><code>{p}blitzwatch on</code> · <code>{p}blitzwatch off</code></td>
        </tr>
        <tr>
          <td>Home</td>
          <td>
            <code>{p}blitzwatch 8km</code> — Radius (1–10 km)<br>
            <code>{p}blitzwatch home Friedberg</code> — fester Ort (auch Coords/Grid)<br>
            <code>{p}blitzwatch home gps</code> — wieder Node-GPS
          </td>
        </tr>
        <tr>
          <td>Zusatzorte (max. 3)</td>
          <td>
            <code>{p}blitzwatch add Kassel</code> · <code>add 5km JO40AA</code><br>
            <code>{p}blitzwatch del 1</code> — Slot löschen<br>
            <code>{p}blitzwatch 1 5km</code> — Radius für Slot 1<br>
            <code>{p}blitzwatch list</code> — Standorte
          </td>
        </tr>
        <tr>
          <td>Web</td>
          <td>
            <code>{p}blitzwatch web</code> · <code>{p}blitzwatch set</code> —
            nur als <strong>DM</strong>: 5-stelliger Code,
            15&nbsp;Minuten, einmalig. Eingabe oben auf dieser Seite.
          </td>
        </tr>
      </tbody>
    </table>
  </div>

  <h3 class="h6 text-success mt-3 mb-2">Warnungen</h3>
  <ul class="text-muted small mb-0">
    <li>Bei Treffer erhältst du eine <strong>Direktnachricht (DM)</strong> vom Bot
      (z. B. „von dir“ oder „bei &lt;Ortsname&gt;“).</li>
    <li>Zusätzlich erscheint meist eine kurze <strong>Kanalmeldung</strong>
      (Kurzname + Distanz; bei Zusatzorten mit Label).</li>
    <li>Details live nachschlagen: <code>{p}blitz</code> (optional mit Ort).</li>
    <li>Ohne frisches GPS und ohne Fix/Zusatzorte kann Home nicht warnen —
      Zusatzorte funktionieren trotzdem.</li>
  </ul>
</div>
"""


def _radio_channels() -> List[Dict[str, Any]]:
    """Funkkanäle für die öffentliche Seite: nur die in ``[webAdmin] publicChannels`` freigegebenen."""
    try:
        from modules.admin_web_ops import list_radio_channels
        from modules.web_dashboard import _public_channel_allowlist

        allowed = set(_public_channel_allowlist())
        out = []
        for ch in list_radio_channels():
            try:
                if int(ch["number"]) in allowed:
                    out.append(ch)
            except (KeyError, TypeError, ValueError):
                continue
        return out
    except Exception:
        return []


def _channel_reply_rows(channels: List[Dict[str, Any]]) -> List[Tuple[str, str, str]]:
    """Per channel (label, action HTML, example HTML) — mirrors mesh_bot channel handling."""
    public_ch = int(getattr(st, "publicChannel", 0))
    ignore_default = bool(getattr(st, "ignoreDefaultChannel", False))
    ignored = {str(c).strip() for c in (getattr(st, "ignoreChannels", None) or []) if str(c).strip()}
    dm_only = bool(getattr(st, "useDMForResponse", True))
    anti_spam = bool(getattr(st, "antiSpam", True))
    test_on = bool(getattr(st, "channel_test_enabled", False))
    test_channels = {
        str(c).strip() for c in (getattr(st, "channel_test_channels", None) or []) if str(c).strip()
    }

    by_num: Dict[int, str] = {}
    for ch in channels:
        try:
            num = int(ch["number"])
        except (KeyError, TypeError, ValueError):
            continue
        by_num.setdefault(num, str(ch.get("label") or f"Kanal {num}").strip())
    if test_on:
        for t in test_channels:
            if t.isdigit():
                by_num.setdefault(int(t), f"Kanal {t}")

    rows: List[Tuple[str, str, str]] = []
    for num in sorted(by_num):
        actions: List[str] = []
        examples: List[str] = []
        cmds_on = not (ignore_default and num == public_ch) and str(num) not in ignored
        if cmds_on:
            if dm_only or (num == public_ch and anti_spam):
                actions.append("Befehle mit <strong>!</strong> &rarr; Antwort per <strong>DM</strong>")
                examples.append("<code>!ping</code> &rarr; Antwort kommt per DM")
            else:
                actions.append("Befehle mit <strong>!</strong> &rarr; Antwort im <strong>Kanal</strong>")
                examples.append("<code>!ping</code> &rarr; Antwort im Kanal")
        if test_on and str(num) in test_channels:
            mode, emoji, hops, mqtt_emoji = st.channel_test_mode(num)
            if mode == "react":
                funk = html_escape(emoji or st.CHANNEL_TEST_DEFAULT_EMOJI)
                mqtt = html_escape(mqtt_emoji or st.CHANNEL_TEST_DEFAULT_MQTT_EMOJI)
                hop_txt = " + Hop-Zahl" if hops else ""
                actions.append("„test“ &rarr; nur <strong>Emoji-Reaktion</strong>")
                examples.append(
                    f"<code>test</code> &rarr; {funk} (Funk) / {mqtt} (MQTT){hop_txt}"
                )
            else:
                actions.append("„test“ &rarr; <strong>Langantwort</strong> im Kanal")
                examples.append("<code>test</code> &rarr; Antwort mit Signaldaten (SNR/RSSI, Hops)")
        if not actions:
            actions.append('<span class="text-muted">nicht überwacht</span>')
            examples.append('<span class="text-muted">keine Antwort</span>')
        label = html_escape(by_num[num])
        rows.append((f"<strong>{label}</strong>", "<br>".join(actions), "<br>".join(examples)))
    return rows


def _render_reply_overview(channels: Optional[List[Dict[str, Any]]] = None) -> str:
    """'Wo antwortet der Bot?' table for the top of /befehle."""
    if channels is None:
        channels = _radio_channels()
    rows = [
        (
            "<strong>Direktnachricht (DM)</strong>",
            "Befehle mit oder ohne <strong>!</strong> &rarr; Antwort per <strong>DM</strong>",
            "<code>ping</code> an den Bot &rarr; Antwort per DM",
        )
    ]
    rows.extend(_channel_reply_rows(channels))
    body = "".join(
        f'<tr><td class="cmd-help-cmd">{a}</td><td>{b}</td><td class="cmd-help-example">{c}</td></tr>'
        for a, b, c in rows
    )
    return f"""
<div class="cmd-help-reply mt-3">
  <h2 class="h6 text-success mb-2"><i class="bi bi-reply me-1"></i>Wo antwortet der Bot?</h2>
  <div class="table-responsive">
    <table class="table table-sm cmd-help-table mb-0">
      <thead><tr><th>Kanal</th><th>Was der Bot tut</th><th>Beispiel</th></tr></thead>
      <tbody>{body}</tbody>
    </table>
  </div>
</div>
"""


def render_commands_page_body() -> str:
    """HTML body (inside portal wrapper) for /befehle."""
    p = html_escape(_prefix())
    bang = getattr(st, "cmdBang", False)
    explicit = getattr(st, "explicitCmd", True)
    if bang and explicit:
        usage = (
            "Im <strong>Kanal</strong> Befehle mit <strong>!</strong> am Anfang, z. B. <code>!ping</code>. "
            "Per <strong>DM</strong> reicht der Befehl als erstes Wort auch ohne <code>!</code> "
            "(z. B. <code>ping</code>)."
        )
    elif bang:
        usage = (
            "Im Kanal mit <strong>!</strong>, per DM auch ohne — z. B. <code>!cmd</code> / <code>cmd</code>."
        )
    else:
        usage = "Befehle ohne Ausrufezeichen, z. B. <code>ping</code> (je nach Bot-Konfiguration)."

    intro = f"""
<div class="cmd-help-intro portal-card p-4 mb-4">
  <h1 class="h3 section-title mb-3">
    <i class="bi bi-terminal text-success me-2"></i>Mesh-Befehle
  </h1>
  <p class="text-muted mb-0">{usage}
    Mehr zum Bot: <a href="https://github.com/chrishaef/Hessenbot" target="_blank" rel="noopener noreferrer"><i class="bi bi-github"></i> GitHub</a>.
  </p>
  {_render_reply_overview()}
</div>
"""

    parts: List[str] = [intro, '<div class="accordion cmd-help-accordion" id="cmdHelpAccordion">']
    sec_idx = 0
    for section in _sections():
        if not _section_visible(section):
            continue
        rows = "".join(_render_entry_row(e) for e in section.commands)
        if not rows.strip():
            continue
        collapse_id = f"cmdSec{sec_idx}"
        expanded = sec_idx == 0
        sec_idx += 1
        title = html_escape(section.title)
        icon = html_escape(section.icon)
        sec_intro = ""
        if section.intro:
            paragraphs = [x.strip() for x in section.intro.split("\n\n") if x.strip()]
            sec_intro = (
                '<div class="cmd-help-section-intro text-muted small mb-3">'
                + "".join(
                    f'<p class="mb-2">{x if section.intro_html else html_escape(x)}</p>'
                    for x in paragraphs
                )
                + "</div>"
            )
        btn_cls = "" if expanded else " collapsed"
        show_cls = " show" if expanded else ""
        parts.append(
            f"""
<div class="accordion-item portal-card border mb-2 overflow-hidden">
  <h2 class="accordion-header">
    <button class="accordion-button{btn_cls}" type="button"
            data-bs-toggle="collapse" data-bs-target="#{collapse_id}"
            aria-expanded="{"true" if expanded else "false"}" aria-controls="{collapse_id}">
      <i class="bi {icon} text-success me-2"></i>{title}
    </button>
  </h2>
  <div id="{collapse_id}" class="accordion-collapse collapse{show_cls}"
       data-bs-parent="#cmdHelpAccordion">
    <div class="accordion-body pt-0">
      {sec_intro}
      <div class="table-responsive">
        <table class="table table-sm table-hover cmd-help-table mb-0">
          <thead><tr><th>Befehl</th><th>Beschreibung</th></tr></thead>
          <tbody>{rows}</tbody>
        </table>
      </div>
    </div>
  </div>
</div>
"""
        )

    parts.append("</div>")
    if sec_idx == 0:
        parts.append(
            '<p class="text-muted portal-card p-4">Keine Befehlsmodule aktiv — prüfe <code>config.ini</code>.</p>'
        )
    return "\n".join(parts)
