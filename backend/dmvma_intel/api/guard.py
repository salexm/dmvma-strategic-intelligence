"""Startup checks that keep internal and demo environments apart. Any problem stops startup."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from sqlalchemy import Engine, text

from dmvma_intel.api.settings import ApiSettings

# Nothing with these names belongs in a demo process.
FORBIDDEN_IN_DEMO = ("OPENAI_API_KEY", "FIRECRAWL_API_KEY", "DATABASE_URL",
                     "ALLOW_INTERNAL_TEXT_TO_OPENAI", "SUPABASE_SERVICE_ROLE_KEY")
FORBIDDEN_PATHS_IN_DEMO = ("private", "data", ".env")


class UnsafeEnvironment(RuntimeError):
    """Raised at startup. Messages name settings and paths, never values."""


def check_process(settings: ApiSettings, environ: Mapping[str, str], root: Path) -> None:
    if settings.mode != "demo":
        return
    problems = [f"{name} is set" for name in FORBIDDEN_IN_DEMO if environ.get(name)]
    problems += [f"{name} exists next to the application" for name in FORBIDDEN_PATHS_IN_DEMO
                 if (root / name).exists()]
    if problems:
        raise UnsafeEnvironment("demo mode refuses to start: " + "; ".join(problems))


def check_database(settings: ApiSettings, engine: Engine) -> None:
    with engine.connect() as conn:
        bypasses = conn.execute(text(
            "SELECT rolsuper OR rolbypassrls OR pg_has_role(current_user, "
            "(SELECT relowner FROM pg_class WHERE oid = 'public.organizations'::regclass), "
            "'MEMBER') FROM pg_roles WHERE rolname = current_user")).scalar_one()
        if bypasses:  # checked first: such a login makes every other rule meaningless
            raise UnsafeEnvironment("the API database login can bypass row-level security; use "
                                    "a login that is only a member of dmvma_api")
        mode = conn.execute(text("SELECT mode FROM app_environment")).scalar()
        if mode != settings.mode:
            raise UnsafeEnvironment(f"API mode is {settings.mode!r} but the database is marked "
                                    f"{mode!r}")
