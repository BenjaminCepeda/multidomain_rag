"""TDD: SAD-18 passive vision residency and memory budget invariants."""

from __future__ import annotations

import pytest

from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)
from src.domain.services.vision_readiness import (
    VISION_MEMORY_BUDGET_EXCEEDED,
    VISION_OUTCOME_CONTROLLED_REJECT,
    VISION_OUTCOME_DEFER,
    VISION_OUTCOME_PROCEED,
    VISION_OUTCOME_TRACEABLE_DEGRADATION,
    VISION_ROLE_TIMEOUT,
    VISION_ROLE_UNAVAILABLE,
    VISION_SWITCH_DEFERRED,
    VisionReadiness,
    evaluate_vision_readiness,
)


def _status(*, text: bool = True, vision: bool = True, vision_reason=None) -> LLMServiceStatus:
    return LLMServiceStatus(
        text=RoleAvailability(
            ServiceRole.TEXT,
            text,
            RoleAvailabilityReason.OK if text else RoleAvailabilityReason.UNAVAILABLE,
        ),
        vision=RoleAvailability(
            ServiceRole.VISION,
            vision,
            vision_reason
            or (RoleAvailabilityReason.OK if vision else RoleAvailabilityReason.UNAVAILABLE),
        ),
    )


def _readiness(**overrides: object) -> VisionReadiness:
    base = dict(
        status=_status(),
        memory_budget_mb=512,
        estimated_vision_role_mb=512,
        precheck_seconds=0.01,
    )
    base.update(overrides)
    return VisionReadiness(**base)  # type: ignore[arg-type]


def test_resident_vision_within_budget_proceeds() -> None:
    decision = evaluate_vision_readiness(_readiness())

    assert decision.ready is True
    assert decision.outcome == VISION_OUTCOME_PROCEED
    assert decision.code == "none"
    assert decision.precheck_seconds == 0.01


def test_unavailable_role_with_textual_basis_defers() -> None:
    decision = evaluate_vision_readiness(
        _readiness(status=_status(vision=False)), has_textual_basis=True
    )

    assert decision.ready is False
    assert decision.code == VISION_ROLE_UNAVAILABLE
    assert decision.outcome == VISION_OUTCOME_DEFER


def test_unavailable_role_without_textual_basis_is_controlled_reject() -> None:
    decision = evaluate_vision_readiness(
        _readiness(status=_status(vision=False)), has_textual_basis=False
    )

    assert decision.ready is False
    assert decision.code == VISION_ROLE_UNAVAILABLE
    assert decision.outcome == VISION_OUTCOME_CONTROLLED_REJECT


def test_vision_probe_timeout_is_distinct_from_unavailable() -> None:
    decision = evaluate_vision_readiness(
        _readiness(
            status=_status(vision=False, vision_reason=RoleAvailabilityReason.TIMEOUT),
        ),
        has_textual_basis=True,
    )

    assert decision.code == VISION_ROLE_TIMEOUT
    assert decision.outcome == VISION_OUTCOME_DEFER


def test_memory_budget_exceeded_is_traceable_degradation() -> None:
    decision = evaluate_vision_readiness(
        _readiness(memory_budget_mb=128, estimated_vision_role_mb=512),
        has_textual_basis=True,
    )

    assert decision.ready is False
    assert decision.code == VISION_MEMORY_BUDGET_EXCEEDED
    assert decision.outcome == VISION_OUTCOME_TRACEABLE_DEGRADATION


@pytest.mark.parametrize(
    ("lane", "expected_outcome"),
    [
        ("deferred", VISION_OUTCOME_TRACEABLE_DEGRADATION),
        ("query", VISION_OUTCOME_DEFER),
    ],
)
def test_required_role_switch_blocks_synchronous_activation(
    lane: str, expected_outcome: str
) -> None:
    decision = evaluate_vision_readiness(
        _readiness(role_switch_required=True), has_textual_basis=True, lane=lane
    )

    assert decision.ready is False
    assert decision.code == VISION_SWITCH_DEFERRED
    assert decision.outcome == expected_outcome


def test_deferred_lane_without_textual_basis_degrades_without_vision_call() -> None:
    decision = evaluate_vision_readiness(
        _readiness(status=_status(vision=False)),
        has_textual_basis=False,
        lane="deferred",
    )

    assert decision.code == VISION_ROLE_UNAVAILABLE
    assert decision.outcome == VISION_OUTCOME_TRACEABLE_DEGRADATION
