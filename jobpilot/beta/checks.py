"""Checks on model-written documents. In a finished cover letter: statements the CV, the posting and the
config do not support; they are reported for review and the letter is never changed. In a CV translation:
missing parts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal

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
MIN_TRANSLATION_LENGTH = 0.7  # of the original
BULLET_TOLERANCE = 0.1
UNITS = {
    **dict.fromkeys(("k", "tsd", "tausend", "thousand"), 1_000),
    **dict.fromkeys(("m", "mio", "million", "millionen", "millions"), 1_000_000),
    **dict.fromkeys(("mrd", "milliarde", "milliarden", "billion", "billions"), 1_000_000_000),
}
# 1.400.000 / 1,400,000 / 30.000 (also with an apostrophe or a non-breaking space), or plain digits; then an
# optional decimal part and a unit or percent sign. "03.2023" is read as 03 and 2023, not as a decimal.
# k and M must touch the number, and M must be a capital: "5 m" is a length.
_NUMBER = re.compile(
    r"(?P<whole>\d{1,3}(?:[.,'\u2019\u00a0\u202f]\d{3})+(?!\d)|\d+)"
    r"(?:[.,](?P<decimals>\d{1,2})(?![.,]?\d))?"
    r"(?:(?P<short>k|(?-i:M))(?!\w)"
    r"|\s*(?P<word>" + "|".join(u for u in UNITS if len(u) > 1) + r")(?!\w)"
    r"|(?P<percent>\s*(?:%|(?:prozent|percent)\b)))?",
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
    supported: set[tuple[Decimal, bool]] = set()
    for text in (*cv_texts, posting_text):
        for value, percent in _numbers(text):
            supported |= {(value, percent), (value, False)}  # "60" is covered by "60%", but not the reverse
    for (value, percent), written in _numbers(letter_text).items():
        checked = value >= 10 or sum(c.isdigit() for c in written) >= 2  # "5 Teams" is not worth a look
        if checked and (value, percent) not in supported:
            issues.append(f"number '{written}' is neither in the CV nor in the posting")
    return issues


def translation_problem(source: str, translation: str) -> str | None:
    """Why a translated Markdown CV looks incomplete compared with its source; None if it looks complete."""
    sections, translated_sections = _count_lines(source, "## "), _count_lines(translation, "## ")
    if translated_sections != sections:
        return f"it has {translated_sections} of {sections} sections"
    bullets, translated_bullets = _count_lines(source, "- "), _count_lines(translation, "- ")
    if abs(translated_bullets - bullets) > bullets * BULLET_TOLERANCE:
        return f"it has {translated_bullets} bullet points instead of {bullets}"
    if len(translation) < len(source) * MIN_TRANSLATION_LENGTH:
        return f"it has {len(translation) / len(source):.0%} of the original's length"
    return None


def _count_lines(text: str, marker: str) -> int:
    return sum(line.startswith(marker) for line in text.splitlines())


def _numbers(text: str) -> dict[tuple[Decimal, bool], str]:
    """(value, is it a percentage) → how the text writes it first: '1,4 Mio' → (1400000, False)."""
    numbers: dict[tuple[Decimal, bool], str] = {}
    for m in _NUMBER.finditer(text):
        value = Decimal(f"{re.sub(r'\D', '', m['whole'])}.{m['decimals'] or 0}")
        if unit := m["short"] or m["word"]:
            value *= UNITS[unit.lower()]
        numbers.setdefault((value, bool(m["percent"])), m[0])
    return numbers
