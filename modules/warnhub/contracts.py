"""Gemeinsamer Schnittstellenvertrag (contracts/): Schemas laden und anwenden.

Das Verzeichnis contracts/ ist eine unveränderte Kopie aus dem Repository des
Gateways; der übernommene Stand steht in contracts.lock.json und wird in den
Tests geprüft. Maßgeblich ist das Schema, nicht der Auftragstext.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List

ENVELOPE = "urn:meshhessen:dab-warning:v1:warning-envelope"
RECEIVER_STATUS = "urn:meshhessen:dab-warning:v1:receiver-status"
INGEST_ACK = "urn:meshhessen:dab-warning:v1:ingest-ack"
PROCESSOR_RESPONSE = "urn:meshhessen:dab-warning:v1:processor-response"

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = REPO_ROOT / "contracts"
LOCK_FILE = Path(__file__).resolve().parent / "contracts.lock.json"


class Contracts:
    def __init__(self, directory: str | Path = DEFAULT_DIR) -> None:
        # jsonschema ist dieselbe Bibliothek, mit der das Gateway prüft: Beide
        # Seiten legen das Schema dadurch gleich aus.
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource

        self.dir = Path(directory)
        schemas = {}
        resources = []
        for path in sorted((self.dir / "schema").glob("*.schema.json")):
            schema = json.loads(path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
            schemas[schema["$id"]] = schema
            resources.append((schema["$id"], Resource.from_contents(schema)))
        if ENVELOPE not in schemas:
            raise FileNotFoundError(f"keine Vertragsschemas in {self.dir / 'schema'}")
        registry = Registry().with_resources(resources)
        self._validators = {
            schema_id: Draft202012Validator(schema, registry=registry)
            for schema_id, schema in schemas.items()
        }

    def errors(self, schema_id: str, instance: object, limit: int = 10) -> List[str]:
        """Verstöße als kurze Texte (Pfad: Meldung). Leer = gültig."""
        out: List[str] = []
        for error in self._validators[schema_id].iter_errors(instance):
            where = "/".join(str(p) for p in error.absolute_path) or "(root)"
            out.append(f"{where}: {error.message[:200]}")
            if len(out) >= limit:
                break
        return sorted(out)


def fixture_envelopes(directory: str | Path = DEFAULT_DIR) -> dict:
    """Name → Liste der Envelopes aus contracts/fixtures/envelopes."""
    out = {}
    for path in sorted((Path(directory) / "fixtures" / "envelopes").glob("*.json")):
        out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return out
