"""BudgetGuard — application-level spending limits for billable APIs.

Provider budget alerts are not hard limits, so every billable request goes through
``BudgetGuard.run``. That method:

1. **Reserves** the estimated cost (plus a safety margin) *before* the request is sent
   and refuses with ``BudgetExceeded`` if spent + reserved + estimate would pass a cap.
   Because reservations are taken under a lock, concurrent workers cannot collectively
   overshoot.
2. **Settles** the reservation afterwards with the measured usage. A failed request is
   charged its estimate, since failures and retries can still be billed.
3. In **dry-run** mode it never calls the request function. It records the planned
   usage and still applies caps, so a dry run shows where a real run would stop.

Retries are counted naturally: the retry loop wraps ``run``, so each attempt reserves.

A failed request is charged its estimate unless the exception carries ``charged_meters``:
provider clients set that only where the provider documents that nothing is billed (e.g. a
Firecrawl error response with no document). Client-side timeouts keep the conservative
estimate, because the provider may have finished — and billed — the work.

Two different safety margins exist and both are applied:
- **per request** (``run``): each in-flight request reserves ``estimate × (1 + margin)``;
- **per plan** (``plan_shortfalls``): before a live run starts, the whole dry-run plan
  times ``(1 + margin)`` must fit under each cap, so a run is not cut off half-way.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dmvma_intel.config import BudgetConfig, TokenPrice

FIRECRAWL_CREDITS = "firecrawl_credits"
OPENAI_USD = "openai_usd"
OPENAI_CALLS = "openai_calls"
# Meters that are estimates (the safety margin applies); counts are exact.
ESTIMATED_METERS = frozenset({FIRECRAWL_CREDITS, OPENAI_USD})

Meters = dict[str, float]


class BudgetExceeded(RuntimeError):
    """Raised before a request would push usage past a configured cap."""


@dataclass(frozen=True)
class Measured:
    meters: Meters
    tokens_in: int | None = None
    tokens_out: int | None = None


@dataclass(frozen=True)
class UsageEvent:
    provider: str
    operation: str
    model: str | None
    meters: Meters
    dry_run: bool = False
    cache_hit: bool = False
    succeeded: bool = True
    tokens_in: int | None = None
    tokens_out: int | None = None
    context: dict[str, Any] = field(default_factory=dict)  # org_id, target URL, attempt
    error: str | None = None


@dataclass
class BudgetGuard:
    caps: Meters
    safety_margin: float = 0.0
    dry_run: bool = False
    on_usage: Callable[[UsageEvent], None] | None = None
    events: list[UsageEvent] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._spent: defaultdict[str, float] = defaultdict(float)
        self._reserved: defaultdict[str, float] = defaultdict(float)
        self._lock = threading.Lock()

    @classmethod
    def from_config(
        cls,
        budget: BudgetConfig,
        *,
        dry_run: bool = False,
        on_usage: Callable[[UsageEvent], None] | None = None,
    ) -> BudgetGuard:
        caps = {
            FIRECRAWL_CREDITS: budget.max_firecrawl_credits_per_run,
            OPENAI_USD: budget.max_openai_usd_per_run,
            OPENAI_CALLS: float(budget.max_openai_calls_per_run),
        }
        return cls(
            caps=caps, safety_margin=budget.safety_margin, dry_run=dry_run, on_usage=on_usage
        )

    # -- public API -----------------------------------------------------------------

    def run[T](
        self,
        *,
        provider: str,
        operation: str,
        estimate: Meters,
        fn: Callable[[], T],
        model: str | None = None,
        measure: Callable[[T], Measured] | None = None,
        context: dict[str, Any] | None = None,
    ) -> T | None:
        ctx = dict(context or {})
        if self.dry_run:
            with self._lock:
                self._check(estimate, include_margin=False)
                for meter, amount in estimate.items():
                    self._spent[meter] += amount
            self._emit(UsageEvent(provider, operation, model, dict(estimate), dry_run=True,
                                  context=ctx))
            return None

        reservation = self._reserve(estimate)
        try:
            result = fn()
        except Exception as exc:
            charged = getattr(exc, "charged_meters", None)
            actual = dict(estimate) if charged is None else dict(charged)
            self._settle(reservation, actual)
            self._emit(UsageEvent(provider, operation, model, actual, succeeded=False,
                                  context=ctx, error=_describe(exc)))
            raise

        measured = measure(result) if measure else Measured(dict(estimate))
        self._settle(reservation, measured.meters)
        self._emit(
            UsageEvent(
                provider,
                operation,
                model,
                dict(measured.meters),
                tokens_in=measured.tokens_in,
                tokens_out=measured.tokens_out,
                context=ctx,
            )
        )
        return result

    def record_cache_hit(
        self,
        provider: str,
        operation: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        self._emit(UsageEvent(provider, operation, model, {}, cache_hit=True,
                              context=dict(context or {})))

    def preload(self, spent: Meters) -> None:
        """Restore usage already spent by an interrupted run, so a resume keeps its caps."""
        with self._lock:
            for meter, amount in spent.items():
                self._spent[meter] += amount

    def spent(self, meter: str) -> float:
        with self._lock:
            return self._spent[meter]

    def remaining(self, meter: str) -> float:
        with self._lock:
            return self.caps[meter] - self._spent[meter] - self._reserved[meter]

    # -- internals ------------------------------------------------------------------

    def _with_margin(self, meter: str, amount: float, include_margin: bool) -> float:
        if include_margin and meter in ESTIMATED_METERS:
            return amount * (1 + self.safety_margin)
        return amount

    def _check(self, estimate: Meters, *, include_margin: bool) -> None:
        for meter, amount in estimate.items():
            if meter not in self.caps:
                raise ValueError(f"No cap configured for meter {meter!r}")
            projected = (
                self._spent[meter]
                + self._reserved[meter]
                + self._with_margin(meter, amount, include_margin)
            )
            if projected > self.caps[meter] + 1e-9:
                raise BudgetExceeded(
                    f"{meter}: projected {projected:.4f} would exceed cap {self.caps[meter]:.4f}"
                )

    def _reserve(self, estimate: Meters) -> Meters:
        with self._lock:
            self._check(estimate, include_margin=True)
            reservation = {m: self._with_margin(m, a, True) for m, a in estimate.items()}
            for meter, amount in reservation.items():
                self._reserved[meter] += amount
            return reservation

    def _settle(self, reservation: Meters, actual: Meters) -> None:
        with self._lock:
            for meter, amount in reservation.items():
                self._reserved[meter] -= amount
            for meter, amount in actual.items():
                self._spent[meter] += amount

    def _emit(self, event: UsageEvent) -> None:
        self.events.append(event)
        if self.on_usage:
            self.on_usage(event)


def _describe(exc: BaseException) -> str:
    """Short, secret-free error label for usage records (no messages from untrusted bodies)."""
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    parts = [type(exc).__name__] + [str(p) for p in (status, code) if p]
    return ":".join(parts)[:120]


def plan_shortfalls(planned: Meters, caps: Meters, safety_margin: float) -> list[str]:
    """Plan-level check: every estimated meter × (1 + margin) must fit its cap."""
    problems = []
    for meter, amount in planned.items():
        need = amount * (1 + safety_margin) if meter in ESTIMATED_METERS else amount
        cap = caps.get(meter, 0.0)
        if need > cap + 1e-9:
            problems.append(f"{meter}: plan {amount:.4f} (with margin {need:.4f}) exceeds cap "
                            f"{cap:.4f}")
    return problems


def openai_cost_usd(
    pricing: dict[str, TokenPrice], model: str, tokens_in: int, tokens_out: int
) -> float:
    """Estimated USD cost. Unknown models are an error, never a silent $0."""
    if model not in pricing:
        raise KeyError(f"No price configured for model {model!r}; add it to config/settings.toml")
    price = pricing[model]
    return (tokens_in * price.input + tokens_out * price.output) / 1_000_000
