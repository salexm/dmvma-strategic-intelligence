"""The public demo (synthetic, resettable, no administrator) and the internal local setup.

Both use their own throwaway databases and login names, never the ones a developer may have."""

from __future__ import annotations

import json
import uuid
from collections import Counter

import httpx
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from dmvma_intel import demo_seed, local_setup
from dmvma_intel.api import guard
from dmvma_intel.api.app import create_app
from dmvma_intel.api.auth import SupabaseVerifier
from dmvma_intel.api.settings import ApiSettings
from dmvma_intel.dbsetup import WEB_ROLES, SetupError
from dmvma_intel.models import (
    Finding,
    Organization,
    Recommendation,
    UserRole,
    UserRoleEvent,
)

from .api_support import Api, code, internal_settings, login_url, token, verifier

pytestmark = pytest.mark.integration
DEMO_LOGIN, DEMO_PASSWORD = "dmvma_test_demo_api", "100%-made-up'password"
SETUP_LOGIN, SETUP_AUTH = "dmvma_test_setup_api", "dmvma_test_auth"


@pytest.fixture(scope="module")
def server(pg_url: str):
    engine = create_engine(make_url(pg_url).set(database="postgres"),
                           isolation_level="AUTOCOMMIT")
    yield engine
    engine.dispose()


def _fresh_database(server, name: str) -> str:
    with server.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    return server.url.set(database=name).render_as_string(hide_password=False)


def _drop(server, databases: tuple[str, ...], roles: tuple[str, ...]) -> None:
    with server.connect() as conn:
        for name in databases:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        for name in roles:
            conn.execute(text(f'DROP ROLE IF EXISTS "{name}"'))


# --- Demo -------------------------------------------------------------------------------------


def _like_supabase(server, url: str) -> list[str]:
    """Web roles that automatically get access to every new object. Returns the roles made."""
    with server.connect() as conn:
        missing = [r for r in WEB_ROLES if not conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": r}).scalar()]
        for role in missing:
            conn.execute(text(f"CREATE ROLE {role} NOLOGIN"))
    engine = create_engine(url)
    with engine.begin() as conn:
        for role in WEB_ROLES:
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
            for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
                conn.execute(text(
                    f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON {kind} TO {role}"))
    engine.dispose()
    return missing


@pytest.fixture(scope="module")
def demo_url(server):
    url = _fresh_database(server, "dmvma_test_demo")
    roles = _like_supabase(server, url)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(demo_seed, "API_LOGIN", DEMO_LOGIN)
        demo_seed.prepare(url, DEMO_PASSWORD)
    yield url
    _drop(server, ("dmvma_test_demo",), (DEMO_LOGIN, *roles))


@pytest.fixture
def owner(demo_url):
    engine = create_engine(demo_url)
    yield engine
    with engine.begin() as conn:  # leave the baseline for the next test
        conn.execute(text("UPDATE demo_state SET last_reset = now() - interval '1 day'"))
        conn.execute(text("SELECT demo_reset(1)"))
    engine.dispose()


@pytest.fixture
def demo(demo_url, owner, tmp_path, monkeypatch) -> Api:
    for name in guard.FORBIDDEN_IN_DEMO:
        monkeypatch.delenv(name, raising=False)
    settings = ApiSettings(_env_file=None, mode="demo", demo_requests_per_minute=10_000,
                           demo_allow_reviews=True,
                           database_url=login_url(demo_url, DEMO_LOGIN, DEMO_PASSWORD))
    api = Api(create_app(settings, root=tmp_path), client=("203.0.113.9", 4000))
    yield api
    api.app.state.engine.dispose()


def _session(demo: Api, role: str) -> str:
    response = demo.post("/demo/session", {"role": role}, as_=None)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _reject(demo: Api, bearer: str, item: dict, **kw):
    detail = demo.ok(f"/review/findings/{item['id']}", bearer=bearer)
    return demo.post(f"/review/findings/{item['id']}/decision", {
        "decision": "reject", "reason": "outdated", "content_hash": detail["content_hash"],
        "expected_status": detail["review_status"]} | kw, bearer=bearer)


def test_demo_data_covers_every_state(owner) -> None:
    with Session(owner) as s:
        assert s.scalar(select(func.count()).select_from(Organization)) == 61
        assert set(Counter(s.scalars(select(Finding.review_status)))) == {
            "approved", "pending", "rejected"}
        assert Counter(s.scalars(select(Recommendation.review_status))) == {
            "approved": 4, "pending": 2, "rejected": 1}


def test_supabase_web_roles_get_nothing(owner) -> None:
    with owner.connect() as conn:
        for role in WEB_ROLES:
            tables, functions = conn.execute(text(
                "SELECT (SELECT count(*) FROM pg_class c WHERE relnamespace = 'public'"
                "::regnamespace AND relkind = 'r' AND has_table_privilege(:r, c.oid, "
                "'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')), (SELECT count(*) FROM pg_proc p "
                "WHERE pronamespace = 'public'::regnamespace "
                "AND has_function_privilege(:r, p.oid, 'EXECUTE'))"),
                {"r": role}).one()
            assert (role, tables, functions) == (role, 0, 0)


def test_demo_is_labelled_and_entirely_invented(demo: Api, owner) -> None:
    assert "invented" in demo.ok("/meta", as_=None)["demo_notice"]
    with owner.connect() as conn:
        dump = " ".join(str(row) for table in (
            "organizations", "source_pages", "content_snapshots", "findings", "recommendations",
            "finding_reviews", "recommendation_reviews", "capability_assessments", "user_roles")
            for row in conn.execute(text(f"SELECT * FROM {table}")))
        urls = conn.execute(text("SELECT url FROM source_pages UNION "
                                 "SELECT website_url FROM organizations")).scalars().all()
    assert "dmvma" not in dump.lower()
    assert all(u.split("/")[2].endswith(".example.org") for u in urls)


def test_demo_has_no_way_to_become_admin(demo: Api, owner) -> None:
    assert demo.post("/demo/session", {"role": "admin"}, as_=None).status_code == 422
    bearer = _session(demo, "reviewer")
    for method, path in (("GET", "/admin/users"), ("GET", "/admin/role-events"),
                         ("PUT", f"/admin/users/{uuid.UUID(int=1)}/role")):
        assert demo.call(method, path, bearer=bearer).status_code == 404
    restricted = create_engine(make_url(login_url(
        owner.url.render_as_string(hide_password=False), DEMO_LOGIN, DEMO_PASSWORD)))
    for engine, state in ((restricted, "42501"), (owner, "23514")):  # even the owner is refused
        with pytest.raises(DBAPIError) as err, engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.user_id', :i, true)"),
                         {"i": str(demo.app.state.verifier.USERS["reviewer"])})
            conn.execute(text("INSERT INTO user_roles (user_id, email, role) "
                              "VALUES (:i, 'x@example.org', 'admin')"), {"i": uuid.UUID(int=5)})
        assert err.value.orig.args[0]["C"] == state
    restricted.dispose()


def test_demo_and_internal_sign_in_do_not_mix(demo: Api) -> None:
    assert code(demo.get("/me", bearer=token())) == "invalid_token"
    with pytest.raises(Exception, match="invalid_token"):
        verifier().user_id(_session(demo, "reviewer"))
    assert not isinstance(demo.app.state.verifier, SupabaseVerifier)


def test_demo_changes_are_real_but_resettable(demo: Api, owner) -> None:
    reviewer, viewer = _session(demo, "reviewer"), _session(demo, "viewer")
    before = demo.ok("/overview", bearer=reviewer)
    published = demo.ok("/recommendations", bearer=viewer)
    assert published and before["recommendations"]["approved_but_stale"] == 1
    cited = {"id": published[0]["finding_ids"][0]}
    assert code(_reject(demo, reviewer, cited, comment="visitor text")) == "comments_disabled"
    assert _reject(demo, reviewer, cited).status_code == 200
    assert len(demo.ok("/recommendations", bearer=viewer)) == len(published) - 1
    blocked = demo.post("/demo/reset", None, bearer=viewer)
    assert blocked.status_code == 429  # seconds after the last reset
    with owner.begin() as conn:
        conn.execute(text("UPDATE demo_state SET last_reset = now() - interval '1 minute'"))
    assert demo.post("/demo/reset", None, bearer=viewer).status_code == 204
    assert demo.ok("/overview", bearer=reviewer) == before
    assert demo.ok("/recommendations", bearer=viewer) == published


def test_demo_resets_itself_when_someone_signs_in(demo: Api, owner) -> None:
    reviewer = _session(demo, "reviewer")
    item = demo.ok("/review/findings", bearer=reviewer)["items"][0]
    assert _reject(demo, reviewer, item).status_code == 200
    _session(demo, "viewer")  # too early
    path = f"/review/findings/{item['id']}"
    assert demo.ok(path, bearer=reviewer)["review_status"] == "rejected"
    with owner.begin() as conn:
        conn.execute(text("UPDATE demo_state SET last_reset = now() - interval '31 minutes'"))
    _session(demo, "viewer")
    restored = demo.ok(path, bearer=reviewer)
    assert restored["review_status"] == item["review_status"] and restored["history"] == []


def test_demo_is_read_only_unless_reviews_are_switched_on(demo: Api, owner, tmp_path) -> None:
    assert ApiSettings.model_fields["demo_allow_reviews"].default is False
    settings = demo.app.state.settings.model_copy(update={"demo_allow_reviews": False})
    api = Api(create_app(settings, root=tmp_path))
    assert api.ok("/meta", as_=None)["reviews_enabled"] is False
    bearer = _session(api, "reviewer")
    item = api.ok("/review/findings", bearer=bearer)["items"][0]  # looking is still possible
    refused = _reject(api, bearer, item)
    assert (refused.status_code, code(refused)) == (403, "read_only")
    rec = api.ok("/recommendations", bearer=bearer)[0]
    assert code(api.post(f"/review/recommendations/{rec['id']}/decision", {
        "decision": "reject", "content_hash": "0" * 64, "expected_status": "pending"},
        bearer=bearer)) == "read_only"
    api.app.state.engine.dispose()


def test_demo_rate_limit(demo_url, tmp_path, monkeypatch, demo: Api) -> None:
    settings = demo.app.state.settings.model_copy(update={"demo_requests_per_minute": 2})
    api = Api(create_app(settings, root=tmp_path), client=("203.0.113.9", 4000))
    assert [api.get("/health", as_=None).status_code for _ in range(3)] == [200, 200, 429]
    other = {"X-Forwarded-For": "198.51.100.7"}
    assert api.get("/health", as_=None, headers=other).status_code == 200
    api.app.state.engine.dispose()


def test_modes_cannot_open_each_others_database(demo_url, tmp_path) -> None:
    url = login_url(demo_url, DEMO_LOGIN, DEMO_PASSWORD)
    with pytest.raises(guard.UnsafeEnvironment, match="marked 'demo'"):
        create_app(internal_settings(url), root=tmp_path, verifier=verifier())


def test_seeder_never_touches_other_data(server) -> None:
    url = _fresh_database(server, "dmvma_test_other")
    engine = create_engine(url)
    try:
        for sql in ("CREATE TABLE organizations (id int); INSERT INTO organizations VALUES (1)",
                    "CREATE TABLE app_environment (mode text); "
                    "INSERT INTO app_environment VALUES ('internal')"):
            with engine.begin() as conn:
                for part in sql.split("; "):
                    conn.execute(text(part))
            with pytest.raises(SetupError):
                demo_seed.prepare(url, DEMO_PASSWORD)
            with engine.connect() as conn:
                assert conn.execute(text("SELECT count(*) FROM organizations")).scalar() == 1
    finally:
        engine.dispose()
        _drop(server, ("dmvma_test_other",), ())


# --- Internal setup ---------------------------------------------------------------------------


@pytest.fixture
def setup_names(monkeypatch) -> None:
    monkeypatch.setattr(local_setup, "API_LOGIN", SETUP_LOGIN)
    monkeypatch.setattr(local_setup, "AUTH_NAME", SETUP_AUTH)


def test_internal_setup(server, db, tmp_path, setup_names, capsys) -> None:
    folder, url = tmp_path / "local", db.url.render_as_string(hide_password=False)
    local_setup.init(url, folder)
    try:
        api_env = local_setup._read(folder / "api.env")
        auth_env = local_setup._read(folder / "auth.env")
        assert api_env["API_MODE"] == "internal" and auth_env["GOTRUE_DISABLE_SIGNUP"] == "true"
        assert "d" in json.loads(auth_env["GOTRUE_JWT_KEYS"])[0]
        assert "GOTRUE_JWT_KEYS" not in api_env  # the API never holds the signing key
        settings = ApiSettings(_env_file=folder / "api.env")
        app = create_app(settings, root=tmp_path, verifier=verifier())  # passes every check
        app.state.engine.dispose()
        with pytest.raises(DBAPIError):  # the API login cannot open the password database
            create_engine(make_url(api_env["API_DATABASE_URL"]).set(database=SETUP_AUTH)).connect()
        with pytest.raises(SetupError, match="already set up"):
            local_setup.init(url, folder)
        assert capsys.readouterr().out == ""
    finally:
        with db.begin() as conn:
            conn.execute(text(f"DROP OWNED BY {SETUP_LOGIN}"))
        _drop(server, (SETUP_AUTH,), (SETUP_LOGIN, SETUP_AUTH))


def test_internal_setup_refuses_remote_unmigrated_and_demo_databases(
        server, demo_url, tmp_path, setup_names) -> None:
    empty = _fresh_database(server, "dmvma_test_empty")
    try:
        for url, message in (
                ("postgresql+pg8000://u:p@db.example.org/x", "local-only"),
                (empty, "latest migration"), (demo_url, "already marked 'demo'")):
            with pytest.raises(SetupError, match=message):
                local_setup.init(url, tmp_path / "local")
        assert not (tmp_path / "local").exists()
    finally:
        _drop(server, ("dmvma_test_empty",), (SETUP_LOGIN, SETUP_AUTH))


def test_add_user_records_each_change_once(db, tmp_path, monkeypatch) -> None:
    url, person = db.url.render_as_string(hide_password=False), uuid.UUID(int=7)
    monkeypatch.setattr(local_setup, "_account", lambda *a: person)
    with pytest.raises(SetupError, match="not marked internal"):
        local_setup.add_user(url, "a@example.org", "viewer", "long-password-1")
    with db.begin() as conn:
        conn.execute(text("INSERT INTO app_environment (mode) VALUES ('internal')"))
    for role in ("viewer", "viewer", "admin"):
        local_setup.add_user(url, " A@Example.org ", role, "long-password-1")
    with pytest.raises(SetupError, match="at least 12"):
        local_setup.add_user(url, "a@example.org", "viewer", "short")
    with Session(db) as s:
        assert [(r.email, r.role) for r in s.scalars(select(UserRole))] == [
            ("a@example.org", "admin")]
        assert [(e.actor_user_id, e.old_role, e.new_role) for e in s.scalars(
            select(UserRoleEvent).order_by(UserRoleEvent.id))] == [
            (None, None, "viewer"), (None, "viewer", "admin")]


def test_mistyped_password_changes_nothing(monkeypatch, capsys) -> None:
    typed = iter(("first-long-password", "other-long-password"))
    monkeypatch.setattr(local_setup.getpass, "getpass", lambda prompt: next(typed))
    monkeypatch.setattr(local_setup, "add_user", lambda *a: pytest.fail("must not be called"))
    with pytest.raises(SystemExit, match="differ") as err:
        local_setup.main(["add-user", "a@example.org", "--role", "admin"])
    assert "password-" not in str(err.value) + capsys.readouterr().out
    assert "long-password" not in str(err.value)


def test_forgotten_password_is_replaced_for_that_account_only(tmp_path, monkeypatch) -> None:
    local_setup._write(tmp_path / "auth.env", {
        "GOTRUE_JWT_ISSUER": "http://127.0.0.1:9999",
        "GOTRUE_JWT_KEYS": json.dumps([local_setup.signing_key()])})
    ann, sent = uuid.UUID(int=1), []

    def server(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"].startswith("Bearer ey")
        if request.method == "GET":
            return httpx.Response(200, json={"users": [
                {"id": str(uuid.UUID(int=2)), "email": "bo@example.org"},
                {"id": str(ann), "email": "ann@example.org"}]})
        sent.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    client = httpx.Client
    monkeypatch.setattr(local_setup.httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(server), **kw))
    local_setup.set_password(" Ann@Example.org ", "long-password-2", tmp_path)
    assert sent == [("PUT", f"/admin/users/{ann}", {"password": "long-password-2"})]
    for email, password, problem in (("cy@example.org", "long-password-2", "no account"),
                                     ("ann@example.org", "short", "at least 12")):
        with pytest.raises(SetupError, match=problem):
            local_setup.set_password(email, password, tmp_path)
    assert len(sent) == 1
