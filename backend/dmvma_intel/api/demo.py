"""Public demo only: sign in as a synthetic viewer or reviewer, and reset the shared data.

Visitors share one synthetic database. Their decisions are real writes there, but the data goes
back to its baseline automatically, or when someone asks for it. The reset runs in a database
function that only the demo seeder installs, so it cannot exist in the internal database.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

from fastapi import APIRouter, Request, Response
from sqlalchemy import Engine, text

from dmvma_intel.api import schemas as out
from dmvma_intel.api.auth import DemoSessions
from dmvma_intel.api.deps import Viewer
from dmvma_intel.api.errors import ApiError
from dmvma_intel.api.routes import ERRORS

router = APIRouter(prefix="/demo", tags=["Demo"], responses=ERRORS)
MIN_SECONDS_BETWEEN_RESETS = 10


def reset_if_due(engine: Engine, max_age_seconds: int) -> bool:
    """The database decides (and locks), so several server processes cannot disagree."""
    with engine.begin() as conn:
        return bool(conn.execute(text("SELECT demo_reset(:age)"),
                                 {"age": max_age_seconds}).scalar_one())


@router.post("/session")
def start_session(request: Request, body: out.DemoSessionRequest) -> out.DemoSession:
    """No password: both people are fictional. There is no administrator to sign in as."""
    state = request.app.state
    reset_if_due(state.engine, state.settings.demo_reset_minutes * 60)
    return out.DemoSession(access_token=state.verifier.issue(body.role), role=body.role,
                           expires_in=DemoSessions.LIFETIME)


@router.post("/reset", status_code=204)
def reset(request: Request, ctx: Viewer) -> Response:
    """Puts the shared demo data back to its starting point for everyone."""
    if not reset_if_due(request.app.state.engine, MIN_SECONDS_BETWEEN_RESETS):
        raise ApiError(429, "too_many_requests", "The demo was reset a moment ago")
    return Response(status_code=204)


class RateLimiter:
    """Fixed one-minute windows per client address. Enough for one small demo server."""

    MAX_CLIENTS = 5000

    def __init__(self, per_minute: int) -> None:
        self._limit = per_minute
        self._seen: OrderedDict[str, tuple[int, int]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, client: str, now: float | None = None) -> bool:
        window = int((time.monotonic() if now is None else now) // 60)
        with self._lock:
            start, count = self._seen.pop(client, (window, 0))
            count = count + 1 if start == window else 1
            self._seen[client] = (window, count)
            while len(self._seen) > self.MAX_CLIENTS:
                self._seen.popitem(last=False)
            return count <= self._limit
