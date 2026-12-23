"""TDD: contention classification and dimensional invariants (P3.C)."""

from __future__ import annotations

import pytest

from src.domain.models.visual_contention import (
    CONTENTION_BUDGET_EXHAUSTED,
    CONTENTION_DEFERRED_DEGRADATION,
    CONTENTION_PAUSE_APPLIED,
    CONTENTION_REASON_BUDGET_EXHAUSTED,
    CONTENTION_REASON_LATENCY_TREND,
    CONTENTION_REASON_VLM_TIMEOUT,
    CONTENTION_STATE_BUDGET_EXHAUSTED,
    CONTENTION_STATE_DEGRADED,
    CONTENTION_STATE_ELEVATED,
    CONTENTION_STATE_NOMINAL,
    CONTENTION_VISUAL_SAMPLE,
    ContentionEvent,
    ContentionSnapshot,
    VisualSampleDimensions,
)
from src.domain.services.visual_contention import InMemoryContentionMetrics, classify_contention


def _dimensions(**overrides: int) -> VisualSampleDimensions:
    base = dict(
        image_bytes=100,
        image_pixels=1000,
        payload_bytes=200,
        context_chars=50,
        output_tokens=5,
    )
    base.update(overrides)
    return VisualSampleDimensions(**base)


def _pause(**overrides: object) -> ContentionEvent:
    base: dict[str, object] = dict(
        kind=CONTENTION_PAUSE_APPLIED,
        reason=CONTENTION_REASON_LATENCY_TREND,
        duration_ms=50.0,
        budget_ms=100.0,
        spent_ms=50.0,
        latency_ms=120.0,
        baseline_ms=100.0,
        dimensions=_dimensions(),
    )
    base.update(overrides)
    return ContentionEvent(**base)  # type: ignore[arg-type]


def _exhausted() -> ContentionEvent:
    return ContentionEvent(
        kind=CONTENTION_BUDGET_EXHAUSTED,
        reason=CONTENTION_REASON_BUDGET_EXHAUSTED,
        budget_ms=100.0,
        spent_ms=100.0,
        dimensions=_dimensions(),
    )


def _degraded() -> ContentionEvent:
    return ContentionEvent(
        kind=CONTENTION_DEFERRED_DEGRADATION,
        reason=CONTENTION_REASON_VLM_TIMEOUT,
        latency_ms=120.0,
        baseline_ms=100.0,
        dimensions=_dimensions(),
    )


def _sample() -> ContentionEvent:
    return ContentionEvent(
        kind=CONTENTION_VISUAL_SAMPLE,
        latency_ms=90.0,
        baseline_ms=80.0,
        dimensions=_dimensions(),
    )


def test_dimensions_accept_correlated_sample() -> None:
    dimensions = _dimensions()

    assert dimensions.payload_bytes >= dimensions.image_bytes
    assert not dimensions.is_empty
    assert VisualSampleDimensions.from_mapping(dimensions.to_mapping()) == dimensions


@pytest.mark.parametrize(
    "overrides",
    [
        {"image_bytes": -1},
        {"output_tokens": -1},
        {"image_bytes": 100, "image_pixels": 0},
        {"image_bytes": 0, "image_pixels": 10},
        {"image_bytes": 100, "payload_bytes": 50},
    ],
)
def test_dimensions_reject_incoherent_samples(overrides: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        _dimensions(**overrides)


def test_pause_event_is_valid_and_roundtrips() -> None:
    event = _pause()

    assert event.ratio == pytest.approx(1.2)
    assert ContentionEvent.from_mapping(event.to_mapping()) == event


def test_pause_event_requires_positive_duration_and_spent_budget() -> None:
    with pytest.raises(ValueError):
        _pause(duration_ms=0.0)
    with pytest.raises(ValueError):
        _pause(duration_ms=60.0, spent_ms=50.0)


def test_budget_exhaustion_never_waits() -> None:
    assert _exhausted().duration_ms == 0.0
    with pytest.raises(ValueError):
        ContentionEvent(
            kind=CONTENTION_BUDGET_EXHAUSTED,
            reason=CONTENTION_REASON_BUDGET_EXHAUSTED,
            duration_ms=10.0,
            budget_ms=100.0,
            spent_ms=100.0,
        )
    with pytest.raises(ValueError):
        ContentionEvent(
            kind=CONTENTION_BUDGET_EXHAUSTED,
            reason=CONTENTION_REASON_BUDGET_EXHAUSTED,
            budget_ms=100.0,
            spent_ms=50.0,
        )


def test_degradation_event_requires_vlm_reason() -> None:
    assert _degraded().kind == CONTENTION_DEFERRED_DEGRADATION
    with pytest.raises(ValueError):
        ContentionEvent(
            kind=CONTENTION_DEFERRED_DEGRADATION,
            reason=CONTENTION_REASON_LATENCY_TREND,
        )


def test_snapshot_classifies_each_state_with_priority() -> None:
    assert classify_contention([]).state == CONTENTION_STATE_NOMINAL
    assert classify_contention([_sample()]).state == CONTENTION_STATE_NOMINAL
    assert classify_contention([_pause()]).state == CONTENTION_STATE_ELEVATED
    assert classify_contention([_degraded()]).state == CONTENTION_STATE_DEGRADED
    combined = classify_contention([_pause(), _degraded(), _exhausted()])
    assert combined.state == CONTENTION_STATE_BUDGET_EXHAUSTED
    assert combined.budget_exhausted == 1
    assert combined.pauses_applied == 1
    assert combined.deferred_degradations == 1
    assert combined.pause_ms == 50.0
    assert combined.spent_ms == 100.0
    assert combined.is_square


def test_snapshot_rejects_incoherent_totals() -> None:
    with pytest.raises(ValueError):
        ContentionSnapshot(state=CONTENTION_STATE_ELEVATED, pause_ms=10.0, spent_ms=0.0)
    with pytest.raises(ValueError):
        ContentionSnapshot(state="invented")


def test_contention_metrics_are_tenant_partitioned() -> None:
    metrics = InMemoryContentionMetrics()
    metrics.record("tenant-a", _pause())

    assert len(metrics.events("tenant-a")) == 1
    assert metrics.snapshot("tenant-a").state == CONTENTION_STATE_ELEVATED
    assert metrics.snapshot("tenant-b").state == CONTENTION_STATE_NOMINAL
    assert metrics.snapshot("tenant-b").events == 0
    with pytest.raises(ValueError):
        metrics.record("../escape", _pause())
