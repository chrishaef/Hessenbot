# Warnspeicher: DAB+ und Onlinequellen

Der Bot kann Warnungen annehmen, die ein [MeshHessen DAB+ Warning Gateway](https://github.com/SMLunchen/meshhessen_dab_warning_gateway_for_hessenbot) aus dem Rundfunk empfängt (DAB+ ASA). Er speichert sie, ordnet sie räumlich und gegenüber anderen Quellen ein, beantwortet Abfragen dazu ohne Internet und kann sie nach Freigabe als kurze Funknachricht ins Mesh senden.

Über denselben Weg laufen die Onlinequellen MoWaS, Katwarn, die übrigen NINA-Meldungen und der DWD. Welche Quelle in welchem Kanal ausgespielt wird, legt eine [Kanal-Übersicht](#kanal-übersicht) mit Haken fest.

Im Auslieferungszustand ist alles aus. Eingeschaltet läuft der Warnspeicher zuerst im **Schattenbetrieb**: annehmen, speichern, Funknachricht berechnen, nichts senden.

Zwei Dinge gelten überall:

- Über jede Aussendung entscheidet der Bot. Ein Gateway liefert, was es empfangen hat; es kann weder einen Sendebefehl noch einen Kanal vorgeben.
- Das Ende einer Aussendung, ein verstummtes Gateway oder eine abgelaufene Frist sind keine Entwarnung. Eine Entwarnung gibt es nur, wenn sie als solche empfangen wurde.

Inhalt: [Einrichten](#1-einrichten) · [Netz und TLS](#2-netz-und-tls) · [Betriebsmodi und Freigabe](#3-betriebsmodi-und-freigabe) · [Wie der Bot entscheidet](#4-wie-der-bot-entscheidet) · [Befehle](#5-befehle) · [ACP](#6-acp-warnungen) · [Daten, Migration, Rollback](#7-daten-migration-rollback) · [Betrieb ohne Internet](#8-betrieb-ohne-internet) · [Sicherheit](#9-sicherheit) · [Aufbau](#10-aufbau) · [Stand der Prüfung](#11-stand-der-prüfung) · [Offene Punkte](#12-offene-punkte)

## 1. Einrichten

1. In `config.ini` einschalten und den Bot neu starten:

   ```ini
   [warnings]
   enabled = True
   mode = shadow
   ```

   Das Webportal muss laufen (`[webAdmin] enabled = True`). Über dessen Port nimmt der Bot auch die Meldungen der Gateways an; ein zweiter Port ist nicht nötig. Die Abschnitte stehen mit allen Schaltern in `config.template`. Fehlen sie in einer älteren `config.ini`, gelten die Standardwerte (Warnspeicher aus).

2. Im ACP unter **Warnungen** ein Gateway anlegen. Die `gateway_id` muss die sein, die das Gateway selbst verwendet. Der Token wird genau einmal angezeigt; er gehört in die Secret-Datei des Gateways (`secrets/bot_token`). Gespeichert ist beim Bot nur sein Hash.

3. Am Gateway die Adresse des Bots eintragen (`bot.url`) und dort „Bot-Verbindung testen“ ausführen. Die Adresse ist die des Webportals, zum Beispiel `http://host.docker.internal:5000`; die Übersicht im ACP nennt sie in der Zeile „Ingest“. Mehr dazu unter [Netz und TLS](#2-netz-und-tls).

4. Prüfen: Im ACP zeigt die Übersicht das Gateway mit Empfangszustand, sobald der erste Empfängerstatus eintrifft (Standard alle 60 s). `!warning status` nennt den Zustand im Mesh.

Vor dem ersten echten Gateway lässt sich der Ingest mit dem Prüfwerkzeug aus dem Gateway-Repository testen. Es sendet nur Testdaten (`mode = replay`), die der Bot speichert und nie sendet:

```sh
python tools/check_bot_ingest.py --url http://127.0.0.1:5000 --token <Token> --gateway-id <ID>
```

Für die Aussendung braucht es zusätzlich mindestens einen Haken in der [Kanal-Übersicht](#kanal-übersicht) und einen anderen Betriebsmodus als `shadow`. Ohne Haken wird nichts gesendet, auch nicht nach Freigabe.

## 2. Netz und TLS

Das Gateway baut die Verbindung auf, der Bot nimmt sie an. Die Pfade der API v1 (`/api/v1/warnings/…`) liegen am Port des Webportals (`[webAdmin] port`, Standard 5000), neben der Service-API des Bots. Jedes Gateway weist sich mit seinem eigenen Token aus; der Token öffnet nur diese Pfade, nicht das ACP und nicht die Service-API.

| Aufstellung | am Bot | `bot.url` am Gateway |
|---|---|---|
| Bot und Gateway auf demselben Gerät, Gateway im Docker-Container | Portal lauscht an `0.0.0.0` (Standard der Vorlage) | `http://host.docker.internal:5000` |
| Bot und Gateway auf demselben Gerät, Gateway ohne Container | nichts weiter | `http://127.0.0.1:5000` |
| Bot auf einem anderen Gerät | Portal im LAN erreichbar | mit TLS: `https://<name-oder-ip>:8443` über den eigenen Listener (siehe unten). Ohne TLS: `http://<ip>:5000` und am Gateway `bot.allow_insecure_http = true` |

Das Gateway sendet über unverschlüsseltes HTTP von sich aus nur an das eigene Gerät. An ein anderes Gerät verlangt es HTTPS oder den ausdrücklichen Schalter `bot.allow_insecure_http`. Ohne TLS läuft der Token im Klartext durch das Netz; das ist für einen gesicherten Tunnel (WireGuard) oder ein abgeschottetes Netz gedacht, nicht für das offene LAN.

Über unverschlüsseltes HTTP nimmt das Portal Gateway-Anfragen nur vom eigenen Gerät und aus privaten Netzen an (192.168.x.x, 10.x.x.x, 172.16–31.x.x, Docker-Bridge, Tailscale). Eine Anfrage von einer öffentlichen Adresse ohne HTTPS bekommt 403, auch wenn sie über einen Reverse-Proxy oder Tunnel auf demselben Gerät hereinkommt. `[warnIngest] allowInsecureHttp = True` hebt das auf.

`127.0.0.1` im Gateway-Container ist der Container selbst. Ein Portal, das auf dem Pi nur an `127.0.0.1` lauscht (`[webAdmin] host`), ist aus einem Container unter Linux nicht erreichbar; das ist der häufigste Fehler bei der Aufstellung auf einem Gerät.

### Eigener Listener (optional)

Zusätzlich zum Portal kann der Bot einen eigenen Listener nur für den Ingest öffnen. Er hat nur die vier Pfade der API v1 und keine Oberfläche. Er startet, sobald in `[warnIngest]` ein `port` eingetragen ist (üblich 8443). Sinnvoll ist er in drei Fällen:

- **TLS direkt am Bot**, wenn das Gateway auf einem anderen Gerät steht und kein Reverse-Proxy mit TLS vor dem Portal sitzt.
- **Das Portal ist aus dem Internet erreichbar** (Tunnel, Portfreigabe). Dann `portal = False` setzen, damit der Ingest dort nicht angeboten wird.
- **Betrieb ohne Webportal.**

| Aufstellung | `[warnIngest]` am Bot | `bot.url` am Gateway |
|---|---|---|
| Gateway im Docker-Container auf demselben Gerät | `port = 8443`, `host = 172.17.0.1` (Adresse der Docker-Bridge, mit `ip addr show docker0` prüfen) und `allowInsecureHttp = True` | `http://host.docker.internal:8443` |
| Gateway ohne Container auf demselben Gerät | `port = 8443`, `host = 127.0.0.1` | `http://127.0.0.1:8443` |
| Bot auf einem anderen Gerät | `port = 8443`, `host = <LAN-Adresse>`, `tlsCert` und `tlsKey` gesetzt | `https://<name-oder-ip>:8443`, dazu `bot.ca_file` |

Ohne TLS startet der eigene Listener nur an `127.0.0.1`. An jeder anderen Adresse verlangt er ein Zertifikat oder den ausdrücklichen Schalter `allowInsecureHttp = True`. Scheitert sein Start (Adresse nicht vorhanden, Port belegt), läuft der Bot weiter; das ACP zeigt die Meldung. Der Listener nimmt höchstens 32 Verbindungen gleichzeitig an; eine Verbindung, die 10 Sekunden lang keinen TLS-Handshake oder 15 Sekunden lang keine Anfrage schickt, wird getrennt.

**Zertifikat mit eigener CA** (einmalig, auf dem Bot-Rechner; `192.168.1.50` und `hessenbot.lan` durch die eigene Adresse ersetzen):

```sh
mkdir -p /opt/hessenbot/tls && cd /opt/hessenbot/tls
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
  -keyout ca.key -out ca.pem -subj "/CN=Hessenbot lokale CA"
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout ingest.key -out ingest.csr -subj "/CN=hessenbot.lan"
printf "subjectAltName=DNS:hessenbot.lan,IP:192.168.1.50\n" > san.cnf
openssl x509 -req -in ingest.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 825 \
  -extfile san.cnf -out ingest.pem
chmod 600 ca.key ingest.key
```

```ini
[warnIngest]
port = 8443
host = 192.168.1.50
tlsCert = /opt/hessenbot/tls/ingest.pem
tlsKey = /opt/hessenbot/tls/ingest.key
```

`ca.pem` kommt auf das Gateway (`bot.ca_file`). Das Zertifikat muss den Namen oder die IP-Adresse enthalten, unter der das Gateway den Bot anspricht. `ca.key` bleibt auf dem Bot-Rechner oder wird nach dem Ausstellen offline aufbewahrt.

**Firewall:** Den Port des eigenen Listeners nur für die Adressen der Gateways öffnen, bei der Aufstellung auf einem Gerät nur für das Docker-Netz. Läuft der Ingest über das Portal, muss dessen Port für das Gateway erreichbar sein. Beispiel mit `ufw`:

```sh
sudo ufw allow from 192.168.1.60 to any port 8443 proto tcp   # Adresse des Gateways
```

Der Weg braucht kein Internet, kein öffentliches DNS und kein NTP. Läuft der Bot selbst im Container, muss der verwendete Port in der Compose-Datei veröffentlicht sein.

## 3. Betriebsmodi und Freigabe

| Modus | Wirkung |
|---|---|
| `disabled` | Ereignisse werden angenommen und gespeichert, aber nicht verarbeitet. Das Gateway staut dadurch nichts auf. |
| `shadow` | Annehmen, speichern, vergleichen, Funknachricht berechnen. Keine Aussendung, keine Freigabe möglich. |
| `manual` | Jede Aussendung braucht eine Freigabe im ACP. |
| `automatic` | Was alle Regeln erfüllt, geht von selbst raus. Alles andere wartet auf Freigabe. |

Der Modus steht in `config.ini`. Im ACP lässt er sich im laufenden Betrieb ändern; diese Einstellung bleibt über Neustarts bestehen, bis sie dort zurückgesetzt wird.

### Kanal-Übersicht

Im ACP unter **Warnungen → Kanäle** steht je Kanal des Funkgeräts eine Zeile, je Quelle eine Spalte:

| Spalte | Was dort ausgespielt wird |
|---|---|
| MoWaS | Warnungen des Modularen Warnsystems (Bund, Länder, Leitstellen) |
| Katwarn | Warnungen aus Katwarn |
| NINA (übrige) | alles Weitere aus der NINA-Schnittstelle, zum Beispiel BIWAPP und Hochwasserportale |
| DWD Wetter | Wetterwarnungen des DWD, mit Mindeststufe statt eines Hakens (siehe unten) |
| DAB+ | über DAB+ empfangene Warnungen |
| DAB+ Testwarnungen | Meldungen, die der Sender selbst als Test kennzeichnet |
| ohne Freigabe senden | im Modus `automatic` gehen Meldungen in diesem Kanal von selbst raus |

Ein Haken heißt: Warnungen dieser Quelle werden in diesem Kanal ausgespielt. Ohne Haken bleibt die Quelle für den Kanal stumm; gespeichert und angezeigt wird trotzdem alles. Nach dem Speichern gilt die Übersicht sofort, auch für laufende Warnungen: In einem neu angehakten Kanal entsteht eine Meldung, in einem abgewählten wird eine wartende zurückgezogen.

`channels` und `testChannel` in `config.ini` belegen die Übersicht nur beim allerersten Start vor. Danach gilt allein die Übersicht.

**Wetterwarnungen nach Stufe.** Die Spalte „DWD Wetter“ ist eine Auswahl je Kanal:

| Auswahl | In den Kanal gehen |
|---|---|
| aus | keine Wetterwarnungen |
| alle | alle, auch Frost, Nebel oder Glätte (Stufe „Wetterwarnung“, gelb) |
| ab markantem Wetter | markantes Wetter (orange), Unwetter (rot), extremes Unwetter (violett) |
| ab Unwetter | Unwetter und extremes Unwetter |
| nur extremes Unwetter | nur die höchste Stufe |

Die Stufe stammt aus dem Feld `level` der DWD-Warnliste. Steigt die Stufe einer laufenden Warnlage, bekommt ein Kanal die Meldung, sobald seine Mindeststufe erreicht ist. Hitze- und UV-Warnungen führt der DWD außerhalb dieser Stufen; sie zählen wie eine unbekannte Stufe als unterste und gehen nur in Kanäle mit „alle“. Für MoWaS, Katwarn und NINA gibt es keine Mindeststufe; ihre Stufe wird, soweit geliefert, gespeichert und im ACP angezeigt.

**Einführung über einen Testkanal.** Den Testkanal für alle Quellen anhaken und dort „ohne Freigabe senden“ setzen, den Betriebsmodus auf `automatic` stellen. Die öffentlichen Kanäle bleiben leer oder bekommen Haken ohne „ohne Freigabe senden“; dort wartet dann jede Meldung auf Freigabe. So lässt sich im Testkanal mitlesen, was der Bot aus echten Warnungen macht, bevor ein öffentlicher Kanal etwas davon sieht. Replay- und Simulationsdaten gehen auch im Testkanal nie raus.

**„ohne Freigabe senden“ gilt für jede Art von Meldung.** In einem Kanal mit diesem Haken geht im Modus `automatic` alles von selbst raus, was für den Kanal angehakt ist: Warnung, Update, Entwarnung und, mit dem Haken „DAB+ Testwarnungen“, auch Testwarnungen des Senders. Wer Entwarnungen oder Testwarnungen in einem Kanal einzeln freigeben will, lässt dort den Haken „ohne Freigabe senden“ weg.

**Onlinequellen** fragt der Bot nur dann laufend ab, wenn mindestens eine davon in einem Kanal angehakt ist: alle `onlinePollMin` Minuten (Standard 10) die 26 Kreis-Übersichten der NINA-Schnittstelle, bei angehaktem DWD zusätzlich dessen Warnliste. Läuft daneben noch die bisherige Sammel-Aussendung (`[location] deAlertAutoBroadcast`), gehen Onlinewarnungen doppelt raus; das ACP weist darauf hin. Für die Steuerung je Kanal die Sammel-Aussendung ausschalten.

**Sperre (Kill-Switch):** „Aussendung sofort sperren“ im ACP hält alle Aussendungen an, auch bereits freigegebene; sie gilt bis unmittelbar vor der Übergabe an das Funkgerät. Empfang, Speicher und Abfragen laufen weiter. Eine Freigabe, die länger als `maxAgeMin` in der Schlange lag, verfällt und muss neu erteilt werden. Ein Kurztext aus mehreren Nachrichten, von dem schon eine raus ist, wird durch die Sperre abgebrochen: Seine übrigen Nachrichten gehen auch nach dem Aufheben nicht mehr raus.

**Automatisch gesendet** wird nur, wenn alles zutrifft:

- Live-Daten, Art bekannt (Warnung, Update oder Entwarnung), Teststatus bekannt (echt oder Test)
- das Gebiet ist vollständig empfangen und berührt die Zielregion
- der Text ist als vollständig gemeldet und passt ungekürzt ins Budget
- die Zeit des Gateways ist verlässlich und das Ereignis nicht älter als `maxAgeMin`
- es gibt keine offene mögliche Dublette (bei `duplicatePolicy = hold`) und keine bestätigte Dublette, die über eine Onlinequelle schon gesendet wurde
- eine Entwarnung stammt aus derselben Quelle wie die Warnung, die sie aufhebt (MoWaS hebt MoWaS auf, dasselbe Gateway seine eigene Meldung); eine Entwarnung aus anderer Quelle wartet immer auf Freigabe
- das Gateway hat sein Stundenkontingent nicht erreicht (`gatewayAutoPerHour`, Standard 10 automatisch freigegebene Meldungen je Gateway und Stunde, je Kanal gezählt; was darüber liegt, wartet auf Freigabe). Ein Kurztext aus mehreren Nachrichten zählt mit jeder Nachricht; passen nicht alle ins Kontingent, wird nicht begonnen
- ein Kurztext des Processors (AUX) stammt aus einem zugelassenen Verfahren (`allowedAuxMethods`), ohne Sprachmodell. Besteht er aus mehreren Nachrichten, muss der Mehrteil-Versand eingeschaltet sein (`multipart`), und er muss vollständig sein oder `sendIncomplete` gesetzt (siehe [Kurztexte aus mehreren Funknachrichten](#kurztexte-aus-mehreren-funknachrichten))
- die Quelle ist in dem Kanal angehakt, und für den Kanal ist „ohne Freigabe senden“ gesetzt
- dieselbe Warnung (gleiche Fakten oder ähnlicher Text) ging in dem Kanal nicht schon über eine Onlinequelle raus. Umgekehrt gilt das nicht: Eine Meldung aus DAB+ hält die amtliche Onlinewarnung nie zurück
- die Warnung wurde vor höchstens `maxAgeMin` herausgegeben (beim Einschalten einer Onlinequelle werden die seit Stunden laufenden Warnungen also nicht nachträglich gesendet)

Schalter lockern zwei dieser Punkte: `autoPartial` (gekürzte Meldung als „Teilinfo“) und `autoEnsembleScope` (Alarm für das ganze Sendegebiet ohne Gebietsangabe).

**Nie automatisch**, unabhängig vom Modus: Meldungen mit unklarem Teststatus oder unbekannter Art, Meldungen mit unbekanntem oder unvollständigem Gebiet, gekürzte Meldungen, in denen eine Verneinung, Bedingung, Ausnahme oder Zeitangabe wegfiele, Kurztexte eines nicht freigegebenen AUX-Verfahrens und Kurztexte, an denen ein Sprachmodell mitgewirkt hat (`model_id` gesetzt).

**Nie sendefähig**, auch nicht von Hand: Replay- und Simulationsdaten. Testwarnungen des Senders gehen nur in Kanäle mit dem Haken „DAB+ Testwarnungen“; ohne einen solchen Kanal gar nicht. Sie tragen immer die Kennzeichnung `TEST`. Ebenfalls nie gesendet wird ein Kurztext aus mehreren Nachrichten, solange `multipart` aus ist oder wenn eine Prüfung des Bots an ihm scheitert (eine Nachricht passt mit Präfix nicht ins Budget, es sind mehr Nachrichten als `maxParts`, die erste weicht von `summary` ab); er steht mit dem Grund im ACP.

**Mehrere Bots:** In einem Funkgebiet darf nur eine Instanz `dispatcher = True` haben. Jede andere nimmt an, speichert und beantwortet Abfragen, sendet aber nie. Die Übernahme bei einem Ausfall ist eine Entscheidung des Betreibers: `dispatcher` an der Ersatzinstanz einschalten. Im Cluster-Betrieb (Branch `clusterbot`) sendet zusätzlich nur die handelnde Instanz. Empfangen zwei Gateways dieselbe Aussendung, entsteht daraus ein Vorfall und eine Funknachricht. Eine Entwarnung in einem solchen Vorfall wartet auf Freigabe, weil er Meldungen eines zweiten Gateways enthält.

**Reihenfolge und Grenzen der Funklast.** Warten mehrere freigegebene Meldungen, gehen sie in dieser Reihenfolge raus:

| Rang | Quelle |
|---|---|
| 1 | DAB+ und MoWaS |
| 2 | Katwarn und NINA (übrige) |
| 3 | DWD Wetter, höhere Stufe zuerst |
| 4 | DAB+ Testwarnungen |

Innerhalb eines Rangs entscheidet der Eingang. Das ist eine Reihenfolge nach Quelle, keine Einstufung der Gefahr: Eine Warnstufe für MoWaS, Katwarn und NINA leitet der Bot nicht ab.

- `minIntervalSec` (Standard 60) ist der Abstand zwischen zwei Aussendungen und gilt für jede Quelle.
- `partDelaySec` (Standard 10) ist der Abstand zwischen zwei Nachrichten desselben Kurztextes und gilt dort statt `minIntervalSec`. Ein begonnener Kurztext wird zu Ende gesendet, bevor die nächste Meldung beginnt; nach seiner letzten Nachricht gilt wieder `minIntervalSec`. Kürzer als etwa 1 Sekunde wird der Abstand nicht, auch nicht mit `0`: So oft läuft die Sendeschleife höchstens.
- `maxPerHour` (Standard 6) begrenzt nur die Wetterwarnungen des DWD. Gefahrenwarnungen zählen nicht mit und warten nie auf dieses Kontingent; für sie gilt allein der Mindestabstand.

Was über einer Grenze liegt, bleibt freigegeben in der Schlange und ist im ACP sichtbar; nichts wird stillschweigend verworfen. Die Übersicht nennt die Aussendungen der letzten Stunde und den Anteil der Wetterwarnungen.

## 4. Wie der Bot entscheidet

**Drei getrennte Zustände.** Der Zustand der Aussendung (`trigger`, `sustain`, `end`, `unknown`), der fachliche Zustand der Warnung (`aktiv`, `aktualisiert`, `amtliche Entwarnung`, `abgelaufen`, `Stand unbekannt`) und der Zustand der Zustellung werden nie vermischt. `abgelaufen` und `Stand unbekannt` ergeben sich aus der Zeit und heißen ausdrücklich nicht „entwarnt“. Der Empfangszustand eines Gateways gilt als unbekannt, wenn sein Status fehlt, älter als `statusStaleSec` ist oder der Empfänger etwas anderes als Empfang meldet.

**Gebiet.** Geprüft wird, ob die signalisierten Flächen die Zielregion berühren (Standard: Umriss von Hessen mit 2 km Toleranz, eigene Region über `regionFile`).

| Ergebnis | Bedeutung | Folge |
|---|---|---|
| berührt | mindestens eine Fläche berührt die Region | Funknachricht wird berechnet |
| außerhalb | es gibt Flächen, keine berührt die Region | nur Archiv, keine Funknachricht |
| ganzes Sendegebiet | ohne Gebietsangabe signalisiert | Funknachricht wartet auf Freigabe |
| unbekannt | keine oder unvollständige Gebietsangabe | Funknachricht wartet auf Freigabe |

Ein Gebiet mit mehr als 5000 Punkten aus einem Gateway wird nicht ausgewertet: Es gilt als unbekannt, und die Funknachricht wartet auf Freigabe. Aus einem fehlenden Gebiet wird nie „ganz Hessen“ und aus einem unvollständigen nie „nicht betroffen“. Die Gebietsangabe in der Funknachricht nennt bei DAB+ die größten Orte in den signalisierten Zellen („Raum Frankfurt am Main/Offenbach“); die Zellen sind keine Verwaltungsgrenzen.

**Kreise.** Die Grenzen der 21 Landkreise und 6 kreisfreien Städte in Hessen sind hinterlegt (amtliche Daten des BKG, vereinfacht auf rund 100 m). Sie dienen dreierlei:

- Die Zielregion lässt sich auf einzelne Kreise beschränken: `regionDistricts = Wetteraukreis, Main-Kinzig-Kreis`. Leer bedeutet ganz Hessen.
- Onlinewarnungen bekommen als Gebiet die Flächen der Kreise, in denen sie gelistet sind. Dadurch lassen sie sich räumlich mit DAB+-Warnungen vergleichen, und ihre Funknachricht nennt die Kreise beim Namen („Kr. Bergstraße/Odenwaldkreis“, bei allen Kreisen „ganz Hessen“).
- `!warning <Kreis>` und das ACP zeigen, welche Kreise eine DAB+-Warnung berührt.

Hanau ist seit 2026 kreisfrei. Die NINA-Schnittstelle führt die Stadt weiter unter dem Main-Kinzig-Kreis; der Bot rechnet sie deshalb bei Onlinewarnungen dieses Kreises mit ein.

**Der bundesweite ASA-Funktionstest** (alle fünf Minuten ein echter Alarm ohne Text für einen Test-Standort in Paris) wird am Gebiet als „außerhalb“ erkannt und erzeugt keine Funknachricht. Den Hinweis `asa_function_test` des Gateways nutzt der Bot zusätzlich: Die Meldungen stehen im ACP in einer eigenen Liste, werden nach `retainFunctionTestDays` gelöscht, und der Zeitpunkt des letzten Tests ist als Lebenszeichen der Empfangskette sichtbar (`!warning status`, ACP). Die Gebietsprüfung ersetzt der Hinweis nicht.

**Vorfall.** Eine Warninstanz des Gateways ist eine Alarmmeldung. Mehrere davon gehören zu einem Vorfall, wenn eine feste Regel zutrifft:

- Folgemeldung (Update, Repeat) mit gleichem Ensemble und gleichem Incident Identifier
- dieselbe Aussendung über ein zweites Gateway (gleiches Ensemble, gleicher Identifier, gleiche Stage, innerhalb weniger Minuten)
- Wiederholung mit gleichem Gebiet und gleichem Dienst
- Fortsetzungshinweis des Gateways (`possible_continuation_of`)

Der Incident Identifier allein führt nie zusammen: Er hat 16 Werte und wird wiederverwendet. Eine als Wiederholung zugeordnete Meldung, deren vollständiger Text abweicht, wird wieder abgetrennt. Test- und echte Meldungen sowie Live- und Replay-Daten kommen nie in denselben Vorfall.

**Onlinequellen.** Eine Warnung aus MoWaS, Katwarn, NINA oder vom DWD wird gespeichert wie eine DAB+-Warnung: mit Revisionen, Gebiet, Vorfall, Kennung und Sendekandidat. Ihre Funknachricht besteht aus Quelle, Kennung, Kreisen und der amtlichen Überschrift; die Beschreibung bleibt für `!warning details <ID>`. Drei Besonderheiten:

- Verschwindet eine Warnung aus der Liste der Quelle, gilt sie als „nicht mehr gelistet“. Das ist keine Entwarnung. Eine Entwarnung gibt es nur, wenn die Quelle die Warnung ausdrücklich aufhebt; die zugehörige Funknachricht trägt die Kennzeichnung `ENTWARNUNG` und geht raus wie jede andere Meldung des Kanals.
- Gelang die Abfrage nicht für alle Kreise, wird aus dem Fehlen einer Warnung nichts gefolgert.
- Der DWD vergibt je Kreis eine eigene Kennung und verschiebt Warngebiete laufend. Der Bot fasst gleichlautende Wetterwarnungen zu einer Warnlage zusammen und sendet je Warnlage eine Meldung; wandert das Gebiet, wird das gespeichert, aber nicht erneut gesendet. War eine Überschrift länger als eine Stunde nirgends in Hessen gelistet und taucht dann wieder auf, ist das eine neue Warnlage mit eigener Kennung und eigener Meldung.

**Dubletten.** Ähnliche Warnungen anderer Vorfälle, gleich aus welcher Quelle, werden bei ähnlichem Text und überlappendem Gebiet als mögliche Dublette vorgemerkt und im ACP gezeigt, aber nie automatisch zusammengeführt. Solange eine solche Zuordnung offen ist, wartet die Aussendung auf Prüfung (`duplicatePolicy = hold`). Zwischen DAB+ und einer Onlinequelle wartet dabei immer die DAB+-Meldung, nie die amtliche Onlinewarnung: Kommt DAB+ zuerst und die Onlinewarnung danach, gehen beide raus. Nennt ein Gateway die CAP-Kennung einer Onlinewarnung, gehören beide nur dann zu einem Vorfall, wenn auch der Text ähnlich ist und die Gebiete sich überlappen; die Kennung allein ist eine Behauptung des Gateways und wird sonst nur als mögliche Zuordnung vermerkt. Passt eine spätere Fassung nicht mehr, wird die Meldung wieder abgetrennt. Was in einem Kanal über eine Onlinequelle schon raus ist, geht aus DAB+ dort nicht noch einmal von selbst raus. Alle Originale bleiben erhalten.

**Was eine neue Funknachricht auslöst.** Maßgeblich sind die amtlichen Fakten: Art, Teststatus, Text und Gebiet. Bleiben sie gleich (Sustain, Ende der Aussendung, Wiederholung, zweites Gateway, weiterer Kurztext), wird nichts erneut gesendet. Ändern sie sich nach einer Aussendung, entsteht eine als `UPDATE` gekennzeichnete Meldung.

**Signal ohne Text.** Wird gespeichert und angezeigt. Eine Funknachricht entsteht daraus nicht von selbst. Der Betreiber kann im ACP eine neutrale Mitteilung vorbereiten („Warnsignal ohne Text empfangen …“), die wie jede andere freigegeben werden muss.

**Funknachricht.** Das Budget (`maxBytes`, Standard 200) gilt für die ganze Nachricht in UTF-8-Byte:

```text
DAB/ASA W7F2: Raum Frankfurt am Main/Offenbach: Großbrand in Frankfurt-Höchst. Fenster und Türen geschlossen halten.
```

`W7F2` ist eine Kennung des Bots, keine amtliche. Kennzeichnungen stehen vor dem Gebiet: `TEST`, `TESTSTATUS UNKLAR`, `UPDATE`, `ENTWARNUNG`. Der amtliche Text wird nicht verändert; nur Leerraum wird zusammengezogen, und Steuerzeichen sowie unsichtbare Zeichen (Breite null, Schreibrichtung) entfallen. Sind die vierstelligen Kennungen aufgebraucht, vergibt der Bot sechs- und dann achtstellige. Passt er nicht, entfallen ganze Sätze vom Ende her, die Nachricht heißt dann „Teilinfo“ und verweist auf den Volltext (`Volltext: !warning W7F2`). Passt nicht einmal ein Satz, gibt es keine Funknachricht.

**AUX-Kurztexte.** Ein Kurztext des optionalen Processors wird nur berücksichtigt, wenn Revision und Hash zum gespeicherten Original passen, der Status `candidate` ist, nichts als unvollständig oder als kritische Auslassung gemeldet ist und die Nachricht mit den Zusätzen des Bots ins Budget passt. Automatisch verwendet wird er nur, wenn sein Verfahren in `allowedAuxMethods` steht. Ein Eintrag hat die Form `processor_id/method@ruleset_version`, zum Beispiel `mh-warning-shortener/block_table@0.1.0`; alle drei Angaben sind Pflicht. Eine neue `ruleset_version` heißt, dass sich die Tabelle der Kurzformen geändert hat, und braucht einen neuen Eintrag. Einträge in der früheren Form (`methode` oder `methode@regelversion`) geben nichts mehr frei; die Übersicht im ACP weist darauf hin. Hat ein Sprachmodell mitgewirkt (`model_id` gesetzt), geht der Kurztext nie automatisch raus, gleich was zugelassen ist. In beiden Fällen erscheint er zum Vergleich im ACP und kann von Hand freigegeben werden. Ein Kurztext ändert nie Art, Teststatus oder Gebiet. Trifft er vor seinem Original ein, wartet er zehn Minuten und wird danach verworfen.

### Kurztexte aus mehreren Funknachrichten

Eine amtliche Warnung ist im Mittel rund 700 Byte lang, eine Funknachricht fasst 200. Der Kurztext kann deshalb aus mehreren Funknachrichten bestehen: `processor.parts` nennt sie in Sendereihenfolge (das Gateway lässt höchstens vier zu), `processor.parts_needed` sagt, wie viele das vollständige Ergebnis bräuchte. Fehlt `parts` oder ist die Liste leer, besteht das Ergebnis wie bisher aus `summary` allein; hat `parts` mehr als einen Eintrag, wird `summary` nie allein gesendet. Ein Ergebnis aus einer Nachricht behält Format und Verhalten wie oben.

Der Bot sendet mehrere Nachrichten nur, wenn es eingeschaltet ist:

| Schalter in `[warnings]` | Standard | Bedeutung |
|---|---|---|
| `multipart` | `False` | Aus: Ein Kurztext aus mehreren Nachrichten wird gespeichert und im ACP gezeigt, aber nicht gesendet |
| `maxParts` | 4 | Höchstzahl der Nachrichten je Kurztext (1 bis 4). Nie über `aux.max_parts` am Gateway; kleiner ist erlaubt |
| `partDelaySec` | 10 | Abstand zwischen zwei Nachrichten eines Kurztextes. Am eigenen Kanal erproben |
| `sendIncomplete` | `False` | Unvollständige Kurztexte automatisch senden, jede Nachricht mit `+` am Zähler |
| `allowedAuxMethods` | leer | zugelassene Verfahren als `processor_id/method@ruleset_version` |

Jede Nachricht bekommt Quelle, Kennung, Kennzeichnung und Zähler vorangestellt:

```text
DAB W7F2 1/2: Großbrand in Musterstadt-Nord - Musterstadt: Fenster/Türen zu, Lüftung/Klima aus; Gebiet meiden; Lokalradio hören. In Musterstadt-Nord brennt eine Lagerhalle.
DAB W7F2 2/2: Es kommt zu starker Rauchentwicklung in Richtung Innenstadt.
```

Die Kennung ist für alle Nachrichten gleich. Die Kennzeichnung ist dieselbe wie bei einer einzelnen Nachricht (`TEST`, `TESTSTATUS UNKLAR`, `UPDATE`, `ENTWARNUNG`) und steht in jeder Nachricht, weil jede für sich gelesen wird: `DAB W7F2 TEST 2/2: …`. Eine Gebietsangabe des Bots entfällt; der Platz gehört dem Kurztext. An den Nachrichten selbst ändert der Bot nichts: Er kürzt nicht, legt nicht zusammen und sortiert nicht um.

Geprüft wird vor dem Senden, zusätzlich zu den Prüfungen für jeden Kurztext und unabhängig von den Prüfungen des Gateways:

- `parts[0]` ist wortgleich `summary`, keine Nachricht ist leer, und es sind nicht mehr als `maxParts`.
- Jede fertige Funknachricht, also Präfix plus Teil, hält `maxBytes` ein.
- Keine Nachricht enthält Zeilenumbrüche, Steuerzeichen, unsichtbare Zeichen oder Leerraum am Rand. Solche Zeichen entfernt der Bot hier nicht, weil er die Nachricht sonst verändern müsste.

Scheitert eine dieser Prüfungen, wird das ganze Ergebnis nicht gesendet, auch nicht die Nachrichten, die für sich in Ordnung wären; das ACP nennt den Grund.

**Ein Sendeauftrag.** Die Nachrichten eines Kurztextes gehen in der gelieferten Reihenfolge in denselben Kanal und bilden einen Auftrag in der Sendeschlange. Bevor die erste rausgeht, steht fest, dass alle zulässig sind: Betriebsmodus, Sperre und Stundenkontingent des Gateways gelten für den ganzen Auftrag, und jede Nachricht zählt für das Kontingent voll. Vor jeder einzelnen Nachricht, auch der ersten, prüft der Bot, ob der Auftrag noch gilt. Er bricht ab, und die übrigen Nachrichten entfallen, wenn inzwischen

- eine Revision mit anderem Originaltext vorliegt,
- sich Art oder Teststatus der Warnung geändert haben oder eine Entwarnung aus derselben Quelle vorliegt (oder der Vorfall als amtlich entwarnt gilt),
- der Betreiber gesperrt, die Freigabe zurückgenommen oder das Gateway gesperrt hat,
- der Betriebsmodus keine Aussendung mehr zulässt, `multipart` ausgeschaltet oder der Kanal abgewählt wurde,
- die Freigabe älter als `maxAgeMin` ist.

Das gilt auch für einen Eingriff genau in dem Augenblick, in dem eine Nachricht an den Funk übergeben wird: Diese Nachricht lässt sich nicht mehr aufhalten, die folgenden gehen nicht mehr raus. Einen Kurztext aus mehreren Nachrichten, dessen Gateway gesperrt oder gelöscht ist, gibt das ACP auch von Hand nicht frei; die Meldung aus dem Originaltext bleibt wie bisher von Hand freigebbar.

Eine neue Revision mit gleichem Text bricht nicht ab, etwa das Ende der Aussendung (`warning.transmission_ended`). Rechnet das Gateway den Kurztext für eine solche Revision neu und übergibt ihn erneut, entsteht kein zweiter Auftrag: Gleicher Originaltext und gleiche Nachrichten ergeben denselben Sendeschlüssel. Nach einem Abbruch wegen einer Entwarnung ist die Entwarnung die nächste Meldung dieser Quelle in der Schlange.

Scheitert die Übergabe einer Nachricht, wird sie wie jede andere wiederholt (zweimal im Abstand von zwei Minuten), bevor die nächste gesendet wird. Scheitert sie endgültig oder ist ihr Verbleib unklar, gehen die folgenden nicht mehr raus; der Auftrag steht als „teilweise gesendet“ im ACP. Ein abgebrochener oder teilweise gesendeter Auftrag lässt sich nicht erneut freigeben.

**Unvollständige Kurztexte.** Vollständig ist ein Ergebnis nur mit Status `candidate`, `incomplete = false`, leeren `critical_omissions` und einem `parts_needed`, das nicht über der Zahl der Nachrichten liegt. Alles andere ist unvollständig. Ein unvollständiger Kurztext aus mehreren Nachrichten geht nie von selbst raus; er wartet im ACP auf Entscheidung, mit der Angabe, wie viele Nachrichten nötig wären und welche Stellen fehlen. Gibt der Betreiber ihn frei oder ist `sendIncomplete` gesetzt, trägt jede Nachricht ein `+` am Zähler (`DAB W7F2 2/2+: …`), und der volle Originaltext bleibt über `!warning W7F2` und `!warning details W7F2` abrufbar. Ein unvollständiges Ergebnis aus nur einer Nachricht wird wie bisher nicht verwendet.

## 5. Befehle

| Befehl | Antwort |
|---|---|
| `!warning` | Warnungen für den Standort: wie bisher NINA/Katwarn/DWD, dazu lokal empfangene DAB+-Warnungen und der Stand des Empfangs |
| `!warning Friedberg` | dasselbe für einen Ort (auch Koordinaten oder Locator) |
| `!warning Wetteraukreis` | Warnungen für einen ganzen Kreis: NINA/DWD für den Kreis und DAB+-Warnungen, deren Gebiet ihn berührt |
| `!warning W7F2` | Kurzfassung der Warnung mit dieser Kennung: ganze Sätze bis etwa 300 Byte, danach der Verweis auf `!warning details W7F2`. Replay- und Simulationsdaten werden über Funk nicht beantwortet |
| `!warning details W7F2` | Originaltext seitenweise, nur per DM; weiter mit `!warning details W7F2 2` |
| `!warning status` | Zustand der Quellen: DAB+-Empfang, letzter Funktionstest, Onlinequellen, Zahl lokaler Warnungen, Modus, Sperre |

Die Abfragen nach Kennung und Status kommen aus dem lokalen Speicher und brauchen kein Internet. Keine Antwort klingt nach „keine Warnung“, wenn der Empfang unbekannt ist: Der Stand der Quelle steht immer dabei, zum Beispiel „Keine DAB+-Warnung für den Standort im lokalen Bestand. DAB-Empfang unbekannt seit 14:05.“ Schlägt die Online-Abfrage fehl, heißt es „NINA/DWD nicht erreichbar – keine Aussage zu Online-Warnungen“ statt wie bisher „Keine aktiven Meldungen“.

Für den Standort zählt eine DAB+-Warnung, wenn er im signalisierten Gebiet liegt. Warnungen ohne bekanntes Gebiet werden mit diesem Hinweis genannt. Ortsnamen löst der Bot ohne Internet über eine mitgelieferte Liste auf (Hessen und Umgebung, Orte ab 3000 Einwohnern).

Als Kreis gilt eine Angabe mit Vorsatz („Kreis Offenbach“, „Landkreis Kassel“, „Stadt Kassel“) oder ein Kreisname, der nicht zugleich ein Ort ist („Wetteraukreis“, „Bergstraße“). „Fulda“, „Kassel“ oder „Offenbach“ ohne Vorsatz bleiben Ortsabfragen. Die Kennungen (`W7F2`) gelten für alle Quellen: `!warning <ID>` und `!warning details <ID>` funktionieren auch für eine MoWaS- oder DWD-Warnung aus dem Bestand.

Ist nur der Warnspeicher an und `enableDEalerts` aus, beantwortet `!warning` ausschließlich aus dem lokalen Bestand.

## 6. ACP: Warnungen

| Ansicht | Inhalt |
|---|---|
| Übersicht | Modus, Sperre, Kanäle mit ihren Quellen, Zielregion, Stand der Onlinequellen, Adresse des Ingest, Sendeschlange, je Gateway: Empfangszustand, Alter des Status, Kanal, SNR, letzter gültiger FIB und letztes ASA-Signal, letzter Funktionstest, Laufzeit, beim Gateway offene Ereignisse, Software; Zähler |
| Kanäle | die [Kanal-Übersicht](#kanal-übersicht): Haken je Kanal und Quelle |
| Warnungen | Vorfälle nach Bezug zur Zielregion: berührt oder unklar, außerhalb, ASA-Funktionstest, alle |
| Einzelne Warnung | Quellen mit Aussendung, Inhalt, Gebiet und Zuordnung; Originaltext je Fassung; Gebiet als Karte aus lokalen Daten; mögliche Dubletten; AUX-Ergebnisse (siehe unten); Funknachrichten mit Byte-Zahl, Herkunft, Zustand und Hinweisen; alle Revisionen im Wortlaut |
| Sendeschlange | Kandidaten, die auf Prüfung oder Versand warten, mit Versuchen; laufende, abgebrochene und teilweise gesendete Aufträge |
| Protokolle | Konflikte, Zustellung, Eingang, Audit |

Aktionen an einer Funknachricht: freigeben (gebunden an genau diesen Text und Kanal), Freigabe zurücknehmen, verwerfen, bearbeiten. Eine bearbeitete Fassung ist ein eigener Kandidat und muss eigens freigegeben werden; das Original bleibt unverändert. Quelle, Kennung und Kennzeichnung (`TEST`, `UPDATE`, `ENTWARNUNG`) lassen sich durch Bearbeiten nicht entfernen.

**AUX-Ergebnisse** stehen auf der Seite der Warnung mit Original und Kurztext nebeneinander: links der Originaltext der Revision, rechts die Nachrichten einzeln mit Byte-Zahl. Dazu Verfahren, `processor_id`, `ruleset_version`, gegebenenfalls `model_id`, das Prüfergebnis des Bots, die verwendeten Regeln (`applied_rules`) und das Weggelassene (`diagnostics.notes`). Bei einem unvollständigen Ergebnis steht dabei, wie viele Nachrichten nötig wären („2 von 4“) und was fehlt (`critical_omissions`, soweit sie eine Stelle im Original nennen, mit deren Wortlaut).

Ein Kurztext aus mehreren Nachrichten erscheint unter „Funknachricht“ als ein Auftrag: jede fertige Nachricht mit Byte-Zahl, der Fortschritt („1 von 2 Nachrichten gesendet“) und je Übergabe eine Zeile. Freigegeben, zurückgenommen oder verworfen wird immer das Ergebnis als Ganzes, nie eine einzelne Nachricht; bearbeiten lässt es sich nicht. Die Rücknahme während des Versands bricht den Auftrag ab. Das Protokoll „Zustellung“ führt jede übergebene Nachricht für sich: Warninstanz und Revision, Auftrag des Processors, Hash des Originaltextes, Teil k von N, den gesendeten Text mit Hash und Byte-Zahl, Kanal, Zeit und Ergebnis des Funkzugangs.

**Rechte:**

| Bereich | Administrator | Manager | Benutzer |
|---|---|---|---|
| Warnungen (ansehen = lesen, freigeben und bearbeiten = schreiben) | schreiben | lesen | kein Zugriff |
| Warnungen: Quellen & Sperre (Kanal-Übersicht, Gateways, Tokens, Modus, Sperre) | schreiben | kein Zugriff | kein Zugriff |

Beide Bereiche lassen sich je Benutzer im ACP unter „Benutzer“ anders vergeben.

## 7. Daten, Migration, Rollback

Alles liegt in einer SQLite-Datei (`[warnings] db`, Standard `data/warnings.db`). Sie entsteht beim ersten Start mit `enabled = True`. Bestehende Daten des Bots werden nicht angefasst.

- Jedes Ereignis eines Gateways wird im Wortlaut gespeichert, bevor es bestätigt wird. Die Verarbeitung läuft getrennt davon; stürzt der Bot direkt nach der Bestätigung ab, holt er sie beim nächsten Start nach.
- Ändert eine neue Bot-Version das Schema, legt sie vorher eine Kopie `warnings.db.bak-v<alte Version>` an. Das aktuelle Schema ist Version 4 (Version 2: Kanal-Übersicht und Onlinequellen im gemeinsamen Modell; Version 3: Warnstufe und Mindeststufe für Wetterwarnungen; Version 4: Kurztexte aus mehreren Funknachrichten, je übergebener Nachricht ein Protokolleintrag).
- **Rollback:** Bot stoppen, die Kopie über `warnings.db` zurückspielen, die ältere Bot-Version starten. Eine Datei mit neuerem Schema startet die ältere Version nicht (Fehlermeldung im Log).
- **Sicherung:** Bot stoppen und die Datei kopieren, oder im laufenden Betrieb `sqlite3 data/warnings.db ".backup 'sicherung.db'"`.
- **Ganz entfernen:** `enabled = False`, Bot neu starten, `data/warnings.db*` löschen.

**Aufbewahrung** (alle sechs Stunden geprüft; maßgeblich ist, wann der Bot eine Meldung erhalten hat):

| Was | Schalter | Standard |
|---|---|---|
| Warnungen, die die Zielregion berühren oder unklar sind, samt Revisionen, Kandidaten, Konflikt- und Audit-Einträgen | `retainDays` | 365 Tage |
| Warnungen außerhalb der Zielregion | `retainIrrelevantDays` | 14 Tage |
| Meldungen des ASA-Funktionstests außerhalb der Zielregion | `retainFunctionTestDays` | 2 Tage |

Der Funktionstest allein erzeugt rund 290 Meldungen am Tag. Weil er sich ohne Ende wiederholt, bilden seine Meldungen einen einzigen fortlaufenden Vorfall; gelöscht werden deshalb die einzelnen alten Meldungen, nicht erst der ganze Vorfall.

## 8. Betrieb ohne Internet

- Der Bot startet ohne externe Dienste. Der Warnspeicher, der Ingest, die Abfragen nach Kennung und Status und der Weg zum Funkgerät brauchen kein Internet, kein DNS und kein NTP.
- Fallen die Onlinequellen aus, gilt nur diese Quelle als nicht erreichbar. Die Ortsliste für NINA wird nach einem Fehlschlag alle fünf Minuten neu versucht, nicht erst nach einem Neustart.
- Fällt der Bot aus, puffert das Gateway und liefert nach. Nachgelieferte Ereignisse werden vollständig archiviert, lösen aber keine automatische Aussendung mehr aus, wenn sie älter als `maxAgeMin` sind.
- Fällt das Gateway aus, zeigt der Bot die letzten Daten und ihr Alter; der Empfang gilt als unbekannt.
- Ohne verlässliche Zeit am Gateway (`time_quality = uncertain`) wird nichts automatisch gesendet.
- Die Funknachricht geht über das lokal angeschlossene Funkgerät (`[interface]`), nicht über MQTT.

**Nach einem Neustart:** Eine Aussendung, die beim Absturz gerade an das Funkgerät übergeben wurde, steht als „Ausgang unbekannt“ in der Sendeschlange. Sie wird nicht von selbst wiederholt. Der Betreiber entscheidet: verwerfen oder bei unveränderter Lage neu freigeben. Ein Kurztext aus mehreren Nachrichten, der zwischen zwei Nachrichten stand, wird mit der nächsten nicht gesendeten Nachricht fortgesetzt, solange seine Freigabe nicht älter als `maxAgeMin` ist; bereits gesendete Nachrichten werden nicht wiederholt. War eine seiner Nachrichten gerade in der Übergabe, ist ihr Verbleib unklar, und die folgenden gehen nicht mehr raus.

## 9. Sicherheit

- Der Ingest ist nicht für das Internet gedacht. Über das Webportal nimmt er unverschlüsselte Anfragen nur vom eigenen Gerät und aus privaten Netzen an; ist das Portal aus dem Internet erreichbar, zusätzlich `[warnIngest] portal = False` setzen und den eigenen Listener nutzen. Ohne gültigen Token antworten die Pfade nur mit 401; der Token wird geprüft, bevor der Inhalt gelesen wird.
- Jedes Gateway hat einen eigenen Token, gebunden an seine `gateway_id`; ein Token kann nur Warnungen und Status des eigenen Gateways liefern. Das gilt auch inhaltlich: Ein Gateway kann die Warnung einer anderen Quelle weder verdrängen noch entwarnen. Seine automatischen Aussendungen (`gatewayAutoPerHour`) und sein Speicherverbrauch (`maxBytesPerDay`, Standard 50 MB je Tag, darüber 429) sind begrenzt. Wird ein Gateway im ACP gesperrt oder gelöscht, werden seine noch nicht verarbeiteten Ereignisse verworfen und seine freigegebenen Meldungen angehalten. Mit dem ACP-Login und dem Token der Service-API hat er nichts zu tun: Ein Gateway-Token öffnet weder das ACP noch `/api/v1/dm`, und umgekehrt. Tokens stehen in keinem Log, keiner Oberfläche und keinem Export.
- Der Token belegt, welches Gateway gesendet hat. Er belegt nicht, dass der Rundfunkinhalt echt ist; Empfangsqualität und Prüfsummen tun das auch nicht.
- Eingaben gelten als nicht vertrauenswürdig: strenges Schema, Zeitangaben vor dem Jahr 2000 oder mehr als 24 Stunden in der Zukunft sowie `NaN` werden abgewiesen (ein Gateway, das seine Uhr als unsicher meldet, darf ab 1970 liefern; seine Warnung wartet dann auf Freigabe), Größenlimit (`maxRequestBytes`), Rate-Limit (`rateLimitPerMin`, für Anfragen ohne gültigen Token 60 je Minute und Adresse), maskierte Ausgabe im ACP, parametrisierte Datenbankabfragen. Verweise in einem Ereignis werden nie abgerufen.
- Gleiche `event_id` mit anderem Inhalt und gleiche Revision unter anderer `event_id` werden abgelehnt (409) und im Konfliktprotokoll festgehalten; überschrieben wird nichts.
- Vor einem öffentlichen Betrieb mit automatischer Aussendung ist mit den zuständigen Warnstellen und dem Betreiber des Mesh abzustimmen, welche verkürzte Weitergabe zulässig ist. Der Bot ist kein amtlicher Warnmultiplikator.

## 10. Aufbau

Ausgangslage vor dieser Erweiterung: Die Warnfunktionen des Bots fragten NINA und DWD bei jedem Befehl frisch ab. Es gab keinen Warnspeicher, keine Sendewarteschlange und keinen lokalen Eingang. Deshalb ist der Warnspeicher ein eigener Baustein. `!dealert` und die Sammel-Aussendung bleiben. `!warning` nennt zusätzlich lokal empfangene Warnungen, beantwortet Kennung, Status und Kreis aus dem Bestand und sagt bei fehlgeschlagener Online-Abfrage „NINA/DWD nicht erreichbar - keine Aussage zu Online-Warnungen“. Für die Kanal-Übersicht holt eine eigene Abfrage die Onlinewarnungen in den Warnspeicher; dort durchlaufen sie dieselbe Verarbeitung und dieselbe Sendeschlange wie DAB+-Warnungen.

```mermaid
flowchart TD
    GW[DAB+-Gateway] -->|HTTP oder HTTPS, Token| L[Ingest: Webportal oder eigener Listener]
    L --> S[(data/warnings.db)]
    N[MoWaS / Katwarn / NINA / DWD] -->|laufende Abfrage| S
    S --> P[Verarbeitung: Warninstanz, Vorfall, Gebiet, Dubletten]
    P --> D[Sendekandidat und Regeln]
    D -->|Freigabe| Q[Sendeschlange]
    Q --> RF[Funkgerät]
    S --> C[!warning]
    S --> A[ACP Warnungen]
```

| Datei | Aufgabe |
|---|---|
| `contracts/` | Schnittstellenvertrag API v1, unveränderte Kopie aus dem Gateway-Repository; der Stand steht in `modules/warnhub/contracts.lock.json` |
| `modules/warnhub/ingest.py`, `listener.py` | Annahme, Authentifizierung, Schema, Idempotenz; die vier HTTP-Pfade für das Webportal und den eigenen Listener |
| `modules/warnhub/db.py` | Speicher mit Migrationen |
| `modules/warnhub/core.py`, `geo.py` | Warninstanz, Vorfall, Dubletten, Gebiet, Aufbewahrung |
| `modules/warnhub/message.py`, `dispatch.py` | Funknachricht im Budget, AUX-Prüfung, Betriebsmodi, Freigabe, Sendeschlange |
| `modules/warnhub/commands.py`, `admin.py` | `!warning` aus dem Bestand, Seiten im ACP |
| `modules/warn_bridge.py` | Anbindung an Einstellungen und Funkzugang, laufende Abfrage der Onlinequellen, Kanalnamen des Funkgeräts |
| `modules/warnhub/geodata/` | Umriss von Hessen, Kreisgrenzen, Ortsliste (Herkunft und Lizenzen in der README dort) |

**Ein Port oder zwei:** Der Auftrag zur Integration verlangt in 3.4, den Ingest vom öffentlichen Webportal zu trennen. Standard ist trotzdem der Weg über das Portal: Dort gibt es mit der Service-API schon eine Schnittstelle mit Token, ein zweiter Port bedeutet eine zweite Bind-Adresse, eine zweite Firewall-Regel und bei Docker die Adresse der Bridge. Die Trennung bleibt als Option erhalten (`portal = False` und eigener `port`). Beide Wege nutzen denselben Code und verhalten sich gleich.

**Testwarnungen und Entwarnungen ohne Einzelfreigabe:** Der Auftrag nennt in 8.3 für Testwarnungen eine „Testfreigabe“, und die erste Fassung hielt Entwarnungen und Testwarnungen in jedem Kanal an. Im Betrieb hieß das: Ein eigens eingerichteter Testkanal mit „ohne Freigabe senden“ sendete gerade die Testwarnungen nicht, und jede Aufhebung einer Wetterwarnung blieb in der Schlange liegen. Jetzt gilt der Haken „ohne Freigabe senden“ je Kanal als diese Freigabe. Unverändert bleibt: Ein Ende der Aussendung, ein verstummter Sender oder eine abgelaufene Frist ist nie eine Entwarnung; Testwarnungen gehen nur in Kanäle mit eigenem Haken; Replay- und Simulationsdaten sind nie sendefähig.

Neue Abhängigkeit: `jsonschema` (dieselbe Bibliothek, mit der das Gateway den Vertrag prüft).

**Präfix und Reserve bei mehreren Nachrichten:** Das Gateway hält in jeder Nachricht eines Kurztextes Platz für das Präfix des Bots frei (`aux.reserved_utf8_bytes`, Voreinstellung 20 von 200 Byte). Das Format `DAB <ID> k/N` ist so gewählt, dass das längste übliche Präfix hineinpasst: `DAB W7F2 TEST 4/4+: ` hat 20 Byte. Deshalb steht dort `DAB` und nicht `DAB/ASA`, und die Gebietsangabe entfällt. Reserve und Präfix müssen zusammenpassen. Die Kennzeichnungen `UPDATE` (7 Byte mehr), `ENTWARNUNG` (11) und `TESTSTATUS UNKLAR` (18) sowie sechs- und achtstellige Kennungen passen nicht mehr in 20 Byte. Der Bot prüft jede fertige Nachricht gegen `maxBytes`; reicht der Platz nicht, sendet er das Ergebnis nicht und nennt den Grund. Wer solche Kurztexte senden will, stellt die Reserve am Gateway entsprechend höher.

**Vertrag aktualisieren:** `contracts/` aus dem Gateway-Repository neu kopieren, und zwar aus den Git-Objekten (`git cat-file blob <commit>:<pfad>`), nicht aus dem Arbeitsverzeichnis, damit die Zeilenenden stimmen. Danach `modules/warnhub/contracts.lock.json` mit den neuen Hashes erzeugen und die Tests laufen lassen. Im Bot-Repository wird in `contracts/` nichts geändert. Übernommen ist der Stand `d96d72a` vom 26.12.2026 mit `processor.parts`, `processor.parts_needed` und den Beispielen in `contracts/examples/`.

## 11. Stand der Prüfung

Automatische Tests: `modules/test_warnhub.py`, `modules/test_warnhub_web.py`, `modules/test_warnhub_multipart.py` und `modules/test_sec_warnhub_*.py` (299 Tests), dazu die bestehende Testauswahl der CI.

| ID | Testfall | Stand |
|---|---|---|
| B01 | Bestehende Warnquellen und `!warning` | bestehende Testauswahl läuft unverändert durch; die Onlinequellen selbst nicht gegen die echten Dienste geprüft |
| B02 | Valider Envelope | Test; Prüfwerkzeug |
| B03 | Doppelte `event_id`, verlorenes ACK | Test; Prüfwerkzeug |
| B04 | Gleiche ID, anderer Inhalt | Test; Prüfwerkzeug |
| B05 | Alte oder ungeordnete Revision | Test; Prüfwerkzeug |
| B06 | Signal ohne Text, später vervollständigt | Test |
| B07 | Ende der Aussendung, Ausfall, veralteter Status | Test |
| B08 | Teilentwarnung, Entwarnung | Test mit nachgebildeten Ereignissen; das Gateway sendet in Version 0.1.0 keine Entwarnung |
| B09 | DAB+ und NINA dasselbe Ereignis | Test mit nachgebildeten Onlinemeldungen: mögliche Dublette, gleiche CAP-Kennung, Sammel-Aussendung |
| B10 | Ähnlicher Text, gleicher Identifier | Test |
| B11 | AUX korrekt, veraltet, manipuliert, ohne Original | Test |
| B12 | Umlaute, Kennung, Präfix, Budget | Test |
| B13 | Verneinung, Bedingung, Ausnahme, Zeit | Test (Erkennung über eine Wortliste) |
| B14 | Replay, Test, unklarer Teststatus | Test |
| B15 | Mehrere Gateways, mehrere Bots | Test für zwei Gateways und für die nicht sendende Instanz; ein Aufbau mit zwei laufenden Bots nicht geprüft |
| B16 | Ohne Internet, DNS, NTP, MQTT | Ingest, Speicher und Abfragen laufen in den Tests ohne Netz; der Weg bis zum Funkgerät nicht geprüft |
| B17 | 24 Stunden Ausfall, Nachlieferung | Test mit nachgebildeten alten Ereignissen |
| B18 | Authentifizierung, falsche Gateway-ID, XSS, Übergröße | Test; Prüfwerkzeug |
| B19 | Neustart vor und nach der Übergabe | Test |
| B20 | Sperre, Widerruf | Test |
| B21 | Unbekanntes Gebiet, fehlende Zeit | Test |
| B22 | Warn- und Retry-Sturm | Test für Rate-Limit, Funkgrenzen und 40 Funktionstest-Meldungen; kein Lasttest |
| B23 | Gemeinsame Live-Abnahme | offen |

Abnahmefälle der Anpassung „Kurztexte aus mehreren Funknachrichten“. Die Tests stehen in `modules/test_warnhub_multipart.py` und heißen nach dem Fall; der Funkzugang ist dort simuliert:

| ID | Fall | Stand |
|---|---|---|
| M01 | `two-parts` einspielen | Test mit den Beispielen aus `contracts/examples/`: 201 für beide Paare, gespeichert, nichts gesendet |
| M02 | `tools/check_bot_ingest.py` gegen den Bot | von Hand am 26.12.2026, siehe unten |
| M03 | zweiteiliges Ergebnis, Mehrteil-Versand aus | Test: keine Aussendung, auch nicht von `summary`; im ACP sichtbar |
| M04 | zweiteiliges Ergebnis, Mehrteil-Versand an, Methode zugelassen | Test: zwei Nachrichten in Reihenfolge, gleiche Kennung, Zähler 1/2 und 2/2, jede im Limit, je Nachricht ein Protokolleintrag |
| M05 | wie M04, als Testwarnung | Test: `TEST` in beiden Nachrichten, nur im Kanal für Testwarnungen |
| M06 | Ergebnis mit einer Nachricht | Test: Format und Verhalten wie zuvor, auch mit `parts` aus einem Eintrag; dazu die bestehenden Tests zu B11 |
| M07 | `incomplete` einspielen | Test mit dem Beispiel und mit denselben Inhalten als Live-Ereignis: keine automatische Aussendung, ACP zeigt „2 von 4“ und was fehlt |
| M08 | wie M07, `sendIncomplete` an | Test: beide Nachrichten mit `+`, Original über `!warning details <ID>` vollständig abrufbar |
| M09 | eine Nachricht passt mit Präfix nicht ins Limit | Test: nichts gesendet, Grund im ACP |
| M10 | Revision mit anderem Text zwischen Nachricht 1 und 2 | Test: Nachricht 2 bleibt aus, Auftrag als abgebrochen vermerkt |
| M11 | `warning.transmission_ended` mit gleichem Text zwischen Nachricht 1 und 2, danach dasselbe Ergebnis erneut | Test: Nachricht 2 wird gesendet, kein zweiter Auftrag |
| M12 | Neustart zwischen Nachricht 1 und 2 | Test mit Datenbank auf dem Datenträger und zwei Instanzen nacheinander: Nachricht 2 wird gesendet, Nachricht 1 nicht noch einmal |
| M13 | `parts[0]` weicht von `summary` ab | Test: nicht gesendet, Grund im ACP |
| M14 | Ergebnis mit `model_id` | Test: wartet auf Freigabe, auch bei zugelassenem Verfahren und auch als einzelne Nachricht; im Schattenbetrieb nur berechnet |

Weitere Tests dort: Stundenkontingent je Nachricht, Abstand zwischen den Nachrichten, Abbruch durch Sperre, Rücknahme, Entwarnung, geänderten Teststatus, gesperrtes Gateway und abgelaufene Freigabe, Sperren oder Löschen des Gateways und Abwählen des Kanals während der Übergabe einer Nachricht, Wiederholung einer gescheiterten Nachricht, unklarer Verbleib, Neustart während der Übergabe, Einträge alter Form in `allowedAuxMethods`, Maskierung der Processor-Angaben im ACP und die Migration einer Datenbank im Schema 3.

Zusätzlich am 22.12.2026 von Hand geprüft, alles ohne Funkgerät und ohne SDR. Die Läufe mit Container und mit dem echten Gateway gingen an den eigenen Listener; über den Portal-Port sind sie nicht wiederholt:

| Prüfung | Ergebnis |
|---|---|
| Prüfwerkzeug des Gateways (`tools/check_bot_ingest.py`) gegen den eigenen Listener, auf demselben Rechner | 72 bestanden, 0 fehlgeschlagen |
| dasselbe gegen den Ingest am Port des Webportals, ohne eigenen Listener (23.12.2026, derselbe Rechner) | 72 bestanden, 0 fehlgeschlagen |
| dasselbe aus einem Container über das Netz (`host.docker.internal`, Docker Desktop unter Windows) | 72 bestanden, 0 fehlgeschlagen |
| Echtes Gateway 0.1.0 aus dessen Dev-Stack (ohne Decoder), alle sieben Fixtures über „Test & Replay“ an den Bot | 21 Ereignisse angenommen und verarbeitet, 7 Warninstanzen in 6 Vorfällen (die Update-Meldung aus Fixture 06 als Folgemeldung erkannt), kein Konflikt, eine Funknachricht nur als Vergleich (Testwarnung mit Text), nichts gesendet |
| Live-Weg desselben Gateways | Der Empfängerstatus kam an; ohne Decoder meldet das Gateway `no_signal`, der Bot zeigt den Empfang als unbekannt. „Bot-Verbindung testen“ in der Gateway-Oberfläche wurde nicht ausgelöst; den Endpunkt dahinter prüft das Prüfwerkzeug. |
| M02: Prüfwerkzeug des Gateways im Stand `d96d72a` (schickt ein zweiteiliges Ergebnis mit) gegen den Ingest am Port des Webportals, 26.12.2026, derselbe Rechner, Schattenbetrieb mit `multipart` aus | 72 bestanden, 0 fehlgeschlagen; 30 Ereignisse gespeichert, beide Nachrichten des Ergebnisses im Bestand, nichts gesendet |
| dasselbe im Modus `automatic` mit `multipart` an, zugelassenem Verfahren und simuliertem Funkzugang | 72 bestanden, 0 fehlgeschlagen; nichts an den Funkzugang übergeben (Replay-Daten). Das Ergebnis des Werkzeugs lehnt der Bot als Kurztext ab, weil es für `summary` 14 Byte angibt und der Text 13 hat |

Kanal-Übersicht, Kreise und Onlinequellen sind mit Tests abgedeckt (Zuordnung je Kanal, Einführung über einen Testkanal, An- und Abwählen bei laufender Warnung, Aufhebung, unvollständige Abfrage, Wetterwarnungen). Die laufende Abfrage lief einmal gegen die echten Schnittstellen von NINA und DWD, im Schattenbetrieb mit temporärer Datenbank: Eine DWD-Nebelwarnung für drei Kreise ergab „DWD M9W3: Kr. Bergstraße/Kr. Darmstadt-Dieburg/Odenwaldkreis: Amtliche WARNUNG vor NEBEL“. Eine MoWaS- oder Katwarn-Warnung lag zu dem Zeitpunkt nicht vor; deren Felder (Art der Meldung, Zeitpunkt der Herausgabe) sind nur mit nachgebildeten Daten geprüft.

Nicht geprüft: TLS zwischen zwei Geräten außerhalb der Tests (dort mit selbst ausgestelltem Zertifikat an `127.0.0.1`), der Aufbau unter Linux auf dem Raspberry Pi und alles, was ein Funkgerät oder ein SDR braucht.

## 12. Offene Punkte

- **Funk:** Die Aussendung ist bis zur Übergabe an `send_message` getestet, nicht mit einem Funkgerät.
- **Live-Abnahme mit Gateway und SDR (B23)** und der Aufbau auf dem Raspberry Pi unter Linux (Gateway im Container erreicht den Portal-Port des Geräts über `host.docker.internal`) stehen aus.
- **Verwaltungsgrenzen:** Hinterlegt sind die Kreise in Hessen, keine Gemeindegrenzen und keine Kreise anderer Länder. Eine Onlinewarnung gilt deshalb für den ganzen Kreis, in dem sie gelistet ist, auch wenn sie nur eine Gemeinde betrifft; die Überschrift nennt meist den Ort.
- **Onlinequellen:** Abgefragt werden die Kreis-Übersichten für Hessen. Eine neue Warnung erscheint spätestens nach `onlinePollMin` Minuten. Die bisherige Sammel-Aussendung (`deAlertAutoBroadcast`) läuft unabhängig davon über ihren eigenen Weg; wer beides einschaltet, sendet doppelt.
- **Warnstufen:** Eine Mindeststufe gibt es nur für den DWD. Hitze- und UV-Warnungen lassen sich nicht nach Stufe wählen.
- **Onlinewarnungen ohne laufende Abfrage:** Ist keine Onlinequelle angehakt, spiegelt der Bot nur, was ein Befehl oder die Sammel-Aussendung ohnehin abruft, ohne Gebiet und ohne Aussendung. Das dient dem Vergleich mit DAB+.
- **Mehrere Funknachrichten** gibt es nur für Kurztexte des Processors. Der Bot selbst teilt keinen Text: Ohne Kurztext wird, was nicht in eine Nachricht passt, Teilinfo mit Verweis auf den Volltext. Auf Funk erprobt ist der Versand mehrerer Nachrichten nicht; der Abstand `partDelaySec` ist am eigenen Kanal einzustellen.
- **Empfang mehrerer Nachrichten:** Es gibt keine Empfangsbestätigung je Nachricht, kein erneutes Anfordern und kein Zusammensetzen beim Empfänger. Fehlt einem Empfänger eine Nachricht, bleibt ihm `!warning <ID>`.
- **Teilweise gesendete Kurztexte** lassen sich nicht von Hand fortsetzen. Die restlichen Nachrichten später nachzuschieben wäre möglich, ist aber nicht gebaut, weil eine Nachricht ab der zweiten nicht für sich steht.
- **Entwarnung während eines laufenden Kurztextes:** Der Auftrag bricht ab, und die Entwarnung ist die nächste Meldung der Quelle. Der Mindestabstand `minIntervalSec` gilt auch für sie; eine eigene Vorfahrt vor anderen Quellen hat sie nicht.
- **Reserve am Gateway und Präfix des Bots** sind auf 20 Byte abgestimmt (`DAB W7F2 TEST 4/4+: `). Für `UPDATE`, `ENTWARNUNG`, `TESTSTATUS UNKLAR` und längere Kennungen reicht das nicht immer; siehe [Aufbau](#10-aufbau). Ob die Reserve erhöht wird, ist mit dem Betreiber des Gateways festzulegen.
- **Kurzformen des Processors:** Die Tabelle des derzeitigen Processors (`mh-warning-shortener`, Verfahren `block_table`) ist ein Entwurf. Vor einem Eintrag in `allowedAuxMethods` ist sie vom Betreiber durchzusehen; der Bot prüft Form und Zugehörigkeit eines Kurztextes, nicht seine Bedeutung.
- **Führung im Ausfall:** Welche Instanz sendet, legt der Betreiber fest (`dispatcher`). Eine automatische Übernahme gibt es nur im Cluster-Betrieb.
- **Öffentliche Seite:** Warnungen erscheinen nur im ACP, nicht im öffentlichen Portal.
- **Airtime** wird über Anzahl und Abstand der Aussendungen begrenzt, nicht gemessen.
- **Kritische Aussagen** in gekürzten Texten erkennt der Bot an einer Wortliste. Das ist eine mechanische Prüfung, keine inhaltliche.
- **Hinterlegte Ortsliste und Umriss** decken Hessen und Umgebung ab. Für andere Regionen sind `regionFile` und eine andere Ortsliste nötig.
