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


def country_of(location: str) -> Country:
    """DE, AT, other, or unknown (empty or unrecognised). The earliest place named wins."""
    loc = _padded(location)
    if not loc.strip():
        return "unknown"
    best: tuple[int, Country] | None = None
    for country, places in _PLACES.items():
        for place in places:
            i = loc.find(_padded(place))
            if i >= 0 and (best is None or i < best[0]):
                best = (i, country)
    if best:
        return best[1]
    return _CODES.get(loc.split()[-1], "unknown")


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


def drop_reason(
    title: str, location: str, title_terms: Iterable[str], countries: Iterable[str], cities: Iterable[str]
) -> str | None:
    """None if the posting goes on to scoring, else why it was dropped."""
    if not title_matches(title, title_terms):
        return TITLE_REASON
    if country_of(location) in tuple(countries) or _mentions(location, cities):
        return None
    return f"location '{location or '(none)'}' is not in {'/'.join(countries)} or one of your cities"
