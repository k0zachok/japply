"""Lever Postings API: api.lever.co/v0/postings/{site}?mode=json, EU boards on api.eu.lever.co."""

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import ClassVar, Final

import structlog
from pydantic import HttpUrl, JsonValue, TypeAdapter, ValidationError
from pydantic_extra_types.country import CountryAlpha2
from pydantic_extra_types.currency_code import ISO4217

from jobman.connectors.base import (
    BoardNotFoundError,
    CrawlTarget,
    IdScope,
    ListingResult,
    NormalizationError,
    PostingRef,
    RawPayload,
    RawPosting,
    Snapshot,
    SourceTerms,
    TermsStatus,
    UnexpectedPayloadError,
    as_object,
    item_id,
    opt_str,
    req_str,
    source_date,
)
from jobman.http.client import HttpClient, HttpNotFoundError
from jobman.model.enums import EmploymentType, RemotePolicy, SalaryPeriod, ValueOrigin
from jobman.model.posting import JobPosting, Location, Organization, Salary
from jobman.normalize.text import html_to_text
from jobman.normalize.urls import canonical_url

_log = structlog.get_logger(__name__)
_COUNTRY: TypeAdapter[CountryAlpha2] = TypeAdapter(CountryAlpha2)
_CURRENCY: TypeAdapter[ISO4217] = TypeAdapter(ISO4217)

US_API: Final = "https://api.lever.co/v0/postings"
EU_API: Final = "https://api.eu.lever.co/v0/postings"
REGIONS: Final = {"us": US_API, "eu": EU_API}
REGION_PARAM: Final = "lever_region"

WORKPLACE_TYPES: Final = {
    "onsite": RemotePolicy.ONSITE,
    "hybrid": RemotePolicy.HYBRID,
    "remote": RemotePolicy.REMOTE,
    "unspecified": RemotePolicy.UNKNOWN,
}

COMMITMENTS: Final = {
    "full-time": EmploymentType.FULL_TIME,
    "full time": EmploymentType.FULL_TIME,
    "fulltime": EmploymentType.FULL_TIME,
    "part-time": EmploymentType.PART_TIME,
    "part time": EmploymentType.PART_TIME,
    "parttime": EmploymentType.PART_TIME,
    "internship": EmploymentType.INTERN,
    "intern": EmploymentType.INTERN,
    "contract": EmploymentType.CONTRACTOR,
    "contractor": EmploymentType.CONTRACTOR,
    "temporary": EmploymentType.TEMPORARY,
}

SALARY_INTERVALS: Final = {
    "per-hour-wage": SalaryPeriod.HOUR,
    "per-day-wage": SalaryPeriod.DAY,
    "per-week-salary": SalaryPeriod.WEEK,
    "per-month-salary": SalaryPeriod.MONTH,
    "per-year-salary": SalaryPeriod.YEAR,
}


def _categories(posting: dict[str, JsonValue]) -> dict[str, JsonValue]:
    categories = posting.get("categories")
    return categories if isinstance(categories, dict) else {}


def _country(raw: RawPosting, value: str | None) -> CountryAlpha2 | None:
    if value is None:
        return None
    try:
        return _COUNTRY.validate_python(value)
    except ValidationError:
        _log.warning("country_invalid", source=raw.source, external_id=raw.external_id, value=value[:20])
        return None


def _locations(raw: RawPosting, posting: dict[str, JsonValue]) -> tuple[Location, ...]:
    categories = _categories(posting)
    names: list[str] = []
    all_locations = categories.get("allLocations")
    if isinstance(all_locations, list):
        names = [name.strip() for name in all_locations if isinstance(name, str) and name.strip()]
    if not names and (single := opt_str(categories, "location")):
        names = [single]
    unique = list(dict.fromkeys(names))
    country = _country(raw, opt_str(posting, "country")) if len(unique) == 1 else None
    return tuple(Location(raw=name[:500], country=country) for name in unique)


def _description(posting: dict[str, JsonValue]) -> str:
    parts: list[str] = []
    if body := html_to_text(opt_str(posting, "description")) or (opt_str(posting, "descriptionPlain") or ""):
        parts.append(body)
    lists = posting.get("lists")
    if isinstance(lists, list):
        for section in lists:
            if not isinstance(section, dict):
                continue
            heading = opt_str(section, "text")
            content = html_to_text(opt_str(section, "content"))
            text = "\n".join(part for part in (heading, content) if part)
            if text:
                parts.append(text)
    if additional := html_to_text(opt_str(posting, "additional")):
        parts.append(additional)
    return "\n\n".join(parts)


def _amount(value: JsonValue) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _salary(raw: RawPosting, posting: dict[str, JsonValue]) -> Salary | None:
    salary = posting.get("salaryRange")
    if not isinstance(salary, dict):
        return None
    interval = opt_str(salary, "interval")
    period = SALARY_INTERVALS.get(interval.lower()) if interval else None
    currency_text = opt_str(salary, "currency")
    try:
        currency = _CURRENCY.validate_python(currency_text) if currency_text else None
    except ValidationError:
        currency = None
    if period is None or currency is None:
        _log.warning(
            "salary_unmapped",
            source=raw.source,
            external_id=raw.external_id,
            interval=interval,
            currency=currency_text,
        )
        return None
    try:
        return Salary(
            currency=currency,
            min_amount=_amount(salary.get("min")),
            max_amount=_amount(salary.get("max")),
            period=period,
            origin=ValueOrigin.SOURCE,
        )
    except ValidationError as exc:
        _log.warning(
            "salary_invalid",
            source=raw.source,
            external_id=raw.external_id,
            error=exc.errors()[0]["msg"],
        )
        return None


class LeverConnector:
    source: ClassVar[str] = "lever"
    snapshot: ClassVar[Snapshot] = Snapshot.FULL
    id_scope: ClassVar[IdScope] = IdScope.BOARD
    host_group: ClassVar[str] = "lever.co"
    normalizer_version: ClassVar[int] = 1
    terms: ClassVar[SourceTerms] = SourceTerms(
        status=TermsStatus.VERIFIED,
        url="https://github.com/lever/postings-api",
        checked_on=date(2026, 11, 29),
    )

    def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult:
        """Try the stored region first (else US, then EU), each host once; both 404 means no such board.

        The region that answered is returned in params_update so the next crawl starts there.
        """
        stored = target.params.get(REGION_PARAM)
        order = [r for r in REGIONS if r == stored] + [r for r in REGIONS if r != stored]
        for region in order:
            url = f"{REGIONS[region]}/{target.key}"
            try:
                body = http.get_json(url, params={"mode": "json"}, host_group=self.host_group)
            except HttpNotFoundError:
                continue
            if not isinstance(body, list):
                raise UnexpectedPayloadError(f"{url}: expected a JSON list")
            return self._listing(target, body, region=region, fetched_at=datetime.now(UTC))
        raise BoardNotFoundError(f"lever site {target.key!r} not found on US or EU host")

    def _listing(
        self, target: CrawlTarget, postings: list[JsonValue], *, region: str, fetched_at: datetime
    ) -> ListingResult:
        items: list[RawPosting] = []
        complete = True
        for posting in postings:
            external_id = item_id(posting)
            if external_id is None:
                complete = False
                _log.warning("listing_item_without_id", source=self.source, board=target.key)
                continue
            items.append(
                RawPosting(
                    source=self.source,
                    namespace=target.key,
                    external_id=external_id,
                    payload=posting,
                    fetched_at=fetched_at,
                    org_name_hint=target.org_name_hint,
                )
            )
        return ListingResult(items=tuple(items), complete=complete, params_update={REGION_PARAM: region})

    def fetch_detail(self, target: CrawlTarget, ref: PostingRef, http: HttpClient) -> RawPayload | None:
        return None  # mode=json returns every posting in full

    def normalize(self, raw: RawPosting) -> JobPosting:
        posting = as_object(raw.payload, f"lever:{raw.external_id}")
        categories = _categories(posting)
        hosted_url = opt_str(posting, "hostedUrl")
        if hosted_url is None:
            raise NormalizationError(f"lever:{raw.external_id}: missing 'hostedUrl'")
        apply_url = opt_str(posting, "applyUrl")
        workplace = opt_str(posting, "workplaceType")
        commitment = opt_str(categories, "commitment")
        employment = COMMITMENTS.get(commitment.lower()) if commitment else None
        return JobPosting(
            source=self.source,
            namespace=raw.namespace,
            external_id=raw.external_id,
            title=req_str(posting, "text", raw),
            description_text=_description(posting),
            hiring_organization=Organization(name=raw.org_name_hint),
            department=opt_str(categories, "department") or opt_str(categories, "team"),
            url=HttpUrl(canonical_url(hosted_url)),
            apply_url=HttpUrl(canonical_url(apply_url)) if apply_url else None,
            employment_types=frozenset({employment}) if employment else frozenset(),
            locations=_locations(raw, posting),
            remote_policy=WORKPLACE_TYPES.get(workplace.lower(), RemotePolicy.UNKNOWN)
            if workplace
            else RemotePolicy.UNKNOWN,
            base_salary=_salary(raw, posting),
            date_posted=source_date(raw, "createdAt", posting.get("createdAt")),
            source_updated_at=source_date(raw, "updatedAt", posting.get("updatedAt")),
        )
