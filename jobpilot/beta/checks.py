"""Checks on a finished cover letter: statements the CV, the posting and the config do not support.
Findings are reported for review; the letter itself is never changed."""

from __future__ import annotations

import re
from collections.abc import Sequence

AVAILABILITY_PHRASES = (
    "verfügbar",
    "verfügbarkeit",
    "eintrittstermin",
    "eintritt",
    "ab sofort",
    "kurzfristig",
    "available immediately",
    "available from",
    "availability",
    "start date",
    "notice period",
    "can start",
)
_PHRASE = re.compile(
    r"(?<!\w)(?:" + "|".join(p.replace(" ", r"\s+") for p in AVAILABILITY_PHRASES) + r")(?!\w)", re.I
)
# 1.400.000 / 1,400,000 / 30.000 (also with an apostrophe or a non-breaking space), or plain digits; then an
# optional decimal part and percent sign. "03.2023" is read as 03 and 2023, not as a decimal.
_NUMBER = re.compile(
    r"(?P<whole>\d{1,3}(?:[.,'\u2019\u00a0\u202f]\d{3})+(?!\d)|\d+)"
    r"(?:[.,](?P<decimals>\d{1,2})(?![.,]?\d))?"
    r"(?P<percent>\s*(?:%|(?:prozent|percent)\b))?",
    re.I,
)


def check_letter(
    letter_text: str,
    cv_texts: Sequence[str],
    posting_text: str,
    expected_name: str,
    availability_configured: bool,
) -> list[str]:
    """The issues a person should look at before the letter is sent; empty if none were found."""
    issues: list[str] = []
    if not availability_configured:
        found = dict.fromkeys(" ".join(m[0].lower().split()) for m in _PHRASE.finditer(letter_text))
        issues += [f"availability not configured, but the letter says '{phrase}'" for phrase in found]
    lines = [line.strip() for line in letter_text.splitlines() if line.strip()]
    if not lines or lines[-1] != expected_name:
        issues.append(f"the letter does not end with the name '{expected_name}'")
    supported: set[str] = set()
    for text in (*cv_texts, posting_text):
        for value in _numbers(text):
            supported |= {value, value.rstrip("%")}  # "60" is covered by "60%", but not the reverse
    for value, written in _numbers(letter_text).items():
        if sum(c.isdigit() for c in value) >= 2 and value not in supported:
            issues.append(f"number '{written}' is neither in the CV nor in the posting")
    return issues


def _numbers(text: str) -> dict[str, str]:
    """Normalised number → how the text writes it first: '1.400.000' → 1400000, '93,5 %' → 93.5%."""
    numbers: dict[str, str] = {}
    for m in _NUMBER.finditer(text):
        value = re.sub(r"\D", "", m["whole"])
        if m["decimals"]:
            value += f".{m['decimals']}"
        numbers.setdefault(value + ("%" if m["percent"] else ""), m[0])
    return numbers
