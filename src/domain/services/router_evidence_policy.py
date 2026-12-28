# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12/§13 (Adenda D v2)
"""Pure policy for validating and contrasting router evidence (INV-B5)."""

from __future__ import annotations

from src.domain.models.router_diagnostics import (
    BREAKER_OPEN,
    CONTRAST_ACCEPTED,
    CONTRAST_INCONCLUSIVE,
    CONTRAST_REJECTED_TIMEOUT_SHIFTED,
    RouterContrastDecision,
    RouterTurnEvidence,
)


def validate_evidence_package(evidence: RouterTurnEvidence) -> tuple[bool, tuple[str, ...]]:
    """Return ``(valid, closed reasons)`` for one objective evidence package."""
    reasons: list[str] = []
    if evidence.latency.timeout_budget_seconds <= 0.0 or evidence.latency.total_seconds <= 0.0:
        reasons.append("missing_timeout_budget")
    if not evidence.sequential or not evidence.single_tenant or evidence.effective_concurrency != 1:
        reasons.append("concurrent_execution")
    return (not reasons), tuple(reasons)


def classify_router_contrast(
    baseline: RouterTurnEvidence, changed: RouterTurnEvidence
) -> RouterContrastDecision:
    """Accept only observable decision recovery, never a shifted timeout margin.

    A change that merely raises ``read_timeout_seconds`` and therefore lets the
    failure occur later at the new margin is ``rejected_timeout_shifted``: it is
    not a resolution of the underlying router degradation.
    """
    base_context = (
        baseline.sequential,
        baseline.single_tenant,
        baseline.effective_concurrency,
        baseline.residency.text_resident,
        baseline.residency.vision_resident,
    )
    changed_context = (
        changed.sequential,
        changed.single_tenant,
        changed.effective_concurrency,
        changed.residency.text_resident,
        changed.residency.vision_resident,
    )
    if base_context != changed_context:
        return RouterContrastDecision(
            outcome=CONTRAST_INCONCLUSIVE,
            reason_code="context_mismatch",
        )

    base_valid, _ = validate_evidence_package(baseline)
    changed_valid, _ = validate_evidence_package(changed)
    if not base_valid or not changed_valid:
        return RouterContrastDecision(
            outcome=CONTRAST_INCONCLUSIVE,
            reason_code="incomplete_package",
        )

    latency_delta = changed.latency.total_seconds - baseline.latency.total_seconds
    budget_delta = changed.latency.timeout_budget_seconds - baseline.latency.timeout_budget_seconds

    if changed.breaker.state == BREAKER_OPEN or changed.breaker.recovery_active:
        return RouterContrastDecision(
            outcome=CONTRAST_INCONCLUSIVE,
            reason_code="inconclusive",
            latency_delta_seconds=latency_delta,
            budget_delta_seconds=budget_delta,
        )

    if (
        baseline.degradation_code == "router_timeout"
        and changed.degradation_code == "router_timeout"
        and budget_delta > 0.0
        and latency_delta >= 0.0
        and not changed.decision_produced
    ):
        return RouterContrastDecision(
            outcome=CONTRAST_REJECTED_TIMEOUT_SHIFTED,
            reason_code="timeout_shifted_to_new_budget",
            latency_delta_seconds=latency_delta,
            budget_delta_seconds=budget_delta,
        )

    if (
        baseline.degradation_code is not None
        and changed.degradation_code is None
        and changed.decision_produced
        and latency_delta < 0.0
    ):
        return RouterContrastDecision(
            outcome=CONTRAST_ACCEPTED,
            reason_code="decision_recovered",
            accepted=True,
            latency_delta_seconds=latency_delta,
            budget_delta_seconds=budget_delta,
        )

    return RouterContrastDecision(
        outcome=CONTRAST_INCONCLUSIVE,
        reason_code="inconclusive",
        latency_delta_seconds=latency_delta,
        budget_delta_seconds=budget_delta,
    )
