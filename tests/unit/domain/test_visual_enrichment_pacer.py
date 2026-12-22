"""TDD: adaptive, tenant-partitioned latency-trend cooldown (Fase 2 P1)."""

from __future__ import annotations

import pytest

from src.domain.services.visual_enrichment_pacer import (
    COOLDOWN_BUDGET_EXHAUSTED,
    COOLDOWN_REASON_LATENCY_TREND,
    CooldownDecision,
    VisualEnrichmentPacer,
)


def test_moving_average_of_effective_inferences_triggers_bounded_cooldown() -> None:
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        window_size=4,
        ratio=1.5,
        min_increase_ms=250.0,
        base_cooldown_ms=500.0,
        max_cooldown_ms=1200.0,
        budget_ms=2000.0,
        sleeper=slept.append,
    )
    assert pacer.record_effective_inference("t1", 100.0) == CooldownDecision(
        reason=None, duration_ms=0.0, baseline_ms=0.0, observed_ms=100.0, increase_ratio=0.0
    )
    assert pacer.record_effective_inference("t1", 100.0).reason is None
    decision = pacer.record_effective_inference("t1", 400.0)
    assert decision.reason == COOLDOWN_REASON_LATENCY_TREND
    assert decision.baseline_ms == 100.0
    assert decision.increase_ratio == 4.0
    assert decision.duration_ms == 1000.0  # 500 * min(2.0, 4.0), under 1200 cap

    assert pacer.acquire("t1") == (COOLDOWN_REASON_LATENCY_TREND, 1000.0)
    assert slept == [1.0]
    assert pacer.acquire("t1") == (None, 0.0)  # decision consumed once


def test_cooldown_is_capped_by_per_batch_budget_and_reports_exhaustion() -> None:
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        window_size=5,
        ratio=1.5,
        min_increase_ms=100.0,
        base_cooldown_ms=800.0,
        max_cooldown_ms=2000.0,
        budget_ms=1000.0,
        sleeper=slept.append,
    )
    for _ in range(2):
        pacer.record_effective_inference("t1", 100.0)
    pacer.record_effective_inference("t1", 300.0)
    assert pacer.acquire("t1") == (COOLDOWN_REASON_LATENCY_TREND, 1000.0)  # clamped to budget

    pacer.record_effective_inference("t1", 300.0)
    assert pacer.acquire("t1") == (COOLDOWN_BUDGET_EXHAUSTED, 0.0)
    assert slept == [1.0]

    pacer.start_batch("t1")  # budget resets; moving average persists
    assert pacer.moving_average("t1") == pytest.approx(200.0)
    pacer.record_effective_inference("t1", 600.0)
    assert pacer.acquire("t1") == (COOLDOWN_REASON_LATENCY_TREND, 1000.0)


def test_cache_reuse_and_degraded_outcomes_never_enter_moving_average() -> None:
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(sleeper=slept.append)
    for _ in range(3):
        pacer.record_effective_inference("t1", 100.0)
    assert pacer.moving_average("t1") == pytest.approx(100.0)
    # No method for reuse/degraded exists by design; pending state must be empty.
    assert pacer.acquire("t1") == (None, 0.0)
    assert slept == []


def test_tenant_isolation_of_averages_and_cooldown_state() -> None:
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        ratio=1.5,
        min_increase_ms=250.0,
        base_cooldown_ms=500.0,
        max_cooldown_ms=1000.0,
        budget_ms=3000.0,
        sleeper=slept.append,
    )
    for _ in range(2):
        pacer.record_effective_inference("tenant-a", 100.0)
    pacer.record_effective_inference("tenant-a", 500.0)
    assert pacer.moving_average("tenant-a") == pytest.approx(233.333, rel=1e-3)
    assert pacer.moving_average("tenant-b") is None
    assert pacer.acquire("tenant-b") == (None, 0.0)
    assert pacer.acquire("tenant-a") == (COOLDOWN_REASON_LATENCY_TREND, 1000.0)
    assert slept == [1.0]


def test_disabled_or_stable_latency_never_sleeps() -> None:
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        ratio=1.5, min_increase_ms=250.0, enabled=False, sleeper=slept.append
    )
    for value in (100.0, 100.0, 900.0):
        assert pacer.record_effective_inference("t1", value).reason is None
    assert pacer.acquire("t1") == (None, 0.0)
    assert slept == []
