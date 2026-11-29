"""Stable identity and content hashing for postings (ADR 0002, "Stable identity")."""

import hashlib
import json
import uuid
from typing import Final

from pydantic import JsonValue

from jobman.model.posting import JobPosting

JOBMAN_NAMESPACE_UUID: Final = uuid.UUID("db78bac9-0b41-4110-b075-dc8e1725fe11")


def posting_key(source: str, namespace: str, external_id: str) -> str:
    """`{source}:{namespace}:{external_id}`; namespace is "" for globally unique source ids."""
    return f"{source}:{namespace}:{external_id}"


def posting_id(key: str) -> uuid.UUID:
    """Deterministic UUIDv5 of the posting key, so re-ingestion addresses the same row."""
    return uuid.uuid5(JOBMAN_NAMESPACE_UUID, key)


def canonical_json(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(posting: JobPosting) -> str:
    """sha256 over the canonical JSON of the whole JobPosting."""
    return _sha256(canonical_json(posting.model_dump(mode="json")))


def raw_content_hash(payload: JsonValue) -> str:
    """sha256 over the canonical JSON of a raw source payload."""
    return _sha256(canonical_json(payload))
