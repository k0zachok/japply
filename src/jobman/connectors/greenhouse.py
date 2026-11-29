"""Greenhouse Job Board API: boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true."""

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
from jobman.model.posting import JobPosting, Location, Organization
from jobman.normalize.text import html_to_text
from jobman.normalize.urls import canonical_url

_log = structlog.get_logger(__name__)

API_BASE: Final = "https://boards-api.greenhouse.io/v1/boards"


def _first_department(job: dict[str, JsonValue]) -> str | None:
    departments = job.get("departments")
    if isinstance(departments, list):
        for department in departments:
            if isinstance(department, dict) and (name := opt_str(department, "name")):
                return name
    return None


def _location(job: dict[str, JsonValue]) -> tuple[Location, ...]:
    location = job.get("location")
    if isinstance(location, dict) and (name := opt_str(location, "name")):
        return (Location(raw=name[:500]),)
    return ()


class GreenhouseConnector:
    source: ClassVar[str] = "greenhouse"
    snapshot: ClassVar[Snapshot] = Snapshot.FULL
    id_scope: ClassVar[IdScope] = IdScope.BOARD
    host_group: ClassVar[str] = "greenhouse.io"
    normalizer_version: ClassVar[int] = 1
    terms: ClassVar[SourceTerms] = SourceTerms(
        status=TermsStatus.VERIFIED,
        url="https://docs.greenhouse.io/job-board.html",
        checked_on=date(2026, 11, 29),
    )

    def listing_url(self, token: str) -> str:
        return f"{API_BASE}/{token}/jobs"

    def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult:
        url = self.listing_url(target.key)
        try:
            body = http.get_json(url, params={"content": "true"}, host_group=self.host_group)
        except HttpNotFoundError as exc:
            raise BoardNotFoundError(f"greenhouse board {target.key!r} not found") from exc
        if not isinstance(body, dict) or not isinstance(jobs := body.get("jobs"), list):
            raise UnexpectedPayloadError(f"{url}: expected an object with a 'jobs' list")
        return self._listing(target, jobs, fetched_at=datetime.now(UTC))

    def _listing(self, target: CrawlTarget, jobs: list[JsonValue], *, fetched_at: datetime) -> ListingResult:
        items: list[RawPosting] = []
        complete = True
        for job in jobs:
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
        return ListingResult(items=tuple(items), complete=complete)

    def fetch_detail(self, target: CrawlTarget, ref: PostingRef, http: HttpClient) -> RawPayload | None:
        return None  # content=true already returns every posting in full

    def normalize(self, raw: RawPosting) -> JobPosting:
        job = as_object(raw.payload, f"greenhouse:{raw.external_id}")
        url = opt_str(job, "absolute_url")
        if url is None:
            raise NormalizationError(f"greenhouse:{raw.external_id}: missing 'absolute_url'")
        return JobPosting(
            source=self.source,
            namespace=raw.namespace,
            external_id=raw.external_id,
            title=req_str(job, "title", raw),
            description_text=html_to_text(opt_str(job, "content")),
            hiring_organization=Organization(name=opt_str(job, "company_name") or raw.org_name_hint),
            department=_first_department(job),
            url=HttpUrl(canonical_url(url)),
            locations=_location(job),
            date_posted=source_date(raw, "first_published", job.get("first_published")),
            source_updated_at=source_date(raw, "updated_at", job.get("updated_at")),
        )
