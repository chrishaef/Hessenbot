"""Funknachricht aus einer Warninstanz bauen und AUX-Kandidaten prüfen.

Grundsätze:

- Das Budget gilt für die komplette Nachricht in UTF-8-Byte, mit Quelle,
  Kurz-ID, Kennzeichnung und Gebiet.
- Der amtliche Text wird nie verändert, nur Leerraum zusammengezogen. Passt er
  nicht, werden ganze Sätze vom Ende her weggelassen; die Nachricht heißt dann
  ausdrücklich "Teilinfo" und verweist auf den Volltext beim Bot. Mitten im
  Satz wird nie abgeschnitten.
- Fällt dabei ein Satz weg, der eine Verneinung, Bedingung, Ausnahme oder
  Zeitangabe enthält, gilt das als kritische Auslassung: Eine solche Nachricht
  geht nie automatisch raus.
- Nichts wird ergänzt: keine Warnstufe, keine Handlung, kein Ortsname aus
  eigener Deutung. Die Gebietsangabe ist als Signalisierung gekennzeichnet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from .util import sha256_hex, utf8_len

SOURCE_LABEL = "DAB/ASA"

# Wörter, die die Bedeutung eines Satzes tragen: Verneinung, Bedingung,
# Ausnahme, zeitliche oder räumliche Einschränkung.
CRITICAL_PATTERN = re.compile(
    r"\b(nicht|nie|niemals|kein|keine|keinen|keinem|keiner|keinesfalls|ohne|nur|außer|ausser|"
    r"ausgenommen|sofern|falls|wenn|solange|bis|ab|vor|nach|erst|sobald|verboten|untersagt|"
    r"vermeiden|meiden|[0-9]{1,2}[:.][0-9]{2}\s*uhr|[0-9]{1,2}\s*uhr)\b",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ0-9„\"(])")


# Zeichen, die in einer Funknachricht nichts verloren haben: Steuerzeichen (C0, C1), unsichtbare
# Zeichen der Breite null und Zeichen, die die Schreibrichtung umkehren. Sie tragen keinen Inhalt,
# können aber Anzeige und Protokolle der Empfänger stören oder Text verbergen.
_HIDDEN = re.compile(
    "[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]"
)


def normalize_text(text: Optional[str]) -> str:
    """Leerraum und Zeilenumbrüche zu einem Leerzeichen; Steuer- und unsichtbare Zeichen entfallen.

    Am Wortlaut ändert sich sonst nichts.
    """
    collapsed = " ".join((text or "").split())
    if _HIDDEN.search(collapsed):
        collapsed = " ".join(_HIDDEN.sub("", collapsed).split())
    return collapsed


def has_hidden_characters(text: Optional[str]) -> bool:
    """Enthält ein Text Steuerzeichen oder unsichtbare Zeichen (Leerraum und Zeilenumbrüche zählen nicht)?"""
    return bool(_HIDDEN.search(" ".join((text or "").split())))


def clip_bytes(text: str, max_bytes: int) -> str:
    """Text auf höchstens max_bytes UTF-8-Byte kürzen, ohne ein Zeichen zu zerteilen."""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")


def split_sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENTENCE_END.split(normalize_text(text)) if s.strip()]


def is_critical(sentence: str) -> bool:
    return bool(CRITICAL_PATTERN.search(sentence))


def marker_for(kind: str, test_status: str) -> str:
    if test_status == "test":
        return "TEST "
    if test_status == "unknown":
        return "TESTSTATUS UNKLAR "
    if kind == "all_clear":
        return "ENTWARNUNG "
    if kind == "update":
        return "UPDATE "
    return ""


def prefix_for(short_id: str, kind: str, test_status: str, partial: bool = False,
               source: str = SOURCE_LABEL) -> str:
    head = f"{source} {short_id}"
    if partial:
        head += " Teilinfo"
    return f"{head}: {marker_for(kind, test_status)}"


@dataclass
class Built:
    text: str = ""
    bytes: int = 0
    complete: bool = False
    reasons: List[str] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.text)

    @property
    def sha256(self) -> str:
        return sha256_hex(self.text)


def build(short_id: str, kind: str, test_status: str, original_text: Optional[str], area_label: str,
          max_bytes: int = 200, source: str = SOURCE_LABEL) -> Built:
    """Funknachricht im Budget. Ohne Text gibt es keine Nachricht."""
    body = normalize_text(original_text)
    if not body:
        return Built(reasons=["no_text"])
    area = f"{area_label}: " if area_label else ""
    full = f"{prefix_for(short_id, kind, test_status, source=source)}{area}{body}"
    if utf8_len(full) <= max_bytes:
        return Built(text=full, bytes=utf8_len(full), complete=True)

    # Zu lang: ganze Sätze behalten, solange sie passen.
    sentences = split_sentences(body)
    tail = f" Volltext: !warning {short_id}"
    head = f"{prefix_for(short_id, kind, test_status, partial=True, source=source)}{area}"
    kept: List[str] = []
    for sentence in sentences:
        attempt = head + " ".join(kept + [sentence]) + tail
        if utf8_len(attempt) > max_bytes:
            break
        kept.append(sentence)
    dropped = sentences[len(kept):]
    if not kept:
        return Built(reasons=["over_budget", "no_safe_minimum"], dropped=dropped)
    text = head + " ".join(kept) + tail
    reasons = ["partial"]
    if any(is_critical(s) for s in dropped):
        reasons.append("critical_omission")
    return Built(text=text, bytes=utf8_len(text), complete=False, reasons=reasons, dropped=dropped)


def build_signal_info(short_id: str, test_status: str, area_label: str, max_bytes: int = 200) -> Built:
    """Neutrale Mitteilung über ein Warnsignal ohne Text. Nur nach Freigabe durch den Betreiber."""
    area = area_label or "Gebiet unbekannt"
    text = (
        f"{prefix_for(short_id, 'alert', test_status)}Warnsignal ohne Text empfangen. "
        f"{area}. Inhalt nicht bekannt, Radio einschalten."
    )
    if utf8_len(text) > max_bytes:
        text = f"{prefix_for(short_id, 'alert', test_status)}Warnsignal ohne Text empfangen. Inhalt nicht bekannt."
    return Built(text=text, bytes=utf8_len(text), complete=True, reasons=["signal_info"])


def check_manual_text(text: str, short_id: str, kind: str, test_status: str, max_bytes: int = 200,
                      source: str = SOURCE_LABEL) -> List[str]:
    """Prüfung eines vom Betreiber bearbeiteten Textes. Leer = zulässig.

    Quelle, Kurz-ID und Kennzeichnung (Test, Update, Entwarnung) lassen sich
    durch Bearbeiten nicht entfernen.
    """
    problems: List[str] = []
    if has_hidden_characters(text):
        problems.append("Text enthält Steuerzeichen oder unsichtbare Zeichen")
    text = normalize_text(text)
    if not text:
        return ["Text ist leer"]
    if utf8_len(text) > max_bytes:
        problems.append(f"{utf8_len(text)} Byte, erlaubt sind {max_bytes}")
    if not (text.startswith(f"{source} {short_id}:") or text.startswith(f"{source} {short_id} Teilinfo:")):
        problems.append(f"Text muss mit „{source} {short_id}:“ beginnen")
    marker = marker_for(kind, test_status).strip()
    if marker and marker not in text:
        problems.append(f"Kennzeichnung „{marker}“ fehlt")
    return problems


def check_enrichment(processor: dict, *, current_revision: int, event_revision: int, text_sha256: Optional[str],
                     envelope_text_sha256: Optional[str], original_text: Optional[str], prefix_bytes: int,
                     max_bytes: int, allowed_methods: List[str]) -> List[str]:
    """Gründe, warum ein AUX-Kandidat nicht verwendet wird. Leer = formal gültig.

    Die Prüfungen sind mechanisch. Sie belegen nicht, dass die Kurzfassung
    inhaltlich stimmt; deshalb zählt zusätzlich die Freigabe der Methode.
    """
    reasons: List[str] = []
    if processor.get("status") != "candidate":
        reasons.append(f"status_{processor.get('status')}")
    if processor.get("input_revision") != event_revision:
        reasons.append("revision_mismatch")
    if event_revision != current_revision:
        reasons.append("stale_revision")
    if not text_sha256 or processor.get("input_sha256") != text_sha256 or envelope_text_sha256 != text_sha256:
        reasons.append("hash_mismatch")
    if processor.get("incomplete"):
        reasons.append("incomplete")
    if processor.get("critical_omissions"):
        reasons.append("critical_omissions")
    summary = processor.get("summary") or ""
    if not summary.strip():
        reasons.append("no_summary")
    elif "\n" in summary or "\r" in summary:
        reasons.append("format")
    declared = processor.get("summary_utf8_bytes")
    if summary and declared != utf8_len(summary):
        reasons.append("byte_count_wrong")
    if summary and utf8_len(summary) + prefix_bytes > max_bytes:
        reasons.append("over_budget")
    length = len(original_text or "")
    for span in processor.get("evidence_spans") or []:
        if not (0 <= span.get("start", -1) < span.get("end", -1) <= length):
            reasons.append("evidence_span_out_of_range")
            break
    method = str(processor.get("method") or "")
    ruleset = str(processor.get("ruleset_version") or "")
    if method not in allowed_methods and f"{method}@{ruleset}" not in allowed_methods:
        reasons.append("method_not_released")
    return reasons
