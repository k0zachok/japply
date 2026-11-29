"""Terms columns of the source row follow the connector's declaration (ADR 0003 compliance gate)."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jobman.connectors.base import Snapshot, SourceTerms, TermsStatus
from jobman.storage.repository import ensure_source
from jobman.storage.tables import SourceRow

pytestmark = pytest.mark.postgres

CREATED = datetime(2026, 1, 1, tzinfo=UTC)
LATER = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)


def test_new_source_row_gets_the_connector_terms(sessions: sessionmaker[Session]) -> None:
    terms = SourceTerms(
        status=TermsStatus.VERIFIED, url="https://example.invalid/terms", checked_on=date(2026, 11, 29)
    )
    with sessions.begin() as session:
        ensure_source(session, "greenhouse", Snapshot.FULL, terms, CREATED)
    with sessions() as session:
        row = session.execute(select(SourceRow)).scalar_one()
    assert (row.terms_status, row.terms_url, row.terms_checked_on) == (
        "verified",
        "https://example.invalid/terms",
        date(2026, 11, 29),
    )


def test_terms_sync_on_existing_source_row(sessions: sessionmaker[Session]) -> None:
    blocked = SourceTerms(
        status=TermsStatus.BLOCKED, url="https://example.invalid/old", checked_on=date(2026, 1, 1)
    )
    with sessions.begin() as session:
        ensure_source(session, "lever", Snapshot.FULL, blocked, CREATED)
        session.execute(select(SourceRow)).scalar_one().tier = 2  # a manual edit the sync must keep

    to_verify = SourceTerms(status=TermsStatus.TO_VERIFY, url=None, checked_on=None)
    with sessions.begin() as session:
        ensure_source(session, "lever", Snapshot.PARTIAL, to_verify, LATER)
    with sessions() as session:
        row = session.execute(select(SourceRow)).scalar_one()
    assert (row.terms_status, row.terms_url, row.terms_checked_on) == ("to_verify", None, None)
    assert (row.tier, row.snapshot, row.created_at) == (2, "FULL", CREATED)
