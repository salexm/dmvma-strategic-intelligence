"""Shared database setup steps: environment marker and restricted API logins."""

from __future__ import annotations

from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError


class SetupError(RuntimeError):
    pass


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
