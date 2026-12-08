"""Workable public jobs endpoint: www.workable.com/api/accounts/{subdomain}?details=true."""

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
    opt_str,
    req_str,
    source_date,
)
from jobman.http.client import HttpClient, HttpNotFoundError
from jobman.model.enums import RemotePolicy
from jobman.model.posting import JobPosting, Location, Organization
from jobman.normalize.text import html_to_text
from jobman.normalize.urls import canonical_url

_log = structlog.get_logger(__name__)

API_BASE: Final = "https://www.workable.com/api/accounts"

WORKPLACE_TYPES: Final = {
    "on_site": RemotePolicy.ONSITE,
    "hybrid": RemotePolicy.HYBRID,
    "remote": RemotePolicy.REMOTE,
}


def _shortcode(item: JsonValue) -> str | None:
    """The item's `shortcode` (Workable documents no `id`): a non-empty string only, stripped."""
    if not isinstance(item, dict):
        return None
    value = item.get("shortcode")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _locations(job: dict[str, JsonValue]) -> tuple[Location, ...]:
    """One location from city, state and country as given; country stays unmapped (format undocumented)."""
    parts = [part for key in ("city", "state", "country") if (part := opt_str(job, key))]
    return (Location(raw=", ".join(parts)[:500]),) if parts else ()


def _remote_policy(job: dict[str, JsonValue]) -> RemotePolicy:
    """workplace_type decides; the docs do not say how hybrid maps to `telecommuting`, so it is not used."""
    workplace = opt_str(job, "workplace_type")
    return WORKPLACE_TYPES.get(workplace.lower(), RemotePolicy.UNKNOWN) if workplace else RemotePolicy.UNKNOWN


class WorkableConnector:
    source: ClassVar[str] = "workable"
    snapshot: ClassVar[Snapshot] = Snapshot.FULL
    id_scope: ClassVar[IdScope] = IdScope.BOARD
    host_group: ClassVar[str] = "workable.com"
    normalizer_version: ClassVar[int] = 1
    terms: ClassVar[SourceTerms] = SourceTerms(
        status=TermsStatus.TO_VERIFY,
        url="https://workable.readme.io/reference/jobs-1",
        checked_on=date(2026, 12, 6),
    )

    def listing_url(self, board: str) -> str:
        return f"{API_BASE}/{board}"

    def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult:
        url = self.listing_url(target.key)
        try:
            body = http.get_json(url, params={"details": "true"}, host_group=self.host_group)
        except HttpNotFoundError as exc:
            raise BoardNotFoundError(f"workable board {target.key!r} not found") from exc
        if not isinstance(body, dict) or not isinstance(jobs := body.get("jobs"), list):
            raise UnexpectedPayloadError(f"{url}: expected an object with a 'jobs' list")
        return self._listing(target, jobs, fetched_at=datetime.now(UTC))

    def _listing(self, target: CrawlTarget, jobs: list[JsonValue], *, fetched_at: datetime) -> ListingResult:
        items: list[RawPosting] = []
        complete = True
        for job in jobs:
            external_id = _shortcode(job)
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
        return None  # details=true already puts every posting's description in the listing

    def normalize(self, raw: RawPosting) -> JobPosting:
        job = as_object(raw.payload, f"workable:{raw.external_id}")
        job_url = opt_str(job, "url")
        if job_url is None:
            raise NormalizationError(f"workable:{raw.external_id}: missing 'url'")
        apply_url = opt_str(job, "application_url")
        return JobPosting(
            source=self.source,
            namespace=raw.namespace,
            external_id=raw.external_id,
            title=req_str(job, "title", raw),
            description_text=html_to_text(opt_str(job, "description")),
            hiring_organization=Organization(name=raw.org_name_hint),
            url=HttpUrl(canonical_url(job_url)),
            apply_url=HttpUrl(canonical_url(apply_url)) if apply_url else None,
            locations=_locations(job),
            remote_policy=_remote_policy(job),
            date_posted=source_date(raw, "published_on", job.get("published_on")),
        )
