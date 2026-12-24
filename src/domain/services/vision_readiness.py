# Spec anchor: [[spec-phase4-c-visual-role-lifecycle]] §2/§3/§4
"""Pure passive vision readiness and closed non-destructive degradation policy.

Evaluates role residency and the configured memory budget before any synchronous
vision activation. No inference, no role switch, no cache or artifact mutation.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.models.service_status import LLMServiceStatus, RoleAvailabilityReason

DEFAULT_VISION_ROLE_ESTIMATED_MB = 512

VISION_READY = "none"
VISION_ROLE_UNAVAILABLE = "vision_role_unavailable"
VISION_ROLE_TIMEOUT = "vision_role_timeout"
VISION_MEMORY_BUDGET_EXCEEDED = "vision_memory_budget_exceeded"
VISION_SWITCH_DEFERRED = "vision_switch_deferred"
VISION_DEGRADATION_CODES = frozenset(
    {
        VISION_ROLE_UNAVAILABLE,
        VISION_ROLE_TIMEOUT,
        VISION_MEMORY_BUDGET_EXCEEDED,
        VISION_SWITCH_DEFERRED,
    }
)

VISION_OUTCOME_PROCEED = "proceed"
VISION_OUTCOME_DEFER = "defer"
VISION_OUTCOME_CONTROLLED_REJECT = "controlled_reject"
VISION_OUTCOME_TRACEABLE_DEGRADATION = "traceable_degradation"
VISION_OUTCOMES = frozenset(
    {
        VISION_OUTCOME_PROCEED,
        VISION_OUTCOME_DEFER,
        VISION_OUTCOME_CONTROLLED_REJECT,
        VISION_OUTCOME_TRACEABLE_DEGRADATION,
    }
)


@dataclass(frozen=True, slots=True)
class VisionReadiness:
    """Passive state reported by infrastructure before vision activation."""

    status: LLMServiceStatus
    memory_budget_mb: int
    estimated_vision_role_mb: int
    precheck_seconds: float = 0.0
    role_switch_required: bool = False


@dataclass(frozen=True, slots=True)
class VisionReadinessDecision:
    """Closed, Zero-Log-safe outcome for one prospective vision call."""

    ready: bool
    code: str
    outcome: str
    precheck_seconds: float = 0.0
    role_switch_required: bool = False


def evaluate_vision_readiness(
    readiness: VisionReadiness,
    *,
    has_textual_basis: bool = False,
    lane: str = "query",
) -> VisionReadinessDecision:
    """Decide whether vision may be activated without a synchronous role switch."""
    role = readiness.status.vision
    if not role.available:
        code = (
            VISION_ROLE_TIMEOUT
            if role.reason is RoleAvailabilityReason.TIMEOUT
            else VISION_ROLE_UNAVAILABLE
        )
    elif readiness.estimated_vision_role_mb > readiness.memory_budget_mb:
        code = VISION_MEMORY_BUDGET_EXCEEDED
    elif readiness.role_switch_required:
        code = VISION_SWITCH_DEFERRED
    else:
        return VisionReadinessDecision(
            ready=True,
            code=VISION_READY,
            outcome=VISION_OUTCOME_PROCEED,
            precheck_seconds=readiness.precheck_seconds,
            role_switch_required=False,
        )

    if code in {VISION_ROLE_UNAVAILABLE, VISION_ROLE_TIMEOUT}:
        if lane == "deferred":
            outcome = VISION_OUTCOME_TRACEABLE_DEGRADATION
        elif has_textual_basis and readiness.status.text.available:
            outcome = VISION_OUTCOME_DEFER
        else:
            outcome = VISION_OUTCOME_CONTROLLED_REJECT
    elif code == VISION_MEMORY_BUDGET_EXCEEDED or lane == "deferred":
        outcome = VISION_OUTCOME_TRACEABLE_DEGRADATION
    elif has_textual_basis and readiness.status.text.available:
        outcome = VISION_OUTCOME_DEFER
    else:
        outcome = VISION_OUTCOME_CONTROLLED_REJECT

    return VisionReadinessDecision(
        ready=False,
        code=code,
        outcome=outcome,
        precheck_seconds=readiness.precheck_seconds,
        role_switch_required=readiness.role_switch_required,
    )
