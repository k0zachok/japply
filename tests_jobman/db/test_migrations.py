import importlib.util
from types import ModuleType

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text

from jobman.connectors.base import Snapshot, TargetKind, TermsStatus
from jobman.model import CloseReason, EmploymentType, PostingStatus, ProgramType, RemotePolicy, Seniority
from jobman.storage.repository import FetchOutcome
from tests_jobman.db.conftest import ROOT, alembic_config

pytestmark = pytest.mark.postgres

M1_TABLES = {"source", "company", "crawl_target", "fetch_run", "raw_posting", "posting"}


def _migration(name: str = "0001_initial") -> ModuleType:
    path = ROOT / f"src/jobman/storage/alembic/versions/{name}.py"
    spec = importlib.util.spec_from_file_location(f"migration_{name}", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tables(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names()) - {"alembic_version"}
    finally:
        engine.dispose()


def test_upgrade_downgrade_upgrade_round_trip(empty_database_url: str) -> None:
    config = alembic_config(empty_database_url)
    command.upgrade(config, "head")
    assert _tables(empty_database_url) == M1_TABLES
    command.downgrade(config, "base")
    assert _tables(empty_database_url) == set()
    command.upgrade(config, "head")
    assert _tables(empty_database_url) == M1_TABLES


def test_check_constraint_values_match_enums() -> None:
    migration = _migration()
    assert set(migration.SNAPSHOTS) == {s.value for s in Snapshot}
    assert set(migration.TARGET_KINDS) == {k.value for k in TargetKind}
    assert set(migration.FETCH_OUTCOMES) == {o.value for o in FetchOutcome}
    assert set(migration.POSTING_STATUSES) == {s.value for s in PostingStatus}
    assert set(migration.CLOSE_REASONS) == {r.value for r in CloseReason}
    assert set(migration.SENIORITIES) == {s.value for s in Seniority}
    assert set(migration.REMOTE_POLICIES) == {p.value for p in RemotePolicy}
    assert set(migration.EMPLOYMENT_TYPES) == {t.value for t in EmploymentType}
    assert set(migration.PROGRAM_TYPES) == {t.value for t in ProgramType}


def test_terms_status_check_matches_enum() -> None:
    assert set(_migration("0002_source_terms").TERMS_STATUSES) == {s.value for s in TermsStatus}


def _source_columns(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {column["name"] for column in inspect(engine).get_columns("source")}
    finally:
        engine.dispose()


def test_terms_columns_downgrade_and_upgrade(empty_database_url: str) -> None:
    terms = {"terms_status", "terms_url", "terms_checked_on"}
    config = alembic_config(empty_database_url)
    command.upgrade(config, "head")
    assert terms <= _source_columns(empty_database_url)
    command.downgrade(config, "0001_initial")
    assert not terms & _source_columns(empty_database_url)
    command.upgrade(config, "head")
    engine = create_engine(empty_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("insert into source (id, tier, snapshot) values ('legacy', 1, 'FULL')"))
            row = connection.execute(
                text("select terms_status, terms_url, terms_checked_on from source where id = 'legacy'")
            ).one()
    finally:
        engine.dispose()
    assert tuple(row) == ("to_verify", None, None)


def _fetch_run_columns(url: str) -> dict[str, dict[str, object]]:
    engine = create_engine(url)
    try:
        return {column["name"]: dict(column) for column in inspect(engine).get_columns("fetch_run")}
    finally:
        engine.dispose()


def test_fetch_run_transition_counters_downgrade_and_upgrade(empty_database_url: str) -> None:
    counters = {"missing", "closed", "reopened"}
    config = alembic_config(empty_database_url)
    command.upgrade(config, "head")
    columns = _fetch_run_columns(empty_database_url)
    assert counters <= columns.keys()
    assert all(columns[name]["nullable"] is False for name in counters)
    command.downgrade(config, "0002_source_terms")
    assert not counters & _fetch_run_columns(empty_database_url).keys()
    command.upgrade(config, "head")
    engine = create_engine(empty_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("insert into source (id, tier, snapshot) values ('legacy', 1, 'FULL')"))
            target_id = connection.execute(
                text(
                    "insert into crawl_target (id, source_id, kind, key) "
                    "values (gen_random_uuid(), 'legacy', 'board', 'b') returning id"
                )
            ).scalar_one()
            row = connection.execute(
                text(
                    "insert into fetch_run (id, crawl_target_id, started_at, outcome) "
                    "values (gen_random_uuid(), :target, now(), 'running') "
                    "returning missing, closed, reopened"
                ),
                {"target": target_id},
            ).one()
    finally:
        engine.dispose()
    assert tuple(row) == (0, 0, 0)


def test_check_constraints_are_enforced(engine: Engine) -> None:
    with engine.connect() as connection:
        names = set(
            connection.execute(text("select conname from pg_constraint where contype = 'c'")).scalars()
        )
    assert {
        "ck_source_id",
        "ck_source_tier",
        "ck_source_snapshot",
        "ck_source_terms_status",
        "ck_crawl_target_kind",
        "ck_fetch_run_outcome",
        "ck_posting_status",
        "ck_posting_close_reason",
        "ck_posting_seniority",
        "ck_posting_remote_policy",
        "ck_posting_employment_types",
        "ck_posting_program_types",
    } <= names


def test_all_timestamp_columns_are_timestamptz(engine: Engine) -> None:
    with engine.connect() as connection:
        naive = connection.execute(
            text(
                "select table_name || '.' || column_name from information_schema.columns "
                "where table_schema = 'public' and data_type = 'timestamp without time zone'"
            )
        ).all()
    assert naive == []
