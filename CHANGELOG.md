# Changelog

Notable changes for Hessenbot (Meshhessen). Format inspired by [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Added

- **Portal Social Preview:** Öffentliche Portalseiten liefern Open-Graph- und Twitter-Karten mit dem Vorschaubild `/static/portal/social-preview-square.png` (1200×1200). Die Bild-URL ist absolut und folgt dem Request-Host. Die Startseite und die Standardkarte nutzen den Titel „Der Hessenbot“ und die Beschreibung „Meshtastic-Bot für Mesh Hessen“. `twitter:card` ist `summary`.
- **Warnspeicher und DAB+-Warnungen:** Gateway-Listener (`[warnings]`, `[warnIngest]`, Default aus), Speicher `data/warnings.db`, Modi `disabled`/`shadow`/`manual`/`automatic`, ACP **Warnungen**. Neue Befehle `!warning <ID>`, `!warning details <ID>`, `!warning status`. Abhängigkeit `jsonschema`. Anleitung: [docs/dab-warnungen.md](docs/dab-warnungen.md).
- **Kanal-Übersicht für Warnungen:** ACP Warnungen → Kanäle: Quelle je Kanal (MoWaS, Katwarn, NINA, DWD, DAB+, DAB+-Test) und „ohne Freigabe senden“. Onlinequellen über denselben Speicher (`onlinePollMin`). DWD-Mindeststufe je Kanal.
- **Kreisgrenzen:** 27 hessische Kreise (BKG VG250). `regionDistricts`, `!warning <Kreis>`, Kreisnamen in Online-Funknachrichten.
- **Warnspeicher, Kurztexte aus mehreren Funknachrichten:** Ein AUX-Kurztext kann aus bis zu vier Funknachrichten bestehen (`processor.parts`, Vertragsstand `d96d72a`). Mit `[warnings] multipart = True` (Default aus) gehen sie in der gelieferten Reihenfolge als ein Sendeauftrag raus, jede mit Kennung und Zähler (`DAB W7F2 1/2: …`), Test- und Unvollständig-Kennzeichen in jeder Nachricht. Neue Schalter `maxParts` (4), `partDelaySec` (10) und `sendIncomplete` (aus). Vor jeder Nachricht prüft der Bot, ob der Auftrag noch gilt (anderer Originaltext, Entwarnung, Sperre brechen ab); ein Neustart setzt ihn mit der nächsten Nachricht fort. Das ACP zeigt Original und Nachrichten nebeneinander, bei unvollständigen Ergebnissen, was fehlt; das Protokoll führt jede Nachricht einzeln. Schema der `warnings.db` jetzt Version 4 (Sicherung `warnings.db.bak-v3` beim ersten Start). Siehe `docs/dab-warnungen.md`.
- **MQTT-Mithörer fürs Lagebild:** Der Bot kann den MQTT-Broker selbst abonnieren (nur lesend, `[mqttListener]`, Default aus) und sieht damit auch Traceroutes zwischen fremden Nodes — der Funk-Node reicht dem Bot nur Broadcasts und Pakete an den Bot weiter. Entschlüsselt wird mit den Kanalschlüsseln des Funk-Nodes, ausgewertet nur `TRACEROUTE_APP`. Gateways laden hoch, was sie über Funk hören; der Mithörer ergänzt jede Route um den Empfang am hochladenden Gateway. Broker-Zugang auf Wunsch aus dem MQTT-Modul des Funk-Nodes (`fromNode`). Neue Abhängigkeiten `paho-mqtt` und `cryptography`; ohne sie bleibt der Mithörer aus. Mesh-Store Schema v8 (`traceroute_paths`: `packet_id`, `request_id`, `gateway_id`, `source`)
- **!trace / ACP Traceroute (#134 Phase B):** Job-Historie `traceroute_jobs` (Mesh-Store Schema v7, Retention wie `packet_retain_days`); Lifecycle an der seriellen Queue; Mesh-Admin `!trace status` (Queue/Cooldown, 24 h + Top-3); ACP-Tab `/traceroute` (Status, Auslösen, wartend/laufend, 30‑d-Historie); Rechte Admin+Manager RW / User RO; keine Failures im Lagebild

### Changed

- **Portal Social Preview:** Die WhatsApp-Vorschau der Startseite zeigt „Der Hessenbot“ statt „Statistik – Hessenbot“. Die Beschreibung wiederholt den Host nicht mehr. Das Vorschaubild ist quadratisch, damit die kleine Messenger-Kachel erkennbar bleibt.
- **Portal Social Preview, Cache und Kachel:** Das Vorschaubild liegt unter `/static/portal/social-preview-square.png`, damit Messenger und Cloudflare nicht die alte Datei aus dem Cache liefern. Die quadratische Karte zeigt nur Wortmarke und Hessen-Karte. `twitter:card` ist `summary`.
- **Warnspeicher, „ohne Freigabe senden“:** Der Haken gilt jetzt für jede Art von Meldung. Entwarnungen und Testwarnungen des Senders gehen in einem solchen Kanal im Modus `automatic` von selbst raus (bisher immer erst nach Freigabe). Testwarnungen weiter nur in Kanäle mit dem Haken „DAB+ Testwarnungen“. Gehalten wird weiter, was unklar, unvollständig, älter als `maxAgeMin` oder schon gesendet ist. Wer Entwarnungen einzeln freigeben will, nimmt den Haken im Kanal heraus.
- **Warnspeicher, `allowedAuxMethods`:** Ein Eintrag hat jetzt die Form `processor_id/method@ruleset_version` (alle drei Angaben). Einträge in der bisherigen Form (`methode` oder `methode@regelversion`) geben nichts mehr frei: Kurztexte dieser Verfahren warten dann auf Freigabe, und die Übersicht im ACP weist auf solche Einträge hin. Ein Kurztext, an dem ein Sprachmodell mitgewirkt hat (`model_id` gesetzt), geht nie mehr automatisch raus.
- **Warnspeicher, Sendeschlange:** Freigegebene Meldungen gehen nach Quelle geordnet raus statt nach Eingang: DAB+ und MoWaS, dann Katwarn und NINA, dann DWD (höhere Stufe zuerst), zuletzt Testwarnungen. `maxPerHour` begrenzt nur noch Wetterwarnungen des DWD; bisher konnte eine Gefahrenwarnung bis zu einer Stunde warten, wenn Wetterwarnungen das Kontingent verbraucht hatten. `minIntervalSec` gilt weiter für jede Aussendung.
- **Warn-Ingest über das Webportal:** Gateways liefern jetzt am Port des Portals ab (`/api/v1/warnings/…`, Standard 5000), neben der Service-API; ein zweiter Port ist nicht mehr nötig. Der eigene Listener startet nur noch, wenn in `[warnIngest]` ein `port` eingetragen ist (bisher immer auf 8443). Neuer Schalter `[warnIngest] portal` (Standard an; aus für ein vom Internet erreichbares Portal). Wer `port = 8443` in der `config.ini` hat, behält den Listener; ohne den Eintrag am Gateway `bot.url` auf den Portal-Port umstellen. Das ACP nennt die Adresse in der Übersicht.
- **ACP Einstellungen:** Neue Seite statt Akkordeon mit Rohnamen. Links die Abschnitte in Gruppen mit Suche, rechts je Einstellung ein lesbarer Name, die Erklärung im Klartext (bisher nur im Tooltip) und klein der Schlüssel aus `config.ini`. Alle gut 300 Einstellungen der Vorlage haben jetzt einen Namen. Schalter statt `True`/`False`, Auswahllisten für feste Werte, Hinweis auf den Standardwert bei Abweichung, Zähler für ungespeicherte Änderungen. Gespeichert wird wie bisher in einem Formular.
- **ACP Node Settings:** Die Bereiche (Radio-Konfiguration, Module, Administration) stehen als Navigation links im selben Stil wie die Reiter oben statt als blaue Link-Zeilen; auf schmalen Bildschirmen als Leiste zum Wischen.
- **Lagebild Traceroutes:** Anfrage, Antwort und die auf MQTT gesehenen Zwischenstände werden zu einer Traceroute zusammengesetzt (über die Paket-ID der Anfrage). Gezeichnet wird, was gesehen wurde, auch Teilstrecken: Funk gestrichelt, MQTT-Abschnitt violett gepunktet, ein nur von einem Gateway gehörter Abschnitt dünn und blass, Lücke (Hop unbekannt oder ohne Position) fein gepunktet. Jede Traceroute hat eine eigene Farbe, die sie über die Abfragen hinweg behält; teilen sich mehrere eine Strecke, liegen sie nebeneinander und nie in derselben Farbe, solange die 24 Farben reichen (die klarsten zuerst; Violett bleibt MQTT, Rot den Fehlern vorbehalten). Wird dieselbe Strecke mehrfach geprüft, zeigt das Lagebild je Richtung die neueste Traceroute (die Liste nennt die Anzahl). Neue Liste „Traceroutes“ unter dem Radar. „MQTT einbeziehen“ aus blendet nur noch die MQTT-Abschnitte aus, nicht mehr die ganze Traceroute. Unbekannte Hops (`0xFFFFFFFF`) verschieben die SNR-Zuordnung nicht mehr; Cache-Bust `lagebild.css?v=25`, `lagebild-radar.js?v=33`
- **Portal Dashboard-Routen:** Statistik `/`, BBS `/bbs`, NodeDB `/nodedb` als eigene Seiten (nur jeweiliger Content); Admin-BBS-Liste unter `/bbs/posts`; Legacy `/#bbs`/`/#nodedb` redirecten; Cache-Bust `dashboard-live.js?v=7`, `style.css?v=40`

### Security

Ergebnis eines Sicherheitsaudits. Betreiber sollten die Hinweise „Nach dem Update“ lesen.

**Nach dem Update**

- `sudo ./update.sh` zweimal ausführen: Der erste Lauf arbeitet noch mit dem alten Skript und trägt den falschen Benutzer für die Helfer ein.
- Der Code gehört root, nur `data/`, `logs/` und `config.ini` dem Dienstbenutzer. Sonst lehnt der Update-Knopf im ACP ab und nennt den Befehl zum Beheben (`sudo chown -R root:root /opt/Hessenbot && sudo bash /opt/Hessenbot/etc/set-permissions.sh <Dienstbenutzer> /opt/Hessenbot`).
- Alle ACP-Benutzer melden sich einmal neu an.
- Öffentliches Dashboard: Ohne `[webAdmin] publicChannels` ist nur noch der Nachrichtenkanal sichtbar. Weitere öffentliche Kanäle dort eintragen, zum Beispiel `publicChannels = 0,1,2`.
- Hinter nginx, Caddy oder `tailscale serve` auf demselben Rechner `[webAdmin] proxyMode = forwarded` setzen.
- Admins im Mesh senden Admin-Befehle als PKI-verschlüsselte DM an den Bot (`[bbs] adminRequirePki`, Standard an).

**ACP und Portal**

- **Template-Injection geschlossen:** Texte aus dem Mesh (Nachrichten, BBS-Beiträge, Node-Namen, Logzeilen) und gespeicherte Einstellungen wurden auf mehreren ACP-Seiten als Vorlagentext ausgewertet. Jetzt rendert keine Seite mehr Daten als Vorlage.
- **Login:** Das Limit von 5 Anmeldeversuchen pro Minute je Adresse greift jetzt wirklich (stand vorher wirkungslos im Code), ebenso das Limit von `/faq/pki-check`.
- **Sitzungen:** Abmelden (jetzt ein Knopf) und Passwortwechsel beenden alle Sitzungen des Kontos; Ablauf nach `[webAdmin] sessionHours` (Standard 12) ohne Aktivität.
- **Einstellungen:** Schalter für Befehlsausführung (`allowXcmd`, `enable_runShellCmd`, `twoFactor_*`, `cmdShellSentryAlerts`, Sentry-Skripte) sind im Web nur noch lesbar. Pfade nur unter `data/` oder `logs/`. Passwörter, Token und Schlüssel werden nie vorbefüllt. Ein Wagenrücklauf in einem Wert fügt keine Abschnitte mehr in die `config.ini` ein. Zugangsdaten des Portals sieht nur der Administrator.
- **Rechte:** Alert-Text braucht das Recht „Einstellungen“; Kanal-Chat braucht „Kanal“, Mesh-DM braucht „Mesh-DM“; Log-Warnungen auf der Übersicht nur mit „Logs“. Nicht zugeordnete Seiten sind für Nicht-Administratoren gesperrt.
- **Service-API:** `POST /api/v1/dm` lehnt die Rundruf-Adresse, 0 und den Bot selbst als Ziel ab; `channel`/`interface` müssen am Funkgerät existieren; 30 Nachrichten pro Minute je Token. Das neue Token wird direkt nach dem Erzeugen angezeigt.
- **Öffentliche Seiten:** nur freigegebene Kanäle (`publicChannels`); Zeilen zu DMs an den Bot und genaue Positionen nur für angemeldete Betrachter (sonst auf etwa 100 m gerundet, `fuzzItAll`/`fuzzConfigLocation` werden beachtet); BBS-DM und Gruppen-DM ohne Kennzeichen „öffentlich“ gelten als privat; `/`, `/bbs`, `/nodedb` mit Limit und kurzem Zwischenspeicher; Fehlermeldungen ohne Interna.
- **Web-Codes** für `/mein-blitzwatch` und `/antenne`: 8 statt 5 Ziffern, Bremse nach 30 Fehlversuchen.
- **Besucheradresse:** neues `[webAdmin] proxyMode` (`cloudflare` wie bisher, `forwarded`, `none`); IPv6 wird für Limits je /64 gezählt.
- Anfragen über 1 MiB werden abgelehnt; Hinweis im ACP bei einem Sitzungsschlüssel unter 32 Zeichen.

**Host, Installation, Update**

- **Root-Helfer:** Der Update-Helfer liest den Repo-Pfad aus `/etc/hessenbot/hostupdate.repo` statt aus einem Verzeichnis des Dienstbenutzers und führt nur einen Code-Baum aus, der root gehört. Die Helfer bekommen den Benutzer des Dienstes statt des Besitzers des Repos.
- **`etc/set-permissions.sh`** fasst nur noch Pfade unter `data/` und `logs/` an (dazu `config.ini` und `alert.txt`) und folgt keinen Links. Wer Kacheln oder Datenbanken woanders ablegt, setzt die Rechte dort selbst.
- **fail2ban:** Die Sperrliste liegt in `/var/lib/hessenbot-fail2ban/`; eine vorhandene Liste wird übernommen.
- **`update.sh`** übergibt nach dem Pull einmal an die neue Fassung und führt pip als Besitzer des venv aus.
- `config.ini` in allen Installationswegen mit Modus 600; `.dockerignore` hält `config.ini`, `data/` und `logs/` aus dem Image; die Standortabfrage des alten Installers wird geprüft.

**Funk**

- **Admin-Befehle** (`bannode`, `motd $`, `echo … c=`, fremde BBS-Beiträge löschen, `leaderboard reset`, Checklisten-Freigabe, `x:`) gelten nur noch als PKI-verschlüsselte DM an den Bot; die Node-Nummer allein reicht nicht.
- **Lange Antworten** werden nach Byte statt nach Zeichen geteilt. Ein zu großes Paket baut nicht mehr die Funkverbindung neu auf (bisher genügte eine `bbslist` mit Emoji-Betreffs).
- **Auto-Ping:** höchstens `[general] autoPingMax` (Standard 10) je Auftrag, ein Auftrag je Node. Bisher liefen Werte bis 800 durch.
- **Sendebudget:** höchstens `[messagingSettings] maxReplyChunks` (6) Teile je Antwort, `maxReplyPacketsPerMin` (40) Antwortpakete pro Minute; `bbslist` und `map list` mit Seiten zu 10 Einträgen. Warnungen, Zeitplan-Aussendungen und Notruf-Schlüsselwörter sind ausgenommen.
- **Auto-Sperre** nur noch mit eingeschaltetem Schalter; abgeschaltete Befehle sind nicht mehr über `<befehl>?` erreichbar.
- **Automatische Meldungen:** Höhenflug und Sentry höchstens 4 pro 30 Minuten; Sentry meldet eine Node erst, wenn sie 10 Minuten bekannt ist.
- **BBS:** DMs aus dem Mesh erscheinen nicht mehr im öffentlichen Portal; Betreff höchstens 60 Zeichen; optional `[bbs] dmQueueMaxDays`.
- **Privatsphäre:** `!loc <andere Node>` mit 3 Nachkommastellen; `fuzzConfigLocation` wirkt jetzt (Ort des Bots und Sentry-Abstände gerundet).
- **Logs:** Ein Eintrag ist immer eine Zeile; Steuerzeichen aus Nachrichten werden maskiert.
- **Kleineres:** `!sysinfo` ohne `git fetch`; `readnews` nur für bekannte Quellen; E-Mail-Gateway mit einem Empfänger je Befehl und Tageslimits; `itemreset`/`itemremove` nur für Admins; MQTT-Mithörer wertet unverschlüsselte Uploads nur mit `[mqttListener] acceptPlaintext` aus.

**Warnspeicher**

- **Ein Gateway spricht nur für sich:** Die CAP-Kennung aus einem Gateway verbindet seine Meldung nur noch bei ähnlichem Text und überlappendem Gebiet mit einer Onlinewarnung. Eine Meldung aus DAB+ hält die amtliche Onlinewarnung nicht mehr zurück, auch nicht als mögliche Dublette mit ähnlichem Text; kommt DAB+ zuerst, gehen beide raus. Eine Entwarnung aus anderer Quelle als die Warnung wartet immer auf Freigabe, auch in Kanälen mit „ohne Freigabe senden“.
- **Kontingente je Gateway:** `[warnings] gatewayAutoPerHour` (Standard 10 automatisch freigegebene Meldungen je Stunde, der Rest wartet), `[warnIngest] maxBytesPerDay` (Standard 50 MB, darüber 429). Kennungen wachsen bei Bedarf auf sechs und acht Zeichen.
- **Gebietsprüfung begrenzt:** Ein Ereignis mit sehr großer Geometrie blockierte den Speicher bis zu einer Minute. Gebiete über 5000 Punkte gelten als unbekannt.
- **`!warning <ID>`** antwortet mit höchstens etwa 300 Byte und verweist auf `!warning details <ID>`; Replay- und Simulationsdaten werden über Funk nicht mehr beantwortet.
- **Eingaben:** Unsinnige Zeitangaben und `NaN` werden abgewiesen; die ACP-Übersicht mit dem Sperrschalter bleibt bedienbar, wenn ein Abschnitt nicht darstellbar ist.
- **Ingest am Webportal** ohne HTTPS nur vom eigenen Gerät und aus privaten Netzen (`[warnIngest] allowInsecureHttp = True` hebt das auf). Eigener TLS-Listener: Handshake je Verbindung mit Frist; eine stumme Verbindung blockiert nicht mehr alle Gateways.
- **Sperren und Löschen eines Gateways** hält auch dessen schon gelieferte Ereignisse und freigegebene Meldungen an. Die Sperre der Aussendung gilt bis zur Übergabe an das Funkgerät. Steuerzeichen und unsichtbare Zeichen entfallen aus Funktexten.

### Fixed

- **Bot ohne meshStore:** Mit `[meshStore] enabled = False` scheiterte jede Textnachricht an einem Namensfehler im Empfang.
- **Wetterwarnungen des DWD:** Eine neue Warnlage mit derselben Überschrift wie eine frühere („Amtliche WARNUNG vor DAUERREGEN“) blieb in einem Kanal stumm, in dem die frühere schon gemeldet war. War die Überschrift länger als eine Stunde nicht gelistet, beginnt jetzt eine neue Warnung mit eigener Kennung.
- **Warnspeicher-Ingest:** Scheitert das Binden von `[warnIngest] host`/`port` (Adresse nicht lokal oder Port belegt), bleibt der Bot mit Mesh und Webportal aktiv; nur der Gateway-Listener bleibt aus.
- **!warning ohne Internet:** Scheitert NINA oder DWD, antwortet der Bot „NINA/DWD nicht erreichbar - keine Aussage zu Online-Warnungen“ statt „Keine Aktiven Nina oder Katwarn Meldungen“. Gemeindeliste nach Fehlschlag alle fünf Minuten neu.
- **ACP Einstellungen:** Channel-Test und `blitzwatch_db` zeigen die hinterlegte Beschreibung statt des allgemeinen Tooltip-Fallbacks.
- **!trace:** Warte-Timeout 45 s, Cooldown 60 s (Cooldown überdauert den laufenden Trace). Gleicher Nutzer bei laufendem Trace: „Dein Trace läuft noch — bitte auf die Antwort warten.“ Steht der eigene Auftrag nur in der Queue: weiterhin „Warteschlange“. Nächster Trace startet erst nach Erfolg oder Timeout — nie zwei gleichzeitig.
- **Lagebild Detail-Regler:** toten Detail-Slider aus der Steuerung entfernt (fest Detail 100); zugehörige Prefs/CSS-Stufen/JS-Tier-Helfer aufgeräumt; API-Default `detail=100`; Cache-Bust `lagebild.css?v=22`, `lagebild-geo.js?v=16`, `lagebild-vector-layers.js?v=15`, `lagebild-radar.js?v=29`
- **ACP Node-Suche (Mesh-DM / Group-DM):** Keine volle NodeDB-Liste unter leerem Suchfeld; Nodes nur per Suche/Filter (Group-DM: Gruppen bleiben sichtbar; Mesh-DM: NodeDB-Treffer gedeckelt); toter Mesh-DM `dest-picker`-CSS-Rest entfernt; Cache-Bust `mesh-chat.js?v=25`, `group-dm.js?v=4`, `style.css?v=43`
- **ACP UI (#131/#129/#130 + Audit-M):** Admin-NodeDB / Mesh-Admin-NodeDB / Banliste ohne Mittenumbrüche (`cell-*` + nowrap + horizontal scroll); Mesh-DM- und Group-DM-Sidebar-Listen füllen die Box-Höhe per Flex; News- und Alert-Text-Editor `rows=9` mit Resize-Grenze (`admin-text-editor`); Cache-Bust `style.css?v=42`
- **Highfly (#128):** OpenSky-Zuordnung über horizontalen Abstand + Höhe (engere Box, max. ~20 km, `icao24`-Stabilität); kein Blind-Match bei nur einem Flugzeug mehr; Alert mit ShortName + Hex, Vel in km/h, `Land:` = Registrierungsland; typische Route `From:… To:…` per adsbdb (Callsign, nur Anzeige, nicht in DB); fehlende Callsigns/404 still; GPS-Spike-/Absurd-Filter; 30‑Min-Throttle ohne Early-Return
- **ACP Traceroute Layout**: Ziel-Auswahl ohne Layout-Sprung (kein zweites Stations-Label unter dem Input); Auslösen links gestapelt (nicht volle Breite), Status rechts als Metric-Karten; Detail-Connectoren mit Richtungspfeilen statt Strichen; Cache-Bust `traceroute.js?v=6`, `style.css?v=37`
- **ACP Traceroute Detail**: Hin horizontal links→rechts, Zurück darunter rechts→links (Endpunkte ausgerichtet); Cache-Bust `traceroute.js?v=5`, `style.css?v=36`
- **ACP Traceroute UI**: NodeDB-Dropdown nur bei Fokus/Suche (Overlay, Kanal+Start bleiben horizontal); Historie zeigt Anforderer (Mesh-Node / ACP-User) statt nur `mesh`; Hop-Zahl und LoRa/MQTT-Logos aus Reply-Pfad (nicht leerem TX); Detail mit Shortname+Hex, SNR und Transport-Icons (Cache-Bust `traceroute.js?v=4`, `style.css?v=35`)

### Changed

- **ACP Traceroute**: Zielwahl per NodeDB-Suche/Autocomplete (wie Mesh-DM); Interface-Auswahl entfernt (ein Interface pro Bot); Historie mit LoRa/MQTT-Badges + Hop-Zahl; Detail mit Node-Badges, SNR und Transport-Icons je Hop
- **Lagebild Tile User-Agent**: Default `tileUserAgent` / Runtime-Fallback jetzt `hessenbot-v1.0` (ACL-Präfix `hessenbot-v` + Version); leere Config bleibt Fallback. Live-`config.ini` ggf. per ACP anpassen
- **Lagebild Phosphor**: CRT-Look wie Meshhessen-Client (dunkles Land mit Wald/Park-Abstufung, helle Straßen nahe Rampenende `#4ae8a8`, Labels mit Halo, Mindestbreite z8–10); Gebäude/POI/Schilde/dichte Road-Labels aus; CRT-Ebenenlogik überschreibt Mute nicht; Phosphor aus OSM-Basis; Karte-% = `brightness` auf Basemap (Nodes voll); Detail fest 100 (UI-Regler entfernt)
- **Lagebild Linien**: Traceroutes als gestrichelter Hop-Pfad (Bot kräftig, mitgehörte fremde TR dünner/blasser); durchgezogen nur Bot↔Node; POSITION/Broadcast nur Marker; Direktfunk-Glow; TX nach Send-Return im Mesh-Store (`packet_id`-Dedup). Schema v4: `direct_rf`/`directed` an Observations, Unique-Index `packet_id`
- **Lagebild Steuerung**: Historie/Live-Modus entfernt; Anzeigezeit per Regler 1–90 min (Radar-Sweep + Verblassen)

### Added

- **Antennenpflege:** Node-Besitzer tragen Höhe über Grund, Gewinn, Art (Rundstrahler/Richtantenne mit Öffnungswinkel und Ausrichtung), Platzierung und Zusatzinfo ihrer Antenne ein. Per Funk nur als DM und so kurz wie möglich (`ant h12 g5,5 o`, `ant w60 a270`, `ant r`, `ant z …`, `ant del`; Teiländerungen, dBd-Umrechnung), im Portal unter `/antenne` nach Einmal-Code aus `ant web` (wie Blitzwatch, mit CSRF-Schutz). Lokale DB `data/antenna.db`; Übertragung an den Meshhessen-MQTT-Webadmin (`PUT/DELETE /api/v1/node-antennas/<node>`, Bearer-Token) sofort im Hintergrund und mit Wiederholung samt Backoff. Config `[antenna]` (Default `enabled=False`), Env `HESSENBOT_ANTENNA_API_URL` / `HESSENBOT_ANTENNA_API_TOKEN`; Befehlshilfe, Datenschutzhinweis und ACP-Einstellungen ergänzt
- **Lagebild Vektorkacheln:** MapLibre (vendored) + Same-Origin-Proxy für Style/MVT/Glyphen/Sprites; Phosphor-Stil hell/dunkel; feste CRT-Layer-Gruppen; Raster bleibt Fallback wenn Vektor nicht konfiguriert oder der Style scheitert (401/404)

### Fixed

- **!trace Queue/Timeout (#134 Phase A):** Hard-Timeout um `run_traceroute`/`waitForTraceRoute` mit Fehler-DM; Queue-Watchdog räumt hängende Jobs und Flags und startet den Dispatcher neu; strikt seriell (ein Trace gleichzeitig, Radio-Lock); Bot-Cooldown 60s zwischen Sends (Firmware-Minimum 30s); ein Request pro User in der Queue; atomare Enqueue (depth/put); Abort-DMs off-thread; „Warteschlange … ~60s“ nur wenn busy
- **Lagebild Traceroute-Kette:** Antwort-Paket als Hin `to+route+from` (wie DM), nicht `from→route→to`; identischer Rückweg eine Kante je Paar; abweichender Rückweg nur Extra-Kanten
- **Lagebild Vektor-Proxy:** native Kacheln max. z11 (kein öffentlicher z14-Abzug); 429-Backoff wie Raster; Gzip-Inflate mit Größenlimit; nur Basemap/OpenMapTiles auf Style-Host; Style-Cache bei Offline
- **Lagebild Vektorkarte leer/grün:** MapLibre-Worker braucht absolute Kachel-URLs (`transformRequest`); Phosphor behält Helligkeitskontrast; nach wiederholten echten Tile-Fehlern (HTTP/Netz, kein Abort) Fallback auf Raster/Radar
- **Lagebild Traceroute RF/MQTT:** Hop-Segmente per SNR-Heuristik (0≈MQTT magenta, −128 unknown, sonst Funk grün); sticky `via_mqtt` filtert Trace-Obs nicht mehr. Hide (MQTT-Last-Hop / MQTT-Bot-Rand / nur-MQTT-SNR) nur bei Checkbox aus (`include_mqtt=0`); Checkbox an zeigt auch MQTT-Anfang/-Ende. Schema `last_hop_mqtt`
- **Lagebild Traceroute ohne Antwort:** Bot-Requests (auch mit gefüllter `route`) erzeugen keine Linie; Darstellung erst nach Antwort
- **Lagebild Karte bleibt beim Radius:** eine Leaflet-Instanz; Radius nur `setView` (Maßstab 0,46); `radius_km` nicht in der Kachel-URL; `map.remove` nicht bei Poll/`tile_ready=false`; Theme wechselt die Schicht erst nach Laden der neuen Kacheln
- **Lagebild Seitenhintergrund**: Partikel-Hintergrund wie Statistik/Befehle (`particles=True` / `bg-canvas`)
- **Lagebild Kartenmaßstab**: Leaflet-Zoom = Radar km/px am Ring (0,46·Canvas); View-Zoom 7–14 mit Unter-Skalierung nativer Kacheln 8–11; Region-Pad; `lagebild-geo.js` + Geometrie-Tests
- **Lagebild ohne Paket-Koordinaten**: Beobachtungen nutzen bei der Abfrage die letzte bekannte Node-Position aus `mesh_store.nodes`; „ohne Standort“ nur wenn auch dort unbekannt
- **Lagebild Tile-Proxy**: gedrosseltes Warning-Log bei Upstream-Fehlern (HTTP-Status, ohne UA/URL/Host/Secrets)

### Added

- **sqlite3 als Systemabhängigkeit**: apt-Paket `sqlite3` in den Installer-Basispaketen, in `install.sh` und bei Fehlen idempotent in `update.sh` (`sudo -n`, `DEBIAN_FRONTEND=noninteractive`, Lock-/Netz-Timeouts; Fehler non-fatal); auch im Docker-Image. Für Mesh-Store-Backups/Diagnose (`sqlite3 data/mesh_store.db ".backup …"`)
- **Lagebild Tile-Cache (PR-4)**: Same-Origin-Proxy `/api/public/lagebild/tiles/{z}/{x}/{y}.png` mit lokalem LRU-Cache (`data/maptiles/`, `tileCacheMb`), Zoom 8–11 um Bot-Radius; getrennte Upstream-URLs für hell/dunkel (`tileUrlLight`/`tileUrlDark`, leer = nur Radar); User-Agent `tileUserAgent` (Default `hessenbot`; wirksamer Wert nur in config.ini/ACP); Theme-Wechsel schaltet die Kartenschicht; Streaming mit Body-Cap, keine Redirects, Singleflight, 429-Backoff; Offline-Cache-Hit; Miss → Radar/Gitter. Leaflet-Basisschicht, Karte-% dimmt Tiles. Config/ACP + Rechte in `set-permissions.sh`
- **Lagebild Dual-Pfad (Schema v3)**: `nodes.last_heard_rf` / `last_heard_mqtt` speichern Funk- und MQTT-Last-Hop getrennt (sticky `via_mqtt` bleibt); Lagebild-Farbe grün wenn RF im Zeitfenster, sonst lila; MQTT-Checkbox aus lässt Dual-Nodes als Funk sichtbar; Beobachtungs-Linien behalten eigenes `via_mqtt`. Migration: RF-Backfill nur aus Obs mit `via_mqtt=0` (kein `last_heard`-Fallback → kein falsches Grün); Aggregat/`GROUP BY` + Batches, Dauer-Log; Readonly überspringt Migrate wenn Writer läuft
- **Lagebild Ingest**: Beobachtungs-Koordinaten aus POSITION-Cache, `mesh_store.nodes` und lokaler Radio-NodeDB (kein Mesh-Map); Node-`via_mqtt` nach Last-Hop mit sticky HF; NodeDB/SQLite TTL-Cache im RX-Pfad; Unicast-Ziele mit bekannter Position bekommen `to_lat`/`to_lon`; Tile-UA sanitized, `tile_ready` nur bei http(s)
- **Lagebild (Radar)**: öffentliches Portal `/lagebild` mit Kreis-Radar, Live/Historie, Radius 30–100 km, Karten-/Detailregler, MQTT-Checkbox; Router immer bei Gehörtwerden (Raute), Shortname-Labels, Legende; Live-Anzeige erst nach Sweep-Überfahrt, danach Verblassen bis Fensterende. JSON-API aus Mesh-Store (BBox/Limit, Center-Cache; Koordinaten auf 5 Dezimalen gerundet, Filter intern ungerundet). Default `access=public`; optional `users` + Permission. Config `[lagebild]`; Mesh-Store Schema v2 (`via_mqtt,ts`-Index, Node-Stale-Retention/`nodeRetainDays`, Traceroute `obs_id` nach Observation-Enqueue)
- **Mesh-Store RX-Ingest**: bei `[meshStore] enabled=True` speichert der Bot Beobachtungen (TEXT/NODEINFO/POSITION/TRACEROUTE), lokal gehörte Positionen, Traceroute-Pfade und Telemetrie-Samples über die Writer-Queue (`via_mqtt` getrennt; NODEINFO `role`/`hwModel` auch als Enum-Namen). Retention/`maxMb` periodisch (`retentionIntervalSeconds`, Default 3600; pending-Flag, kein Queue-Starve). Shutdown flush via `stop()`. Default bleibt `enabled=False`
- **Mesh-Store (DB-Fundament)**: optionale SQLite-Datenbank `data/mesh_store.db` (WAL, Writer-Queue, Schema-Migrationen, Retention/`maxMb` mit Space-Reclaim) für spätere Lagebild-/Telemetrie-Features. Default `enabled=False` (keine Verhaltensänderung). Config `[meshStore]` in `config.template`; Rechte 600 wie `users.db`. Writer fail-soft bei DB-Fehlern; `start()` bricht bei Schema/IO-Problemen den Bot nicht ab
- **Config-Backup-Rotation**: `update.sh` / Installer / `configMerge` behalten pro Backup-Art nur die letzten zwei (`config.ini.bak.<ts>`, `config.ini.hessenbot-<ts>`, Legacy `config.bak*`), setzen Rechte 600 (Besitzer wie `config.ini`); ältere werden idempotent entfernt. `config_new.ini` / `ini_merge_log.txt` sind Arbeitsdateien (härten, nicht löschen). Nie `config.ini` / `users.db` / `data/`. Fehler brechen das Update nicht ab
- **Bootstrap-Passwort-Hash bei update.sh**: Klartext in `[webAdmin] password` wird idempotent zu einem Werkzeug-Hash (scrypt) migriert — atomisch, mode 600, Verifikation vor Löschen des Klartext-Backups; `config_new.ini`/alte `config.ini.bak*` werden mitgesäubert. Env `HESSENBOT_WEB_PASSWORD` bleibt unangetastet. Fehler brechen das Update nicht ab
- **ACP CSRF flächendeckend**: alle authentifizierten zustandsändernden POSTs (inkl. Link-Control, Mesh-Send, Nodes-Remove, Limits-Reset, Formulare) brauchen Session-Token; Meta/`csrf.js` füllt Formulare und `fetch`; klare Fehlermeldung „Seite neu laden“. Node-Settings nutzt dasselbe Token (Legacy-Key wird weiter akzeptiert).
- **Secrets-Rechte + Bootstrap-Passwort**: `etc/set-permissions.sh` setzt `config.ini` und ACP-`users.db` auf `600` (Service-User, idempotent, ohne Dateien neu anzulegen); Bootstrap-Login vergleicht timing-sicher bzw. akzeptiert optional Werkzeug-Hashes — bestehende Klartext-Passwörter bleiben gültig
- **Web-Admin Härtung**: echte Client-IP hinter Cloudflare (`CF-Connecting-IP` nur bei Loopback-Peer/cloudflared) für Login-Rate-Limit; fehlgeschlagene Logins in `logs/web_auth.log` (fail2ban); Jail/Action-Vorlage `script/install/fail2ban-webadmin.sh` (Installer/`update.sh`, Ban → `logs/web_auth_deny.list`, ignoreip LAN/Tailscale/Loopback); Session-Cookie `Secure` automatisch bei HTTPS; Security-Header (CSP, X-Frame-Options, nosniff, Referrer-Policy, HSTS nur bei HTTPS). Config: `trustCloudflareHeaders`, `securityHeaders`, `authFailLog` (Defaults True)
- **`/befehle`: „Wo antwortet der Bot?“**: Übersicht ganz oben pro Kanal (Name vom Funkgerät) — Befehle mit `!` → Antwort per DM oder im Kanal, „test“ → Langantwort oder nur Emoji-Reaktion, sonst „nicht überwacht“. Abgeleitet aus `respond_by_dm_only`, `defaultChannel`, `ignoreDefaultChannel`, `ignoreChannels` und `[channelTest]`

### Fixed

- **Admin Packetrate LocalStats**: Aktive LocalStats-Abfrage an die eigene Node alle `localStatsPollSec` (Default 60, `config.template` / Settings); Ziel=self über TCP/Serial/BLE → kein LoRa. Identische Cache-Polls zählen nicht als Sample. Fehlende Antwort: gedrosseltes Log, letzter Stand bleibt. MQTT-Kachel zeigt nur noch In (kein Out). Debug-Log `link_status: LocalStats …`; `nodesByNum.localStats`.
- **Admin Packetrate Regression**: LoRa In/Out aus LocalStats-`numPacketsRx`/`numPacketsTx`-Deltas (gesamter RF-Verkehr; Placeholder-0 ohne Uptime ignorieren; Reset bei Zähler-/Uptime-Rückgang; kein Airtime-Cap mehr, der nach Watchdog-Polls echte Deltas verworfen hat). MQTT-In: jede last-hop MQTT/UDP-Zustellung vor Dedup ohne Portnum-Filter; MQTT-Out: Bot-Sends bei aktivem Node-MQTT. `Pakete/h` = Fenster-Summe ohne Kurzzeit-Hochrechnung; LoRa zeigt „—“ bis zwei LocalStats-Samples
- **update.sh nutzt venv-Python**: Config-Merge, Backup-Prune und Bootstrap-Passwort-Migration laufen über `./venv/bin/python` (Fallback: System-`python3`); ohne werkzeug kein Traceback mehr, sondern klare Meldung. Leeres `[webAdmin] password` → `skipped` auch mit System-Python
- **systemd „degraded“ durch `mesh_bot_reporting.service`**: Nach dem Entfernen der Report-Generatoren lief der alte Timer weiter und scheiterte am fehlenden `etc/report_generator5.py`. `update.sh`, `install.sh` und der Wizard entfernen die Legacy-Units jetzt auch ohne Unit-Datei (inkl. `timers.target.wants`-Link) und führen `systemctl reset-failed` aus

## [2.0.0] — 2026-12-11

### Breaking

- **Echte Funk-Hardware statt virtuellem Node**: Primärer Betrieb ist Raspberry Pi 4 + RAK6421/RAK13302 mit `meshtasticd` (nativer Installer). Der frühere Fokus auf virtuelle/Multi-Interface-Setups gilt nicht mehr als Zielplattform.
- **Ein Funk-Interface**: Admin Mesh-DM/Kanal ohne Interface-/Radio-Auswahl — Versand über das einzige verbundene Interface; NodeDB-Schnittstellen-Umschalter ausgeblendet.
- **Legacy-Reports und Orphan-Tools entfernt**: HTML-Report-Generatoren (`launch.sh html|html5`, `mesh_bot_reporting.*`) sowie ungenutzte Simulator-/UDP-/Inject-Hilfen — Statistik nur noch über das Flask-Portal.
- **`bootstrap.sh`**: klont/aktualisiert `/opt/Hessenbot` und startet den Wizard (altes Verhalten nur noch mit `bootstrap.sh --legacy`).

### Changed

- **Dokumentation**: README neu strukturiert (Kap. Überblick / Betrieb / Architektur), Fokus Meshtastic + Meshhessen / Hessen; Screenshots unter `docs/images/`; Detailseiten `docs/betrieb.md` / `docs/architektur.md`; HTML-Vorschau `docs/site/`
- **Danksagung** in der README: Erwähnung von SpudGunMan/meshing-around (Ursprung) und SMLunchen (Reviews, PRs, Support)

### Removed

- **Legacy HTML-Reports**: `etc/report_generator.py` / `report_generator5.py`, `launch.sh html|html5`, systemd `mesh_bot_reporting.*` — Statistik läuft über das Flask-Portal; `update.sh`/`install.sh` entfernen alte Reporting-Units
- **Orphan etc/**: `yolo_vision.py`, `fakeNode.py`, `send-environment-metrics.py`, `3dttt.jpg`, `pong-bot.jpg`; versehentlich getracktes Root-`alert.txt`; tote README-Abschnitte zu bereits fehlenden EAS/ICAD-Skripten
- **Weitere ungenutzte Tools**: `etc/simulator.py`, `etc/db_admin.py`, `modules/udp.py`, `script/injectDM.py`, `script/build_lora_logo.py`, `RELEASE_NOTES_v1.0.0.md`

### Changed

- **`!sysinfo`**: ohne Packet-Counter; Host-Temperatur nur °C; statt Public IP die Portal-URL aus `[webAdmin] publicUrl` (z. B. `https://bot.chrishaef.de`); Local IP weiter nur Admin-DM

### Fixed

- **`!warning`**: kompaktere Mesh-Antworten — kein „Standort bekannt“, keine Handlungs-/Hinweis-Wände; Details als kurze Klausel; weniger Chunks; korrekte Reihenfolge; MoWaS/Katwarn (z. B. Abkochen, Stromausfall, Kampfmittel) mit Kurz-Titel, Ort und Handlungs-Kern
- **Admin Software Update**: Button bleibt sichtbar mit Helper + Recht (Ahead nur Hinweis); Remote-Tip ohne lokale Objekte zählt als ahead (`ls-remote` ohne Fetch) — kein dauerhaftes Verstecken mehr
- **`!warning` / `!dealert`**: Wenn das NINA-Kreis-Dashboard leer ist, obwohl DWD-Wetterwarnungen aktiv sind, ergänzt der Bot DWD-Warnzellen aus dem dokumentierten WarnWetter-Feed ([dwd.api.bund.dev](https://dwd.api.bund.dev/) CDN `warnings.json`, Fallback JSONP) für denselben Kreis — NINA/Katwarn/MoWaS bleiben Primärquelle
- **`!dealert`**: gilt fest für **ganz Hessen** (alle Kreise ARS `06…`), nicht mehr `myRegionalKeysDE` / Bot-Position; gleiche Titel werden zu Gebiets-Counts zusammengefasst; Portal `/befehle` + FAQ + README/Admin-Labels angepasst
- **Admin Software Update**: Ahead-Erkennung robust gegen SSH-ohne-Key (`ls-remote` + HTTPS-Fallback auf github.com); Negativ-Cache nur ~45 s; Übersicht prüft bei jedem Laden neu — Button erscheint wieder, wenn `origin/main` neue Merges hat
- **Admin BBS Beitragsansicht**: „Zurück“-Link zeigte unausgewertetes `{ url_for('bbs_index') }` statt `/bbs` (f-String mit zu wenigen geschweiften Klammern); CI prüft gerendertes HTML und Quell-Muster
- **Web/Admin-Absender**: Anzeige und Labels für Aussendungen/Beiträge nur noch **Hessenbot** (nicht mehr „Hessenbot (Meshhessen Web-Admin)“ / „Web-Admin“); alte Labels bleiben erkannt; Cache-Bust `mesh-chat.js?v=23`

### Added

- **ACP Host-/Link-Rechte**: Bereiche **Software Update**, **Neustarten**, **Herunterfahren**, **LoRa TX / MQTT** in Rechte-pro-Bereich (Default nur Administrator; bestehende Nicht-Admins ohne, Admins behalten); Host-Buttons und Schalter nur mit Recht (Schalter sonst disabled); APIs inkl. Update-Status/Log und `link-control` serverseitig geprüft; CI inkl. `test_admin_web_auth`
- **Admin Übersicht System**: Button **Software Update** (neben Herunterfahren/Neustarten) startet `update.sh` über Root-Helper `script/install/hostupdate.sh` (Installer/`update.sh` legen/refreshen ihn); nur sichtbar wenn `origin/main` ahead (oder Update läuft); Admin-Passwort, CSRF, Rate-Limit, flock; Live-Log mit Reconnect-Polling; ohne systemd kein Button; Layout: Schalter links, kompakte Outline-sm-Buttons rechts (Cache-Bust `style.css?v=32`, `host-shutdown.js?v=4`, `host-update.js?v=4`)
- **Config-Merge**: `script/configMerge.py` / `update.sh` schreiben fehlende Keys/Sektionen aus `config.template` **additiv** in `config.ini` (Defaults + Kommentare); bestehende Werte (auch leer), Kommentare, Formatierung und eigene Keys/Sektionen unverändert — Abgleich case-insensitive ohne Umschreiben; Backup `config.ini.bak` / `config.ini.bak.<UTC>`; atomar; bei Fehler `config.ini` unangetastet; `config_new.ini` weiter als Referenz; CLI `--no-merge` bleibt; CI-Regression in `modules/test_config_merge.py`
- **BBS Group-DM (Backend)**: Fan-out an bis zu N Empfänger (Default 20) mit Pause zwischen Sends (Default 5 s, Config `bbsGroupDmMaxRecipients` / `bbsGroupDmSendGapSeconds`); immer BBS-Zustellung; optional Lesebestätigung/Alarmglocke/Öffentlich; speicherbare Gruppen-Presets; Persistenz `data/bbs_group_dm.pkl` / `data/bbs_group_presets.pkl`
- **BBS Group-DM Mesh-ACK**: `mesh_request_id`/`mesh_acked` wie 1:1 verdrahtet (Routing-Callback → Verlauf „Node empfangen“)
- **Admin-Tab Group-DM**: Mehrfachauswahl mit Suche/Chips, Presets wählen/anlegen/umbenennen/löschen/Nodes aktualisieren, Compose (ACK/Öffentlich/Alarmglocke), Verlauf mit Abbrechen/Löschen
- **Admin BBS Group-DM**: Kategorie mit Übersicht, Details je Group (Node/Status/Statuswechsel), Empfänger-Verlauf, Abbrechen/Löschen
- **Öffentliches Portal Group-DM**: öffentliche Group-DMs mit Empfängerliste (Kurzname + Status je Node); Cache-Bust `style.css?v=24`; README/FAQ erwähnt Group-DM

### Changed

- **BBS-DM Retention**: zugestellte/bestätigte 1:1-DMs bleiben 24 h in `bbsdm.pkl` (Admin immer, öffentlich nur mit Öffentlich-Flag) statt nach Delivery/ACK zu verschwinden; Status „bestätigt“ inkl. Zeitstempel; öffentliches Portal liest dieselbe Queue wie Admin (kein Delivery-Log-Ghost); Auto-Purge nach 24 h bzw. Admin-Löschen; Group-DM analog (`user_acked_at`, 24 h-Purge für done/cancelled)
- **Admin CP Software Update**: Button **Software Update** nur bei Helper + neuerem `origin/main` (oder laufendem Update); Badge „Update“ entfernt; Verfügbarkeits-Cache nach Abschluss invalidiert. Toolbar linksbündig (Schalter, dann Software Update → Neustarten → Herunterfahren); Passwort-/Log-Panel eigene Zeile darunter ohne Umspringen; auf schmalen Viewports Schalter oben, Buttons darunter. Status-/Log-Polling überlebt `mesh_bot`-Neustart still (Backoff, non-JSON/502); Fehler erst nach Timeout. Link-Status: „Statusabfrage fehlgeschlagen“ erst nach ~90 s Lücke. Cache-Bust `style.css?v=34`, `host-update.js?v=5`, `host-shutdown.js?v=5`, `link-status.js?v=7`
- **Node Settings**: Menü auf Bot-relevante Bereiche reduziert (ohne Schnittstelle-Auswahl, Netzwerk, Seriell, Store & Forward, Canned Messages, Audio, Remote Hardware, Umgebungslicht, Detection Sensor, Paxcounter); Reihenfolge Radio: Übersicht → Benutzer → Kanäle → Gerät → LoRa → Position → Energie → Sicherheit → Display → Bluetooth; Module: MQTT → Ext. Benachrichtigung → Telemetrie → Neighbor Info → Range Test → Statusnachricht → Traffic Management → TAK; ungenutzte Schreibwege/FIELD_META entfernt; Cache-Bust `style.css?v=33`
- **Admin Übersicht Host**: Uptime kompakt (`6d 4h 30m`); **Netz**-Kachel (Monat/Gesamt mit kompakten ↑/↓-Raten, Persistenz über Reboots, Gesamt-Reset nur Admin+CSRF); Online-Check via `[webAdmin] hostNetCheckTarget` (Default `1.1.1.1:443`); Pi-Throttle-Badges in CPU-Auslastung; Host-Kacheln gleiche Höhe; Netz-Schrift kleiner ohne Wert-Umbruch; Cache-Bust `style.css?v=32`, `host-metrics.js?v=5`, `host-shutdown.js?v=4`, `host-update.js?v=2`
- **Admin Übersicht System**: Buttons **Herunterfahren** / **Neustarten** (Passwort, CSRF, Rate-Limit, Host-Power-Helper `poweroff`/`reboot`)
- **Admin Übersicht System**: LoRa-TX-/MQTT-Schalter nach vollständigem DOM-Parse gebunden (vorher kein API-Aufruf, Zustand ging beim Reload verloren); Schreibpfad über Node-Settings-`write_section` inkl. Session-Key; Shutdown als großer roter Button **System Herunterfahren** in derselben Aktionszeile; Host-Kacheln Uptime/RAM/Disk kleinere Schrift + RAM/Disk-Balken mit Prozent; Cache-Bust `style.css?v=25`, `link-status.js?v=6`, `host-metrics.js?v=2`, `host-shutdown.js?v=2`
- **Admin Group-DM Härtung**: CSRF auf mutierenden APIs; Rate-Limit Preset/Cancel/Delete; `api_mesh_nodes` auch mit Group-DM-Recht; Text `maxlength` 480; Preset-Buttons lesbar; JSON-Config gegen `</script>` abgesichert
- **BBS Group-DM Härtung**: Textlimit wie 1:1 (480); msg_id eindeutig im Batch; Radio-TX außerhalb RLock; Non-ACK nur bei Heard-Trigger; kein Doppel-TX mit 1:1 im selben Packet; atomares pkl + `.bak` bei Corrupt; Gap-Clock persistent; ACK-Fallback auch bei „Mehrere wartende…“; kein Mesh-DM-Feed-Eintrag; CI führt `test_bbs_group_dm` aus
- **Admin Mesh-DM BBS**: Checkbox „Öffentlich“ (Standard an); aus → nur Admin-CP, nicht öffentliches Portal
- **Admin Mesh-DM / Kanal**: Alarmglocken-Schalter (ASCII BEL `\x07`) neben Senden — aktiv rot mit Glocken-Icon; Wire-Text/Verlauf inkl. BEL
- **Admin Mesh-DM / Kanal Compose**: Eingabefeld breit/mehrzeilig, Senden als kompakter Icon-Button (auch mobil); gleiche Korrektur im Kanal-Tab
- **Admin Mesh-DM Verlauf**: zeigt den vollen Wire-Text (`Mail: … From: …` inkl. ACK-Hinweis); BBS-Status als schlanke Systemzeile statt Nachrichtenkachel; bei ACK-Pflicht „Zugestellt - noch nicht bestätigt“ (gelb), „Bestätigt“ grün
- **Admin BBS**: BBS-DM-Warteschlange inkl. Löschen direkt auf der BBS-Seite
- **Öffentliches Portal BBS-DM**: zugestellte DMs bleiben ~24 h sichtbar; Static-Assets mit Cache-Bust (`style.css?v=22`, `mesh-chat.js?v=22`)
- **Admin Mesh-DM / Kanal**: Interface-/Radio-Auswahl entfernt — Versand nutzt das einzige verbundene Interface; BBS-DM-Checkbox-Texte „(Zustellung sobald Node erreichbar)“ und Lesebestätigung „(erfordert ACK Antwort durch Empfänger)“
- **Admin Mesh-DM BBS-Status**: Verlauf zeigt die Nachricht einmal (kein doppeltes Mail-Log); Stufen hervorgehoben: ohne ACK „Eingereicht“/„Zugestellt“, mit ACK zusätzlich „Bestätigt“; Zwischenstatus (Warten/Zustellversuch) bleiben. Mail-From nutzt Bot-Kurzname + Node-ID statt `!00000000`
- **Öffentliches/Admin-BBS**: Zeitstempel wieder sichtbar (`load_bbsdb` behält `when`; Anzeige `DD.MM.YYYY HH:MM`, Europe/Berlin)
- **Web-Portal Logo**: Trademark-LoRa-Wortmarke durch eigene Funk-Wortmarke ersetzt (`LoR` + Gittermast als A, Wellen links/rechts, Blau→Grün); Hell-/Dunkel-Variante, Favicon (Mast+Wellen), Glow angepasst
- **Web-Portal / Admin Übersicht**: LoRa-/MQTT-Kacheln mit In/Out-Sparklines (`In ≈ N · Out ≈ M Pakete/h`); LoRa-Out aus `LocalStats.numPacketsTx`-Deltas (RF inkl. Telemetrie/Relays), MQTT-Out aus Bot-Sends bei aktivem Node-MQTT
- **Admin Übersicht**: Schalter **LoRa TX** / **MQTT** aus „Verbindung“ (über den Kacheln) nach **System** (über Pi-Herunterfahren) verschoben — Kacheln und Trennlinie wieder ohne Überlappung
- **Web-Portal Aktivität**: leere `data/local_util.json` (z. B. früher durch `set-permissions.sh touch`) gilt nicht mehr als korrupt — Kanalauslastung/Sendezeit laden/schreiben wieder; set-permissions erzeugt JSON als `{}` statt leerer Datei und fasst pkl/db nicht an
- **Admin Übersicht**: LoRa-/MQTT-Kacheln wie öffentlich (Packetrate-Sparkline); kompakte Schalter **LoRa TX** / **MQTT** darüber (grün an / rot aus); schreibt `lora.tx_enabled` bzw. `mqtt.enabled` auf die Node (Node-Settings-Schreibrecht)
- **Admin Übersicht**: Raspberry Pi herunterfahren (nur Administrator, Passwort erneut); Root-Helper `script/install/hostpower.sh` (Installer/update.sh)
- **GitHub Actions Greetings**: `first-interaction@v3` Inputs auf snake_case (`repo_token` …); Workflow überspringt PRs/Issues des Repo-Owners (stoppt `startup_failure`-Mails)
- **Web-Portal Aktivität**: Kanalauslastung/Sendezeit-Minutenwerte in `data/local_util.json` (24 h) persistiert — überleben Restart/Update
- **Web-Portal Statistik**: LoRa-/MQTT-Status auf schmalen Displays kleiner und umbrechbar; MQTT aus nur noch „Deaktiviert“; Mesh-Knoten ohne „n Radio(s)“
- **Web-Portal Aktivität**: Kanalauslastung als 5‑Minuten-Mittel (weniger Zacken); Sendezeit-Linie vor der Kanalauslastung gezeichnet
- **Web-Portal Statistik**: Top-Befehle- und DM-Zustellung gleiche kompakte Höhe (feste Chart-Höhe; DM Metriken und Donut nebeneinander)
- **Messages / Letzte Nachrichten / Mesh-Chat**: Weg-Kennzeichnung als LoRa-/MQTT-Logos (wie KPI-Kacheln); Funk mit MQTT auf dem Pfad zeigt beide Logos
- **`messages.log`**: bei `LogMessagesToFile=True` alle eingehenden Fremdtexte (DM inkl. Befehle und Kanal), nicht nur „Ignoring Message“
- **`!test` / Weg-Badge**: Funk-Empfang mit MQTT auf dem Pfad als `📡 Funk & ☁️ MQTT`; Log `Via:Funk+MQTT`
- **update.sh / set-permissions**: nach Update-Marker `logs/` auf Service-User chownen; Non-Interactive ohne User-Prompt
- **Log-Auswertung**: immer **heute** (`meshbot.log` / `messages.log`) **plus Vortag** (`*.YYYY-MM-DD`) für ~24 h; fairer Line-Budget-Merge, damit keine Seite die andere verdrängt
- **Web-Portal Statistik**: KPIs, Top-Befehle und Aktivität immer über die **letzten 24 h** (durchgehendes Stundenfenster), auch wenn Logs um Mitternacht rotieren; ältere Zeilen fließen nicht in die Zähler
- **update.sh**: Logs bleiben liegen (kein Beiseite-Schieben); einmalig Restore aus `.local_backup`; nach Pull Marker-Zeile in `meshbot.log` mit Branch/Commit
- **Web-Portal Statistik**: findet Rotationen auch in `logs/.local_backup` (Fallback); nach Mitternacht aktuelle Datei **plus** neueste Rotation
- **Web-Admin Einstellungen**: `sysloglevel` als Dropdown (DEBUG … CRITICAL) statt Freitext
- **Web-Portal Statistik**: Aktivität-Chart zählt **Empfangen/Gesendet** (Kanal + DM aus `messages.log` / Send-Events), nicht mehr alle Log-Zeilen; zusätzlich **Kanalauslastung %** und **Sendezeit %** des lokalen Bots (Minutensampling aus `deviceMetrics`, keine Mesh-Aussendung; rechte %-Achse skaliert dynamisch)
- **Web-Portal Statistik**: Leaderboard (24h) als strukturierte Zeilen (Kategorie · Node · Wert) statt flacher Textliste
- **Web-Portal Statistik**: Messages-Karte mit Kanal-Dropdown; LoRa-/MQTT-Kachel ohne „(Hochrechnung)“ bei Pakete/h
- **Web-Portal**: einheitlich breitere Inhaltsfläche (Statistik/NodeDB, Befehle, FAQ, Blitzwatch, Legal); NodeDB-Spalten Kurzname/Name/Standort enger; „Zuletzt gehört“ als `HH:MM TT.MM`.
- **Web-Portal / Admin Tabellen**: modernes Tabellen-Look (weiche Ränder, grüne Header, Code-Chips); öffentliche NodeDB ohne ID/Standort-Umbruch, mobil als Karten; Befehle-/Blitzwatch-Listen und Admin-CP `nodes-table` angepasst.
- **Web-Portal Statistik**: Top-Befehle- und DM-Zustellung-Diagramme optisch modernisiert (abgerundete Verlaufs-Balken, dezentes Raster, Tooltips); Kartenhöhen unverändert.
- **Web-Portal Statistik**: Top-Befehle-Diagramm beginnt direkt unter dem Titel (kein Leerraum durch `margin-top: auto`).
- **Web-Portal Statistik**: redundanten Infotext unter der Aktivitätskarte („Log-Zeilen pro Stunde …“) entfernt; Diagramm und Legende unverändert
- **Dependabot**: Labels entfernt (Repo hat kein `dependencies`-Label); Groups für Actions-/pip-Minor/Patch; Docker-Python Major/Minor ignoriert (meshtastic `<3.15`, Image `3.14-slim`); Schedule Montag Europe/Berlin, Commit-Prefix `deps`
- **Node Settings – Geräte-Rolle**: Auswahl auf `CLIENT_BASE`, `CLIENT`, `CLIENT_MUTE`, `ROUTER_LATE`, `ROUTER` (Meshtastic-Enum-Namen); serverseitig validiert; Warnung/Checkbox und Hilfetext unter dem Dropdown entfernt.

### Added

- **ACP-Rechte pro Benutzer**: Im Tab **Benutzer** können Administratoren die Bereichsrechte einzelner ACP-User per Checkbox (Zugang / nur lesen) anpassen. Rolle bleibt Vorgabe; Overrides liegen als JSON in `web_admin_users.db` (`permissions_json`, Migration per `ALTER TABLE`). Administrator-Rolle und Config-Bootstrap immer voller Zugriff; Tab Benutzer nicht delegierbar. Aktion „Auf Rollen-Standard zurücksetzen“. Serverseitige Guards (GET/POST, RO→403) und Tab-Filter nutzen die effektiven Rechte.
- **MQTT/Funk-Kennzeichnung an Nachrichten**: Empfangene Kanal- und DM-Nachrichten zeigen im Admin (Mesh-DM, Kanal) und im öffentlichen Statistik-Portal ein Badge „MQTT“ bzw. „Funk“ (wie NodeDB-Spalte Weg). Der Empfangsweg wird in `meshbot.log` / `messages.log` als `Via:MQTT`/`Via:Funk` mitgeschrieben; ältere Einträge ohne Token bleiben ohne Badge.
- **NodeDB-Spalten sortierbar**: Im Admin-CP (NodeDB) und in der öffentlichen Statistik-Ansicht NodeDB lassen sich Tabellen per Klick auf den Spaltenkopf auf-/absteigend sortieren (Zahlen/Zeitstempel/Hops/SNR numerisch, Text case-insensitive; leere/unbekannte Werte zuletzt). Ohne aktive Spaltensortierung bleiben Favoriten im ACP oben; mit aktiver Sortierung gilt nur die gewählte Spalte. Die Sortierung bleibt bei Live-Aktualisierung der öffentlichen Ansicht (15 s) erhalten
- **Mesh-DM → BBS-DM**: Im Admin-Tab Mesh-DM können Manager/Administrator beim Senden „als BBS-DM (Zustellung sobald Node erreichbar)“ wählen (optional Lesebestätigung, wenn `bbsDmUserAckEnabled`); nutzt dieselbe Warteschlange wie `/bbs/dm` (`bbs_post_dm`). Rolle Benutzer sieht die Option nicht und erhält bei API-Versuch 403.
- **ACP-Benutzermanagement mit Rollen**: Zusätzliche Web-Admin-Logins in SQLite (`[webAdmin] users_db`, Default `data/web_admin_users.db`) mit Rollen Administrator / Manager / Benutzer; Tab **Benutzer** (CRUD, nur Administrator). Bootstrap-Admin aus Config/Env (`username`/`password` bzw. `HESSENBOT_WEB_PASSWORD`) bleibt unverändert. Tabs und Schreibaktionen serverseitig nach Rollenmatrix (z. B. Manager: Banliste/Limits/NodeDB nur lesen; User: Mesh-DM/Kanal/NodeDB-Lesen). Mesh-`bbs_admin_list` und öffentliche Portal-/Service-API-Auth unverändert.

### Fixed

- **NodeDB / !test-Namen**: Live-Stub ohne Short/LongName fällt auf `data/nodedb.json` zurück (statt `!hex`); Persistenz atomar speichern; kaputte Datei nicht mit `{}` überschreiben; Portal zeigt auch nur-persistente Nodes (nach Eviction aus der Radio-NodeDB)
- **Installer / meshtasticd**: `config.d/hessenbot.yaml` schreibt den kompletten `General`-Block inkl. `MaxNodes`/`MaxMessageQueue` (meshtasticd ersetzt `General` aus `config.d` und verwirft sonst die Werte aus `config.yaml`, Default 200)
- **update.sh**: als root kein bare `-E` mehr an `set-permissions.sh` (vorher `-E: command not found`)
- **Mesh-Leaderboard**: leere/abgeschnittene `data/leaderboard.pkl` (z. B. Absturz mitten im Schreiben → `Ran out of input`) wird still neu gestartet; Speichern atomar (tmp + replace)
- **MQTT deaktiviert / HF-Only**: Bei `module_config.mqtt.enabled=False` zeigen Dashboard und Admin-CP sofort „Deaktiviert · Am Node nicht aktiviert“ (nicht erst nach Ablauf des MQTT-Flow-Fensters) und die LoRa-Kachel „Verbunden HF-Only“; keine Stale-/Fehlerwarnung
- **Update/Restart-Log ohne Schein-WARNINGs**: Beim Start ist „File Monitor Enabled“ jetzt INFO (Status, kein Fehler). Beim geordneten Beenden (SIGINT von `update.sh` / systemd `KillSignal`) setzt der Bot vor dem Interface-`close()` ein Shutdown-Flag — dadurch löst `meshtastic.connection.lost` keinen Reconnect und keine WARNING mehr aus („connection lost“ / „queued for reconnect“). Unerwartete Verbindungsabbrüche im laufenden Betrieb bleiben WARNING inkl. Reconnect. Ursache war nicht ein meshtasticd-Restart durch `update.sh` (der nur `mesh_bot` stoppt/startet), sondern das Schließen der TCP-Schnittstelle im Exit-Handler.
- **Web-Portal öffentlich auch nach ACP-Login**: Eingeloggte Manager/Benutzer (ACP-Rollen) werden auf öffentlichen Seiten (`/`, `/befehle`, `/faq`, Impressum/Datenschutz, öffentliches Blitzwatch, `/api/public/…`) nicht mehr zum Admin-CP umgeleitet bzw. mit 403 blockiert. Die Rollenprüfung gilt nur noch für ACP-Endpunkte in `ENDPOINT_TAB`; der Admin-Link in der Portal-Navigation bleibt für eingeloggte Nutzer (`/choose`).
- **Pi-4-Installer RAK13302 Empfang/Sendeleistung**: die LoRa-Konfiguration (`lora-hat-rak-6421-pi-hat.yaml`) setzt jetzt `Enable_Pins: [12, 13]` und die offizielle PA-Kurve `TX_GAIN_LORA` (wie `lora-RAK6421-13302-slot1.yaml`). Ohne GPIO13 HIGH blieb das SKY66122-Frontend im Shutdown (kein LNA, kein PA): schwacher Empfang (SNR naher Stationen nur ~1–2 dB) und kaum Sendeleistung. `lora.tx_power` gilt damit an der Antennenbuchse; der Selbsttest prüft GPIO13 (`pinctrl get 13`) und meshtasticd ≥ 2.7.20 (ältere Versionen ignorieren `Enable_Pins`). Bestehende Installationen: Installer erneut ausführen oder die beiden Zeilen ergänzen und `meshtasticd` neu starten
- **Pi-4-Installer erneut ausführen**: `mesh_bot.service` wird während der Node-Konfiguration gestoppt (meshtasticd erlaubt nur eine TCP-API-Verbindung; der laufende Bot trennte `node_config.py` mitten im Schreiben, `BrokenPipeError` und `ABWEICHUNG lora.tx_power`); bei Abbruch wird der Bot wieder gestartet

- **Web-Portal Statistik**: Funk-Hardware-/MQTT-Kacheln sind gegen Fehler abgesichert (Link-Status wird nur aus der bereits geladenen Radio-Laufzeit gelesen, Kachel-Rendering mit Fallback „—“); ein Fehler dort kann das Portal nicht mehr beeinträchtigen

### Changed

- **Admin-CP Übersicht**: Hinweistext unter der DM-Zustell-Auswertung („Auswertung der letzten 24 Stunden … Voraussetzung: wantAckOnDm = True“) entfernt; Kacheln/Zahlen unverändert
- **Admin Mesh-DM**: die Zeilen „Aktualisiert HH:MM:SS“ und „Alert-Text (File-Monitor): bearbeiten“ unter dem Eingabefeld entfallen (Route `/alert-text` bleibt).
- **Web-Portal Statistik**: LoRa-Transceiver- und MQTT-Kachel zeigen die empfangenen Pakete pro Stunde (`≈ N Pakete/h`, Hochrechnung solange weniger als 1 h beobachtet, in den ersten 5 min „Verlauf wird aufgebaut …“) mit einer dezenten Sparkline der letzten Stunde (12 × 5-min-Buckets, serverseitig gerendertes SVG) als Kachel-Hintergrund; Kachelgröße unverändert. Die LoRa-Kachel zeigt keinen Verbindungstyp (Serial/TCP) mehr, die MQTT-Kachel nur noch Status und Pakete/h (kein „MQTT am Node aktiv“, keine Gesamtzahl „seit Start“ mehr). Getrennt/Unbekannt: keine Rate und keine Sparkline. Gezählt werden alle empfangenen Pakete vor der Duplikatfilterung (nur im Speicher, nach Neustart leer); `collect_link_status()` liefert dafür zusätzlich `rates`
- **Admin-CP Übersicht**: Abschnitt „Verbindung“ zeigt LoRa und MQTT nebeneinander (auf schmalen Displays untereinander) mit denselben Logos wie die Portal-Kacheln (Hell-/Dunkel-Variante mit Glow); Status-Logik unverändert.
- **Admin**: Hilfetexte auf Mesh-DM, Kanal und News entfernt; auf der NodeDB-Seite steht nur noch „★ = Favorit setzen“, der Schnittstellen-Umschalter ist dort ausgeblendet
- **Web-Portal Statistik**: KPI-Kacheln Nutzer, Mesh-Knoten, BBS DMs, Nachrichten, Befehle und BBS öffentlich tragen Icons (rechts oben, Hell-/Dunkel-Variante mit dezentem Glow wie bei LoRa/MQTT).
- **Befehlsübersicht (Web)**: Infotext unter „Knoten & Position“ wird korrekt als HTML dargestellt (keine sichtbaren `<code>`/`<em>`-Tags mehr), ist in kurze Absätze gegliedert und klarer formuliert; Abschnitts-Intros werden allgemein absatzweise gerendert
- **Web-Portal Statistik**: alles aktualisiert sich live ohne Seiten-Reload — KPI-Kacheln, Message of the Day, Charts (Aktivität, Top-Befehle, DM-Zustellung), Messages, Leaderboard, Letzte Befehle/Nachrichten sowie die BBS- und NodeDB-Ansicht (NodeDB-Suche bleibt erhalten). Abfrage alle 15 s nur für die sichtbare Ansicht und nur bei sichtbarem Tab über den öffentlichen JSON-Endpoint `/api/public/dashboard-live?view=stats|bbs|nodedb` (nur gerenderte Fragmente, keine Secrets, 30/min pro IP, 5 s Server-Cache); Button „Aktualisieren“ und „Stand“-Anzeige entfernt; „Funk-Hardware“ heißt jetzt **LoRa Transceiver** (Untertitel „TCP (meshtasticd)“ wird nicht mehr angezeigt); MQTT-Kachel zeigt „MQTT am Node aktiv“ und „x MQTT-Pakete seit Start“ in getrennten Zeilen
- **Web-Portal Statistik**: MeshHessen-Look (Anthrazit `#0f1419`/`#161d24`, Smaragd, Glas-Karten mit Blur, stärkere KPI-Zahlen, Monospace für Zeitstempel/Befehle) und zwei neue KPI-Kacheln **Funk-Hardware** und **MQTT-Status** (Live aus `link_status`, Platzhalter „—“ ohne Daten); Texte, Charts und Navigation unverändert
- **Channel-Test / `!test`**: neue Antwort in vier Zeilen (`🎙 QSL - Absender`, `📍 Ort · Maidenhead`, `📡 Funk`/`☁️ MQTT` · `direkt`/`N Hops`, `📶 SNR … · RSSI …`); Signalzeile entfällt, wenn keine Werte vorliegen (typisch MQTT). `!ping`/`!ack`/`!cq` unverändert. Reaction-Modus: eigenes Emoji für Funk (📡) und MQTT (☁️), je Kanal im Web-Admin wählbar (Whitelist erweitert; Config `modes`: `2=react:📡:mqtt=☁️[:hops]`, alte Einträge wie `react:👍` bleiben gültig, Funk behält 👍, MQTT/Gateway sendet dann ☁️; ein nacktes `react` ohne Emoji sendet jetzt 📡 statt 👍); lange Absendernamen werden gekürzt (Antwort bleibt ein Paket); Admin-Texte vereinfacht
- **Admin Übersicht**: aufgeräumt — Erklärtexte unter „Verbindung“, `!sysinfo`/sysEnv.sh- und thermal-zone/vcgencmd-Hinweise bei CPU-Last/-Temperatur sowie der Tab-Hinweis am Seitenende entfernt (Statusanzeigen und Messwerte bleiben); engere Abstände

### Added

- **RAK13302 „Full gain“ (bis ~33 dBm am Antennenanschluss), im Web-Admin schaltbar**: Admin → Node Settings → Übersicht → *Sendeleistung* hat ein Eingabefeld und den Schalter *Full gain*. Aus: offizielle `TX_GAIN_LORA`-Kurve, 0–27 dBm = Leistung am Anschluss. An: Kurve deaktiviert (`TX_GAIN_LORA: [0]`, die Firmware zieht nichts mehr ab), 1–22 dBm = Chip-Leistung, rechts neben dem Feld die geschätzte Anschlussleistung (Einstellung + ca. 11 dB PA-Gain, z. B. 20 → ≈ 31 dBm); `lora.tx_power` wird mit dem Feldwert gespeichert. Die Warnung („WARNUNG! Der Full Gain Modus lässt Sendeleistung bis ~33dBm zu! …“) erscheint nur, solange die Checkbox angehakt ist; Ausschalten braucht keine Bestätigung. Die bisherigen Bestätigungs-Checkboxen und der Status-/CLI-Block im Admin entfallen. Umschalten per Root-Helper (systemd-Path-Unit, Anfrage-Datei im Bot-Verzeichnis, Ergebnis in `/run/hessenbot-fullpower/result`; kein sudo nötig, funktioniert trotz `NoNewPrivileges`); der Installer richtet ihn ein (`fullpower.sh install-helper`), `update.sh` frischt ihn auf und migriert die frühere Volllast-Kurve; bestehende Installationen einmalig `sudo bash script/install/fullpower.sh install-helper`. CLI: `fullpower.sh on --accept-high-power | off | status` (Installer `--full-power`/`--full-gain` mit `--accept-high-power`; im Installer gilt mit Full gain 1–22 dBm, sonst 0–27). Kein Amateurfunk-Modus (würde die Kanalverschlüsselung abschalten), kein eigener meshtasticd-Build. Bleibt nach `meshtasticd`-Updates erhalten: Marker im Installer-State plus systemd-Drop-in `meshtasticd.service.d/hessenbot-fullpower.conf` schreibt die Kurve vor jedem Start neu.
- **Web-Portal Statistik**: LoRa-Transceiver- und MQTT-Kachel zeigen jeweils das Markenlogo (transparentes PNG unter `static/portal/`, Hell-/Dunkel-Variante) mit dezentem CSS-Glow
- **Admin NodeDB**: echte Meshtastic-Favoriten (★, oben sortiert): Umschalten sendet `set_favorite_node`/`remove_favorite_node` per Admin-Nachricht an die lokale Node (wie die Companion-App; Voraussetzung für Hop-Sparen mit Rolle `CLIENT_BASE`), Anzeige aus `NodeInfo.is_favorite` der Node, POST mit CSRF, Spalte **Hops** (NodeInfo `hopsAway`, sonst zuletzt gelernter Wert aus `data/nodedb.json`; „Direkt“ nur bei Funk, „—“ wenn unbekannt) und **Weg** (MQTT / Funk laut letztem Paket seit Botstart über `transport_mechanism`/`viaMqtt`, sonst NodeInfo `viaMqtt`)
- **Node Settings mit Companion-Parität**: Unter-Tabs für alle `Config`-/`ModuleConfig`-Bereiche der lokalen Node (Gerät, Position, Energie, Netzwerk, Display, LoRa, Bluetooth, Sicherheit; MQTT, Seriell, Ext. Benachrichtigung, Store & Forward, Range Test, Telemetrie, Canned Messages, Audio, Remote Hardware, Neighbor Info, Umgebungslicht, Detection Sensor, Paxcounter, Statusnachricht, Traffic Management, TAK), plus Benutzer (HAM-Modus, nicht anschreibbar), Canned-Message-Texte, Klingelton und Administration (Uhrzeit, Neustart, Herunterfahren, NodeDB-/Werksreset). Formulare werden aus den Protobuf-Deskriptoren erzeugt, deutsche Labels; gefährliche Felder (Region, Preset, Sendeleistung > 14 dBm, TX aus, Duty-Cycle, Managed Mode, …) und Resets nur mit Bestätigung, keine stille Begrenzung
- **Kanäle**: Positionsgenauigkeit und „stumm“ je Kanal-Slot
- **Remote-Zugriff auf meshtasticd** (`script/install/remote-access.sh`, INSTALL.md): optionaler UFW-Helfer, der Port 4403 nur für das LAN-Subnetz oder `tailscale0` freigibt (`status|lan|tailscale|close`); Sicherheits- und Ein-Client-Hinweise (meshtasticd bedient nur einen TCP-Client gleichzeitig, kein Auth/TLS)
- **Pi-4-Installer (nativ)**: `bootstrap.sh` + `script/install/wizard.sh` für Raspberry Pi 4, RAK6421/RAK13302 Slot 1 (EU_868), Trixie, `meshtasticd` (OBS) + Bot als systemd-Dienste; Preset-/Kanal-Abfrage (#1 Mesh Hessen, optional HessenTest), TX erst nach Antennenbestätigung, `--dry-run`, `--revert`, Reboot-Resume; `install.sh --nope` mit Bestätigung und Backup; `bootstrap.sh --legacy` für das alte Verhalten
- **Node Settings — Absicherung**: CSRF-Token in allen Node-Settings-Formularen (Anfragen ohne gültiges Token ändern nichts), Session-/Remember-Cookie `SameSite=Lax`; vor jedem Schreiben wird der Bereich frisch von der Node gelesen und bei zwischenzeitlicher Änderung abgelehnt (statt veraltete Cache-Werte zurückzuschreiben); Link „Neu von der Node laden“; Canned-Message-Texte und Klingelton werden nur auf Klick gelesen (kein Blockieren beim Tab-Wechsel); veraltete Felder (z. B. `device.is_managed`) nur noch Anzeige; unbekannte Formular-Aktionen werden abgelehnt
- **Admin Übersicht – Verbindung**: Live-Status (Poll alle 5 s, `GET /api/admin/link-status`) für Hardware/meshtasticd (Interface verbunden, Reconnect, letztes Paket) und MQTT (am Node aktiviert, Pakete über MQTT-Transport zuletzt empfangen)
- **BBS-DM Lesebestätigung** (Issue #9): `bbspost ack @Empfänger #Text` verlangt Nutzer-ACK per `ack <id>`; Mesh-/Node-Empfang (`wantAckOnDm`) und Nutzer-Bestätigung getrennt; Absender-Status-DMs; Config `bbsDmUserAckEnabled`, Retry/Max/Expire, Admin-Spalten + Checkbox
- **Service-API**: `POST /api/v1/dm` / `GET /api/v1/whoami` für externe Dienste (z. B. MQTT-Webadmin Watchcat); Admin-Tab **API** (Enable, Key einmalig erzeugen, Doku, Request-Log); Token als SHA-256-Hash (`api_token_hash`), Schalter `api_enabled`, optional Env `HESSENBOT_API_TOKEN`; Rate-Limit 30/min; Audit in `logs/service_api.log`


- **Positionsanfrage**: Fehlt bei ortsabhängigen Befehlen (`!wx`, `!blitz`, `!metar`, `!whereami`, `!map`, …) die Node-Position, fordert der Bot sie per Mesh an, wartet kurz und führt den Befehl automatisch nach; Timeout mit Hinweis auf Ort/Koordinaten
- **Channel-Test**: pro Kanal lange Antwort oder Emoji-Reaction (👍/✅), optional Hop-Ziffern-Reaction; Admin-UI
- **Befehls-Throttling**: Notify-once + teure-Befehl-Cooldowns; Admin-Seite **Limits**
- Config: `locationRequestEnabled`, `locationRequestTimeoutSec`, `locationRequestCooldownSec`

### Changed

- **`bootstrap.sh`**: klont/aktualisiert jetzt `/opt/Hessenbot` und startet den Wizard (bisher: venv + `config.ini` im aktuellen Verzeichnis); das alte Verhalten gibt es mit `bootstrap.sh --legacy`
- **Pi-4-Installer**: Antworten werden bei jedem Lauf gespeichert (Ablehnen der Wiederverwendung fragt alles neu); Node wird nach dem Schreiben zurückgelesen (Kanäle, Region, Preset, TX-Leistung, TX-Gate, mit zweitem Durchlauf, weil die Firmware TX beim ersten Setzen der Region aktiviert); Admin-Pakete werden gedrosselt gesendet (sonst verwirft die Node sie); apt ohne Conffile-Prompts und mit dpkg-Lock-Timeout; `MACAddressSource` via `config.d`; vorhandene Node-Identität muss vor dem Start bestätigt werden; Resume-Dienst bleibt bis zum Erfolg und zeigt Fehler beim Login; OBS-Schlüssel-Fingerprint gepinnt; GPS ist in dieser Version nicht Teil des Wizards; Hardware-Rückfrage ohne EEPROM-Treffer standardmäßig „nein“ (`--confirm-hardware`); Warnung + Bestätigung für das kurze TX-Fenster bei „Antenne: nein“ (`--accept-tx-window`, `tx_power` 1 dBm bis zur Freigabe); Rückfragen auch bei „Antworten wiederverwenden“; bei TX-Gate-Verletzung wird `meshtasticd` gestoppt; fehlgeschlagener Resume startet nicht bei jedem Boot erneut; abgewähltes HessenTest wird auf der Node deaktiviert (nur wenn Kanal #2 noch „HessenTest“ heißt)
- **Pi-4-Installer LoRa-Konfiguration**: übernimmt die RAK6421+RAK13302-Konfiguration von SMLunchen 1:1 als `/etc/meshtasticd/available.d/lora-hat-rak-6421-pi-hat.yaml` (SX1262, `CS: 8`, IRQ 22, Reset 16, Busy 24, `DIO3_TCXO_VOLTAGE`, `DIO2_AS_RF_SWITCH`, spidev0.0; kein `Enable_Pins`/`SX126X_ANT_SW`/`SX126X_MAX_POWER`) statt des Standard-Presets `lora-RAK6421-13302-slot1.yaml`; Boot-Block um `i2c_vc`/`i2c0` (HAT-EEPROM) erweitert; `MACAddressSource` nutzt `end0` (Fallback `eth0`); Selbsttest wertet `SX126x init result` aus
- **Pi-4-Installer Sendeleistung**: kein eigener `tx_power`-Cap des Installers mehr (statt 27 dBm minus Antennengewinn; die Firmware begrenzt ohne HAM-Modus selbst auf das Regionslimit, EU_868 ca. 27 dBm). Wizard/`--tx-power` nimmt 0–30 dBm oder `max` (Volllast), Default 14 dBm. `0` heißt Regions-Maximum der Firmware (nicht „aus“) und wird wie ein hoher Wert behandelt. Werte über 14 dBm und 0 zeigen eine Warnung (EU-868-Grenzwerte, zusätzliche PA-Verstärkung der RAK13302) und brauchen eine Bestätigung (`--accept-tx-power` bei `--yes`); nichts wird still begrenzt
- **Web-Admin Node Settings**: neue Sektion „Sendeleistung (LoRa)“ zum Lesen/Setzen von `lora.tx_power` (0–30 dBm) auf der lokalen Node; Werte über 14 dBm und 0 (Regions-Maximum) zeigen die EU-868/PA-Warnung und brauchen eine Bestätigung
- **Kein Bot-Standort-Fallback** mehr für Nutzer-Nodes (`get_node_location*` / Wetter & Co.)
- **DM-Befehle**: mit und ohne `!` (erstes Wort); im Kanal weiter nur mit `!` (außer Channel-Test `test`)
- Entfernt: Aliase `pong` / `pinging` / `testing`
- Unbekannte DMs: einmal Welcome, danach Hinweis mit 5-Min-Cooldown (statt kompletter Befehlsliste)

### Fixed

- **Node Settings (Übersicht)**: Namen speichern setzte den Amateurfunk-Status (`is_licensed`) und „nicht anschreibbar“ (`is_unmessagable`) der Node stillschweigend zurück; Rollenwechsel auf Router/Repeater/Tracker/Sensor/Hidden braucht jetzt auch in der Übersicht eine Bestätigung
- **Node Settings (Sicherheit)**: Neuer privater Schlüssel leert den öffentlichen Schlüssel, damit die Firmware ihn neu ableitet (vorher blieb das alte Paar inkonsistent); keine irreführende „leeren“-Option mehr für den privaten Schlüssel
- **Node Settings (LoRa)**: Sendeleistung 0 bedeutet Regionsmaximum (EU_868: 27 dBm) und braucht auch im LoRa-Tab eine Bestätigung; Übersicht und LoRa-Tab nutzen dieselbe Prüfung und denselben Warntext
- **Node Settings (Benutzer)**: HAM-Modus warnt vor den Firmware-Folgen (PSKs aller Kanäle inkl. Meshhessen werden gelöscht, Admin-Kanal aus, neues Schlüsselpaar) und verlangt zusätzlich das Wort „HAM“; Namensänderung aktualisiert sofort die Anzeige
- **`!readnews`**: Führendes `!` wird vor der Quellen-Auswertung entfernt — sonst wurde `!` als Quellenname gelesen (`data/!_news.txt`) und fälschlich „No news for you!“ geliefert (DM und Kanal)
- **News-Versand (ACP)**: Zeitplan-Hinweise/`config.template`/Tooltips an MOTD-Versand angeglichen (inkl. mehrerer Uhrzeiten)
- **ACP Einstellungen**: Speichern schrieb `config.ini` per `ConfigParser.write()` und flattente dabei alle Keys auf Kleinbuchstaben; Formular-POST aktualisiert jetzt nur übermittelte `cfg__*`-Felder (übrige Keys bleiben), Schreibweg stellt camelCase aus `config.template` wieder her
- **Öffentliches Dashboard**: Crash „Dashboard: 0“ nach BBS-DM mit Lesebestätigung — Queue-Zeilen sind seit Issue #9 Dicts; Render griff noch per `row[0]`/`row[2]` zu (`KeyError(0)`). Nutzt jetzt `dm_to`/`dm_from`, isoliert BBS-DM-Fehler vom Rest der Seite
- **Blitzwatch**: `dictionary changed size during iteration` im Poll-Zyklus — Snapshot von `iface.nodes` vor dem Walk (MQTT kann Nodes parallel hinzufügen)
- **`!trace`**: ROUTING_APP-NAKs (z. B. mit `route_request`) nicht mehr als `RouteDiscovery` parsen — verhindert `Trace fehlgeschlagen: Error parsing message with type 'meshtastic.protobuf.RouteDiscovery'`; klarere DE-Hinweise bei Routing-Fehler / unlesbarer Antwort
- DM: `!ping` und `ping` beide gültig (`messageTrap` strippt optionales `!`)
- Diverse Admin-/Dashboard- und Hop-/MQTT-Korrekturen (siehe Commits seit 1.1.0)

## [1.1.0] — 2026-09-04

### Added

- **Blitzwatch**: Nähe-Warnungen per DM/Kanal; Home + bis zu 3 Zusatzorte; Admin-UI (NodeDB-Liste, Suche, Editor); öffentliches Setup per DM-PIN (`!blitzwatch web` / `set` → `/mein-blitzwatch`)
- **Impressum & Datenschutz**: öffentliche Seiten `/impressum` und `/datenschutz`, Footer-Links, Felder unter Admin → Web-Admin
- **Standort-Args**: Ort, Koordinaten und Maidenhead-Grid für Standort-Befehle; Quelle (Node/Bot) in Antworten
- **Ping/Test**: Antwort mit Ort, Maidenhead, Hops, SNR oder MQTT
- **Admin Mesh**: Live-Chat (Kanal + DM), Mesh-DM aus NodeDB, Kanalbearbeitung in Node Settings, MOTD/Scheduler-UI mit Kanal-Dropdown
- **Admin Übersicht**: CPU-Temp und Auslastung mit Sparkline
- **Traceroute**: `!trace` mit Warteschlange und DM-Ergebnis
- **NodeDB**: persistente Node-DB, NODEINFO-Erfassung, PKI-Hilfen
- **Channel-Test**: In-Kanal-Antwort auf nacktes `test` auf konfigurierten Kanälen
- Repo-Metadaten: SECURITY, CONTRIBUTING, CODE_OF_CONDUCT, Issue/PR-Templates, Dependabot
- CI: pytest für Blitzwatch und Standort-Args auf Push/PR zu `main`

### Changed

- Install-/Service-Defaults auf **Hessenbot** / `/opt/Hessenbot`
- Docker-Image/-Compose auf `hessenbot`; Container-TZ `Europe/Berlin`
- Leeres Default-Admin-Passwort in `config.template` (bestehende Installs unverändert)
- Config-Schlüssel-Aliases (Template- und Legacy-Namen, z. B. `log_backup_count` / `LogBackupCount`)
- Blitzwatch-Hilfe und Mesh-Status klarer (`!blitzwatch` / `!blitzwatch?`)
- README und Modul-Übersicht an aktuelle Features angepasst
- Legacy pong-bot / tote Webserver-Pfade entfernt

### Fixed

- Kanal-PSK speichern (Bytes-Parsing); eingehende Kanal-Hashes → Slot-Index
- `publicUrl` / Impressum-Keys für bestehende `config.ini` nachziehen
- Viele Admin-Chat-/Dashboard-Dedup- und Layout-Probleme
- Ping/Hop-Zählung bei MQTT; Trace Rate-Limits und Self-Loops
- DWD-Warnungsausgabe; `!wx?` Kurzhilfe; diverse Scheduler/News- und Dashboard-Fixes
- CI: Config-Aliases ohne fehlerhaftes `SectionProxy.has_option`
- `!whereami` nur bei bekanntem Node-Standort (kein Bot-Adress-Fallback)
- **Mesh-DM**: Empfänger-Auflösung in laufenden Chats; Threads am Ziel-Node statt „Web-Admin“; eingehende DMs nicht mehr in allen Threads; stabile Thread-IDs über `[!hex]` in DM-Logs

## [1.0.0] — 2026-05-19

Erstes Hessenbot-Release für Meshhessen (QSL-Ping, Web-Portal, DE-Warnungen, NodeDB-Karten-Fallback u. a.). Details: GitHub Release `v1.0.0`.

## Earlier history

See Git commit history on `main` and upstream [meshing-around](https://github.com/SpudGunMan/meshing-around) for older changes.
