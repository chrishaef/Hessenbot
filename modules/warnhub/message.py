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
- Ein AUX-Kurztext kann aus mehreren Funknachrichten bestehen (processor.parts).
  Jede bekommt Quelle, Kurz-ID, Kennzeichnung und Zähler vorangestellt
  ("DAB W7F2 1/2: ..."). An den Nachrichten selbst ändert der Bot nichts; passt
  eine mit Präfix nicht ins Budget, wird das ganze Ergebnis nicht gesendet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from .config import aux_method_key, split_aux_methods
from .util import sha256_hex, utf8_len

SOURCE_LABEL = "DAB/ASA"
# Quelle in den Nachrichten eines mehrteiligen Kurztextes. Kürzer als SOURCE_LABEL, damit das
# längste übliche Präfix ("DAB W7F2 TEST 4/4+: ", 20 Byte) in die Reserve des Gateways passt
# (aux.reserved_utf8_bytes, Voreinstellung 20). Reserve und Präfix müssen zusammenpassen.
PARTS_SOURCE_LABEL = "DAB"
INCOMPLETE_MARK = "+"

# Gründe, aus denen ein AUX-Ergebnis als unvollständig gilt, und Gründe, aus denen es nur von
# Hand freigegeben werden kann. Alle anderen Gründe schließen die Verwendung aus.
INCOMPLETE_REASONS = ("status_over_budget", "incomplete", "critical_omissions", "parts_needed")
REVIEW_REASONS = ("method_not_released", "model_generated")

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


def part_prefix(short_id: str, kind: str, test_status: str, part: int, total: int, incomplete: bool = False,
                source: str = PARTS_SOURCE_LABEL) -> str:
    """Präfix einer Nachricht eines mehrteiligen Kurztextes: Quelle, Kurz-ID, Kennzeichnung, Zähler.

    Die Kennzeichnung ist dieselbe, die eine einzelne Nachricht trüge (TEST, TESTSTATUS UNKLAR,
    ENTWARNUNG, UPDATE), und steht in jeder Nachricht: Jede wird für sich gelesen. Ein
    unvollständiges Ergebnis trägt in jeder Nachricht ein "+" am Zähler.
    """
    mark = INCOMPLETE_MARK if incomplete else ""
    return f"{source} {short_id} {marker_for(kind, test_status)}{part}/{total}{mark}: "


def build_parts(short_id: str, kind: str, test_status: str, parts: List[str], incomplete: bool = False,
                source: str = PARTS_SOURCE_LABEL) -> List[str]:
    """Die fertigen Funknachrichten eines mehrteiligen Kurztextes, in der gelieferten Reihenfolge.

    Die Teile werden nicht verändert: nicht gekürzt, nicht zusammengelegt, nicht umsortiert.
    """
    total = len(parts)
    return [part_prefix(short_id, kind, test_status, number, total, incomplete, source) + part
            for number, part in enumerate(parts, 1)]


def result_messages(processor: dict) -> List[str]:
    """Die Nachrichten eines AUX-Ergebnisses: parts, wenn die Liste nicht leer ist, sonst summary allein."""
    parts = processor.get("parts")
    if isinstance(parts, list) and parts:
        return [part if isinstance(part, str) else "" for part in parts]
    summary = processor.get("summary")
    return [summary] if isinstance(summary, str) and summary else []


def part_format_problem(part: str) -> bool:
    """Eine Nachricht eines mehrteiligen Kurztextes muss unverändert sendbar sein.

    Der Bot ändert an ihr nichts. Zeilenumbrüche, Steuerzeichen, unsichtbare Zeichen und
    Leerraum am Rand werden deshalb nicht entfernt, sondern führen zur Ablehnung des Ergebnisses.
    """
    return part != part.strip() or any(c in part for c in "\n\r\t\v\f") or bool(_HIDDEN.search(part))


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
                     max_bytes: int, allowed_methods: List[str], max_parts: int = 4, short_id: str = "",
                     kind: str = "alert", test_status: str = "actual") -> List[str]:
    """Gründe, warum ein AUX-Kandidat nicht verwendet wird. Leer = formal gültig.

    Die Prüfungen sind mechanisch. Sie belegen nicht, dass die Kurzfassung
    inhaltlich stimmt; deshalb zählt zusätzlich die Freigabe der Methode.

    Besteht das Ergebnis aus mehreren Nachrichten, wird jede einzeln geprüft: mit dem Präfix,
    das der Bot ihr voranstellt (short_id, kind, test_status), gegen max_bytes. Auf die
    Prüfung des Gateways verlässt sich der Bot nicht. Die Gründe aus INCOMPLETE_REASONS
    heißen "unvollständig", die aus REVIEW_REASONS "nur von Hand"; jeder andere Grund
    schließt die Verwendung aus.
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
    messages = result_messages(processor)
    needed = processor.get("parts_needed")
    if isinstance(needed, int) and not isinstance(needed, bool) and needed > max(1, len(messages)):
        reasons.append("parts_needed")
    summary = processor.get("summary") or ""
    if not summary.strip():
        reasons.append("no_summary")
    elif "\n" in summary or "\r" in summary:
        reasons.append("format")
    declared = processor.get("summary_utf8_bytes")
    if summary and declared != utf8_len(summary):
        reasons.append("byte_count_wrong")
    parts = processor.get("parts")
    if isinstance(parts, list) and parts:
        if parts[0] != processor.get("summary"):
            reasons.append("parts_summary_mismatch")
        if any(not isinstance(part, str) or not part.strip() for part in parts):
            reasons.append("empty_part")
    if len(messages) > max_parts:
        reasons.append("too_many_parts")
    if len(messages) > 1:
        if any(part_format_problem(part) for part in messages) and "format" not in reasons:
            reasons.append("format")
        incomplete = any(reason in INCOMPLETE_REASONS for reason in reasons)
        if any(utf8_len(text) > max_bytes
               for text in build_parts(short_id, kind, test_status, messages, incomplete)):
            reasons.append("part_over_budget")
    elif summary and utf8_len(summary) + prefix_bytes > max_bytes:
        reasons.append("over_budget")
    length = len(original_text or "")
    for span in processor.get("evidence_spans") or []:
        if not (0 <= span.get("start", -1) < span.get("end", -1) <= length):
            reasons.append("evidence_span_out_of_range")
            break
    # Zugelassen ist ein Verfahren nur über processor_id, method und ruleset_version zusammen.
    released, _legacy = split_aux_methods(allowed_methods)
    names = [processor.get("processor_id"), processor.get("method"), processor.get("ruleset_version")]
    if not all(isinstance(name, str) and name.strip() for name in names) \
            or aux_method_key(*(name.strip() for name in names)) not in released:
        reasons.append("method_not_released")
    # Hat ein Sprachmodell mitgewirkt, gilt nur Schatten oder Freigabe von Hand, gleich was zugelassen ist.
    if processor.get("model_id") is not None:
        reasons.append("model_generated")
    return reasons
