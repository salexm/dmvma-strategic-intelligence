"""The second layer: what the API's database login can do when the API itself is bypassed.

Every test talks to PostgreSQL directly, as a bug or an injected query would."""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from .api_support import LOGIN, STRANGER, USERS, email, prepare_internal
from .test_phase5 import World, _book, _decide, _run, world  # noqa: F401

pytestmark = pytest.mark.integration
DENIED = "42501"  # insufficient_privilege: a missing grant or a row-level security violation
REVIEW = ("INSERT INTO finding_reviews (finding_id, decision, previous_status, reviewer, "
          "reviewer_user_id, content_hash) VALUES (:f, 'approved', 'pending', :who, :id, 'x')")
APPROVE = ("UPDATE findings SET review_status = 'approved', reviewed_by = :who, "
           "reviewed_at = now() WHERE id = :f")


@pytest.fixture
def ids(db, world, tmp_path):
    found = world.seed_focus()
    _run(db, _book(found))
    found.pending = world.finding("river", "marketing_outreach", "Clips are posted weekly.",
                                  approved=False)
    return found


@pytest.fixture
def run(db, ids) -> Callable:
    engine = create_engine(prepare_internal(db))

    def execute(role: str | uuid.UUID | None, sql: str, **params):
        """Rows, a row count, or the SQLSTATE of the refusal. Always rolled back."""
        user = USERS.get(role, role) if role else None
        with engine.connect() as conn:
            if user:
                conn.execute(text("SELECT set_config('app.user_id', :i, true)"), {"i": str(user)})
            try:
                result = conn.execute(text(sql), params)
                return result.all() if result.returns_rows else result.rowcount
            except DBAPIError as exc:
                return exc.orig.args[0]["C"]

    yield execute
    engine.dispose()


def count(run: Callable, role, table: str) -> int:
    return run(role, f"SELECT count(*) FROM {table}")[0][0]


def test_without_a_known_user_nothing_is_visible(db, run) -> None:
    with db.connect() as conn:
        tables = [t for (t,) in conn.execute(text(
            "SELECT DISTINCT table_name FROM information_schema.role_table_grants "
            "WHERE grantee = 'dmvma_api' AND privilege_type = 'SELECT'"))]
    assert "findings" in tables and "recommendations" in tables
    for who in (None, STRANGER):
        for table in set(tables) - {"app_environment"}:
            assert count(run, who, table) == 0, (who, table)
        assert count(run, who, "organizations") == 0
        assert run(who, "SELECT * FROM finding_counts()") == []


def test_viewers_see_only_approved_items(db, run, ids, tmp_path) -> None:
    assert count(run, "reviewer", "findings") == 5 and count(run, "viewer", "findings") == 4
    assert run("viewer", "SELECT DISTINCT review_status FROM findings") == [("approved",)]
    assert run("viewer", "SELECT 1 FROM finding_evidence WHERE finding_id = :f",
               f=ids.pending) == []
    for table in ("recommendations", "recommendation_findings", "recommendation_reviews"):
        assert count(run, "viewer", table) == 0, table  # the only one is still a draft
    assert count(run, "reviewer", "recommendations") == 1
    _decide(db, tmp_path)
    assert count(run, "viewer", "recommendations") == 1
    assert count(run, "viewer", "recommendation_findings") == 3
    for table in ("research_runs", "usage_records", "user_role_events"):
        assert count(run, "viewer", table) == 0


def test_viewers_cannot_write_anything(run, ids) -> None:
    who = email("viewer")
    assert run("viewer", APPROVE, who=who, f=ids.dues) == 0  # no row qualifies for the update
    assert run("viewer", APPROVE, who=who, f=ids.pending) == 0
    assert run("viewer", REVIEW, f=ids.dues, who=who, id=USERS["viewer"]) == DENIED
    assert run("viewer", "UPDATE recommendations SET review_status = 'approved', "
                         "reviewed_by = :who, reviewed_at = now()", who=who) == 0


@pytest.mark.parametrize("role", ["viewer", "reviewer"])
def test_nobody_can_give_themselves_a_role(run, role: str) -> None:
    assert count(run, role, "user_roles") == 1  # only their own entry
    assert run(role, "UPDATE user_roles SET role = 'admin'") == 0
    assert run(role, "DELETE FROM user_roles") == 0
    assert run(role, "INSERT INTO user_roles (user_id, email, role) VALUES (:i, 'x', 'admin')",
               i=STRANGER) == DENIED
    assert run(role, "INSERT INTO user_role_events (actor_user_id, target_user_id, target_email) "
                     "VALUES (:i, :i, 'x')", i=USERS[role]) == DENIED


def test_reviews_can_only_be_signed_with_the_callers_identity(run, ids) -> None:
    me, my_id = email("reviewer"), USERS["reviewer"]
    assert run("reviewer", REVIEW, f=ids.pending, who=me, id=my_id) == 1
    for who, user_id in ((email("admin"), my_id), (me, USERS["admin"]), (me, None)):
        assert run("reviewer", REVIEW, f=ids.pending, who=who, id=user_id) == DENIED
    assert run("reviewer", APPROVE, who=me, f=ids.pending) == 1
    assert run("reviewer", APPROVE, who=email("admin"), f=ids.pending) == DENIED


def test_database_refuses_to_approve_unverifiable_findings(db, run, ids) -> None:
    with db.begin() as conn:
        conn.execute(text("UPDATE findings SET evidence_state = 'stale' WHERE id = :f"),
                     {"f": ids.pending})
    assert run("reviewer", APPROVE, who=email("reviewer"), f=ids.pending) == DENIED


@pytest.mark.parametrize("sql", [
    "UPDATE findings SET claim = 'x'",
    "UPDATE findings SET auto_status = 'supported'",
    "UPDATE recommendations SET title = 'x'",
    "UPDATE recommendations SET priority = 'high'",
    "UPDATE finding_reviews SET reviewer = 'x'",
    "DELETE FROM finding_reviews",
    "UPDATE recommendation_reviews SET decision = 'approved'",
    "DELETE FROM recommendation_reviews",
    "UPDATE user_role_events SET new_role = 'admin'",
    "DELETE FROM user_role_events",
    "DELETE FROM findings",
    "DELETE FROM recommendations",
    "INSERT INTO organizations (canonical_name, normalized_name) VALUES ('x', 'x')",
    "UPDATE organizations SET tier = 'core_peer'",
    "INSERT INTO usage_records (provider) VALUES ('openai')",
    "UPDATE app_environment SET mode = 'demo'",
    "TRUNCATE findings",
    "SELECT inventory_row FROM organizations",
    "SELECT source_records FROM organizations",
    "SELECT data_conflicts FROM organizations",
    "SELECT * FROM organizations",
    "SELECT * FROM capability_assessments",
    "SELECT * FROM org_embeddings",
    "SELECT * FROM alembic_version",
    "ALTER TABLE findings DISABLE ROW LEVEL SECURITY",
    "CREATE TABLE stolen (x int)",
    "SET ROLE dmvma",
    "SELECT pg_read_file('/etc/passwd')",
])
def test_even_an_admin_session_cannot(run, sql: str) -> None:
    """Text, scores, raw inventory rows, history and structure are out of reach for the API."""
    assert run("admin", sql) == DENIED, sql


def test_login_is_restricted(db, run) -> None:
    with db.connect() as conn:
        assert conn.execute(text(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles "
            "WHERE rolname = :n"), {"n": LOGIN}).one() == (False, False, False, False)
        # Nothing in the public schema may be readable by "everyone".
        assert conn.execute(text(
            "SELECT count(*) FROM information_schema.role_table_grants "
            "WHERE grantee = 'PUBLIC' AND table_schema = 'public'")).scalar() == 0
    assert run("admin", "SELECT app_role()") == [("admin",)]


def test_identity_does_not_survive_the_transaction(db) -> None:
    engine = create_engine(prepare_internal(db), pool_size=1, max_overflow=0)
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.user_id', :i, true)"),
                     {"i": str(USERS["admin"])})
        assert conn.execute(text("SELECT app_role()")).scalar() == "admin"
    with engine.begin() as conn:  # the same pooled connection, next request
        assert conn.execute(text("SELECT app_role()")).scalar() is None
    engine.dispose()
