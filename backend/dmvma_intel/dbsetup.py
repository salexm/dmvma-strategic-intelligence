"""Shared database setup steps: environment marker, restricted API logins, verified TLS."""

from __future__ import annotations

import ssl
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from dmvma_intel.api.settings import is_loopback

# Roles behind Supabase's automatic web API. This project never uses that API.
WEB_ROLES = ("anon", "authenticated", "service_role")


class SetupError(RuntimeError):
    pass


def tls_arguments(url: str, ca_certificate: str | None = None) -> dict[str, Any]:
    """Connection arguments that verify the server whenever the database is on another machine.

    Left alone, the driver accepts any certificate and falls back to plain text. Loopback
    addresses and container names (no dot) never leave this machine and need no TLS.
    ``ca_certificate`` is PEM text; without it the system's trusted certificates are used.
    """
    host = make_url(url).host or ""
    if is_loopback(host) or not any(c in host for c in ".:"):
        return {}
    try:
        return {"ssl_context": ssl.create_default_context(cadata=ca_certificate or None)}
    except ssl.SSLError:
        raise SetupError("the database CA certificate is not valid PEM text") from None


def close_web_api(conn: Connection) -> None:
    """Supabase grants its web roles access to new tables and functions. Take all of it back."""
    for role in WEB_ROLES:
        if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar():
            for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
                conn.exec_driver_sql(f"REVOKE ALL ON ALL {kind} IN SCHEMA public FROM {role}")


def mark_environment(conn: Connection, mode: str) -> None:
    """Set once. An existing marker is never changed: that would defeat its purpose."""
    current = conn.execute(text("SELECT mode FROM app_environment")).scalar()
    if current is None:
        conn.execute(text("INSERT INTO app_environment (mode) VALUES (:m)"), {"m": mode})
    elif current != mode:
        raise SetupError(f"this database is already marked {current!r}")


def ensure_login(conn: Connection, name: str, password: str, *,
                 member_of: str | None = None) -> None:
    """Create or update a login. ``format`` quotes the values: DDL takes no parameters."""
    exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": name}).scalar()
    verb = "ALTER" if exists else "CREATE"
    run_formatted(conn, f"{verb} ROLE %I LOGIN PASSWORD %L", name, password)
    if member_of:
        run_formatted(conn, "GRANT %I TO %I", member_of, name)


def run_formatted(conn: Connection, template: str, *values: str) -> None:
    names = [f"v{i}" for i in range(len(values))]
    marks = ", ".join(f"CAST(:{n} AS text)" for n in names)
    sql = conn.execute(text(f"SELECT format(CAST(:template AS text), {marks})"),
                       {"template": template} | dict(zip(names, values, strict=True))).scalar_one()
    try:
        conn.exec_driver_sql(sql)
    except DBAPIError:  # the original error repeats the statement, which can hold a password
        raise SetupError("a database role could not be created or changed") from None
