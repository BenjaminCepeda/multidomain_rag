"""TDD: SAD-17 Adenda D v2 — INV-B5 objective router evidence and contrast policy."""

from __future__ import annotations

import pytest

from src.domain.models.router_diagnostics import (
    BREAKER_CLOSED,
    BREAKER_OPEN,
    BREAKER_STATES,
    CONTRAST_ACCEPTED,
    CONTRAST_BASELINE,
    CONTRAST_CHANGED,
    CONTRAST_INCONCLUSIVE,
    CONTRAST_REJECTED_TIMEOUT_SHIFTED,
    ROUTER_DEGRADATION_CODES,
    RoleResidencySnapshot,
    RouterBreakerState,
    RouterPhaseLatency,
    RouterTelemetrySnapshot,
    RouterTurnEvidence,
)
from src.domain.services.router_evidence_policy import (
    classify_router_contrast,
    validate_evidence_package,
)


def _baseline_evidence(**overrides: object) -> RouterTurnEvidence:
    base: dict[str, object] = dict(
        turn_id="turn_base",
        tenant_id="default",
        latency=RouterPhaseLatency(
            connect_seconds=0.05,
            ttfb_seconds=0.0,
            transport_seconds=19.95,
            total_seconds=20.0,
            timeout_budget_seconds=20.0,
            router_prompt_chars=620,
            payload_bytes=2100,
        ),
        degradation_code="router_timeout",
        breaker=RouterBreakerState(state=BREAKER_CLOSED, consecutive_failures=1),
        residency=RoleResidencySnapshot(text_resident=True, vision_resident=False),
        sequential=True,
        single_tenant=True,
        effective_concurrency=1,
        contrast_mode=CONTRAST_BASELINE,
        contrast_configuration_code="read_timeout_20s",
        decision_produced=False,
    )
    base.update(overrides)
    return RouterTurnEvidence(**base)  # type: ignore[arg-type]


def _changed_evidence(**overrides: object) -> RouterTurnEvidence:
    base: dict[str, object] = dict(
        turn_id="turn_changed",
        tenant_id="default",
        latency=RouterPhaseLatency(
            connect_seconds=0.05,
            ttfb_seconds=0.0,
            transport_seconds=39.95,
            total_seconds=40.0,
            timeout_budget_seconds=40.0,
            router_prompt_chars=620,
            payload_bytes=2100,
        ),
        degradation_code="router_timeout",
        breaker=RouterBreakerState(state=BREAKER_CLOSED, consecutive_failures=2),
        residency=RoleResidencySnapshot(text_resident=True, vision_resident=False),
        sequential=True,
        single_tenant=True,
        effective_concurrency=1,
        contrast_mode=CONTRAST_CHANGED,
        contrast_configuration_code="read_timeout_40s",
        decision_produced=False,
    )
    base.update(overrides)
    return RouterTurnEvidence(**base)  # type: ignore[arg-type]


def test_evidence_package_requires_budget_latency_and_sequential_context() -> None:
    ok, reasons = validate_evidence_package(_baseline_evidence())
    assert ok is True
    assert reasons == ()

    bad = _baseline_evidence(
        latency=RouterPhaseLatency(total_seconds=20.0, timeout_budget_seconds=0.0),
        sequential=False,
        effective_concurrency=4,
    )
    ok, reasons = validate_evidence_package(bad)
    assert ok is False
    assert "missing_timeout_budget" in reasons
    assert "concurrent_execution" in reasons
    with pytest.raises(ValueError):
        RouterBreakerState(state="unknown")


def test_closed_degradation_codes_separate_timeout_circuit_and_unavailable() -> None:
    assert {
        "router_timeout",
        "router_circuit_open",
        "router_unavailable",
    } <= ROUTER_DEGRADATION_CODES
    assert "evidence_absent" not in ROUTER_DEGRADATION_CODES
    assert "retrieval_error" not in ROUTER_DEGRADATION_CODES
    assert frozenset({"closed", "open", "half-open"}) == BREAKER_STATES


def test_timeout_shifted_to_new_margin_is_rejected_as_non_resolutive() -> None:
    decision = classify_router_contrast(_baseline_evidence(), _changed_evidence())
    assert decision.outcome == CONTRAST_REJECTED_TIMEOUT_SHIFTED
    assert decision.reason_code == "timeout_shifted_to_new_budget"
    assert decision.accepted is False
    assert decision.latency_delta_seconds == pytest.approx(20.0)
    assert decision.budget_delta_seconds == pytest.approx(20.0)


def test_observable_decision_recovery_with_lower_latency_is_accepted() -> None:
    changed = _changed_evidence(
        latency=RouterPhaseLatency(
            connect_seconds=0.05,
            ttfb_seconds=1.2,
            transport_seconds=2.0,
            total_seconds=3.4,
            timeout_budget_seconds=40.0,
            router_prompt_chars=620,
            payload_bytes=2100,
        ),
        degradation_code=None,
        decision_produced=True,
    )
    decision = classify_router_contrast(_baseline_evidence(), changed)
    assert decision.outcome == CONTRAST_ACCEPTED
    assert decision.reason_code == "decision_recovered"
    assert decision.accepted is True
    assert decision.latency_delta_seconds == pytest.approx(-16.6)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"effective_concurrency": 2}, "context_mismatch"),
        (
            {"residency": RoleResidencySnapshot(text_resident=False, vision_resident=True)},
            "context_mismatch",
        ),
        (
            {"latency": RouterPhaseLatency(total_seconds=40.0, timeout_budget_seconds=0.0)},
            "incomplete_package",
        ),
        (
            {
                "breaker": RouterBreakerState(
                    state=BREAKER_OPEN, consecutive_failures=3, recovery_active=True
                )
            },
            "inconclusive",
        ),
    ],
)
def test_non_comparable_or_open_circuit_changes_are_inconclusive(
    overrides: object, reason: str
) -> None:
    decision = classify_router_contrast(
        _baseline_evidence(),
        _changed_evidence(**overrides),  # type: ignore[arg-type]
    )
    assert decision.outcome == CONTRAST_INCONCLUSIVE
    assert decision.reason_code == reason
    assert decision.accepted is False


def test_evidence_format_line_is_zero_log_safe() -> None:
    line = _baseline_evidence().format_line()
    assert line.startswith("ROUTER_EVIDENCE | ")
    assert "turn_id=turn_base" in line
    assert "degradation_code=router_timeout" in line
    assert "budget_ms=20000.0" in line
    assert "breaker_state=closed" in line
    assert "text_resident=true" in line
    assert "vision_resident=false" in line
    assert "sequential=true" in line
    assert "effective_concurrency=1" in line


def test_telemetry_snapshot_is_immutable_and_zero_log() -> None:
    snapshot = RouterTelemetrySnapshot(
        latency=RouterPhaseLatency(
            total_seconds=20.0,
            timeout_budget_seconds=20.0,
            transport_seconds=19.9,
        ),
        breaker=RouterBreakerState(state=BREAKER_CLOSED),
        residency=RoleResidencySnapshot(text_resident=True, vision_resident=False),
        sequential=True,
        single_tenant=True,
        effective_concurrency=1,
    )
    line = snapshot.format_line()
    assert "transport_ms=19900.0" in line
    assert "budget_ms=20000.0" in line
