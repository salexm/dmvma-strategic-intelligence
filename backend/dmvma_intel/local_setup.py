"""One-time setup of the internal (local-only) environment, and sign-in accounts for it.

    python -m dmvma_intel.local_setup init
    python -m dmvma_intel.local_setup add-user EMAIL --role viewer|reviewer|admin
    python -m dmvma_intel.local_setup set-password EMAIL

``init`` never migrates: applying a migration to real data is a separate, deliberate step.
Generated secrets go to ``private/local/`` (gitignored) and are never printed.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import secrets
import sys
import time
import uuid
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from dmvma_intel.api.settings import is_loopback
from dmvma_intel.config import REPO_ROOT, Settings
from dmvma_intel.dbsetup import SetupError, ensure_login, mark_environment, run_formatted
from dmvma_intel.models import ROLES, UserRole, UserRoleEvent

LOCAL_DIR = REPO_ROOT / "private" / "local"
AUTH_URL = "http://127.0.0.1:9999"
WEB_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]
API_LOGIN = "dmvma_internal_api"
AUTH_NAME = "dmvma_auth"  # its own login and its own database, apart from the research data
MIN_PASSWORD = 12
NO_ANSWER = "the sign-in server does not answer; start it first"


def signing_key() -> dict[str, object]:
    """A new ES256 key pair as a JWK. The sign-in server publishes only the public half."""
    numbers = ec.generate_private_key(ec.SECP256R1()).private_numbers()

    def b64(value: int) -> str:
        return base64.urlsafe_b64encode(value.to_bytes(32, "big")).rstrip(b"=").decode()

    return {"kty": "EC", "crv": "P-256", "alg": "ES256", "use": "sig",
            "key_ops": ["sign", "verify"], "kid": str(uuid.uuid4()),
            "x": b64(numbers.public_numbers.x), "y": b64(numbers.public_numbers.y),
            "d": b64(numbers.private_value)}


def _write(path: Path, values: dict[str, str]) -> None:
    path.write_bytes("".join(f"{k}={v}\n" for k, v in values.items()).encode())


def _read(path: Path) -> dict[str, str]:
    if not path.exists():
        raise SetupError("run the init command first")
    return dict(line.split("=", 1) for line in path.read_text("utf-8").splitlines() if line)


def _require_head(engine: Engine) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar()
        current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar() \
            if exists else None
    if current != ScriptDirectory.from_config(cfg).get_current_head():
        raise SetupError("the database is not at the latest migration; back it up and migrate "
                         "first")


def init(owner_url: str, folder: Path = LOCAL_DIR, *, auth_url: str = AUTH_URL,
         auth_db_host: str = "db:5432") -> None:
    """``auth_db_host``: the same database server as the sign-in container sees it."""
    url = make_url(owner_url)
    if not is_loopback(url.host):
        raise SetupError("the internal environment is local-only; this database is not")
    files = folder / "auth.env", folder / "api.env"
    if any(f.exists() for f in files):
        raise SetupError(f"already set up. To replace all secrets, delete {folder.name}/ and run "
                         "this again (accounts and roles are kept)")
    engine = create_engine(url, hide_parameters=True)
    try:
        _require_head(engine)
        api_password, auth_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with engine.begin() as conn:
            mark_environment(conn, "internal")
            ensure_login(conn, API_LOGIN, api_password, member_of="dmvma_api")
            ensure_login(conn, AUTH_NAME, auth_password)
            # The sign-in server's migrations grant to a role with this name. No login, no rights.
            if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname='postgres'")).scalar():
                conn.execute(text("CREATE ROLE postgres NOLOGIN"))
        _auth_database(engine)
    finally:
        engine.dispose()

    folder.mkdir(parents=True, exist_ok=True)
    _write(files[0], {
        "GOTRUE_API_HOST": "0.0.0.0",  # inside the container; published on 127.0.0.1 only
        "GOTRUE_API_PORT": "9999", "API_EXTERNAL_URL": auth_url,
        "GOTRUE_SITE_URL": WEB_ORIGINS[0], "GOTRUE_DB_DRIVER": "postgres",
        "GOTRUE_DB_DATABASE_URL": f"postgres://{AUTH_NAME}:{auth_password}@{auth_db_host}/"
                                  f"{AUTH_NAME}?search_path=auth",
        "GOTRUE_JWT_SECRET": secrets.token_urlsafe(48),
        "GOTRUE_JWT_KEYS": json.dumps([signing_key()], separators=(",", ":")),
        "GOTRUE_JWT_EXP": "900", "GOTRUE_JWT_AUD": "authenticated",
        "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated",
        "GOTRUE_JWT_ADMIN_ROLES": "service_role", "GOTRUE_JWT_ISSUER": auth_url,
        "GOTRUE_DISABLE_SIGNUP": "true", "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true",
        "GOTRUE_EXTERNAL_ANONYMOUS_USERS_ENABLED": "false",
        # No mail server locally: accounts are created by the owner, already confirmed.
        "GOTRUE_MAILER_AUTOCONFIRM": "true", "GOTRUE_PASSWORD_MIN_LENGTH": str(MIN_PASSWORD)})
    api_url = url.set(username=API_LOGIN, password=api_password)
    _write(files[1], {
        "API_MODE": "internal",
        "API_DATABASE_URL": api_url.render_as_string(hide_password=False),
        "API_AUTH_ISSUER": auth_url, "API_AUTH_JWKS_URL": f"{auth_url}/.well-known/jwks.json",
        "API_CORS_ORIGINS": json.dumps(WEB_ORIGINS)})


def _auth_database(engine: Engine) -> None:
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"),
                            {"n": AUTH_NAME}).scalar():
            run_formatted(conn, "CREATE DATABASE %I OWNER %I", AUTH_NAME, AUTH_NAME)
        # The API's login has no business in the database that holds password hashes.
        run_formatted(conn, "REVOKE ALL ON DATABASE %I FROM PUBLIC", AUTH_NAME)
    auth_engine = create_engine(engine.url.set(database=AUTH_NAME), hide_parameters=True)
    try:
        with auth_engine.begin() as conn:
            run_formatted(conn, "CREATE SCHEMA IF NOT EXISTS auth AUTHORIZATION %I", AUTH_NAME)
    finally:
        auth_engine.dispose()


def _auth_admin(folder: Path) -> httpx.Client:
    """The sign-in server's administration, with a token that lasts one minute."""
    env = _read(folder / "auth.env")
    issuer, key = env["GOTRUE_JWT_ISSUER"], json.loads(env["GOTRUE_JWT_KEYS"])[0]
    now = int(time.time())
    token = jwt.encode({"role": "service_role", "aud": "authenticated", "iss": issuer,
                        "iat": now, "exp": now + 60}, jwt.PyJWK(key).key, algorithm="ES256",
                       headers={"kid": key["kid"]})
    return httpx.Client(base_url=issuer, headers={"Authorization": f"Bearer {token}"}, timeout=10,
                        trust_env=False)


def _find(client: httpx.Client, email: str) -> uuid.UUID | None:
    found = client.get("/admin/users", params={"per_page": 1000})
    if not found.is_success:
        raise SetupError(f"the sign-in server refused the request (HTTP {found.status_code})")
    return next((uuid.UUID(user["id"]) for user in found.json().get("users", [])
                 if user.get("email") == email), None)


def _account(folder: Path, email: str, password: str) -> uuid.UUID:
    """Creates the sign-in account, or finds an existing one (its password is not changed)."""
    with _auth_admin(folder) as client:
        try:
            made = client.post("/admin/users", json={"email": email, "password": password,
                                                     "email_confirm": True})
            existing = None if made.is_success else _find(client, email)
        except httpx.HTTPError:
            raise SetupError(NO_ANSWER) from None
    if made.is_success:
        return uuid.UUID(made.json()["id"])
    if existing:
        return existing
    raise SetupError(f"the sign-in server refused the account (HTTP {made.status_code})")


def set_password(email: str, password: str, folder: Path = LOCAL_DIR) -> None:
    """For a forgotten password. There is no mail server that could send a reset link."""
    _check_password(password)
    with _auth_admin(folder) as client:
        try:
            user_id = _find(client, email.strip().lower())
            if user_id is None:
                raise SetupError("there is no account with this email address")
            done = client.put(f"/admin/users/{user_id}", json={"password": password})
        except httpx.HTTPError:
            raise SetupError(NO_ANSWER) from None
    if not done.is_success:
        raise SetupError(f"the sign-in server refused the password (HTTP {done.status_code})")


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise SetupError(f"the password needs at least {MIN_PASSWORD} characters")


def add_user(owner_url: str, email: str, role: str, password: str,
             folder: Path = LOCAL_DIR) -> None:
    email = email.strip().lower()
    if role not in ROLES:
        raise SetupError(f"role must be one of {', '.join(ROLES)}")
    _check_password(password)
    if not is_loopback(make_url(owner_url).host):
        raise SetupError("the internal environment is local-only; this database is not")
    user_id = _account(folder, email, password)
    engine = create_engine(owner_url, hide_parameters=True)
    try:
        with Session(engine) as s, s.begin():
            if s.scalar(text("SELECT mode FROM app_environment")) != "internal":
                raise SetupError("this database is not marked internal")
            row = s.scalar(select(UserRole).where(UserRole.user_id == user_id).with_for_update())
            old = row.role if row else None
            if old == role:
                return
            if row:
                row.role = role
            else:
                s.add(UserRole(user_id=user_id, email=email, role=role))
            s.add(UserRoleEvent(actor_user_id=None, target_user_id=user_id, target_email=email,
                                old_role=old, new_role=role))
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m dmvma_intel.local_setup")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create logins, sign-in database and local secrets")
    user = commands.add_parser("add-user", help="create an account, or change its role")
    user.add_argument("email")
    user.add_argument("--role", choices=ROLES, required=True)
    forgotten = commands.add_parser("set-password", help="replace a forgotten password")
    forgotten.add_argument("email")
    args = parser.parse_args(argv)
    owner_url = Settings().database_url.get_secret_value()
    try:
        if args.command == "init":
            init(owner_url)
            print("Done. Next: docker compose --profile internal up -d --build --wait")
        else:
            password = getpass.getpass("New password: " if args.command == "set-password" else
                                       "Password (ignored if the account exists): ")
            if password != getpass.getpass("Same password again: "):
                raise SetupError("the two passwords differ; nothing was changed")
            if args.command == "set-password":
                set_password(args.email, password)
            else:
                add_user(owner_url, args.email, args.role, password)
            print("Done.")
    except SetupError as exc:
        sys.exit(f"Stopped: {exc}")


if __name__ == "__main__":
    main()
