"""Ashby Job Postings API: api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true."""

from datetime import UTC, date, datetime
from typing import ClassVar, Final

import structlog
from pydantic import HttpUrl, JsonValue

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
from jobman.model.enums import EmploymentType, RemotePolicy
from jobman.model.posting import JobPosting, Location, Organization
from jobman.normalize.text import html_to_text
from jobman.normalize.urls import canonical_url

_log = structlog.get_logger(__name__)

API_BASE: Final = "https://api.ashbyhq.com/posting-api/job-board"

WORKPLACE_TYPES: Final = {
    "onsite": RemotePolicy.ONSITE,
    "remote": RemotePolicy.REMOTE,
    "hybrid": RemotePolicy.HYBRID,
}

EMPLOYMENT_TYPES: Final = {
    "fulltime": EmploymentType.FULL_TIME,
    "parttime": EmploymentType.PART_TIME,
    "intern": EmploymentType.INTERN,
    "contract": EmploymentType.CONTRACTOR,
    "temporary": EmploymentType.TEMPORARY,
}


def _is_unlisted(job: JsonValue) -> bool:
    """Only an explicit `isListed: false` hides a job; a missing or non-boolean value counts as listed."""
    return isinstance(job, dict) and job.get("isListed") is False


def _locations(job: dict[str, JsonValue]) -> tuple[Location, ...]:
    names: list[str] = []
    if primary := opt_str(job, "location"):
        names.append(primary)
    secondary = job.get("secondaryLocations")
    if isinstance(secondary, list):
        names.extend(
            name for item in secondary if isinstance(item, dict) and (name := opt_str(item, "location"))
        )
    return tuple(Location(raw=name[:500]) for name in dict.fromkeys(names))


def _description(job: dict[str, JsonValue]) -> str:
    return html_to_text(opt_str(job, "descriptionHtml")) or (opt_str(job, "descriptionPlain") or "")


def _remote_policy(job: dict[str, JsonValue]) -> RemotePolicy:
    """workplaceType decides; isRemote is true for Remote and Hybrid alike, so only `false` is conclusive."""
    workplace = opt_str(job, "workplaceType")
    if workplace and (policy := WORKPLACE_TYPES.get(workplace.lower())):
        return policy
    return RemotePolicy.ONSITE if job.get("isRemote") is False else RemotePolicy.UNKNOWN


def _employment_types(job: dict[str, JsonValue]) -> frozenset[EmploymentType]:
    value = opt_str(job, "employmentType")
    employment = EMPLOYMENT_TYPES.get(value.lower()) if value else None
    return frozenset({employment}) if employment else frozenset()


class AshbyConnector:
    source: ClassVar[str] = "ashby"
    snapshot: ClassVar[Snapshot] = Snapshot.FULL
    id_scope: ClassVar[IdScope] = IdScope.BOARD
    host_group: ClassVar[str] = "ashbyhq.com"
    normalizer_version: ClassVar[int] = 1
    terms: ClassVar[SourceTerms] = SourceTerms(
        status=TermsStatus.TO_VERIFY,
        url="https://developers.ashbyhq.com/docs/public-job-posting-api",
        checked_on=date(2026, 12, 5),
    )

    def listing_url(self, board: str) -> str:
        return f"{API_BASE}/{board}"

    def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult:
        url = self.listing_url(target.key)
        try:
            body = http.get_json(url, params={"includeCompensation": "true"}, host_group=self.host_group)
        except HttpNotFoundError as exc:
            raise BoardNotFoundError(f"ashby board {target.key!r} not found") from exc
        if not isinstance(body, dict) or not isinstance(jobs := body.get("jobs"), list):
            raise UnexpectedPayloadError(f"{url}: expected an object with a 'jobs' list")
        return self._listing(target, jobs, fetched_at=datetime.now(UTC))

    def _listing(self, target: CrawlTarget, jobs: list[JsonValue], *, fetched_at: datetime) -> ListingResult:
        items: list[RawPosting] = []
        complete = True
        unlisted = 0
        for job in jobs:
            if _is_unlisted(job):
                unlisted += 1
                continue
            external_id = item_id(job)
            if external_id is None:
                complete = False
                _log.warning("listing_item_without_id", source=self.source, board=target.key)
                continue
            items.append(
                RawPosting(
                    source=self.source,
                    namespace=target.key,
                    external_id=external_id,
                    payload=job,
                    fetched_at=fetched_at,
                    org_name_hint=target.org_name_hint,
                )
            )
        if unlisted:
            _log.info("listing_unlisted_skipped", source=self.source, board=target.key, count=unlisted)
        return ListingResult(items=tuple(items), complete=complete)

    def fetch_detail(self, target: CrawlTarget, ref: PostingRef, http: HttpClient) -> RawPayload | None:
        return None  # the board response already carries every posting's full description

    def normalize(self, raw: RawPosting) -> JobPosting:
        job = as_object(raw.payload, f"ashby:{raw.external_id}")
        job_url = opt_str(job, "jobUrl")
        if job_url is None:
            raise NormalizationError(f"ashby:{raw.external_id}: missing 'jobUrl'")
        apply_url = opt_str(job, "applyUrl")
        return JobPosting(
            source=self.source,
            namespace=raw.namespace,
            external_id=raw.external_id,
            title=req_str(job, "title", raw),
            description_text=_description(job),
            hiring_organization=Organization(name=raw.org_name_hint),
            department=opt_str(job, "department") or opt_str(job, "team"),
            url=HttpUrl(canonical_url(job_url)),
            apply_url=HttpUrl(canonical_url(apply_url)) if apply_url else None,
            employment_types=_employment_types(job),
            locations=_locations(job),
            remote_policy=_remote_policy(job),
            date_posted=source_date(raw, "publishedAt", job.get("publishedAt")),
        )
