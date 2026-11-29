# ADR 0002: Canonical job model

- Status: Proposed
- Date: 2026-11-29
- Related: [0001 ingestion architecture](0001-ingestion-architecture.md), [0004 storage and runtime](0004-storage-and-runtime.md)

## Context

The prototype's `Job` dataclass (`jobpilot/core.py`) has free-text `location`, `salary` and
`employment_hint`, a boolean `remote`, and `posted_at` as an ISO string. It was built for Vienna: location
fit is a Vienna postcode regex plus a commute list, remote eligibility is string matching against region
words, and the salary is pre-formatted with a euro sign. None of this works internationally, and matching,
filtering and dedup all need structured data.

schema.org `JobPosting` is what employers already publish (JSON-LD on career pages, used by search engines),
and several ATS APIs map closely to it. Aligning with it makes the JSON-LD connector nearly a direct mapping
and gives every field a documented meaning.

Known data facts that the model must represent (from the prototype and its sources):

- One posting can have several locations (Ashby `secondaryLocations`, Personio `additionalOffices`, Lever
  `allLocations`).
- Remote jobs are often restricted to regions ("Remote, Europe", "EMEA", "US only", time zones).
- Salary may be structured (Adzuna, Himalayas, Jobicy min/max with currency) or only in text. In Austria
  salaries are usually stated as **monthly gross** with **14 payments a year**, often as a legal minimum with
  "Überzahlung möglich" (overpayment possible).
- Employment type is free text in many languages (`Vollzeit`, `Teilzeit`, `Werkstudent`, `Praktikum`,
  `full_time`); DACH program types (working student, thesis, trainee, apprenticeship) have no schema.org value.
- Required language level matters (the prototype flags "fluent German" and penalises it).
- Titles carry gender markers (`(m/w/d)`, `(all genders)`) that must be removed for comparison.
- Dates arrive as unix seconds or milliseconds, ISO 8601 with or without offset, or RFC 822.
- Greenhouse exposes both `first_published` and `updated_at`; the prototype used `updated_at or
  first_published`, which makes edited jobs look new.

## Decision

### Two layers: posting and job

- **`JobPosting`**: one record per source item (one Greenhouse job, one Adzuna result). Output of a
  connector's pure `normalize()`. Immutable value object, no lifecycle.
- **`PostingRecord`**: the stored posting = `JobPosting` + identity + lifecycle + provenance.
- **`Job`**: a dedup cluster of one or more postings that describe the same real vacancy, with a
  representative posting. Matching and the product UI work on `Job`.

### Pydantic v2 model (normative sketch)

Codes are validated against ISO lists. `pydantic-extra-types` (with `pycountry`) provides `CountryAlpha2`,
`LanguageAlpha2` and `ISO4217`; if their exact API differs at implementation time, equivalent constrained
types validated against `pycountry` are used instead. All datetimes are timezone-aware and converted to UTC.

```python
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, model_validator
from pydantic_extra_types.country import CountryAlpha2
from pydantic_extra_types.currency_code import ISO4217
from pydantic_extra_types.language_code import LanguageAlpha2


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
SourceId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]


class EmploymentType(StrEnum):          # schema.org employmentType values
    FULL_TIME = "FULL_TIME"
    PART_TIME = "PART_TIME"
    CONTRACTOR = "CONTRACTOR"
    TEMPORARY = "TEMPORARY"
    INTERN = "INTERN"
    VOLUNTEER = "VOLUNTEER"
    PER_DIEM = "PER_DIEM"
    OTHER = "OTHER"


class ProgramType(StrEnum):             # extension: early-career programs common in DACH and elsewhere
    WORKING_STUDENT = "WORKING_STUDENT"
    THESIS = "THESIS"
    TRAINEE = "TRAINEE"
    APPRENTICESHIP = "APPRENTICESHIP"
    GRADUATE_PROGRAM = "GRADUATE_PROGRAM"


class Seniority(StrEnum):
    STUDENT = "STUDENT"
    ENTRY = "ENTRY"
    MID = "MID"
    SENIOR = "SENIOR"
    LEAD = "LEAD"
    EXECUTIVE = "EXECUTIVE"
    UNKNOWN = "UNKNOWN"


class RemotePolicy(StrEnum):
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"
    REMOTE = "REMOTE"
    UNKNOWN = "UNKNOWN"


class GeoRegion(StrEnum):               # region words used by job boards; each expands to a country set
    WORLDWIDE = "WORLDWIDE"
    EUROPE = "EUROPE"
    EU = "EU"
    EEA = "EEA"
    DACH = "DACH"
    EMEA = "EMEA"
    AMERICAS = "AMERICAS"
    NORTH_AMERICA = "NORTH_AMERICA"
    LATAM = "LATAM"
    APAC = "APAC"


class SalaryPeriod(StrEnum):            # schema.org unitText values
    HOUR = "HOUR"
    DAY = "DAY"
    WEEK = "WEEK"
    MONTH = "MONTH"
    YEAR = "YEAR"


class PayBasis(StrEnum):
    GROSS = "GROSS"
    NET = "NET"
    UNKNOWN = "UNKNOWN"


class ValueOrigin(StrEnum):             # provenance of derived values
    SOURCE = "SOURCE"                   # structured field given by the source
    PARSED = "PARSED"                   # extracted from text by a deterministic parser
    GEOCODED = "GEOCODED"


class CefrLevel(StrEnum):
    A1 = "A1"
    A2 = "A2"
    B1 = "B1"
    B2 = "B2"
    C1 = "C1"
    C2 = "C2"
    NATIVE = "NATIVE"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class GeoPoint(_Frozen):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Location(_Frozen):                 # schema.org Place / PostalAddress
    raw: str = Field(max_length=500)     # exactly as the source gave it
    country: CountryAlpha2 | None = None # ISO 3166-1 alpha-2
    region_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}-[A-Z0-9]{1,3}$")  # ISO 3166-2, e.g. "AT-9"
    region_name: str | None = None
    city: str | None = None
    postal_code: str | None = None
    point: GeoPoint | None = None
    geonames_id: int | None = None
    origin: ValueOrigin = ValueOrigin.SOURCE
    confidence: float = Field(default=1.0, ge=0, le=1)


class RemoteEligibility(_Frozen):        # schema.org applicantLocationRequirements
    countries: frozenset[CountryAlpha2] = frozenset()
    regions: frozenset[GeoRegion] = frozenset()
    timezones: frozenset[str] = frozenset()          # IANA names when the source states them


class Salary(_Frozen):                   # schema.org MonetaryAmount + QuantitativeValue
    currency: ISO4217
    min_amount: Decimal | None = Field(default=None, ge=0)
    max_amount: Decimal | None = Field(default=None, ge=0)
    period: SalaryPeriod
    basis: PayBasis = PayBasis.UNKNOWN
    payments_per_year: int | None = Field(default=None, ge=1, le=16)  # 14 in Austria
    is_minimum: bool = False                         # legal minimum stated, overpayment possible
    origin: ValueOrigin
    raw_text: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_range(self) -> "Salary":
        if self.min_amount is None and self.max_amount is None:
            raise ValueError("salary needs min_amount or max_amount")
        if self.min_amount is not None and self.max_amount is not None and self.min_amount > self.max_amount:
            raise ValueError("min_amount > max_amount")
        return self


class LanguageRequirement(_Frozen):
    language: LanguageAlpha2             # ISO 639-1
    level: CefrLevel | None = None
    required: bool = True                # False = "nice to have"


class Organization(_Frozen):             # schema.org hiringOrganization
    name: str = Field(min_length=1, max_length=300)
    website: HttpUrl | None = None


class JobPosting(_Frozen):               # schema.org JobPosting
    # identity within the source
    source: SourceId
    namespace: str = Field(default="", max_length=200)   # board token when ids are board-scoped, else ""
    external_id: str = Field(min_length=1, max_length=200)

    # content
    title: str = Field(min_length=1, max_length=300)
    description_text: str = ""           # plain text with paragraph breaks; HTML stays in the raw store
    hiring_organization: Organization
    department: str | None = None
    url: HttpUrl                         # posting page
    apply_url: HttpUrl | None = None     # where the application starts, if different

    # classification
    employment_types: frozenset[EmploymentType] = frozenset()
    program_types: frozenset[ProgramType] = frozenset()
    seniority: Seniority = Seniority.UNKNOWN

    # place
    locations: tuple[Location, ...] = ()
    remote_policy: RemotePolicy = RemotePolicy.UNKNOWN
    remote_eligibility: RemoteEligibility | None = None

    # pay and language
    base_salary: Salary | None = None
    description_language: LanguageAlpha2 | None = None
    language_requirements: tuple[LanguageRequirement, ...] = ()

    # source time stamps (UTC)
    date_posted: UtcDatetime | None = None        # first publication as stated by the source
    source_updated_at: UtcDatetime | None = None  # last edit as stated by the source
    valid_through: UtcDatetime | None = None      # expiry as stated by the source
```

Rules for `normalize()`:

- `date_posted` is the *first publication* date (`first_published` on Greenhouse, `createdAt` on Lever,
  `publishedAt` on Ashby). An edit date goes to `source_updated_at`, never into `date_posted`.
- Naive datetimes from a source are interpreted in that source's documented time zone, and as UTC only when
  undocumented (as `jobpilot.core.to_iso` does today). Unparseable dates become `None` and are counted as a
  parse warning.
- `title` keeps the original wording (gender markers included, since they are part of the employer's text);
  comparison uses `normalized_title` (below).
- `description_text` is produced by a shared HTML-to-text helper derived from `jobpilot.core.strip_html`
  (double unescape, list items as bullets, paragraphs kept, scripts removed).
- Values a source does not provide stay empty or `UNKNOWN`. Enrichment (ADR 0001) may fill them and marks
  them `origin = PARSED` or `GEOCODED`. Personal facts are never invented.
- No recruiter or contact-person fields. Contact details only exist inside `description_text` as published
  (GDPR, ADR 0004).

### International fields

- **Country**: ISO 3166-1 alpha-2 on every `Location` and in `RemoteEligibility`. Subdivisions as ISO 3166-2
  codes where known.
- **Geocoding**: (1) use coordinates or structured address from the source when present; (2) otherwise parse
  the raw string (postal code, city, country hints, the posting's board country) and look it up in a local
  **GeoNames** table (cities with population above a threshold plus postal codes for priority countries),
  loaded by a migration-time import script; (3) cache every resolved raw string in `geocode_cache`; (4)
  unresolved strings keep `raw` only, `confidence = 0`, and are counted in health metrics. No online geocoder
  in the hot path: public Nominatim's usage policy does not allow bulk use (to verify), and paid geocoders cost
  money. GeoNames licence (believed CC BY 4.0, attribution required) to verify.
- **Language**: `description_language` detected offline from `description_text`; library choice in M4
  (candidates: `lingua-language-detector`, fastText `lid.176`; licences to verify).
  `language_requirements` extracted with per-language rules generalised from `jobpilot/match.py`
  (`GERMAN_FLUENT`).
- **Currency**: ISO 4217 code, never a symbol. "€" maps to EUR only together with a country or explicit text;
  ambiguous symbols ("$", "kr") without context leave the salary unset rather than guessed.
- **Salary**: amounts as `Decimal`; period, gross/net basis, payments per year and minimum flag are explicit.
  No conversion between currencies or periods is stored; comparisons compute annualised values at query time.
- **Employment and remote**: enums above. Source free text is mapped by per-source tables first, then by the
  multilingual classifier (ported `TYPE_PATTERNS` and `REMOTE_WORDS`). `GeoRegion` values expand to country
  sets in one tested mapping table, so "Remote, EMEA" is filterable by country.
- **Datetimes**: all stored as `timestamptz` in UTC; models reject naive datetimes.

### Stable identity

- **Posting key**: `"{source}:{namespace}:{external_id}"`. `namespace` is the board token for connectors with
  `id_scope = BOARD`, empty for `id_scope = SOURCE`. Example: `greenhouse:bitmovin:4012345`,
  `adzuna::4987654321`.
- **Posting id**: `UUIDv5(JOBMAN_NAMESPACE_UUID, posting_key)`, deterministic, so re-ingestion and
  reprocessing always address the same row (idempotent upsert).
- **Sources without a native id** (RSS items without `guid`, pages without one): `external_id =
  sha256(canonical_url)[:32]`, matching what the prototype does with `sha1(url)[:16]` but longer.
- **Canonical URL**: lower-case scheme and host, drop fragments, drop tracking parameters (`utm_*`, `gh_src`,
  `source`, `ref`, `lever-source`, others in one tested list), sort the remaining query parameters.
- **Content hash**: `sha256` over the canonical JSON of the `JobPosting` (sorted keys, excluding nothing that
  is in the model). An unchanged hash means no update besides `last_seen_at`.
- **Job id**: random UUIDv7 created when a new cluster is formed. Clusters can merge or split; postings keep
  their ids.

### Lifecycle (`PostingRecord`)

```python
from uuid import UUID


class PostingStatus(StrEnum):
    OPEN = "OPEN"
    MISSING = "MISSING"     # absent from one complete snapshot, not yet closed
    CLOSED = "CLOSED"


class CloseReason(StrEnum):
    ABSENT_FROM_SNAPSHOT = "ABSENT_FROM_SNAPSHOT"
    EXPIRED = "EXPIRED"            # valid_through passed
    TTL = "TTL"                    # partial source, not seen for too long
    DETAIL_GONE = "DETAIL_GONE"    # detail URL answered 404/410 or no longer has a JobPosting
    BOARD_GONE = "BOARD_GONE"      # the whole board disappeared


class PostingRecord(_Frozen):
    id: UUID
    posting_key: str
    posting: JobPosting
    company_id: UUID | None
    crawl_target_id: UUID | None
    status: PostingStatus
    first_seen_at: UtcDatetime
    last_seen_at: UtcDatetime
    missing_since: UtcDatetime | None
    closed_at: UtcDatetime | None
    close_reason: CloseReason | None
    content_hash: str
    normalizer_version: int
    raw_posting_id: UUID
```

Closed detection:

- **FULL snapshot targets (ATS boards)**: after a crawl with `complete = True`, every open posting of that
  target that was not listed moves to `MISSING` (`missing_since = now`). If it is absent from the next complete
  crawl too and at least 12 hours have passed, it becomes `CLOSED` with `ABSENT_FROM_SNAPSHOT`. If it
  reappears, it goes back to `OPEN` (and `closed_at` is cleared). Two confirmations avoid closing jobs because
  of a flaky, half-empty response; a listing that is suddenly empty while the board had many jobs is treated
  as suspicious (`complete = False`) unless the board answers 404 twice (`BOARD_GONE`).
- **Incomplete crawls** (`complete = False`) never move postings to `MISSING`.
- **PARTIAL sources (search APIs, feeds)**: `EXPIRED` when `valid_through` has passed; otherwise `TTL` after
  `ttl_days` without being seen (per source, default 30, to tune). Optional detail checks for postings that
  are important to a user (later milestones) can close with `DETAIL_GONE`.
- A `Job` is open while any of its postings is open; `job.closed_at` is the latest posting close.

### Cross-source dedup

Two stages, both writing explicit links `job_posting(job_id, posting_id, method, score, decided_at)` so every
decision can be audited and undone.

1. **Exact keys, on write** (cheap, high precision). A new posting joins an existing open job if any key
   matches:
   - same canonical `apply_url` or `url` (an aggregator listing that links to the employer's ATS posting);
   - same `company_id` + `normalized_title` + `location_key`, where `normalized_title` follows
     `jobpilot.core.norm` (lower-case, gender markers removed, punctuation collapsed) extended with Unicode
     case folding and accent normalisation for all languages, and `location_key` is
     `country|city` of the first location (or `REMOTE|<regions>`). Adding location fixes the prototype's false
     merge of the same role in two cities.
2. **Near-duplicates, periodic pass** over postings created or changed since the last pass:
   - *blocking*: candidates share `company_id` (or, without a company, the normalized organisation name) and
     a country;
   - *similarity*: word 5-gram shingles of `description_text` (normalized), Jaccard similarity computed
     exactly within the block (blocks are small), plus title token similarity;
   - *decision*: link when description Jaccard ≥ 0.85 and title similarity ≥ 0.8; between 0.6 and 0.85 the pair
     is recorded as `candidate` for review; thresholds are starting points to tune on a labelled sample;
   - a 64-bit SimHash of the description is stored per posting so a global LSH index can be added if blocks
     ever stop being small.

Company identity is the main dedup dependency: `company_id` is resolved from the crawl target (ATS boards
know their company), the employer's website domain, or the normalized organisation name (legal suffixes
removed with a multi-country list generalised from `jobpilot.sources.slug_candidates`, aliases in
`company_alias`). This also solves "ADMIRAL" vs "ADMIRAL Technologies" once both resolve to the same company.

Representative posting of a job: highest source tier (ADR 0003: ATS direct > official employment service >
licensed aggregator > feed), then most complete fields, then most recent `last_seen_at`.

## Alternatives considered

- **Keep free-text location/salary and parse at query time.** Simple ingestion, but every consumer
  re-implements parsing and filters cannot use indexes. Rejected.
- **Adopt HR-Open Standards or a vendor schema** (for example a commercial job data provider's model). Richer
  but heavier and less familiar; schema.org is what sources already emit. Rejected; mapping to HR-Open can be
  added at an export boundary if a partner needs it.
- **Single table, no posting/job split.** Simpler, but loses provenance when two sources describe one vacancy
  and makes un-merging impossible. Rejected.
- **Random UUIDs for postings.** Would need a lookup before each upsert and break idempotent reprocessing.
  Rejected in favour of UUIDv5 from the posting key.
- **Embedding similarity for dedup.** Good recall for paraphrased duplicates, but needs a model in the
  ingestion path and pgvector from day one. Deferred; shingle Jaccard is deterministic and sufficient for
  copies across aggregators.
- **Convert salaries to EUR/year at ingestion.** Convenient for sorting, but exchange rates change and periods
  can be ambiguous. Rejected; computed at query time.

## Consequences

- Every connector must map to enums and ISO codes; unknown values are explicit (`UNKNOWN`, `None`), which
  makes data quality measurable per source.
- The GeoNames import and the region-to-country table become maintained reference data with tests.
- Dedup quality depends on company resolution; discovery (ADR 0003) and dedup (M5) are linked.
- Closed detection is reliable for ATS boards and approximate for partial sources; the UI should show
  "last seen" for the latter.

## Open questions

- Dedup thresholds (0.85 / 0.8) and the 12-hour closure delay: tune on real data in M5 and M2.
- Should `occupational_category` (ISCO-08 or ESCO occupations) be added for international matching, and is
  the ESCO licence compatible with commercial use (to verify)?
- Which GeoNames extract (population threshold, which postal code files) balances size and coverage?
- Is `pydantic-extra-types` stable enough for the ISO types, or should the project own thin validators on top
  of `pycountry`?
