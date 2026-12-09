"""A beta user's config.toml: loading, validation, and the config dict the reused prototype
functions expect."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..core import norm
from ..sources import REGISTRY
from .errors import BetaConfigError
from .filters import BUILTIN_TITLE_TERMS
from .workspace import Workspace

DEFAULT_PROVIDER = "openai"
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_MODEL = "gemini-3.5-flash"
COUNTRIES = ("DE", "AT")
DEFAULT_MIN_SCORE = 40  # postings scored below this get no documents
PROVIDERS = ("openai", "anthropic")

# Not available in beta mode: page scraping of karriere.at, and anything that reads a mailbox.
BLOCKED_SOURCES = {
    "karriere": "karriere.at scraping is disabled in beta mode",
    "email_alerts": "job-alert e-mails (mailbox access) are disabled in beta mode",
}
ADZUNA_ENV = ("JOBPILOT_ADZUNA_APP_ID", "JOBPILOT_ADZUNA_APP_KEY")
# Credentials never come from a file: these keys are refused wherever they appear.
SECRET_KEYS = frozenset(
    {"api_key", "key", "app_id", "app_key", "app_password", "password", "token", "secret"}
)

_ALLOWED = {
    "user": {
        "name",
        "cv_file",
        "city",
        "country",
        "german_level",
        "languages",
        "situation",
        "availability",
        "availability_de",
    },
    "search": {
        "target_roles",
        "keywords",
        "cities",
        "countries",
        "title_terms_extra",
        "keep_unknown_location",
    },
    "output": {"top_n", "min_score"},
    "llm": {"provider", "base_url", "model", "batch_size", "max_llm_calls"},
}


@dataclass(frozen=True)
class UserProfile:
    name: str
    cv_file: str
    city: str
    country: str
    german_level: str
    languages: tuple[str, ...]
    situation: str
    availability: str
    availability_de: str

    @property
    def english_level(self) -> str:
        for entry in self.languages:
            if entry.lower().startswith("english"):
                return entry[len("english") :].strip(" :-()") or entry
        return "not stated"


@dataclass(frozen=True)
class LLMSettings:
    provider: str = DEFAULT_PROVIDER
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    batch_size: int = 5
    max_llm_calls: int = 300


@dataclass(frozen=True)
class BetaSettings:
    user: UserProfile
    target_roles: tuple[str, ...]
    keywords: tuple[str, ...]
    cities: tuple[str, ...]
    countries: tuple[str, ...]
    top_n: int
    min_score: int
    llm: LLMSettings
    sources: dict[str, dict[str, object]] = field(default_factory=dict)
    companies: list[dict[str, object]] = field(default_factory=list)
    title_terms_extra: tuple[str, ...] = ()
    keep_unknown_location: bool = False

    @property
    def title_terms(self) -> tuple[str, ...]:
        """target_roles, keywords, the built-in expansion and title_terms_extra, without duplicates."""
        terms = self.target_roles + self.keywords + BUILTIN_TITLE_TERMS + self.title_terms_extra
        unique: dict[str, str] = {}
        for term in terms:
            if key := norm(term):
                unique.setdefault(key, term)
        return tuple(unique.values())

    @property
    def tailoring_reserve(self) -> int:
        """LLM calls kept back from scoring: one letter per top job plus one translation of the CV."""
        return self.top_n + 1

    def select_sources(
        self, env: Mapping[str, str]
    ) -> tuple[list[str], dict[str, dict[str, object]], list[str]]:
        """(source names to run, their [sources] config, reasons why enabled sources are skipped)."""
        names: list[str] = []
        cfgs: dict[str, dict[str, object]] = {}
        skipped: list[str] = []
        for name, conf in self.sources.items():
            if not conf.get("enabled", False):
                continue
            if name in BLOCKED_SOURCES:
                skipped.append(f"{name}: {BLOCKED_SOURCES[name]}")
                continue
            conf = dict(conf)
            if name == "adzuna":
                app_id, app_key = (env.get(v, "") for v in ADZUNA_ENV)
                if not (app_id and app_key):
                    skipped.append(f"adzuna: set {ADZUNA_ENV[0]} and {ADZUNA_ENV[1]} to use it")
                    continue
                conf.update(app_id=app_id, app_key=app_key)
            names.append(name)
            cfgs[name] = conf
        if self.companies:
            names.append("companies")
        return names, cfgs, skipped

    def to_prototype_cfg(
        self, ws: Workspace, cv_md: Path, out_dir: Path, sources: dict[str, dict[str, object]]
    ) -> dict[str, object]:
        """The config shape sources.py, match.py and tailor.py read. Every path points into the workspace;
        auto-apply and alert e-mails are off."""
        u = self.user
        languages = f"Languages: {', '.join(u.languages)}." if u.languages else ""
        return {
            "_path": str(ws.config),
            "profile": {
                "name": u.name,
                "cv_file": str(cv_md),
                "target_roles": list(self.target_roles),
                "skills": list(self.keywords),
                "german_level": u.german_level,
                "english_level": u.english_level,
                "city": u.city,
                "situation": " ".join(filter(None, [u.situation, languages])),
                "availability": u.availability,
                "availability_de": u.availability_de,
                # used for student jobs; without them tailor.availability() would fall back to its own default
                "availability_student": u.availability,
                "availability_student_de": u.availability_de,
            },
            "search": {"keywords": list(self.keywords or self.target_roles), "max_days_old": 30},
            "sources": {**sources, "email_alerts": {"enabled": False}},
            "companies": list(self.companies),
            "llm": {"provider": self.llm.provider, "model": self.llm.model, "base_url": self.llm.base_url},
            "apply": {"enabled": False, "answers": {"city": u.city, "country": u.country}},
            "app": {"db_file": str(ws.db), "applications_dir": str(out_dir)},
        }


def load_settings(ws: Workspace) -> BetaSettings:
    try:
        with open(ws.config, "rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise BetaConfigError(f"{ws.config}: {e}") from e
    return parse_settings(raw)


def parse_settings(raw: dict[str, object]) -> BetaSettings:
    unknown = set(raw) - set(_ALLOWED) - {"sources", "companies"}
    if unknown:
        raise BetaConfigError(f"unknown section(s): {', '.join(sorted(unknown))}")
    _refuse_secrets(raw, "")
    user, search, output, llm = (_table(raw, name) for name in ("user", "search", "output", "llm"))
    for name, table in (("user", user), ("search", search), ("output", output), ("llm", llm)):
        extra = set(table) - _ALLOWED[name]
        if extra:
            raise BetaConfigError(f"[{name}]: unknown key(s) {', '.join(sorted(extra))}")

    profile = UserProfile(
        name=_str(user, "user.name", required=True),
        cv_file=_str(user, "user.cv_file", required=True),
        city=_str(user, "user.city"),
        country=_str(user, "user.country"),
        german_level=_str(user, "user.german_level") or "B1",
        languages=_str_list(user, "user.languages"),
        situation=_str(user, "user.situation"),
        availability=_str(user, "user.availability"),
        availability_de=_str(user, "user.availability_de"),
    )
    roles = _str_list(search, "search.target_roles")
    if not roles:
        raise BetaConfigError("search.target_roles must list at least one role")
    countries = tuple(c.upper() for c in _str_list(search, "search.countries")) or COUNTRIES
    bad = [c for c in countries if c not in COUNTRIES]
    if bad:
        raise BetaConfigError(
            f"search.countries: only {', '.join(COUNTRIES)} are supported, got {', '.join(bad)}"
        )
    llm_settings = LLMSettings(
        provider=_str(llm, "llm.provider") or DEFAULT_PROVIDER,
        base_url=_str(llm, "llm.base_url") or DEFAULT_BASE_URL,
        model=_str(llm, "llm.model") or DEFAULT_MODEL,
        batch_size=_int(llm, "llm.batch_size", 5, 1, 20),
        max_llm_calls=_int(llm, "llm.max_llm_calls", 300, 1, 5000),
    )
    if llm_settings.provider not in PROVIDERS:
        raise BetaConfigError(f"llm.provider must be one of {', '.join(PROVIDERS)} (billed API only)")

    sources = _table(raw, "sources")
    source_cfgs: dict[str, dict[str, object]] = {}
    for name, conf in sources.items():
        if name not in REGISTRY and name not in BLOCKED_SOURCES:
            raise BetaConfigError(f"[sources.{name}]: unknown source (known: {', '.join(sorted(REGISTRY))})")
        if not isinstance(conf, dict):
            raise BetaConfigError(f"[sources.{name}] must be a table")
        source_cfgs[name] = conf
    companies = raw.get("companies", [])
    if not isinstance(companies, list) or not all(
        isinstance(c, dict) and c.get("ats") and c.get("slug") for c in companies
    ):
        raise BetaConfigError("[[companies]] entries need ats and slug")

    return BetaSettings(
        user=profile,
        target_roles=roles,
        keywords=_str_list(search, "search.keywords"),
        cities=_str_list(search, "search.cities"),
        countries=countries,
        top_n=_int(output, "output.top_n", 15, 1, 100),
        min_score=_int(output, "output.min_score", DEFAULT_MIN_SCORE, 0, 100),
        llm=llm_settings,
        sources=source_cfgs,
        companies=companies,
        title_terms_extra=_title_terms_extra(search),
        keep_unknown_location=_bool(search, "search.keep_unknown_location"),
    )


def _refuse_secrets(node: object, where: str) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            here = f"{where}.{k}" if where else k
            if k in SECRET_KEYS:
                raise BetaConfigError(
                    f"{here}: keys and passwords are never read from files; "
                    "use the environment variables described in users/README.md"
                )
            _refuse_secrets(v, here)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _refuse_secrets(v, f"{where}[{i}]")


def _table(raw: dict[str, object], name: str) -> dict[str, object]:
    t = raw.get(name, {})
    if not isinstance(t, dict):
        raise BetaConfigError(f"[{name}] must be a table")
    return t


def _str(t: dict[str, object], key: str, required: bool = False) -> str:
    v = t.get(key.rsplit(".", 1)[-1], "")
    if not isinstance(v, str):
        raise BetaConfigError(f"{key} must be a string")
    if required and not v.strip():
        raise BetaConfigError(f"{key} is required")
    return v.strip()


def _str_list(t: dict[str, object], key: str) -> tuple[str, ...]:
    v = t.get(key.rsplit(".", 1)[-1], [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise BetaConfigError(f"{key} must be a list of strings")
    return tuple(x.strip() for x in v if x.strip())


def _title_terms_extra(search: dict[str, object]) -> tuple[str, ...]:
    raw = search.get("title_terms_extra", [])
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise BetaConfigError("search.title_terms_extra must be a list of non-empty strings")
    return tuple(x.strip() for x in raw)


def _bool(t: dict[str, object], key: str) -> bool:
    v = t.get(key.rsplit(".", 1)[-1], False)
    if not isinstance(v, bool):
        raise BetaConfigError(f"{key} must be true or false")
    return v


def _int(t: dict[str, object], key: str, default: int, lo: int, hi: int) -> int:
    v = t.get(key.rsplit(".", 1)[-1], default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise BetaConfigError(f"{key} must be a whole number from {lo} to {hi}")
    return v
