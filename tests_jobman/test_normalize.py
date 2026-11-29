from datetime import UTC, datetime, timedelta, timezone

import pytest

from jobman.normalize.dates import parse_datetime
from jobman.normalize.text import html_to_text
from jobman.normalize.urls import canonical_url

# ---------------------------------------------------------------- html_to_text (jobpilot.core.strip_html)


@pytest.mark.parametrize("value", [None, ""])
def test_html_to_text_empty(value: str | None) -> None:
    assert html_to_text(value) == ""


def test_html_to_text_paragraphs_and_breaks() -> None:
    assert html_to_text("<p>One</p><p>Two<br/>Three</p>") == "One\nTwo\nThree"


def test_html_to_text_list_items_become_bullets() -> None:
    assert html_to_text("<ul><li>Python</li><li>SQL</li></ul>") == "• Python\n\n• SQL"


def test_html_to_text_double_escaped_html() -> None:
    # Greenhouse returns HTML-escaped HTML in `content`.
    assert html_to_text("&lt;p&gt;Caf&amp;eacute; &amp;amp; Bar&lt;/p&gt;") == "Café & Bar"


def test_html_to_text_removes_script_and_style() -> None:
    assert html_to_text("<style>p{}</style><p>Hi</p><script>alert(1)</script>") == "Hi"


def test_html_to_text_collapses_whitespace_and_blank_lines() -> None:
    assert html_to_text("<div>a \t  b</div>\n\n\n\n<div>c</div>") == "a b\n\nc"


def test_html_to_text_headings_and_table_rows_break() -> None:
    assert (
        html_to_text("<h2>About</h2><table><tr><td>x</td></tr><tr><td>y</td></tr></table>") == "About\nx\ny"
    )


# ---------------------------------------------------------------- parse_datetime (jobpilot.core.to_iso)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1700000000, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)),
        (1700000000000, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)),
        (1700000000.5, datetime(2023, 11, 14, 22, 13, 20, 500000, tzinfo=UTC)),
        ("1700000000", datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)),
        ("1700000000000", datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)),
        ("2026-03-01T10:00:00Z", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        ("2026-03-01T10:00:00-05:00", datetime(2026, 3, 1, 15, 0, tzinfo=UTC)),
        ("2026-03-01T10:00:00.123+01:00", datetime(2026, 3, 1, 9, 0, 0, 123000, tzinfo=UTC)),
        ("2026-03-01", datetime(2026, 3, 1, tzinfo=UTC)),
        ("Sun, 01 Mar 2026 10:00:00 +0100", datetime(2026, 3, 1, 9, 0, tzinfo=UTC)),
        ("Sun, 01 Mar 2026 10:00:00 GMT", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        ("  2026-03-01T10:00:00Z  ", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
    ],
)
def test_parse_datetime_formats(value: object, expected: datetime) -> None:
    parsed = parse_datetime(value)
    assert parsed == expected
    assert parsed is not None
    assert parsed.utcoffset() == timedelta(0)


def test_parse_datetime_naive_defaults_to_utc() -> None:
    assert parse_datetime("2026-03-01T10:00:00") == datetime(2026, 3, 1, 10, 0, tzinfo=UTC)


def test_parse_datetime_naive_uses_documented_source_zone() -> None:
    cet = timezone(timedelta(hours=1))
    assert parse_datetime("2026-03-01T10:00:00", naive_tz=cet) == datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("value", [None, "", 0, True, False, "not a date", "2026-13-45", [], {}, 10**30])
def test_parse_datetime_unparseable_is_none(value: object) -> None:
    assert parse_datetime(value) is None


# ---------------------------------------------------------------- canonical_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://Boards.Greenhouse.IO/acme/jobs/1", "https://boards.greenhouse.io/acme/jobs/1"),
        ("https://jobs.lever.co/acme/abc#apply", "https://jobs.lever.co/acme/abc"),
        (
            "https://jobs.lever.co/acme/abc?lever-source=LinkedIn&lever-origin=applied",
            "https://jobs.lever.co/acme/abc",
        ),
        ("https://x.io/j?utm_source=a&UTM_Medium=b&id=7", "https://x.io/j?id=7"),
        ("https://x.io/j?gh_src=abc&gh_jid=123", "https://x.io/j?gh_jid=123"),
        ("https://x.io/j?b=2&a=1&ref=feed&source=x", "https://x.io/j?a=1&b=2"),
        ("https://x.io/j?fbclid=1&gclid=2&mc_cid=3&mc_eid=4&_hsenc=5&_hsmkt=6", "https://x.io/j"),
        ("https://x.io/Path/Case?Q=Keep", "https://x.io/Path/Case?Q=Keep"),
        ("https://x.io/j?empty=&a=1", "https://x.io/j?a=1&empty="),
    ],
)
def test_canonical_url(url: str, expected: str) -> None:
    assert canonical_url(url) == expected


def test_canonical_url_is_idempotent() -> None:
    once = canonical_url("https://X.io/j?utm_x=1&b=2&a=1#frag")
    assert canonical_url(once) == once
