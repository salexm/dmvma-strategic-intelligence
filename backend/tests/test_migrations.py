"""Schema tests: DDL compiles, the migration matches the models, constraints hold."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateTable

from dmvma_intel.models import Base

BACKEND = Path(__file__).resolve().parents[1]
VERSIONS = BACKEND / "alembic" / "versions"


def _load_migrations():
    modules = []
    for path in sorted(VERSIONS.glob("*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        modules.append(module)
    return modules


def _alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


# --- Unit (no database) ------------------------------------------------------------------


def test_all_tables_compile_for_postgres() -> None:
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert table.name in ddl


def test_rls_covers_every_table() -> None:
    """Every table created by any migration must enable deny-by-default RLS."""
    covered = {t for m in _load_migrations() for t in getattr(m, "RLS_TABLES", ())}
    assert set(Base.metadata.tables) <= covered


# --- Integration (dedicated test database) ------------------------------------------------


CHECK_VIOLATION, FK_VIOLATION, UNIQUE_VIOLATION = "23514", "23503", "23505"


def _sqlstate(exc: DBAPIError) -> str | None:
    """Postgres SQLSTATE from the driver error (pg8000 reports some constraint
    violations as ProgrammingError, so we assert on the precise code instead)."""
    details = exc.orig.args[0] if exc.orig is not None and exc.orig.args else None
    return details.get("C") if isinstance(details, dict) else None


@pytest.fixture(scope="module")
def _schema(pg_url: str):
    cfg = _alembic_config(pg_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    engine = create_engine(pg_url)
    yield engine
    engine.dispose()
    command.downgrade(cfg, "base")


@pytest.fixture
def migrated(_schema):
    yield _schema
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with _schema.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.mark.integration
def test_migration_matches_models_exactly(migrated) -> None:
    with migrated.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diffs == []


@pytest.mark.integration
def test_rls_enabled_on_all_tables(migrated) -> None:
    with migrated.connect() as conn:
        rows = conn.execute(text(
            "SELECT relname, relrowsecurity FROM pg_class "
            "WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace"
        )).all()
    assert rows, "no tables found"
    assert all(enabled for _, enabled in rows), rows


@pytest.mark.integration
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO organizations (canonical_name, normalized_name, tier) "
        "VALUES ('Org', 'org', 'not_a_tier')",
        "INSERT INTO organizations (canonical_name, normalized_name, relevance_score) "
        "VALUES ('Org', 'org', 3.5)",
        "INSERT INTO organizations (canonical_name, normalized_name, geo_scope) "
        "VALUES ('Org', 'org', 'mars')",
        "INSERT INTO organizations (canonical_name, normalized_name, operating_status) "
        "VALUES ('Org', 'org', 'thriving')",
        "INSERT INTO organizations (canonical_name, normalized_name, research_mode) "
        "VALUES ('Org', 'org', 'robotic')",
    ],
)
def test_check_constraints_reject_invalid_values(migrated, statement: str) -> None:
    with pytest.raises(DBAPIError) as err, migrated.begin() as conn:
        conn.execute(text(statement))
    assert _sqlstate(err.value) == CHECK_VIOLATION


ASSESSMENT = ("INSERT INTO capability_assessments (org_id, capability_area, method_version, state, "
              "maturity, coverage, confidence, evidence_units, source_pages, "
              "unreviewed_findings, rationale, input_hash, computed_at) VALUES "
              "(:o, 'partnerships', :v, :state, :maturity, :coverage, :confidence, 0, 0, 0, "
              "'r', 'h', now())")


@pytest.mark.integration
def test_unknown_capability_has_no_maturity_coverage_or_confidence(migrated) -> None:
    with migrated.begin() as conn:
        org_id = conn.execute(text(
            "INSERT INTO organizations (canonical_name, normalized_name) "
            "VALUES ('Synthetic Org', 'synthetic org') RETURNING id"
        )).scalar_one()
        ok = {"o": org_id, "v": "v1", "state": "unknown", "maturity": None,
              "coverage": "none", "confidence": None}
        conn.execute(text(ASSESSMENT), ok)
    for bad in ({"maturity": "single_practice"}, {"coverage": "limited"}, {"confidence": "low"},
                {"state": "observed"}, {"state": "absent"}):
        with pytest.raises(DBAPIError) as err, migrated.begin() as conn:
            conn.execute(text(ASSESSMENT), ok | {"v": "v2"} | bad)
        assert _sqlstate(err.value) == CHECK_VIOLATION, bad


@pytest.mark.integration
def test_finding_requires_a_collected_snapshot(migrated) -> None:
    with migrated.begin() as conn:
        org_id = conn.execute(text(
            "INSERT INTO organizations (canonical_name, normalized_name) "
            "VALUES ('Synthetic Org', 'synthetic org') RETURNING id"
        )).scalar_one()
    with pytest.raises(DBAPIError) as err, migrated.begin() as conn:
        conn.execute(text(
            "INSERT INTO findings (org_id, snapshot_id, category, claim, impl_status, excerpt, "
            "extraction_model, prompt_version, claim_hash, capability_area) VALUES "
            "(:o, 999999, 'events', 'Runs events', 'implemented', 'x', 'm', 'v1', 'h', "
            "'local_promotion_events')"
        ), {"o": org_id})
    assert _sqlstate(err.value) == FK_VIOLATION


@pytest.mark.integration
def test_duplicate_normalized_name_rejected(migrated) -> None:
    insert = ("INSERT INTO organizations (canonical_name, normalized_name) "
              "VALUES ('Synthetic Org', 'synthetic org')")
    with migrated.begin() as conn:
        conn.execute(text(insert))
    with pytest.raises(DBAPIError) as err, migrated.begin() as conn:
        conn.execute(text(insert))
    assert _sqlstate(err.value) == UNIQUE_VIOLATION


@pytest.mark.integration
def test_phase3_constraints(migrated) -> None:
    with migrated.begin() as conn:
        org_id = conn.execute(text(
            "INSERT INTO organizations (canonical_name, normalized_name) "
            "VALUES ('Synthetic Org', 'synthetic org') RETURNING id")).scalar_one()
    statements = [
        ("INSERT INTO source_pages (org_id, url, normalized_url, discovered_via, fetch_status) "
         "VALUES (:o, 'https://a.example.org', 'https://a.example.org', 'map', 'teleported')",
         CHECK_VIOLATION),
        ("INSERT INTO ranking_results (org_id, version, method, score, coverage) "
         "VALUES (:o, 'v', 'hybrid', 3.5, 1)", CHECK_VIOLATION),
        ("INSERT INTO chunk_embeddings (chunk_hash, model, prep_version, dims, vector, "
         "est_tokens) VALUES ('h', 'm', 'p', 1, '{1}', 1), ('h', 'm', 'p', 1, '{1}', 1)",
         UNIQUE_VIOLATION),
        ("INSERT INTO site_maps (org_id, root_url, link_count, links_hash) "
         "VALUES (999999, 'https://a.example.org', 0, 'x')", FK_VIOLATION),
    ]
    for statement, code in statements:
        with pytest.raises(DBAPIError) as err, migrated.begin() as conn:
            conn.execute(text(statement), {"o": org_id})
        assert _sqlstate(err.value) == code, statement
    with migrated.begin() as conn:  # a rule-only row: NULL score is allowed (never 0)
        conn.execute(text("INSERT INTO ranking_results (org_id, version, method, score, "
                          "coverage) VALUES (:o, 'v2', 'rule_only', NULL, 0)"), {"o": org_id})


@pytest.mark.integration
def test_downgrade_removes_all_tables(pg_url: str) -> None:
    cfg = _alembic_config(pg_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    engine = create_engine(pg_url)
    try:
        remaining = set(inspect(engine).get_table_names()) - {"alembic_version"}
    finally:
        engine.dispose()
    assert remaining == set()

