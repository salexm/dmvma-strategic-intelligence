"""Web API without a database: settings, environment isolation, tokens, schema, imports."""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
from pathlib import Path

import jwt
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from dmvma_intel.api import guard
from dmvma_intel.api.__main__ import SCHEMA_PATH
from dmvma_intel.api.app import mount, schema_json
from dmvma_intel.api.auth import DemoSessions
from dmvma_intel.api.demo import RateLimiter
from dmvma_intel.api.errors import ApiError
from dmvma_intel.api.schemas import DemoSessionRequest
from dmvma_intel.api.settings import ApiSettings, is_loopback, load_api_settings
from dmvma_intel.dbsetup import SetupError, tls_arguments

from .api_support import (
    ISSUER,
    KEY,
    OTHER_KEY,
    USERS,
    internal_settings,
    token,
    unsigned_token,
    verifier,
)

LOCAL_DB = "postgresql+pg8000://u:p@127.0.0.1:5433/x"
REMOTE_DB = "postgresql+pg8000://u:p@db.example.org/x"


def _demo_settings(**kw) -> ApiSettings:
    return ApiSettings(_env_file=None, **({"mode": "demo", "database_url": REMOTE_DB} | kw))


# --- Settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize("kw", [
    {"database_url": REMOTE_DB},
    {"auth_issuer": "https://auth.example.org"},
    {"auth_jwks_url": "https://auth.example.org/keys"},
    {"cors_origins": ["https://dashboard.example.org"]},
    {"allowed_hosts": ["dashboard.example.org"]},
    {"allowed_hosts": ["*"]},
    {"cors_origins": ["*"]},
    {"auth_issuer": None},
])
def test_internal_mode_is_local_only(kw: dict) -> None:
    internal_settings(LOCAL_DB)
    with pytest.raises(ValidationError):
        internal_settings(LOCAL_DB, **kw)


def test_mode_is_required_and_demo_cannot_use_real_sign_in(monkeypatch) -> None:
    for name in [n for n in os.environ if n.startswith("API_")]:
        monkeypatch.delenv(name)
    with pytest.raises(ValidationError):
        ApiSettings(_env_file=None, database_url=LOCAL_DB)
    with pytest.raises(ValidationError):
        _demo_settings(auth_issuer=ISSUER)


@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", True), ("localhost", True), ("::1", True), ("[::1]", True),
    ("0.0.0.0", False), ("10.0.0.4", False), ("localhost.example.org", False), ("", False),
    (None, False)])
def test_loopback(host: str | None, expected: bool) -> None:
    assert is_loopback(host) is expected


@pytest.mark.parametrize("host,verified", [
    ("127.0.0.1", False), ("localhost", False), ("db", False),
    ("db.example.org", True), ("10.0.0.4", True), ("[2001:db8::1]", True)])
def test_remote_databases_need_a_verified_certificate(host: str, verified: bool) -> None:
    arguments = tls_arguments(f"postgresql+pg8000://u:p@{host}:5432/x")
    assert bool(arguments) is verified
    if verified:
        context = arguments["ssl_context"]
        assert context.check_hostname and context.verify_mode is ssl.CERT_REQUIRED


def test_a_broken_certificate_file_is_an_error_not_a_fallback() -> None:
    with pytest.raises(SetupError, match="not valid"):
        tls_arguments(REMOTE_DB, "-----BEGIN CERTIFICATE-----\nbroken\n")


def test_demo_accepts_the_name_its_host_gives_it(monkeypatch) -> None:
    for name in [n for n in os.environ if n.startswith("API_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "demo.example.org")
    monkeypatch.setenv("API_MODE", "demo")
    monkeypatch.setenv("API_DATABASE_URL", REMOTE_DB)
    assert load_api_settings().allowed_hosts == ["127.0.0.1", "localhost", "demo.example.org"]
    monkeypatch.setenv("API_MODE", "internal")
    monkeypatch.setenv("API_DATABASE_URL", LOCAL_DB)
    monkeypatch.setenv("API_AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("API_AUTH_JWKS_URL", f"{ISSUER}/keys")
    assert "demo.example.org" not in load_api_settings().allowed_hosts


# --- Demo process isolation -------------------------------------------------------------------


@pytest.mark.parametrize("name", guard.FORBIDDEN_IN_DEMO)
def test_demo_refuses_provider_keys_without_printing_them(name: str, tmp_path) -> None:
    with pytest.raises(guard.UnsafeEnvironment) as err:
        guard.check_process(_demo_settings(), {name: "very-secret-value"}, tmp_path)
    assert name in str(err.value) and "very-secret-value" not in str(err.value)


@pytest.mark.parametrize("name", guard.FORBIDDEN_PATHS_IN_DEMO)
def test_demo_refuses_to_run_next_to_confidential_folders(name: str, tmp_path) -> None:
    guard.check_process(_demo_settings(), {}, tmp_path)
    (tmp_path / name).mkdir()
    with pytest.raises(guard.UnsafeEnvironment, match="exists next to"):
        guard.check_process(_demo_settings(), {}, tmp_path)


# --- Tokens -----------------------------------------------------------------------------------


def test_valid_token_gives_only_the_user_id() -> None:
    assert verifier().user_id(token()) == USERS["viewer"]


def _bad_tokens() -> dict[str, str]:
    now = int(time.time())
    return {
        "expired": token(exp=now - 5),
        "other issuer": token(iss="http://127.0.0.1:1"),
        "other audience": token(aud="somebody-else"),
        "other key": token(key=OTHER_KEY),
        "unknown key id": token(kid="nobody"),
        "symmetric algorithm": token(key="k" * 40, algorithm="HS256"),
        "no signature": unsigned_token(),
        "service token": token(role="service_role"),
        "anonymous session": token(is_anonymous=True),
        "not a user id": token(sub="admin"),
        "garbage": "not.a.token",
        **{f"no {c}": token(drop=c) for c in ("exp", "iat", "sub", "iss", "aud", "role")},
        "demo token": DemoSessions().issue("reviewer"),
    }


@pytest.mark.parametrize("case", list(_bad_tokens()))
def test_bad_tokens_are_refused(case: str) -> None:
    with pytest.raises(ApiError) as err:
        verifier().user_id(_bad_tokens()[case])
    assert err.value.status == 401


def test_unreachable_sign_in_server_is_not_a_bad_token() -> None:
    v = verifier()

    def down() -> None:
        raise jwt.PyJWKClientConnectionError("offline")

    v._keys.fetch_data = down
    with pytest.raises(ApiError) as err:
        v.user_id(token())
    assert err.value.status == 503


def test_demo_sessions_have_no_admin_and_accept_nothing_else() -> None:
    demo = DemoSessions()
    assert set(demo.USERS) == {"viewer", "reviewer"}
    assert demo.user_id(demo.issue("reviewer")) == demo.USERS["reviewer"]
    with pytest.raises(KeyError):
        demo.issue("admin")
    with pytest.raises(ValidationError):
        DemoSessionRequest(role="admin")
    forged = jwt.encode(jwt.decode(demo.issue("viewer"), options={"verify_signature": False}),
                        KEY, algorithm="ES256")
    for bad in (token(), DemoSessions().issue("reviewer"), forged):
        with pytest.raises(ApiError):
            demo.user_id(bad)


def test_rate_limiter_counts_per_client_and_window() -> None:
    limiter = RateLimiter(2)
    assert [limiter.allow("a", 0) for _ in range(3)] == [True, True, False]
    assert limiter.allow("b", 0) and limiter.allow("a", 61)


# --- Shape of the API -------------------------------------------------------------------------


def _schema(*, demo_routes: bool, admin_routes: bool) -> dict:
    app = FastAPI()
    mount(app, demo_routes=demo_routes, admin_routes=admin_routes)
    return app.openapi()


def test_no_route_can_start_research_or_call_a_model() -> None:
    schema = _schema(demo_routes=True, admin_routes=True)
    writes = {(m, p.removeprefix("/api/v1")) for p, ops in schema["paths"].items()
              for m in ops if m != "get"}
    assert writes == {
        ("post", "/review/findings/{finding_id}/decision"),
        ("post", "/review/recommendations/{recommendation_id}/decision"),
        ("put", "/admin/users/{user_id}/role"), ("delete", "/admin/users/{user_id}"),
        ("post", "/demo/session"), ("post", "/demo/reset")}


def test_published_schema_is_up_to_date() -> None:
    """docs/openapi.json is the frontend's contract. Refresh: python -m dmvma_intel.api --schema"""
    assert SCHEMA_PATH.read_text("utf-8") == schema_json()


def test_demo_has_no_admin_routes() -> None:
    assert not [p for p in _schema(demo_routes=True, admin_routes=False)["paths"] if "admin" in p]


def test_api_never_loads_provider_clients_or_the_pipeline_settings() -> None:
    """Checked in a fresh process: importing the API must not pull in anything billable."""
    script = ("import sys, json, dmvma_intel.api.app, dmvma_intel.config as c; "
              "print(json.dumps([m for m in sys.modules if m.startswith('dmvma_intel')]))")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          check=True, cwd=Path(__file__).resolve().parents[1])
    loaded = set(json.loads(done.stdout))
    assert not loaded & {f"dmvma_intel.{m}" for m in (
        "openai_client", "firecrawl_client", "cli", "local_setup", "demo_seed")}
    source = "".join(p.read_text("utf-8") for p in
                     (Path(__file__).resolve().parents[1] / "dmvma_intel/api").glob("*.py"))
    for name in ("load_profile", "load_playbook", "Settings()", "get_settings", "private/dmvma"):
        assert name not in source
