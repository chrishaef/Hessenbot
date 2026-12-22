"""Warnspeicher und Ingest für externe Warnquellen (erste Quelle: DAB+/ASA).

Aufbau:

  contracts.py  Laden und Anwenden der gemeinsamen JSON-Schemas (contracts/)
  db.py         SQLite-Speicher mit Migrationen (data/warnings.db)
  ingest.py     Annahme der Ereignisse eines Gateways (Auth, Schema, Idempotenz, ACK)
  listener.py   eigener HTTP(S)-Listener für den Ingest, getrennt vom Webportal
  geo.py        Gebiete: Zielregion, Überschneidung, Ortsnamen (alles offline)
  core.py       Verarbeitung: Warninstanz, Vorfall, Korrelation, Relevanz
  message.py    Funknachricht im Bytebudget, Prüfung von AUX-Kandidaten
  dispatch.py   Sendekandidaten, Betriebsmodi, Freigabe, Sendewarteschlange
  commands.py   Antworten für !warning aus dem lokalen Bestand
  admin.py      Seiten für das ACP
  hub.py        Verdrahtung und Start aus den Bot-Einstellungen

Das Paket liest die Bot-Einstellungen nicht beim Import. Alles ist ohne Funk
und ohne Internet testbar.
"""

API_VERSION = "v1"
TRANSPORT_DAB = "dab_asa"
TRANSPORT_ONLINE = "online"
