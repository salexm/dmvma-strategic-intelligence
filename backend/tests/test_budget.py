from __future__ import annotations

import threading
import time

import pytest

from dmvma_intel.budget import (
    FIRECRAWL_CREDITS,
    OPENAI_CALLS,
    OPENAI_USD,
    BudgetExceeded,
    BudgetGuard,
    Measured,
    openai_cost_usd,
)
from dmvma_intel.config import TokenPrice, load_app_config


def _guard(**kwargs) -> BudgetGuard:
    caps = kwargs.pop("caps", {FIRECRAWL_CREDITS: 3, OPENAI_USD: 1.0, OPENAI_CALLS: 10})
    return BudgetGuard(caps=caps, **kwargs)


def test_stops_before_the_request_that_would_exceed_the_cap() -> None:
    guard = _guard()
    calls: list[int] = []
    for i in range(3):
        guard.run(provider="firecrawl", operation="scrape",
                  estimate={FIRECRAWL_CREDITS: 1}, fn=lambda i=i: calls.append(i))
    with pytest.raises(BudgetExceeded):
        guard.run(provider="firecrawl", operation="scrape",
                  estimate={FIRECRAWL_CREDITS: 1}, fn=lambda: calls.append(99))
    assert calls == [0, 1, 2]  # the 4th request was never sent
    assert guard.spent(FIRECRAWL_CREDITS) == 3


def test_safety_margin_applies_to_cost_estimates() -> None:
    guard = _guard(safety_margin=0.15)
    with pytest.raises(BudgetExceeded):  # 0.9 * 1.15 = 1.035 > 1.0
        guard.run(provider="openai", operation="parse", estimate={OPENAI_USD: 0.9},
                  fn=lambda: "never")


def test_measured_usage_replaces_estimate() -> None:
    guard = _guard()
    guard.run(provider="openai", operation="parse", model="m",
              estimate={OPENAI_USD: 0.5, OPENAI_CALLS: 1}, fn=lambda: "ok",
              measure=lambda _: Measured({OPENAI_USD: 0.1, OPENAI_CALLS: 1}, 100, 20))
    assert guard.spent(OPENAI_USD) == pytest.approx(0.1)
    assert guard.remaining(OPENAI_USD) == pytest.approx(0.9)
    assert guard.events[-1].tokens_in == 100


def test_failed_request_is_charged_its_estimate_and_reraised() -> None:
    guard = _guard()

    def fail() -> None:
        raise TimeoutError("upstream timeout")

    with pytest.raises(TimeoutError):
        guard.run(provider="firecrawl", operation="scrape",
                  estimate={FIRECRAWL_CREDITS: 1}, fn=fail)
    assert guard.spent(FIRECRAWL_CREDITS) == 1
    assert guard.events[-1].succeeded is False


def test_retries_each_consume_budget() -> None:
    guard = _guard()
    attempts = 0

    def flaky() -> str:
        nonlocal attempts
        attempts += 1
        raise ConnectionError("rate limited")

    for _ in range(3):  # a retry loop wraps guard.run, so each attempt reserves
        with pytest.raises(ConnectionError):
            guard.run(provider="firecrawl", operation="scrape",
                      estimate={FIRECRAWL_CREDITS: 1}, fn=flaky)
    with pytest.raises(BudgetExceeded):
        guard.run(provider="firecrawl", operation="scrape",
                  estimate={FIRECRAWL_CREDITS: 1}, fn=flaky)
    assert attempts == 3


def test_dry_run_never_calls_the_api_but_still_reports_where_it_would_stop() -> None:
    guard = _guard(dry_run=True)
    sent: list[str] = []
    results = [
        guard.run(provider="firecrawl", operation="scrape",
                  estimate={FIRECRAWL_CREDITS: 1}, fn=lambda: sent.append("x"))
        for _ in range(3)
    ]
    assert results == [None, None, None]
    assert sent == []
    assert all(e.dry_run for e in guard.events)
    with pytest.raises(BudgetExceeded):
        guard.run(provider="firecrawl", operation="scrape",
                  estimate={FIRECRAWL_CREDITS: 1}, fn=lambda: sent.append("x"))
    assert sent == []


def test_concurrent_workers_cannot_collectively_overshoot() -> None:
    guard = _guard(caps={FIRECRAWL_CREDITS: 10})
    succeeded: list[int] = []
    lock = threading.Lock()

    def worker() -> None:
        def slow_call() -> None:
            time.sleep(0.01)  # request in flight while other threads try to reserve
            with lock:
                succeeded.append(1)
        try:
            guard.run(provider="firecrawl", operation="scrape",
                      estimate={FIRECRAWL_CREDITS: 1}, fn=slow_call)
        except BudgetExceeded:
            pass

    threads = [threading.Thread(target=worker) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(succeeded) == 10
    assert guard.spent(FIRECRAWL_CREDITS) == 10


def test_unknown_meter_is_rejected() -> None:
    with pytest.raises(ValueError):
        _guard().run(provider="openai", operation="x", estimate={"mystery": 1}, fn=lambda: 1)


def test_cache_hits_are_recorded_at_zero_cost() -> None:
    guard = _guard()
    guard.record_cache_hit("firecrawl", "scrape")
    assert guard.events[-1].cache_hit is True
    assert guard.spent(FIRECRAWL_CREDITS) == 0


def test_from_config_uses_configured_caps() -> None:
    cfg = load_app_config()
    guard = BudgetGuard.from_config(cfg.budget)
    assert guard.caps[FIRECRAWL_CREDITS] == cfg.budget.max_firecrawl_credits_per_run
    assert guard.safety_margin == cfg.budget.safety_margin


def test_openai_cost_estimate_and_unknown_model() -> None:
    pricing = {"m": TokenPrice(input=1.0, output=2.0)}
    assert openai_cost_usd(pricing, "m", 1_000_000, 500_000) == pytest.approx(2.0)
    with pytest.raises(KeyError):
        openai_cost_usd(pricing, "unpriced-model", 10, 10)
