"""Cheap pre-filter, run before any LLM call: title keywords and location
(country DE/AT or a configured city)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from ..core import norm

Country = Literal["DE", "AT", "other", "unknown"]

_PLACES: dict[Country, tuple[str, ...]] = {
    "AT": (
        "austria",
        "österreich",
        "oesterreich",
        "wien",
        "vienna",
        "graz",
        "linz",
        "salzburg",
        "innsbruck",
        "klagenfurt",
        "villach",
        "wels",
        "st pölten",
        "sankt pölten",
        "st poelten",
        "dornbirn",
        "steyr",
        "feldkirch",
        "bregenz",
        "leoben",
        "krems",
        "eisenstadt",
        "wiener neustadt",
        "mödling",
        "schwechat",
        "niederösterreich",
        "niederoesterreich",
        "lower austria",
        "oberösterreich",
        "oberoesterreich",
        "upper austria",
        "steiermark",
        "styria",
        "tirol",
        "tyrol",
        "kärnten",
        "kaernten",
        "carinthia",
        "vorarlberg",
        "burgenland",
    ),
    "DE": (
        "germany",
        "deutschland",
        "berlin",
        "hamburg",
        "münchen",
        "muenchen",
        "munich",
        "köln",
        "koeln",
        "cologne",
        "frankfurt",
        "stuttgart",
        "düsseldorf",
        "duesseldorf",
        "dortmund",
        "essen",
        "leipzig",
        "bremen",
        "dresden",
        "hannover",
        "hanover",
        "nürnberg",
        "nuernberg",
        "nuremberg",
        "duisburg",
        "bochum",
        "wuppertal",
        "bielefeld",
        "bonn",
        "münster",
        "muenster",
        "mannheim",
        "karlsruhe",
        "augsburg",
        "wiesbaden",
        "aachen",
        "kiel",
        "freiburg",
        "heidelberg",
        "darmstadt",
        "potsdam",
        "mainz",
        "regensburg",
        "ingolstadt",
        "erlangen",
        "jena",
        "walldorf",
        "braunschweig",
        "ulm",
        "würzburg",
        "rostock",
        "bayern",
        "bavaria",
        "baden württemberg",
        "nordrhein westfalen",
        "north rhine westphalia",
        "sachsen",
        "saxony",
        "niedersachsen",
        "lower saxony",
        "hessen",
        "hesse",
    ),
    "other": (
        "switzerland",
        "schweiz",
        "zürich",
        "zurich",
        "basel",
        "bern",
        "geneva",
        "genf",
        "united kingdom",
        "england",
        "london",
        "ireland",
        "dublin",
        "france",
        "paris",
        "netherlands",
        "amsterdam",
        "belgium",
        "brussels",
        "spain",
        "madrid",
        "barcelona",
        "portugal",
        "lisbon",
        "italy",
        "milan",
        "rome",
        "poland",
        "warsaw",
        "krakow",
        "czech",
        "prague",
        "praha",
        "hungary",
        "budapest",
        "slovakia",
        "bratislava",
        "romania",
        "bucharest",
        "sweden",
        "stockholm",
        "denmark",
        "copenhagen",
        "norway",
        "oslo",
        "finland",
        "helsinki",
        "usa",
        "united states",
        "canada",
        "india",
        "singapore",
        "japan",
        "australia",
        "brazil",
        "mexico",
        "latam",
        "americas",
        "north america",
        "apac",
        "nederland",
        "utrecht",
        "noord holland",
        "zuid holland",
        "gelderland",
        "noord brabant",
        "overijssel",
        "friesland",
        "groningen",
        "drenthe",
        "zeeland",
        "flevoland",
        "limburg",
    ),
}
# Two-letter codes count only as the last word ("Berlin, DE"), so "Rio de Janeiro" is not Germany.
_CODES: dict[str, Country] = {
    "de": "DE",
    "at": "AT",
    **{
        c: "other"
        for c in (
            "ch",
            "uk",
            "gb",
            "fr",
            "nl",
            "be",
            "es",
            "pt",
            "it",
            "pl",
            "cz",
            "hu",
            "sk",
            "ro",
            "se",
            "dk",
            "no",
            "fi",
            "us",
            "ca",
            "in",
        )
    },
}


def _padded(text: str) -> str:
    return f" {norm(text)} "


def _named(location: str) -> list[tuple[int, Country]]:
    """Every place named in the location with its position, earliest first. A trailing two-letter
    code ("Elsbethen, AT") counts only when no place is named."""
    loc = _padded(location)
    found = [
        (i, country)
        for country, places in _PLACES.items()
        for place in places
        if (i := loc.find(_padded(place))) >= 0
    ]
    if not found and (code := _CODES.get(loc.split()[-1] if loc.strip() else "")):
        found = [(0, code)]
    return sorted(found)


def countries_in(location: str) -> frozenset[str]:
    """Every country the location names ("Budapest, Vienna" is other and AT); empty if none is recognised."""
    return frozenset(country for _, country in _named(location))


def country_of(location: str, preferred: Iterable[str] = ()) -> Country:
    """DE, AT, other, or unknown (empty or unrecognised). If any named place is in a preferred country, the
    earliest of those wins ("Budapest, Vienna" is AT for an AT user); otherwise the earliest place named."""
    named = _named(location)
    wanted = set(preferred)
    return next((c for _, c in named if c in wanted), named[0][1] if named else "unknown")


BUILTIN_TITLE_TERMS: tuple[str, ...] = (
    "data",
    "daten",
    "analytics",
    "python",
    "softwareentwickl",
    "software engineer",
    "software developer",
    "entwickler",
    "dateningenieur",
    "ki ingenieur",
    "machine learning",
    "mlops",
    "ai",
    "ki",
    "ml",
)
"""Title terms added to every user's target_roles and keywords. Intentionally broad: the title rule only
removes obvious misses, and the LLM scoring is the real relevance filter."""

SHORT_TERM = 3  # terms up to this many characters match on word boundaries only ("ai" is not "maintenance")
REMOTE_MARKERS = ("remote", "remote job", "homeoffice", "home office")
TITLE_REASON = "title matches no target role or keyword"


def _mentions(text: str, terms: Iterable[str]) -> bool:
    """Whole-word match, so "Ulm" is not "Ulmen"."""
    t = _padded(text)
    return any((n := norm(term)) and f" {n} " in t for term in terms)


def title_matches(title: str, terms: Iterable[str]) -> bool:
    """Terms longer than SHORT_TERM match as parts of the normalised title ("entwickler" in
    "Softwareentwickler"); shorter ones match whole words only ("html" is not "ml")."""
    t = _padded(title)
    return any((n := norm(term)) and (f" {n} " if len(n) <= SHORT_TERM else n) in t for term in terms)


def _unplaced(location: str) -> bool:
    """No location at all, or only a remote marker."""
    return norm(location) in ("", *REMOTE_MARKERS)


def drop_reason(
    title: str,
    location: str,
    title_terms: Iterable[str],
    countries: Iterable[str],
    cities: Iterable[str],
    keep_unknown: bool = False,
) -> str | None:
    """None if the posting goes on to scoring, else why it was dropped. The location passes if it names
    any of the countries, one of the cities, or (with keep_unknown) nothing but a remote marker."""
    if not title_matches(title, title_terms):
        return TITLE_REASON
    countries = tuple(countries)
    if (
        not set(countries).isdisjoint(countries_in(location))
        or _mentions(location, cities)
        or (keep_unknown and _unplaced(location))
    ):
        return None
    return f"location '{location or '(none)'}' is not in {'/'.join(countries)} or one of your cities"
