"""Canonical job model (ADR 0002)."""

from jobman.model.enums import (
    CefrLevel,
    CloseReason,
    EmploymentType,
    GeoRegion,
    PayBasis,
    PostingStatus,
    ProgramType,
    RemotePolicy,
    SalaryPeriod,
    Seniority,
    ValueOrigin,
)
from jobman.model.identity import content_hash, posting_id, posting_key, raw_content_hash
from jobman.model.posting import (
    GeoPoint,
    JobPosting,
    LanguageRequirement,
    Location,
    Organization,
    RemoteEligibility,
    Salary,
)
from jobman.model.record import PostingRecord

__all__ = [
    "CefrLevel",
    "CloseReason",
    "EmploymentType",
    "GeoPoint",
    "GeoRegion",
    "JobPosting",
    "LanguageRequirement",
    "Location",
    "Organization",
    "PayBasis",
    "PostingRecord",
    "PostingStatus",
    "ProgramType",
    "RemoteEligibility",
    "RemotePolicy",
    "Salary",
    "SalaryPeriod",
    "Seniority",
    "ValueOrigin",
    "content_hash",
    "posting_id",
    "posting_key",
    "raw_content_hash",
]
