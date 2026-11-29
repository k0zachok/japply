"""Connector interface (ADR 0001, component 3) and the value objects it exchanges."""

from collections.abc import Mapping
from datetime import UTC, date, tzinfo
from enum import StrEnum
from typing import ClassVar, Protocol
from uuid import UUID

import structlog
from pydantic import Field, JsonValue

from jobman.http.client import HttpClient
from jobman.model.posting import JobPosting, SourceId, UtcDatetime, _Frozen
from jobman.normalize.dates import parse_datetime

_log = structlog.get_logger(__name__)

RawPayload = JsonValue


class Snapshot(StrEnum):
    FULL = "FULL"  # a board lists all open jobs: absence means "probably closed"
    PARTIAL = "PARTIAL"  # search/feed: absence means nothing


class IdScope(StrEnum):
    BOARD = "BOARD"  # ids unique per board: namespace = board token
    SOURCE = "SOURCE"  # ids globally unique: namespace = ""


class TargetKind(StrEnum):
    BOARD = "board"
    QUERY = "query"
    FEED = "feed"


class TermsStatus(StrEnum):
    VERIFIED = "verified"
    TO_VERIFY = "to_verify"
    BLOCKED = "blocked"


class SourceTerms(_Frozen):
    """Compliance gate of a source (ADR 0003): declared in code, synced to the `source` row."""

    status: TermsStatus
    url: str | None
    checked_on: date | None


class CrawlTarget(_Frozen):
    """One schedulable unit of fetching (ADR 0001, component 1)."""

    id: UUID | None = None
    source: SourceId
    kind: TargetKind = TargetKind.BOARD
    key: str = Field(min_length=1, max_length=200)
    company_name: str | None = None
    params: Mapping[str, str] = Field(default_factory=dict)  # stored crawl_target.params (string values)

    @property
    def org_name_hint(self) -> str:
        """Employer name to use when the source gives none: the explicit name, else the board token."""
        return self.company_name or self.key


class PostingRef(_Frozen):
    external_id: str
    url: str | None = None


class RawPosting(_Frozen):
    """One source item exactly as received, plus the context normalize() needs."""

    source: SourceId
    namespace: str
    external_id: str = Field(min_length=1, max_length=200)
    payload: RawPayload
    fetched_at: UtcDatetime
    org_name_hint: str = Field(min_length=1)


class ListingResult(_Frozen):
    items: tuple[RawPosting, ...]
    complete: bool  # False whenever the connector stopped early or skipped unusable items
    params_update: Mapping[str, str] = Field(default_factory=dict)  # merged into crawl_target.params


class ConnectorError(Exception):
    """Base class of connector failures."""


class BoardNotFoundError(ConnectorError):
    """The board does not exist on any known host (HTTP 404)."""


class UnexpectedPayloadError(ConnectorError):
    """The listing response does not have the documented shape."""


class NormalizationError(ConnectorError):
    """A raw item cannot be mapped to a JobPosting."""


class Connector(Protocol):
    source: ClassVar[SourceId]
    snapshot: ClassVar[Snapshot]
    id_scope: ClassVar[IdScope]
    host_group: ClassVar[str]
    normalizer_version: ClassVar[int]
    terms: ClassVar[SourceTerms]

    def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult: ...

    def fetch_detail(self, target: CrawlTarget, ref: PostingRef, http: HttpClient) -> RawPayload | None: ...

    def normalize(self, raw: RawPosting) -> JobPosting: ...


def as_object(value: JsonValue, what: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise NormalizationError(f"{what} is not a JSON object")
    return value


def opt_str(obj: dict[str, JsonValue], key: str) -> str | None:
    """A non-empty stripped string field, else None."""
    value = obj.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def req_str(obj: dict[str, JsonValue], key: str, raw: RawPosting) -> str:
    value = opt_str(obj, key)
    if value is None:
        raise NormalizationError(f"{raw.source}:{raw.external_id}: missing {key!r}")
    return value


def item_id(item: JsonValue) -> str | None:
    """The item's `id` as a string, for str or int ids."""
    if not isinstance(item, dict):
        return None
    value = item.get("id")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def source_date(raw: RawPosting, field: str, value: JsonValue, naive_tz: tzinfo = UTC) -> UtcDatetime | None:
    """Parse a source date; an unparseable non-empty value becomes None and logs a parse warning."""
    parsed = parse_datetime(value, naive_tz=naive_tz)
    if parsed is None and value not in (None, "", 0):
        _log.warning(
            "date_unparseable",
            source=raw.source,
            external_id=raw.external_id,
            field=field,
            value=str(value)[:100],
        )
    return parsed
