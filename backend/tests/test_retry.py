"""Bounded retries + backoff wrapped around BudgetGuard (each attempt is budgeted)."""

from __future__ import annotations

import threading

import pytest

from dmvma_intel.budget import (
    FIRECRAWL_CREDITS,
    OPENAI_CALLS,
    OPENAI_USD,
    BudgetExceeded,
    BudgetGuard,
    plan_shortfalls,
)
from dmvma_intel.retry import ProviderError, RetryPolicy, call_with_retries, parse_retry_after


def _guard(credits: float = 10, **kwargs) -> BudgetGuard:
    return BudgetGuard(caps={FIRECRAWL_CREDITS: credits, OPENAI_USD: 1.0, OPENAI_CALLS: 10},
                       **kwargs)


def _policy(waits: list[float], **kwargs) -> RetryPolicy:
    return RetryPolicy(sleep=waits.append, jitter=lambda: 0.0, **kwargs)


def _flaky(errors: list[Exception], result: str = "ok"):
    calls = []

    def fn() -> str:
        calls.append(1)
        if errors:
            raise errors.pop(0)
        return result

    return fn, calls


def _call(guard, policy, fn, **kwargs):
    return call_with_retries(guard, policy, provider="firecrawl", operation="scrape",
                             estimate={FIRECRAWL_CREDITS: 1}, fn=fn, **kwargs)


def test_retries_transient_errors_with_exponential_backoff() -> None:
    waits: list[float] = []
    fn, calls = _flaky([ProviderError("t", retryable=True), ProviderError("t", retryable=True)])
    guard = _guard()
    assert _call(guard, _policy(waits, backoff_base_seconds=2.0), fn) == "ok"
    assert len(calls) == 3
    assert waits == [1.0, 2.0]  # equal jitter with jitter()=0 → base/2: 2/2, 4/2
    assert [e.context["attempt"] for e in guard.events] == [1, 2, 3]


def test_retry_after_header_wins_and_unbilled_failures_cost_nothing() -> None:
    waits: list[float] = []
    fn, _ = _flaky([ProviderError("429", status=429, retryable=True, retry_after=5.0,
                                  charged_meters={})])
    guard = _guard()
    _call(guard, _policy(waits), fn)
    assert waits == [5.0]
    assert guard.spent(FIRECRAWL_CREDITS) == 1  # the failed 429 attempt was free


def test_unknown_failures_are_charged_the_estimate() -> None:
    fn, _ = _flaky([ProviderError("timeout", retryable=True)])  # charged_meters=None
    guard = _guard()
    _call(guard, _policy([]), fn)
    assert guard.spent(FIRECRAWL_CREDITS) == 2


def test_gives_up_after_max_retries() -> None:
    fn, calls = _flaky([ProviderError("t", retryable=True) for _ in range(5)])
    with pytest.raises(ProviderError):
        _call(_guard(), _policy([], max_retries=2), fn)
    assert len(calls) == 3


def test_retry_after_longer_than_max_wait_gives_up_instead_of_ignoring_it() -> None:
    waits: list[float] = []
    fn, calls = _flaky([ProviderError("t", retryable=True, retry_after=600)])
    with pytest.raises(ProviderError):
        _call(_guard(), _policy(waits, max_wait_seconds=60), fn)
    assert len(calls) == 1 and waits == []


@pytest.mark.parametrize("error", [ProviderError("bad request", status=400),
                                   ProviderError("no credits", status=402, fatal=True)])
def test_non_retryable_and_fatal_errors_raise_immediately(error: ProviderError) -> None:
    fn, calls = _flaky([error])
    with pytest.raises(ProviderError):
        _call(_guard(), _policy([]), fn)
    assert len(calls) == 1


def test_budget_exhaustion_is_never_retried() -> None:
    guard = _guard(credits=1)
    fn, calls = _flaky([ProviderError("t", retryable=True)])
    with pytest.raises(BudgetExceeded):  # attempt 1 spends the only credit; retry is refused
        _call(guard, _policy([]), fn)
    assert len(calls) == 1 and guard.spent(FIRECRAWL_CREDITS) == 1


def test_dry_run_never_calls_or_retries() -> None:
    fn, calls = _flaky([])
    assert _call(_guard(dry_run=True), _policy([]), fn) is None
    assert calls == []


def test_concurrent_attempts_never_exceed_the_cap() -> None:
    guard = _guard(credits=20, safety_margin=0.15)
    sent, lock, refused = [0], threading.Lock(), [0]

    def fn() -> None:
        with lock:
            sent[0] += 1
        raise ProviderError("t", retryable=True)

    def worker() -> None:
        for _ in range(10):
            try:
                _call(guard, _policy([]), fn)
            except ProviderError:
                pass
            except BudgetExceeded:
                with lock:
                    refused[0] += 1

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert guard.spent(FIRECRAWL_CREDITS) <= 20
    assert sent[0] == guard.spent(FIRECRAWL_CREDITS) and refused[0] > 0


def test_retry_after_parsing() -> None:
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert parse_retry_after("-3") is None


def test_preload_keeps_caps_across_a_resume() -> None:
    guard = _guard(credits=3)
    guard.preload({FIRECRAWL_CREDITS: 3})
    with pytest.raises(BudgetExceeded):
        _call(guard, _policy([]), lambda: "never")


def test_plan_level_margin_check() -> None:
    caps = {FIRECRAWL_CREDITS: 100, OPENAI_USD: 0.1, OPENAI_CALLS: 5}
    assert plan_shortfalls({FIRECRAWL_CREDITS: 86, OPENAI_USD: 0.01, OPENAI_CALLS: 3},
                           caps, 0.15) == []
    problems = plan_shortfalls({FIRECRAWL_CREDITS: 93, OPENAI_USD: 0.0, OPENAI_CALLS: 6},
                               caps, 0.15)
    assert len(problems) == 2  # 93 × 1.15 = 106.95 > 100; calls are exact, 6 > 5
