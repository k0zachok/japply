"""Fixture scrubbing: e-mail addresses and phone numbers (ADR 0004, tests_jobman/fixtures/README.md)."""

import copy
from pathlib import Path

import pytest
from pydantic import JsonValue

from jobman.fixtures.scrub import (
    EMAIL_PLACEHOLDER,
    PHONE_PLACEHOLDER,
    PHONE_RE,
    ScrubCounts,
    scrub_json,
    scrub_text,
)
from tests_jobman.conftest import FIXTURES, load_fixture


def test_plain_address() -> None:
    assert scrub_text("write to jane.doe+jobs@acme-corp.co.uk today") == (
        f"write to {EMAIL_PLACEHOLDER} today",
        ScrubCounts(emails=1),
    )


def test_mailto_link_in_html() -> None:
    html = '<a href="mailto:talent.acquisition@storyblok.com">talent.acquisition@storyblok.com</a>'
    assert scrub_text(html) == (
        f'<a href="mailto:{EMAIL_PLACEHOLDER}">{EMAIL_PLACEHOLDER}</a>',
        ScrubCounts(emails=2),
    )


def test_domain_alone_is_not_an_address() -> None:
    text = "an email address ending in @storyblok.com"
    assert scrub_text(text) == (text, ScrubCounts())


def test_placeholders_are_neither_changed_nor_counted() -> None:
    text = f"{EMAIL_PLACEHOLDER} or {PHONE_PLACEHOLDER}"
    assert scrub_text(text) == (text, ScrubCounts())
    assert PHONE_RE.search(PHONE_PLACEHOLDER) is None


@pytest.mark.parametrize(
    ("text", "phone"),
    [
        ("+43 1 234 5678", None),
        ("0043 664 1234567", None),
        ("0664 1234567", None),
        ("+1 (415) 555-0100", None),
        ("Tel.: +43 (0)1 234 5678", "+43 (0)1 234 5678"),
        ("tel:+436641234567", "+436641234567"),
        ("0664/123 45 67", None),
        ("01 234 5678", None),
        ("(01) 234 5678", None),
        ("(0664) 123 4567", None),
        ("+43-1-234-5678", None),
        ("+44 20 7946 0958", None),
        ("0043 (0)664 1234567", None),
        ("Call +43 664 1234567.", "+43 664 1234567"),
    ],
)
def test_phone_positives(text: str, phone: str | None) -> None:
    expected = phone or text
    assert [m.group() for m in PHONE_RE.finditer(text)] == [expected]
    assert scrub_text(text) == (text.replace(expected, PHONE_PLACEHOLDER), ScrubCounts(phones=1))


@pytest.mark.parametrize(
    "text",
    [
        # ISO dates and timestamps
        "2026-11-29",
        "2026-11-29T08:00:00Z",
        "2026-11-29T08:00:00+01:00",
        "2026-11-29T08:00:00.000+00:00",
        # numeric ids and UUIDs
        "1732867200000",
        "4012345007",
        "0123456789",
        "3b79bee1-4a71-4808-a56c-85b655469f77",
        "00431234-5678-1234-5678-123456789012",
        # ids inside URLs
        "https://boards.greenhouse.io/x/jobs/4012345007?gh_jid=0043123456",
        "https://jobs.lever.co/unzer/0664-1234-5678",
        # salary amounts
        "60 000",
        "€50,000 - €70,000",
        "EUR 60 000 - 70 000",
        "€ 55.000 - 65.000",
        "EUR 4.000,00 brutto",
        "€60,000 \u2013 €80,000",  # en dash as in real postings
        "CHF 100 000 - 120 000",
        "+30 000 EUR bonus",
        # year ranges and other numbers
        "2020-2024",
        "2020 - 2024",
        "(2020) 2024",
        "(0) 1234",
        "01/02/2024",
        "05/2024",
        "05.11.2024",
        "10 000 000 users",
        "1 000 000",
        "+20% growth",
        "+ 3 years",
        "0.5 FTE",
        "version 2.10.0",
        "ISO 27001 / ISO 9001",
        "SAP S/4HANA 2023",
        PHONE_PLACEHOLDER,
    ],
)
def test_phone_negatives(text: str) -> None:
    assert PHONE_RE.search(text) is None
    assert scrub_text(text) == (text, ScrubCounts())


def test_scrub_json_recurses_into_values_only() -> None:
    value: JsonValue = {
        "a@b.example.com": "keep the key",
        "nested": [{"contact": "x@acme.com, +43 664 1234567"}, ["0664 1234567"]],
        "id": 4012345007,
        "flag": True,
        "none": None,
        "ratio": 0.5,
    }
    original = copy.deepcopy(value)
    scrubbed, counts = scrub_json(value)
    assert value == original  # input not mutated
    assert scrubbed == {
        "a@b.example.com": "keep the key",
        "nested": [{"contact": f"{EMAIL_PLACEHOLDER}, {PHONE_PLACEHOLDER}"}, [PHONE_PLACEHOLDER]],
        "id": 4012345007,
        "flag": True,
        "none": None,
        "ratio": 0.5,
    }
    assert counts == ScrubCounts(emails=1, phones=2)


COMMITTED_FIXTURES = sorted(FIXTURES.rglob("*.json"))


def test_fixture_glob_finds_the_committed_files() -> None:
    # An empty or broken glob would make the parametrized test below pass by running nothing.
    assert len(COMMITTED_FIXTURES) >= 6


@pytest.mark.parametrize(
    "path", COMMITTED_FIXTURES, ids=[p.relative_to(FIXTURES).as_posix() for p in COMMITTED_FIXTURES]
)
def test_committed_fixtures_are_already_scrubbed(path: Path) -> None:
    body = load_fixture(path.parent.name, path.stem)
    assert scrub_json(body) == (body, ScrubCounts())
