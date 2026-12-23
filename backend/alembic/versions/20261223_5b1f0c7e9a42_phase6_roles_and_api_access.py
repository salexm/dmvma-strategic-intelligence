"""phase6: reviewer role, reviewer identities, environment marker, restricted API access

Additive: no table or column is dropped and no existing row is changed.

Database-level access control for the web API:
- ``dmvma_api`` is a NOLOGIN group role with only the privileges the API needs. It cannot read
  raw inventory columns, and it cannot change or delete review history.
- The API sets ONLY the authenticated user id (``app.user_id``) per transaction. Policies look
  the role up in ``user_roles`` themselves, so a bug in the API cannot claim a higher role.
- Supabase's ``anon`` / ``authenticated`` roles get nothing: the browser never talks to the
  database directly.

Revision ID: 5b1f0c7e9a42
Revises: da8ac432941f
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "5b1f0c7e9a42"
down_revision: str | None = "da8ac432941f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_TABLES = ("user_role_events", "app_environment")

# Everything on organizations except raw workbook rows, provenance records and owner notes.
# Explicit on purpose: a column added later stays unreadable until someone decides otherwise.
ORGANIZATION_COLUMNS = (
    "id, canonical_name, normalized_name, aliases, website_url, website_domain, location_raw, "
    "geo_scope, org_type, mission, audience, programs, inventory_category, "
    "inventory_classification, relevance_score, relevance_coverage, criterion_scores, "
    "relevance_explanation, ranking_version, tier, tier_source, is_pilot, is_shortlisted, "
    "operating_status, research_mode, is_reference, created_at, updated_at")

ANY_ROLE = "(SELECT app_role()) IS NOT NULL"
REVIEWER = "(SELECT app_role()) IN ('reviewer', 'admin')"
ADMIN = "(SELECT app_role()) = 'admin'"
FINDING_VISIBLE = "EXISTS (SELECT 1 FROM findings f WHERE f.id = finding_id)"
RECOMMENDATION_VISIBLE = ("EXISTS (SELECT 1 FROM recommendations r "
                          "WHERE r.id = recommendation_id)")
# table -> condition for SELECT. Sub-selects run with the caller's own policies, so a viewer's
# access to evidence follows from their access to the finding itself.
READ_POLICIES = {
    "organizations": ANY_ROLE,
    "source_pages": ANY_ROLE,
    "content_snapshots": ANY_ROLE,
    "ranking_results": ANY_ROLE,
    "finding_links": ANY_ROLE,
    "findings": f"{REVIEWER} OR ({ANY_ROLE} AND review_status = 'approved')",
    "finding_evidence": FINDING_VISIBLE,
    "finding_assessments": FINDING_VISIBLE,
    "finding_reviews": FINDING_VISIBLE,
    "recommendations": (f"{REVIEWER} OR ({ANY_ROLE} AND is_current "
                        "AND review_status = 'approved')"),
    "recommendation_findings": RECOMMENDATION_VISIBLE,
    "recommendation_reviews": RECOMMENDATION_VISIBLE,
    "research_runs": REVIEWER,
    "usage_records": REVIEWER,
    "user_roles": f"user_id = (SELECT app_user_id()) OR {ADMIN}",
    "user_role_events": ADMIN,
    "app_environment": "true",
}
REVIEW_COLUMNS = "(review_status, reviewed_by, reviewed_at, review_note{extra})"

FUNCTIONS = [
    """CREATE FUNCTION app_user_id() RETURNS uuid LANGUAGE sql STABLE
       SET search_path = pg_catalog
       AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$""",
    # SECURITY DEFINER: these read user_roles / findings on behalf of the policies.
    """CREATE FUNCTION app_role() RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
       SET search_path = pg_catalog
       AS $$ SELECT role::text FROM public.user_roles
             WHERE user_id = public.app_user_id() $$""",
    """CREATE FUNCTION app_user_email() RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
       SET search_path = pg_catalog
       AS $$ SELECT left(email, 120) FROM public.user_roles
             WHERE user_id = public.app_user_id() $$""",
    # Counts only: lets a viewer see HOW MANY findings are unreviewed without seeing them.
    """CREATE FUNCTION finding_counts()
       RETURNS TABLE (org_id bigint, capability_area text, review_status text, n bigint)
       LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
       AS $$ SELECT f.org_id, f.capability_area::text, f.review_status::text, count(*)
             FROM public.findings f WHERE public.app_role() IS NOT NULL
             GROUP BY 1, 2, 3 $$""",
]
FUNCTION_NAMES = ("finding_counts()", "app_user_email()", "app_role()", "app_user_id()")


def upgrade() -> None:
    op.create_table(
        "app_environment",
        sa.Column("singleton", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("mode", sa.String(length=10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.CheckConstraint("mode IN ('internal', 'demo')",
                           name=op.f("ck_app_environment_mode_valid")),
        sa.CheckConstraint("singleton", name=op.f("ck_app_environment_one_row")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("pk_app_environment")),
    )
    op.create_table(
        "user_role_events",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("target_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target_email", sa.String(length=320), nullable=False),
        sa.Column("old_role", sa.String(length=10), nullable=True),
        sa.Column("new_role", sa.String(length=10), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.CheckConstraint("old_role IN ('admin', 'reviewer', 'viewer')",
                           name=op.f("ck_user_role_events_old_role_valid")),
        sa.CheckConstraint("new_role IN ('admin', 'reviewer', 'viewer')",
                           name=op.f("ck_user_role_events_new_role_valid")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_role_events")),
    )
    op.create_index(op.f("ix_user_role_events_target_user_id"), "user_role_events",
                    ["target_user_id"])
    for table in ("finding_reviews", "recommendation_reviews"):
        op.add_column(table, sa.Column("reviewer_user_id", postgresql.UUID(as_uuid=True),
                                       nullable=True))
    # Widened vocabulary; every existing value stays valid.
    op.drop_constraint(op.f("ck_user_roles_role_valid"), "user_roles", type_="check")
    op.create_check_constraint(op.f("ck_user_roles_role_valid"), "user_roles",
                               "role IN ('admin', 'reviewer', 'viewer')")
    for table in RLS_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    _create_access_rules()


def _create_access_rules() -> None:
    # Roles are server-wide, so the role may already exist (e.g. from another database).
    op.execute("""DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dmvma_api') THEN
            CREATE ROLE dmvma_api NOLOGIN;
        END IF; END $$""")
    op.execute("""DO $$ DECLARE r text; BEGIN
        FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', r);
                EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %I', r);
            END IF;
        END LOOP; END $$""")
    for ddl in FUNCTIONS:
        op.execute(ddl)
    for name in FUNCTION_NAMES:
        op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO dmvma_api")

    op.execute("GRANT USAGE ON SCHEMA public TO dmvma_api")
    for table, condition in READ_POLICIES.items():
        columns = f" ({ORGANIZATION_COLUMNS})" if table == "organizations" else ""
        op.execute(f"GRANT SELECT{columns} ON {table} TO dmvma_api")
        op.execute(f"CREATE POLICY api_read ON {table} FOR SELECT TO dmvma_api "
                   f"USING ({condition})")

    # Reviews: only a reviewer or admin, only the review columns, only under their own name.
    for table, extra, approvable in (
            ("findings", ", updated_at", "stage_a_passed AND evidence_state = 'current'"),
            ("recommendations", "", "is_current")):
        op.execute(f"GRANT UPDATE {REVIEW_COLUMNS.format(extra=extra)} ON {table} TO dmvma_api")
        op.execute(
            f"CREATE POLICY api_review ON {table} FOR UPDATE TO dmvma_api USING ({REVIEWER}) "
            f"WITH CHECK ({REVIEWER} AND reviewed_by = (SELECT app_user_email()) "
            f"AND (review_status = 'rejected' OR (review_status = 'approved' AND {approvable})))")
    for table in ("finding_reviews", "recommendation_reviews"):
        op.execute(f"GRANT INSERT ON {table} TO dmvma_api")
        op.execute(f"GRANT USAGE ON SEQUENCE {table}_id_seq TO dmvma_api")
        op.execute(
            f"CREATE POLICY api_append ON {table} FOR INSERT TO dmvma_api WITH CHECK "
            f"({REVIEWER} AND reviewer_user_id = (SELECT app_user_id()) "
            "AND reviewer = (SELECT app_user_email()))")

    # Access management: admins only; every change must be recorded under their own id.
    op.execute("GRANT INSERT, UPDATE, DELETE ON user_roles TO dmvma_api")
    op.execute(f"CREATE POLICY api_admin ON user_roles FOR ALL TO dmvma_api USING ({ADMIN}) "
               f"WITH CHECK ({ADMIN})")
    op.execute("GRANT INSERT ON user_role_events TO dmvma_api")
    op.execute("GRANT USAGE ON SEQUENCE user_role_events_id_seq TO dmvma_api")
    op.execute("CREATE POLICY api_append ON user_role_events FOR INSERT TO dmvma_api "
               f"WITH CHECK ({ADMIN} AND actor_user_id = (SELECT app_user_id()))")


def downgrade() -> None:
    for table in READ_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS api_read ON {table}")
    for policy, table in (("api_review", "findings"), ("api_review", "recommendations"),
                          ("api_append", "finding_reviews"),
                          ("api_append", "recommendation_reviews"),
                          ("api_append", "user_role_events"), ("api_admin", "user_roles")):
        op.execute(f"DROP POLICY {policy} ON {table}")
    # Removes this database's grants only; the server-wide role itself is left in place.
    op.execute("DROP OWNED BY dmvma_api")
    for name in FUNCTION_NAMES:
        op.execute(f"DROP FUNCTION {name}")
    # Fails (safely) if a reviewer still exists, instead of silently changing their role.
    op.drop_constraint(op.f("ck_user_roles_role_valid"), "user_roles", type_="check")
    op.create_check_constraint(op.f("ck_user_roles_role_valid"), "user_roles",
                               "role IN ('admin', 'viewer')")
    for table in ("finding_reviews", "recommendation_reviews"):
        op.drop_column(table, "reviewer_user_id")
    op.drop_index(op.f("ix_user_role_events_target_user_id"), table_name="user_role_events")
    op.drop_table("user_role_events")
    op.drop_table("app_environment")
