"""Bounded retries with exponential backoff around ``BudgetGuard.run``.

The retry loop wraps the guard (not the other way round), so every attempt reserves and
settles its own budget — retries can never silently exceed a cap. Provider clients raise
``ProviderError`` with an explicit classification; this module only decides *whether* and
*when* to try again:

- non-retryable (400/401/402/403/404/422, quota exhausted) → raise immediately;
- ``fatal`` (bad key, no credits, quota) → the whole run must stop, not just this request;
- retryable (408/429/5xx, timeouts, connection errors) → wait and retry, at most
  ``max_retries`` times. A provider's ``Retry-After`` wins over our backoff; if it asks for
  longer than ``max_wait_seconds`` we give up instead of ignoring it.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dmvma_intel.budget import BudgetGuard, Measured, Meters


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        retryable: bool = False,
        fatal: bool = False,
        retry_after: float | None = None,
        charged_meters: Meters | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retryable = retryable
        self.fatal = fatal
        self.retry_after = retry_after
        # None = unknown → BudgetGuard charges the estimate. {} = documented as not billed.
        self.charged_meters = charged_meters


def parse_retry_after(value: str | None) -> float | None:
    """Seconds from a ``Retry-After`` header (delta-seconds form only; dates are ignored)."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


@dataclass
class RetryPolicy:
    max_retries: int = 2
    backoff_base_seconds: float = 2.0
    max_wait_seconds: float = 60.0
    sleep: Callable[[float], None] = time.sleep
    jitter: Callable[[], float] = field(default=random.random)

    def delay(self, attempt: int, retry_after: float | None) -> float | None:
        """Seconds to wait before retry number ``attempt`` (1-based); None = give up."""
        if retry_after is not None:
            return retry_after if retry_after <= self.max_wait_seconds else None
        base = min(self.max_wait_seconds, self.backoff_base_seconds * 2 ** (attempt - 1))
        return base / 2 + self.jitter() * base / 2  # "equal jitter": spreads synchronized retries


def call_with_retries[T](
    guard: BudgetGuard,
    policy: RetryPolicy,
    *,
    provider: str,
    operation: str,
    estimate: Meters,
    fn: Callable[[], T],
    model: str | None = None,
    measure: Callable[[T], Measured] | None = None,
    context: dict[str, Any] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> T | None:
    attempt = 0
    while True:
        attempt += 1
        try:
            return guard.run(provider=provider, operation=operation, estimate=estimate, fn=fn,
                             model=model, measure=measure,
                             context={**(context or {}), "attempt": attempt})
        except ProviderError as exc:
            if not exc.retryable or exc.fatal or attempt > policy.max_retries:
                raise
            wait = policy.delay(attempt, exc.retry_after)
            if wait is None or (should_stop and should_stop()):
                raise
            policy.sleep(wait)
