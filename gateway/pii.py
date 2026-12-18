"""PII detection and redaction.

Regex finds candidates, then a checksum or format rule decides if the
candidate is real. Checksums matter here: a random 12 digit order number
should not be treated as an Aadhaar, and a random 16 digit number should
not be treated as a card.

Detectors, in priority order (earlier wins when spans overlap):
  EMAIL, UPI, CARD (Luhn), AADHAAR (Verhoeff), PAN, IFSC, PHONE_IN
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ---------- checksums ----------

_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_VERHOEFF_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_check_digit(digits: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[(i + 1) % 8][int(ch)]]
    return str(_VERHOEFF_INV[c])


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


# ---------- detectors ----------

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
# UPI VPA: handle@psp, where the psp part has no dot (that is what separates it from an email)
UPI_RE = re.compile(r"(?<![\w.@-])[A-Za-z0-9][A-Za-z0-9._-]{1,63}@[A-Za-z]{2,32}\b(?![.@]\w)")
# Lookbehind: not preceded by a digit, or by "digit-" (part of a longer
# number). A plain [^\d-] lookbehind looked right but missed "UID-2345...".
CARD_RE = re.compile(r"(?<!\d)(?<!\d[-.])(?:\d[ -]?){12,18}\d(?![-.]?\d)")
AADHAAR_RE = re.compile(r"(?<!\d)(?<!\d[-.])[2-9]\d{3}([ .-]?)\d{4}\1\d{4}(?![-.]?\d)")
# 4th letter of a PAN encodes holder type (P person, C company, H HUF, ...)
PAN_RE = re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]\b", re.IGNORECASE)  # people type it lowercase too
IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
PHONE_RE = re.compile(
    r"(?<![\d+])(?:(?:\+|00)?91[ -]?|0)?"
    r"(?:[6-9]\d{4}[ -]?\d{5}|[6-9]\d{2}[ -]\d{3}[ -]\d{4})(?!\d)")


@dataclass(frozen=True)
class Finding:
    entity: str
    start: int
    end: int
    text: str


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _find_cards(text: str):
    for m in CARD_RE.finditer(text):
        d = _digits(m.group())
        if 13 <= len(d) <= 19 and luhn_valid(d):
            yield Finding("CARD", m.start(), m.end(), m.group())


def _find_aadhaar(text: str):
    for m in AADHAAR_RE.finditer(text):
        d = _digits(m.group())
        if len(d) == 12 and verhoeff_valid(d):
            yield Finding("AADHAAR", m.start(), m.end(), m.group())


def _simple(entity: str, rx: re.Pattern, upper: bool = False):
    def f(text: str):
        for m in rx.finditer(text):
            if upper and not m.group().isupper():
                continue
            yield Finding(entity, m.start(), m.end(), m.group())
    return f


def _find_upi(text: str):
    for m in UPI_RE.finditer(text):
        yield Finding("UPI", m.start(), m.end(), m.group())


DETECTORS = [
    ("EMAIL", _simple("EMAIL", EMAIL_RE)),
    ("UPI", _find_upi),
    ("CARD", _find_cards),
    ("AADHAAR", _find_aadhaar),
    ("PAN", _simple("PAN", PAN_RE)),
    ("IFSC", _simple("IFSC", IFSC_RE)),
    ("PHONE_IN", _simple("PHONE_IN", PHONE_RE)),
]


def detect(text: str) -> list[Finding]:
    """Return non-overlapping findings, earlier detectors taking priority."""
    taken: list[Finding] = []
    for _, fn in DETECTORS:
        for f in fn(text):
            if any(f.start < t.end and t.start < f.end for t in taken):
                continue
            taken.append(f)
    return sorted(taken, key=lambda f: f.start)


def redact(text: str) -> tuple[str, list[Finding]]:
    """Replace each finding with a typed placeholder like <AADHAAR_1>.

    The same value gets the same placeholder within one call, so the model can
    still tell "the same number appears twice" without seeing the number.
    """
    findings = detect(text)
    if not findings:
        return text, []
    counters: dict[str, int] = {}
    seen: dict[tuple[str, str], str] = {}
    out, last = [], 0
    for f in findings:
        key = (f.entity, _digits(f.text) or f.text.lower())
        if key not in seen:
            counters[f.entity] = counters.get(f.entity, 0) + 1
            seen[key] = f"<{f.entity}_{counters[f.entity]}>"
        out.append(text[last:f.start])
        out.append(seen[key])
        last = f.end
    out.append(text[last:])
    return "".join(out), findings
