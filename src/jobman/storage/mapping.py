"""Conversion between the canonical model (ADR 0002) and posting rows."""

from typing import Any

from jobman.model.posting import JobPosting
from jobman.model.record import PostingRecord
from jobman.storage.tables import PostingRow


def posting_content_values(posting: JobPosting) -> dict[str, Any]:
    """Column values that come from the JobPosting itself (everything except identity and lifecycle)."""
    data = posting.model_dump(mode="json")
    organization = data["hiring_organization"]
    return {
        "title": posting.title,
        "description_text": posting.description_text,
        "organization_name": organization["name"],
        "organization_website": organization["website"],
        "department": posting.department,
        "url": data["url"],
        "apply_url": data["apply_url"],
        "employment_types": data["employment_types"],
        "program_types": data["program_types"],
        "seniority": posting.seniority.value,
        "locations": data["locations"],
        "remote_policy": posting.remote_policy.value,
        "remote_eligibility": data["remote_eligibility"],
        "base_salary": data["base_salary"],
        "description_language": data["description_language"],
        "language_requirements": data["language_requirements"],
        "date_posted": posting.date_posted,
        "source_updated_at": posting.source_updated_at,
        "valid_through": posting.valid_through,
    }


def posting_from_row(row: PostingRow) -> JobPosting:
    return JobPosting.model_validate(
        {
            "source": row.source_id,
            "namespace": row.namespace,
            "external_id": row.external_id,
            "title": row.title,
            "description_text": row.description_text,
            "hiring_organization": {"name": row.organization_name, "website": row.organization_website},
            "department": row.department,
            "url": row.url,
            "apply_url": row.apply_url,
            "employment_types": row.employment_types,
            "program_types": row.program_types,
            "seniority": row.seniority,
            "locations": row.locations,
            "remote_policy": row.remote_policy,
            "remote_eligibility": row.remote_eligibility,
            "base_salary": row.base_salary,
            "description_language": row.description_language,
            "language_requirements": row.language_requirements,
            "date_posted": row.date_posted,
            "source_updated_at": row.source_updated_at,
            "valid_through": row.valid_through,
        }
    )


def record_from_row(row: PostingRow) -> PostingRecord:
    return PostingRecord.model_validate(
        {
            "id": row.id,
            "posting_key": row.posting_key,
            "posting": posting_from_row(row),
            "company_id": row.company_id,
            "crawl_target_id": row.crawl_target_id,
            "status": row.status,
            "first_seen_at": row.first_seen_at,
            "last_seen_at": row.last_seen_at,
            "missing_since": row.missing_since,
            "closed_at": row.closed_at,
            "close_reason": row.close_reason,
            "content_hash": row.content_hash,
            "normalizer_version": row.normalizer_version,
            "raw_posting_id": row.raw_posting_id,
        }
    )
