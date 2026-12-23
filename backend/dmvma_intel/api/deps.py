"""Request context: verified user, role from the database, and one transaction.

Every transaction carries only the user id. PostgreSQL policies look up the role themselves, so
the route checks (``require``) and the database rules are two independent layers.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dmvma_intel.api.auth import ROLE_RANK
from dmvma_intel.api.errors import ApiError
from dmvma_intel.config import BenchmarkConfig
from dmvma_intel.evidence import EvidenceSet, collect_evidence
from dmvma_intel.models import UserRole

_bearer = HTTPBearer(auto_error=False, description="Access token from the sign-in service")
Token = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    email: str
    role: str

    def can(self, role: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


@dataclass
class Context:
    session: Session
    user: Principal
    config: BenchmarkConfig
    demo: bool

    @cached_property
    def evidence(self) -> EvidenceSet:
        """What this user may see, with every qualification enforced."""
        return collect_evidence(self.session, self.config)

    def commit(self) -> None:
        """Explicit, so a failed commit can never be reported as a success."""
        self.session.commit()


def bind_user(session: Session, user_id: uuid.UUID) -> None:
    """Identity for the row-level security policies; lasts for this transaction only."""
    session.execute(text("SELECT set_config('app.user_id', :id, true)"), {"id": str(user_id)})


def get_context(request: Request, token: Token) -> Iterator[Context]:
    if token is None:
        raise ApiError(401, "not_authenticated", "Sign in to continue")
    state = request.app.state
    user_id = state.verifier.user_id(token.credentials)
    with Session(state.engine) as session:  # anything not committed is rolled back
        if request.method == "GET":
            session.execute(text("SET TRANSACTION READ ONLY"))
        bind_user(session, user_id)
        row = session.execute(select(UserRole.email, UserRole.role)
                              .where(UserRole.user_id == user_id)).one_or_none()
        if row is None:
            raise ApiError(403, "no_access", "This account has no access. Ask an administrator.")
        request.state.user_id = str(user_id)
        yield Context(session, Principal(user_id, row.email[:120], row.role), state.config,
                      state.settings.mode == "demo")


def require(role: str) -> Callable[[Context], Context]:
    def check(ctx: Annotated[Context, Depends(get_context)]) -> Context:
        if not ctx.user.can(role):
            raise ApiError(403, "forbidden", f"This needs the {role} role")
        return ctx
    return check


Viewer = Annotated[Context, Depends(require("viewer"))]
Reviewer = Annotated[Context, Depends(require("reviewer"))]


def _decider(ctx: Reviewer, request: Request) -> Context:
    if ctx.demo and not request.app.state.settings.demo_allow_reviews:
        raise ApiError(403, "read_only", "This demo is read-only")
    return ctx


Decider = Annotated[Context, Depends(_decider)]  # a reviewer, where reviews are switched on
Admin = Annotated[Context, Depends(require("admin"))]
