# Gemeinsamer Schnittstellenvertrag (API v1)

Führender Vertrag zwischen **MeshHessen DAB+ Warning Gateway** und dem Empfänger seiner
Ereignisse – dem **Hessenbot** oder jedem anderen Dienst, der diese Schnittstelle anbietet
(Gateway-Auftrag Abschnitte 5 und 6). Dieses Verzeichnis ist dafür gedacht, unverändert in
beide Repositories übernommen und dort in der CI geprüft zu werden.

Wer einen eigenen Empfänger bauen will, beginnt mit der Anleitung
[docs/schnittstelle.md](../docs/schnittstelle.md) und dem Beispiel
[examples/receiver_minimal.py](../examples/receiver_minimal.py). Wo hier „Bot“ steht, ist
der Empfänger gemeint.

```
schema/    JSON Schema 2020-12 (maßgeblich)
openapi/   OpenAPI 3.1, verweist auf die Schemas
fixtures/
  replay/     synthetische Decoder-Zeitleisten (*.jsonl), Eingabe für das Gateway
  envelopes/  die Envelopes, die das Gateway daraus erzeugen muss, Eingabe für den Bot
examples/  einzelne Ereignisse zum Nachlesen und Einspielen: Kurztexte aus mehreren
           Funknachrichten (`*.original.json` zuerst senden, dann `*.enriched.json`)
```

| Datei | Gegenstand |
|---|---|
| `schema/warning-envelope-v1.schema.json` | Ereignis `POST /api/v1/warnings/ingest` |
| `schema/ingest-ack-v1.schema.json` | Antwort 200/201 des Bots |
| `schema/receiver-status-v1.schema.json` | `POST /api/v1/warnings/receivers/status` |
| `schema/processor-request-v1.schema.json` | AUX: `POST /api/v1/process`, Anfrage |
| `schema/processor-response-v1.schema.json` | AUX: Antwort; zugleich `processor` im `warning.enriched` |
| `openapi/hessenbot-ingest-v1.yaml` | Bot-Seite |
| `openapi/aux-processor-v1.yaml` | Processor-Seite |

## Grundsätze

- Der Vertrag transportiert **empfangene Informationen**, keine Bot-Befehle. Eine Quelle
  kann weder eine Aussendung noch einen Kanal vorgeben.
- **`null` heißt unbekannt / nicht empfangen.** `unknown` ist ein bewusster Wert, nie
  gleichbedeutend mit `false`. Es gibt keine Platzhaltertexte und keine erfundenen CAP-Felder.
- Drei Dinge werden nie vermischt: `event_type` (was ist am Gateway passiert),
  `source.phase` (Zustand der ASA-Aussendung), `warning.kind` (amtlicher Inhalt).
- `warning.transmission_ended` ist **keine Entwarnung**. `warning.all_clear` verlangt
  empfangenen Text und eine dokumentierte Grundlage in `evidence.notes`; das Gateway erzeugt
  dieses Ereignis in Version 0.1.0 nicht.
- `mode = replay | simulation` ist niemals sendefähig, unabhängig vom Betriebsmodus des Bots.

## Wer verbindet sich wohin

Das **Gateway** baut die Verbindung auf (HTTP-Client), der **Hessenbot** nimmt sie an
(HTTP-Server). Der Bot verbindet sich nie zum Gateway.

| Aufstellung | `bot.url` am Gateway | Der Bot muss |
|---|---|---|
| Bot auf demselben Gerät, Gateway im Container | `http://host.docker.internal:<port>` | auf `0.0.0.0` oder der Docker-Bridge-Adresse lauschen (unter Linux **nicht** nur `127.0.0.1`) |
| Bot auf demselben Gerät, Gateway ohne Container | `http://127.0.0.1:<port>` | auf `127.0.0.1` lauschen |
| Bot und Gateway im selben Docker-Netz | `http://<servicename>:<port>`, Name in `bot.local_http_hosts` | im gemeinsamen Netz erreichbar sein |
| Bot auf einem anderen Gerät | `https://<name-oder-ip>:<port>` mit `bot.ca_file` | TLS anbieten; Zertifikat mit dem verwendeten Namen bzw. der IP als SAN |

Unverschlüsseltes HTTP sendet das Gateway nur dorthin, wo der Verkehr das Gerät nicht
verlässt (Loopback, Namen aus `bot.local_http_hosts`, die auf private Adressen zeigen),
oder nach ausdrücklicher Freigabe für einen gesicherten Tunnel (`bot.allow_insecure_http`).
Zeitlimits des Gateways: 3 s Verbindungsaufbau, 10 s je Request. Weiterleitungen (3xx)
werden nicht verfolgt.

Geprüft am 22.12.2026 mit Docker Desktop: gleiche Maschine über `host.docker.internal`,
anderes Gerät über die LAN-Adresse, HTTPS mit lokaler CA und IP-SAN (ohne CA bzw. mit
falschem Namen wird die Verbindung abgelehnt). Unter Linux auf dem Raspberry Pi noch zu
bestätigen.

## Prüfwerkzeug für die Bot-Seite

```sh
python tools/check_bot_ingest.py --url http://127.0.0.1:8443 --token <Token> --gateway-id <ID>
python tools/check_bot_ingest.py --url https://hessenbot.lan:8443 --ca-file local-ca.pem --token … --gateway-id …
```

Sendet die Fixtures wie das Gateway und prüft 72 Einzelpunkte: ACK, Duplikat (200),
Konflikt (409), 401/403, 400/422, 413, verspätete ältere Revision, vier parallele
Warninstanzen, Enrichment, Empfängerstatus, Health, Antwortzeit. Nur
Python-Standardbibliothek; alles Gesendete trägt `mode = replay`.

## Kompatibilitätsregeln innerhalb von v1

1. Erweiterungen sind ausschließlich **additiv**: neue optionale Felder, `schema_version`
   steigt auf `1.1`, `1.2` …
2. Empfänger **müssen unbekannte Felder ignorieren**. Die Schemas lassen deshalb
   zusätzliche Eigenschaften zu, prüfen aber alle bekannten streng (Typ, Enum, Muster,
   Längen, Abhängigkeiten).
3. **Enum-Werte sind innerhalb von v1 abgeschlossen.** Ein neuer Wert ist eine
   inkompatible Änderung.
4. Inkompatible Änderungen bekommen eine neue Major-Version mit neuem Pfad (`/api/v2/…`).

## Festlegungen, die der Auftragstext offen lässt

Diese Punkte wurden bei der Umsetzung entschieden und sind mit dem Hessenbot-Team
abzustimmen:

| Punkt | Festlegung |
|---|---|
| IDs | `ensemble_id`, `other_ensemble_id`: 4 Hex-Ziffern groß, ohne Präfix; `ecc`: 2; `service_id`: 4 oder 8; `subchannel_id` und `incident_id`: Zahl |
| `location_codes` | Notation der Norm `Z<Zone>:<Hex-Ziffern>`, z. B. `Z1:92C`; Sub-Codes sind expandiert |
| `area.geometry` | nur `Polygon` oder `MultiPolygon` (ein Gebiet wird nie auf einen Punkt reduziert); bei `scope = ensemble` ist sie `null`, weil das Versorgungsgebiet nicht übertragen wird |
| `area.scope` | `ensemble` = ohne Location Codes signalisiert (TS 104 089, 6.2.4); `coded`; `unknown` |
| `warning.kind` | aus der Stage: Start, Repeat, Critical, Test → `alert`; Update → `update`; ohne Stage → `unknown` |
| `warning.test_status` | Stage 7 → `test`; sonst `actual`; nennt der Text die Meldung ausdrücklich Probe/Übung, obwohl die Signalisierung „echt“ sagt → `unknown` mit Hinweis |
| `revision` | zählt je `alert_id` für jedes Nicht-Enrichment-Ereignis hoch (auch `transmission_ended`) |
| Eine `alert_id` | = eine Alarmmeldung (Trigger … End). Folgemeldungen desselben Incidents sind neue `alert_id` mit gleichem `incident_id` |
| `source.decoder_commit` | additives optionales Feld |
| `evidence.raw_ref` | `gw:<gateway_id>:alert:<alert_id>` – opak, kein URL |
| `evidence.raw_sha256` | SHA-256 über die aneinandergehängten Roh-FIGs des Alert Sets der Revision |
| `receiver-status`: `ensemble_id`, `uptime_s` | additive optionale Felder |
| `processor.applied_rules` | additives optionales Feld für freigegebene Regel-IDs |
| Reihenfolge | Garantiert je `alert_id`; verschiedene Warninstanzen werden parallel zugestellt |
| Weiterleitung von Processor-Ergebnissen | Status `candidate`, `no_summary`, `over_budget` werden als `warning.enriched` übergeben (konfigurierbar), `error`/`unsupported` bleiben lokal |

## Hinweise in `evidence.notes`

Freitext für Menschen (Anzeige im Portal, Fehlersuche). Der Teil vor dem ersten
Doppelpunkt ist innerhalb von v1 stabil; der Rest kann sich ändern. Entscheidungen des Bots
stützen sich auf die strukturierten Felder.

| Präfix | Bedeutung |
|---|---|
| `transmission_ended_is_not_an_all_clear` | steht an jedem Ende einer Aussendung |
| `end_phase_not_observed` | Ende erschlossen, nicht beobachtet; Grund folgt (`heartbeat_after_missing_end`, `superseded_by_new_trigger`, `superseded_by_other_alert`) |
| `other_ensemble_reference` | Verweis auf einen Alarm in einem anderen Ensemble; kein Text, kein Ende beobachtbar |
| `joined_during_sustain` | Einstieg mitten in einer Meldung; Stage, IId und Gebiet nicht empfangen |
| `possible_continuation_of` | gefolgt von einer `alert_id`: könnte dieselbe Meldung sein wie diese frühere Instanz (lange Empfangslücke oder Neustart) |
| `alert_area_changed_or_completed` | Gebiet wurde vollständig oder hat sich geändert |
| `pre_trigger_sec` | Die Meldung wurde per Pre-trigger angekündigt (Sekundenwert des Sec-Felds) |
| `subchannel_shared_by_services`, `no_audio_service_for_subchannel`, `subchannel_not_in_mci` | Auffälligkeiten bei der Zuordnung Sub-Channel → Dienst |
| `content_hint` | Wortlaut im Text: `test_marker`, `negated_test_marker`, `all_clear_wording` – nur Hinweis, nie automatisch ausgewertet |
| `test_status_conflict`, `test_status_from_content` | Text nennt die Meldung Probe/Übung, Signalisierung sagt „echt“ |
| `dls_baseline_unknown`, `dls_baseline_uncertain` | Das Label vor dem Alarm war nicht bzw. nicht sicher bekannt; Vollständigkeit deshalb `unknown` |
| `journaline_association`, `journaline_baseline_unknown` | Journaline-Text ist nur zeitlich zugeordnet |
| `additional_text_source_archived` | eine weitere Textquelle liegt lokal vor, wurde aber nicht als Originaltext gewählt |
| `asa_function_test` | Die Meldung adressiert ausschließlich den veröffentlichten Test-Standort des bundesweiten ASA-Funktionstests (`1253-3513-3668` = `Z1:894095`, Paris). Signalisierte Werte wie `test_status` bleiben unverändert |
| `reception_omitted` | Der Block `reception` fehlt (`null`), weil ein Messwert des Decoders außerhalb des Vertragsbereichs lag; die Warnung selbst ist vollständig |
| `geometry_omitted`, `area_geometry_unavailable` | Geometrie fehlt (Größenlimit bzw. nicht berechenbar); die Location Codes sind vollständig |

## Stage-Werte (ETSI TS 104 089, Anhang E)

| `stage_raw` | Bedeutung | | `stage_raw` | Bedeutung |
|---|---|---|---|---|
| 0 | Level 1 Start | | 4 | Level 2 Start |
| 1 | Level 1 Update | | 5 | Level 2 Update |
| 2 | Level 1 Repeat | | 6 | Level 2 Repeat |
| 3 | Level 1 Critical | | 7 | Test |

## Fixtures

Alle Fixtures sind **synthetisch** und so gekennzeichnet (`"synthetic": true`). Sie sind
keine Aufzeichnung einer realen Aussendung.

| Fixture | Inhalt | Erwartete Ereignisse |
|---|---|---|
| `01-test-stage-with-text` | Test-Stage, gesamtes Ensemble, ein DLS-Label, mit Pre-trigger | observed, updated (partial), updated (complete), transmission_ended |
| `02-signal-without-text` | Level 1 Start mit Location Codes, kein Text | observed, transmission_ended |
| `03-text-arrives-later-multi-label` | Gebiet aus Anhang C der Norm, Text als Karussell aus drei Labels | observed, updated, updated, transmission_ended |
| `04-end-missed-reception-gap` | Empfangsverlust im Sustain, danach Heartbeat | observed, transmission_ended (`phase = unknown`) |
| `05-other-ensemble-reference` | nur OE-Verweis | observed |
| `06-update-stage-after-start` | Start- und später Update-Meldung desselben IId | je Meldung eine eigene `alert_id` |
| `07-heartbeat-only` | nur Heartbeat | keine |

Neu erzeugen: `python tools/make_fixtures.py`. Der Contract-Test verlangt, dass das Ergebnis
bytegleich bleibt (IDs und Zeitstempel eingeschlossen).

**Für den Hessenbot:** Die Dateien unter `fixtures/envelopes/` der Reihe nach an den Ingest
senden. Erwartet wird je Ereignis 201 mit gültigem ACK, bei Wiederholung 200 mit
`duplicate = true`. Die Tests in `tests/contract/test_contract.py` zeigen das gegen die
Referenz der Bot-Seite und lassen sich gegen einen realen Ingest richten.
