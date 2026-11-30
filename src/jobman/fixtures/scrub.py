"""Replace e-mail addresses and phone numbers in recorded JSON with placeholders (ADR 0004).

Pure functions: no I/O, the input is never mutated. Recruiter names are reviewed by hand, not here.
"""

import re
from dataclasses import dataclass
from typing import Final

from pydantic import JsonValue

EMAIL_PLACEHOLDER: Final = "redacted@example.invalid"
PHONE_PLACEHOLDER: Final = "+00 000 000000"

EMAIL_RE: Final = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Not preceded by a word char or URL/id punctuation; at least 8 digits ahead; then one of:
# "+" and 8-15 digits unseparated | "+"/"00", country code 1-9.., optional "(0)" group, separated groups |
# national "0" + 1-9 area code (optional parentheses), separator, a subscriber group of 3+ digits.
PHONE_RE: Final = re.compile(
    r"(?<![\w/=&?#.+-])"
    r"(?=\+?(?:[ ()./-]{0,2}\d){8})"
    r"(?:"
    r"\+[1-9]\d{7,14}"
    r"|(?:\+|00)[1-9]\d{0,2}(?:[ .-]?\(\d{1,4}\)\d{0,8})?(?:[ ./-]\d{1,8}){1,5}"
    r"|\(?0[1-9]\d{0,4}\)?[ /-]\d{3,8}(?:[ -]\d{2,8}){0,3}"
    r")"
    r"(?![\w/-])"
)


@dataclass(frozen=True, slots=True)
class ScrubCounts:
    emails: int = 0
    phones: int = 0

    def __add__(self, other: "ScrubCounts") -> "ScrubCounts":
        return ScrubCounts(emails=self.emails + other.emails, phones=self.phones + other.phones)


def _replace(pattern: re.Pattern[str], placeholder: str, text: str) -> tuple[str, int]:
    """Replace every match except the placeholder itself; return the text and the number replaced."""
    replaced = 0

    def substitute(match: re.Match[str]) -> str:
        nonlocal replaced
        if match.group() != placeholder:
            replaced += 1
        return placeholder

    return pattern.sub(substitute, text), replaced


def scrub_text(text: str) -> tuple[str, ScrubCounts]:
    """E-mail addresses first, then phone numbers."""
    text, emails = _replace(EMAIL_RE, EMAIL_PLACEHOLDER, text)
    text, phones = _replace(PHONE_RE, PHONE_PLACEHOLDER, text)
    return text, ScrubCounts(emails=emails, phones=phones)


def scrub_json(value: JsonValue) -> tuple[JsonValue, ScrubCounts]:
    """Scrub every string value (dict values and list items); keys and non-string values stay untouched."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, list):
        items: list[JsonValue] = []
        total = ScrubCounts()
        for item in value:
            scrubbed, counts = scrub_json(item)
            items.append(scrubbed)
            total += counts
        return items, total
    if isinstance(value, dict):
        obj: dict[str, JsonValue] = {}
        total = ScrubCounts()
        for key, item in value.items():
            obj[key], counts = scrub_json(item)
            total += counts
        return obj, total
    return value, ScrubCounts()
