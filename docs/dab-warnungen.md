# Warnspeicher und DAB+-Warnungen

Der Bot kann Warnungen annehmen, die ein [MeshHessen DAB+ Warning Gateway](https://github.com/SMLunchen/meshhessen_dab_warning_gateway_for_hessenbot) aus dem Rundfunk empfängt (DAB+ ASA). Er speichert sie, ordnet sie räumlich und gegenüber anderen Quellen ein, beantwortet Abfragen dazu ohne Internet und kann sie nach Freigabe als kurze Funknachricht ins Mesh senden.

Im Auslieferungszustand ist alles aus. Eingeschaltet läuft die Quelle zuerst im **Schattenbetrieb**: annehmen, speichern, Funknachricht berechnen, nichts senden.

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

   [warnIngest]
   host = 127.0.0.1
   port = 8443
   ```

   Die Abschnitte stehen mit allen Schaltern in `config.template`. Fehlen sie in einer älteren `config.ini`, gelten die Standardwerte (aus).

2. Im ACP unter **Warnungen** ein Gateway anlegen. Die `gateway_id` muss die sein, die das Gateway selbst verwendet. Der Token wird genau einmal angezeigt; er gehört in die Secret-Datei des Gateways. Gespeichert ist beim Bot nur sein Hash.

3. Am Gateway die Adresse des Bots eintragen (`bot.url`, siehe [Netz und TLS](#2-netz-und-tls)) und dort „Bot-Verbindung testen“ ausführen.

4. Prüfen: Im ACP zeigt die Übersicht das Gateway mit Empfangszustand, sobald der erste Empfängerstatus eintrifft (Standard alle 60 s). `!warning status` nennt den Zustand im Mesh.

Vor dem ersten echten Gateway lässt sich der Ingest mit dem Prüfwerkzeug aus dem Gateway-Repository testen. Es sendet nur Testdaten (`mode = replay`), die der Bot speichert und nie sendet:

```sh
python tools/check_bot_ingest.py --url http://127.0.0.1:8443 --token <Token> --gateway-id <ID>
```

Für die Aussendung braucht es zusätzlich mindestens einen Kanal (`[warnings] channels`) und einen anderen Betriebsmodus als `shadow`. Ohne Kanal wird nichts gesendet, auch nicht nach Freigabe.

## 2. Netz und TLS

Das Gateway baut die Verbindung auf, der Bot nimmt sie an. Der Ingest hat einen eigenen Port, getrennt vom Webportal, und bietet nur die vier Pfade der API v1 an – keine Oberfläche.

| Aufstellung | `[warnIngest]` am Bot | `bot.url` am Gateway |
|---|---|---|
| Bot und Gateway auf demselben Gerät, Gateway im Docker-Container | `host = 172.17.0.1` (Adresse der Docker-Bridge, mit `ip addr show docker0` prüfen) und `allowInsecureHttp = True` | `http://host.docker.internal:8443` |
| Bot und Gateway auf demselben Gerät, Gateway ohne Container | `host = 127.0.0.1` | `http://127.0.0.1:8443` |
| Bot auf einem anderen Gerät | `host = <LAN-Adresse>`, `tlsCert` und `tlsKey` gesetzt | `https://<name-oder-ip>:8443`, dazu `bot.ca_file` |

Ohne TLS startet der Listener nur an `127.0.0.1`. An jeder anderen Adresse verlangt er ein Zertifikat oder den ausdrücklichen Schalter `allowInsecureHttp = True`. Der Schalter ist für die Docker-Bridge und für einen gesicherten Tunnel (WireGuard) gedacht, nicht für das offene LAN.

`127.0.0.1` im Gateway-Container ist der Container selbst. Ein Bot, der auf dem Pi nur an `127.0.0.1` lauscht, ist aus einem Container unter Linux nicht erreichbar; das ist der häufigste Fehler bei der Aufstellung auf einem Gerät.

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
host = 192.168.1.50
tlsCert = /opt/hessenbot/tls/ingest.pem
tlsKey = /opt/hessenbot/tls/ingest.key
```

`ca.pem` kommt auf das Gateway (`bot.ca_file`). Das Zertifikat muss den Namen oder die IP-Adresse enthalten, unter der das Gateway den Bot anspricht. `ca.key` bleibt auf dem Bot-Rechner oder wird nach dem Ausstellen offline aufbewahrt.

**Firewall:** Den Port nur für die Adressen der Gateways öffnen, bei der Aufstellung auf einem Gerät nur für das Docker-Netz. Beispiel mit `ufw`:

```sh
sudo ufw allow from 192.168.1.60 to any port 8443 proto tcp   # Adresse des Gateways
```

Der Weg braucht kein Internet, kein öffentliches DNS und kein NTP. Im Docker-Betrieb des Bots muss der Port zusätzlich in der Compose-Datei veröffentlicht werden.

## 3. Betriebsmodi und Freigabe

| Modus | Wirkung |
|---|---|
| `disabled` | Ereignisse werden angenommen und gespeichert, aber nicht verarbeitet. Das Gateway staut dadurch nichts auf. |
| `shadow` | Annehmen, speichern, vergleichen, Funknachricht berechnen. Keine Aussendung, keine Freigabe möglich. |
| `manual` | Jede Aussendung braucht eine Freigabe im ACP. |
| `automatic` | Was alle Regeln erfüllt, geht von selbst raus. Alles andere wartet auf Freigabe. |

Der Modus steht in `config.ini`. Im ACP lässt er sich im laufenden Betrieb ändern; diese Einstellung bleibt über Neustarts bestehen, bis sie dort zurückgesetzt wird.

**Sperre (Kill-Switch):** „Aussendung sofort sperren“ im ACP hält alle Aussendungen an, auch bereits freigegebene. Empfang, Speicher und Abfragen laufen weiter. Eine Freigabe, die länger als `maxAgeMin` in der Schlange lag, verfällt und muss neu erteilt werden.

**Automatisch gesendet** wird nur, wenn alles zutrifft:

- echte Warnung (`test_status = actual`), Live-Daten, Art bekannt, keine Entwarnung
- das Gebiet ist vollständig empfangen und berührt die Zielregion
- der Text ist als vollständig gemeldet und passt ungekürzt ins Budget
- die Zeit des Gateways ist verlässlich und das Ereignis nicht älter als `maxAgeMin`
- es gibt keine offene mögliche Dublette (bei `duplicatePolicy = hold`) und keine bestätigte Dublette, die über eine Onlinequelle schon gesendet wurde
- ein Zielkanal ist konfiguriert

Schalter lockern zwei dieser Punkte: `autoPartial` (gekürzte Meldung als „Teilinfo“) und `autoEnsembleScope` (Alarm für das ganze Sendegebiet ohne Gebietsangabe).

**Nie automatisch**, unabhängig vom Modus: Testwarnungen, Meldungen mit unklarem Teststatus, Entwarnungen, Meldungen mit unbekanntem oder unvollständigem Gebiet, gekürzte Meldungen, in denen eine Verneinung, Bedingung, Ausnahme oder Zeitangabe wegfiele, und Kurztexte eines nicht freigegebenen AUX-Verfahrens.

**Nie sendefähig**, auch nicht von Hand: Replay- und Simulationsdaten. Testwarnungen gehen nur auf den Testkanal (`testChannel`) und nur nach Freigabe; ohne Testkanal gar nicht.

**Mehrere Bots:** In einem Funkgebiet darf nur eine Instanz `dispatcher = True` haben. Jede andere nimmt an, speichert und beantwortet Abfragen, sendet aber nie. Die Übernahme bei einem Ausfall ist eine Entscheidung des Betreibers: `dispatcher` an der Ersatzinstanz einschalten. Im Cluster-Betrieb (Branch `clusterbot`) sendet zusätzlich nur die handelnde Instanz. Empfangen zwei Gateways dieselbe Aussendung, entsteht daraus ein Vorfall und eine Funknachricht.

**Grenzen der Funklast:** `minIntervalSec` und `maxPerHour`. Was darüber liegt, bleibt freigegeben in der Schlange und ist im ACP sichtbar; nichts wird stillschweigend verworfen.

## 4. Wie der Bot entscheidet

**Drei getrennte Zustände.** Der Zustand der Aussendung (`trigger`, `sustain`, `end`, `unknown`), der fachliche Zustand der Warnung (`aktiv`, `aktualisiert`, `amtliche Entwarnung`, `abgelaufen`, `Stand unbekannt`) und der Zustand der Zustellung werden nie vermischt. `abgelaufen` und `Stand unbekannt` ergeben sich aus der Zeit und heißen ausdrücklich nicht „entwarnt“. Der Empfangszustand eines Gateways gilt als unbekannt, wenn sein Status fehlt, älter als `statusStaleSec` ist oder der Empfänger etwas anderes als Empfang meldet.

**Gebiet.** Geprüft wird, ob die signalisierten Flächen die Zielregion berühren (Standard: Umriss von Hessen mit 2 km Toleranz, eigene Region über `regionFile`).

| Ergebnis | Bedeutung | Folge |
|---|---|---|
| berührt | mindestens eine Fläche berührt die Region | Funknachricht wird berechnet |
| außerhalb | es gibt Flächen, keine berührt die Region | nur Archiv, keine Funknachricht |
| ganzes Sendegebiet | ohne Gebietsangabe signalisiert | Funknachricht wartet auf Freigabe |
| unbekannt | keine oder unvollständige Gebietsangabe | Funknachricht wartet auf Freigabe |

Aus einem fehlenden Gebiet wird nie „ganz Hessen“ und aus einem unvollständigen nie „nicht betroffen“. Die Gebietsangabe in der Funknachricht nennt die größten Orte in den signalisierten Zellen („Raum Frankfurt am Main/Offenbach“); die Zellen sind keine Verwaltungsgrenzen.

**Der bundesweite ASA-Funktionstest** (alle fünf Minuten ein echter Alarm ohne Text für einen Test-Standort in Paris) wird am Gebiet als „außerhalb“ erkannt und erzeugt keine Funknachricht. Den Hinweis `asa_function_test` des Gateways nutzt der Bot zusätzlich: Die Meldungen stehen im ACP in einer eigenen Liste, werden nach `retainFunctionTestDays` gelöscht, und der Zeitpunkt des letzten Tests ist als Lebenszeichen der Empfangskette sichtbar (`!warning status`, ACP). Die Gebietsprüfung ersetzt der Hinweis nicht.

**Vorfall.** Eine Warninstanz des Gateways ist eine Alarmmeldung. Mehrere davon gehören zu einem Vorfall, wenn eine feste Regel zutrifft:

- Folgemeldung (Update, Repeat) mit gleichem Ensemble und gleichem Incident Identifier
- dieselbe Aussendung über ein zweites Gateway (gleiches Ensemble, gleicher Identifier, gleiche Stage, innerhalb weniger Minuten)
- Wiederholung mit gleichem Gebiet und gleichem Dienst
- Fortsetzungshinweis des Gateways (`possible_continuation_of`)

Der Incident Identifier allein führt nie zusammen: Er hat 16 Werte und wird wiederverwendet. Eine als Wiederholung zugeordnete Meldung, deren vollständiger Text abweicht, wird wieder abgetrennt. Test- und echte Meldungen sowie Live- und Replay-Daten kommen nie in denselben Vorfall.

**Dubletten.** Ähnliche Warnungen anderer Vorfälle und der Onlinequellen (NINA, DWD) werden als mögliche Dublette vorgemerkt und im ACP gezeigt, aber nie automatisch zusammengeführt. Als bestätigt gilt eine Zuordnung nur bei gleicher CAP-Kennung oder nach Entscheidung des Betreibers. Alle Originale bleiben erhalten.

**Was eine neue Funknachricht auslöst.** Maßgeblich sind die amtlichen Fakten: Art, Teststatus, Text und Gebiet. Bleiben sie gleich (Sustain, Ende der Aussendung, Wiederholung, zweites Gateway, weiterer Kurztext), wird nichts erneut gesendet. Ändern sie sich nach einer Aussendung, entsteht eine als `UPDATE` gekennzeichnete Meldung.

**Signal ohne Text.** Wird gespeichert und angezeigt. Eine Funknachricht entsteht daraus nicht von selbst. Der Betreiber kann im ACP eine neutrale Mitteilung vorbereiten („Warnsignal ohne Text empfangen …“), die wie jede andere freigegeben werden muss.

**Funknachricht.** Das Budget (`maxBytes`, Standard 200) gilt für die ganze Nachricht in UTF-8-Byte:

```text
DAB/ASA W7F2: Raum Frankfurt am Main/Offenbach: Großbrand in Frankfurt-Höchst. Fenster und Türen geschlossen halten.
```

`W7F2` ist eine Kennung des Bots, keine amtliche. Kennzeichnungen stehen vor dem Gebiet: `TEST`, `TESTSTATUS UNKLAR`, `UPDATE`, `ENTWARNUNG`. Der amtliche Text wird nicht verändert; nur Leerraum wird zusammengezogen. Passt er nicht, entfallen ganze Sätze vom Ende her, die Nachricht heißt dann „Teilinfo“ und verweist auf den Volltext (`Volltext: !warning W7F2`). Passt nicht einmal ein Satz, gibt es keine Funknachricht.

**AUX-Kurztexte.** Ein Kurztext des optionalen Processors wird nur berücksichtigt, wenn Revision und Hash zum gespeicherten Original passen, der Status `candidate` ist, nichts als unvollständig oder als kritische Auslassung gemeldet ist und die Nachricht mit den Zusätzen des Bots ins Budget passt. Automatisch verwendet wird er nur, wenn sein Verfahren in `allowedAuxMethods` steht (`methode` oder `methode@regelversion`). Sonst erscheint er zum Vergleich im ACP und kann von Hand freigegeben werden. Ein Kurztext ändert nie Art, Teststatus oder Gebiet. Trifft er vor seinem Original ein, wartet er zehn Minuten und wird danach verworfen.

## 5. Befehle

| Befehl | Antwort |
|---|---|
| `!warning` | Warnungen für den Standort: wie bisher NINA/Katwarn/DWD, dazu lokal empfangene DAB+-Warnungen und der Stand des Empfangs |
| `!warning Friedberg` | dasselbe für einen Ort (auch Koordinaten oder Locator) |
| `!warning W7F2` | Kurzfassung der Warnung mit dieser Kennung |
| `!warning details W7F2` | Originaltext seitenweise, nur per DM; weiter mit `!warning details W7F2 2` |
| `!warning status` | Zustand der Quellen: DAB+-Empfang, letzter Funktionstest, Onlinequellen, Zahl lokaler Warnungen, Modus, Sperre |

Die Abfragen nach Kennung und Status kommen aus dem lokalen Speicher und brauchen kein Internet. Keine Antwort klingt nach „keine Warnung“, wenn der Empfang unbekannt ist: Der Stand der Quelle steht immer dabei, zum Beispiel „Keine DAB+-Warnung für den Standort im lokalen Bestand. DAB-Empfang unbekannt seit 14:05.“ Schlägt die Online-Abfrage fehl, heißt es „NINA/DWD nicht erreichbar – keine Aussage zu Online-Warnungen“ statt wie bisher „Keine aktiven Meldungen“.

Für den Standort zählt eine DAB+-Warnung, wenn er im signalisierten Gebiet liegt. Warnungen ohne bekanntes Gebiet werden mit diesem Hinweis genannt. Ortsnamen löst der Bot ohne Internet über eine mitgelieferte Liste auf (Hessen und Umgebung, Orte ab 3000 Einwohnern).

Ist nur der Warnspeicher an und `enableDEalerts` aus, beantwortet `!warning` ausschließlich aus dem lokalen Bestand.

## 6. ACP: Warnungen

| Ansicht | Inhalt |
|---|---|
| Übersicht | Modus, Sperre, Zielregion, Adresse des Ingest, Sendeschlange, je Gateway: Empfangszustand, Alter des Status, Kanal, SNR, letzter gültiger FIB und letztes ASA-Signal, letzter Funktionstest, Laufzeit, beim Gateway offene Ereignisse, Software; Zähler |
| Warnungen | Vorfälle nach Bezug zur Zielregion: berührt oder unklar, außerhalb, ASA-Funktionstest, alle |
| Einzelne Warnung | Quellen mit Aussendung, Inhalt, Gebiet und Zuordnung; Originaltext je Fassung; Gebiet als Karte aus lokalen Daten; mögliche Dubletten; AUX-Ergebnisse mit Prüfergebnis; Funknachrichten mit Byte-Zahl, Herkunft, Zustand und Hinweisen; alle Revisionen im Wortlaut |
| Sendeschlange | Kandidaten, die auf Prüfung oder Versand warten, mit Versuchen |
| Protokolle | Konflikte, Zustellung, Eingang, Audit |

Aktionen an einer Funknachricht: freigeben (gebunden an genau diesen Text und Kanal), Freigabe zurücknehmen, verwerfen, bearbeiten. Eine bearbeitete Fassung ist ein eigener Kandidat und muss eigens freigegeben werden; das Original bleibt unverändert. Quelle, Kennung und Kennzeichnung (`TEST`, `UPDATE`, `ENTWARNUNG`) lassen sich durch Bearbeiten nicht entfernen.

**Rechte:**

| Bereich | Administrator | Manager | Benutzer |
|---|---|---|---|
| Warnungen (ansehen = lesen, freigeben und bearbeiten = schreiben) | schreiben | lesen | kein Zugriff |
| Warnungen: Quellen & Sperre (Gateways, Tokens, Modus, Sperre) | schreiben | kein Zugriff | kein Zugriff |

Beide Bereiche lassen sich je Benutzer im ACP unter „Benutzer“ anders vergeben.

## 7. Daten, Migration, Rollback

Alles liegt in einer SQLite-Datei (`[warnings] db`, Standard `data/warnings.db`). Sie entsteht beim ersten Start mit `enabled = True`. Bestehende Daten des Bots werden nicht angefasst.

- Jedes Ereignis eines Gateways wird im Wortlaut gespeichert, bevor es bestätigt wird. Die Verarbeitung läuft getrennt davon; stürzt der Bot direkt nach der Bestätigung ab, holt er sie beim nächsten Start nach.
- Ändert eine neue Bot-Version das Schema, legt sie vorher eine Kopie `warnings.db.bak-v<alte Version>` an.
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

**Nach einem Neustart:** Eine Aussendung, die beim Absturz gerade an das Funkgerät übergeben wurde, steht als „Ausgang unbekannt“ in der Sendeschlange. Sie wird nicht von selbst wiederholt. Der Betreiber entscheidet: verwerfen oder bei unveränderter Lage neu freigeben.

## 9. Sicherheit

- Der Ingest ist nicht für das Internet gedacht. Jedes Gateway hat einen eigenen Token, gebunden an seine `gateway_id`; ein Token kann nur Warnungen und Status des eigenen Gateways liefern. Tokens stehen in keinem Log, keiner Oberfläche und keinem Export.
- Der Token belegt, welches Gateway gesendet hat. Er belegt nicht, dass der Rundfunkinhalt echt ist; Empfangsqualität und Prüfsummen tun das auch nicht.
- Eingaben gelten als nicht vertrauenswürdig: strenges Schema, Größenlimit (`maxRequestBytes`), Rate-Limit (`rateLimitPerMin`, für Anfragen ohne gültigen Token 60 je Minute und Adresse), maskierte Ausgabe im ACP, parametrisierte Datenbankabfragen. Verweise in einem Ereignis werden nie abgerufen.
- Gleiche `event_id` mit anderem Inhalt und gleiche Revision unter anderer `event_id` werden abgelehnt (409) und im Konfliktprotokoll festgehalten; überschrieben wird nichts.
- Vor einem öffentlichen Betrieb mit automatischer Aussendung ist mit den zuständigen Warnstellen und dem Betreiber des Mesh abzustimmen, welche verkürzte Weitergabe zulässig ist. Der Bot ist kein amtlicher Warnmultiplikator.

## 10. Aufbau

Ausgangslage vor dieser Erweiterung: Die Warnfunktionen des Bots fragten NINA und DWD bei jedem Befehl frisch ab. Es gab keinen Warnspeicher, keine Sendewarteschlange und keinen lokalen Eingang. Deshalb ist der Warnspeicher ein eigener Baustein neben den bestehenden Funktionen; diese bleiben unverändert und werden über einen Beobachter gespiegelt, damit sich DAB+- und Onlinewarnungen vergleichen lassen.

```mermaid
flowchart TD
    GW[DAB+-Gateway] -->|HTTPS, Token| L[Ingest-Listener]
    L --> S[(data/warnings.db)]
    N[NINA / DWD, bestehend] -.gespiegelt.-> S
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
| `modules/warnhub/ingest.py`, `listener.py` | Annahme, Authentifizierung, Schema, Idempotenz; eigener HTTP(S)-Listener |
| `modules/warnhub/db.py` | Speicher mit Migrationen |
| `modules/warnhub/core.py`, `geo.py` | Warninstanz, Vorfall, Dubletten, Gebiet, Aufbewahrung |
| `modules/warnhub/message.py`, `dispatch.py` | Funknachricht im Budget, AUX-Prüfung, Betriebsmodi, Freigabe, Sendeschlange |
| `modules/warnhub/commands.py`, `admin.py` | `!warning` aus dem Bestand, Seiten im ACP |
| `modules/warn_bridge.py` | Anbindung an Einstellungen, Funkzugang und Onlinequellen |

Neue Abhängigkeit: `jsonschema` (dieselbe Bibliothek, mit der das Gateway den Vertrag prüft).

**Vertrag aktualisieren:** `contracts/` aus dem Gateway-Repository neu kopieren, `modules/warnhub/contracts.lock.json` mit den neuen Hashes erzeugen, Tests laufen lassen. Im Bot-Repository wird in `contracts/` nichts geändert.

## 11. Stand der Prüfung

Automatische Tests: `modules/test_warnhub.py` und `modules/test_warnhub_web.py` (106 Tests), dazu die bestehende Testauswahl der CI.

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
| B09 | DAB+ und NINA dasselbe Ereignis | Test mit nachgebildeten Onlinemeldungen |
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

Zusätzlich am 22.12.2026 von Hand geprüft, alles ohne Funkgerät und ohne SDR:

| Prüfung | Ergebnis |
|---|---|
| Prüfwerkzeug des Gateways (`tools/check_bot_ingest.py`) gegen den Listener, auf demselben Rechner | 72 bestanden, 0 fehlgeschlagen |
| dasselbe aus einem Container über das Netz (`host.docker.internal`, Docker Desktop unter Windows) | 72 bestanden, 0 fehlgeschlagen |
| Echtes Gateway 0.1.0 aus dessen Dev-Stack (ohne Decoder), alle sieben Fixtures über „Test & Replay“ an den Bot | 21 Ereignisse angenommen und verarbeitet, 7 Warninstanzen in 6 Vorfällen (die Update-Meldung aus Fixture 06 als Folgemeldung erkannt), kein Konflikt, eine Funknachricht nur als Vergleich (Testwarnung mit Text), nichts gesendet |
| Live-Weg desselben Gateways | Der Empfängerstatus kam an; ohne Decoder meldet das Gateway `no_signal`, der Bot zeigt den Empfang als unbekannt. „Bot-Verbindung testen“ in der Gateway-Oberfläche wurde nicht ausgelöst; den Endpunkt dahinter prüft das Prüfwerkzeug. |

Nicht geprüft: TLS zwischen zwei Geräten außerhalb der Tests (dort mit selbst ausgestelltem Zertifikat an `127.0.0.1`), der Aufbau unter Linux auf dem Raspberry Pi und alles, was ein Funkgerät oder ein SDR braucht.

## 12. Offene Punkte

- **Funk:** Die Aussendung ist bis zur Übergabe an `send_message` getestet, nicht mit einem Funkgerät.
- **Live-Abnahme mit Gateway und SDR (B23)** und der Aufbau auf dem Raspberry Pi unter Linux (Bind an die Docker-Bridge) stehen aus.
- **Verwaltungsgrenzen:** Kreis- und Gemeindegrenzen sind nicht hinterlegt. Die Zielregion ist ein Umriss (Hessen oder eine eigene Datei); die Ortsangabe stammt aus einer Ortsliste. Eine Abfrage „nach Kreis“ gibt es deshalb nicht, nur nach Ort oder Standort.
- **Onlinequellen:** NINA und DWD werden gespiegelt, sobald der Bot sie abfragt (Befehl oder automatische Aussendung), nicht laufend. Sie tragen hier keine Flächen; der Vergleich mit DAB+ stützt sich auf Text und CAP-Kennung. Die bestehende automatische Aussendung der Onlinewarnungen läuft unverändert über ihren eigenen Weg, nicht über die neue Sendeschlange.
- **Mehrteilige Funknachrichten** gibt es nicht. Was nicht in eine Nachricht passt, wird Teilinfo mit Verweis auf den Volltext.
- **Führung im Ausfall:** Welche Instanz sendet, legt der Betreiber fest (`dispatcher`). Eine automatische Übernahme gibt es nur im Cluster-Betrieb.
- **Öffentliche Seite:** Warnungen erscheinen nur im ACP, nicht im öffentlichen Portal.
- **Airtime** wird über Anzahl und Abstand der Aussendungen begrenzt, nicht gemessen.
- **Kritische Aussagen** in gekürzten Texten erkennt der Bot an einer Wortliste. Das ist eine mechanische Prüfung, keine inhaltliche.
- **Hinterlegte Ortsliste und Umriss** decken Hessen und Umgebung ab. Für andere Regionen sind `regionFile` und eine andere Ortsliste nötig.
