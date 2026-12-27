# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12
"""Pure INV-B5 validation and base/change contrast decision for router quotas.

A quota change is accepted only when objective evidence shows an observable
decision recovery under comparable sequential single-user conditions. A change
that merely shifts the timeout to the new margin is rejected as non-resolutive.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.models.router_diagnostics import (
    BREAKER_CLOSED,
    BREAKER_STATES,
    CONTRAST_ACCEPTED,
    CONTRAST_INCONCLUSIVE,
    CONTRAST_REJECTED_TIMEOUT_SHIFTED,
    ROUTER_TIMEOUT,
    RouterTurnEvidence,
)

TIMEOUT_SHIFT_RATIO = 0.8


@dataclass(frozen=True, slots=True)
class RouterContrastDecision:
    outcome: str
    reason_code: str
    latency_delta_seconds: float
    budget_delta_seconds: float
    accepted: bool


def validate_evidence_package(evidence: RouterTurnEvidence) -> tuple[bool, tuple[str, ...]]:
    """Return completeness and closed reason codes for missing/invalid evidence."""
    reasons: list[str] = []
    latency = evidence.latency
    if latency.timeout_budget_seconds <= 0.0 or latency.total_seconds <= 0.0:
        reasons.append("missing_timeout_budget")
    if evidence.breaker.state not in BREAKER_STATES:
        reasons.append("unknown_breaker_state")
    if not evidence.sequential or evidence.effective_concurrency != 1:
        reasons.append("concurrent_execution")
    if not evidence.single_tenant:
        reasons.append("multi_tenant")
    return (not reasons, tuple(reasons))


def classify_router_contrast(
    baseline: RouterTurnEvidence, changed: RouterTurnEvidence
) -> RouterContrastDecision:
    """Compare a baseline turn against a changed-quota turn under INV-B5."""
    delta = changed.latency.total_seconds - baseline.latency.total_seconds
    budget_delta = changed.latency.timeout_budget_seconds - baseline.latency.timeout_budget_seconds

    for evidence in (baseline, changed):
        if evidence.latency.timeout_budget_seconds <= 0.0 or evidence.latency.total_seconds <= 0.0:
            return RouterContrastDecision(
                outcome=CONTRAST_INCONCLUSIVE,
                reason_code="incomplete_package",
                latency_delta_seconds=delta,
                budget_delta_seconds=budget_delta,
                accepted=False,
            )

    same_context = (
        baseline.sequential == changed.sequential
        and baseline.single_tenant == changed.single_tenant
        and baseline.effective_concurrency == changed.effective_concurrency
        and baseline.residency == changed.residency
    )
    if not same_context:
        return RouterContrastDecision(
            outcome=CONTRAST_INCONCLUSIVE,
            reason_code="context_mismatch",
            latency_delta_seconds=delta,
            budget_delta_seconds=budget_delta,
            accepted=False,
        )

    if changed.breaker.state != BREAKER_CLOSED:
        return RouterContrastDecision(
            outcome=CONTRAST_INCONCLUSIVE,
            reason_code="inconclusive",
            latency_delta_seconds=delta,
            budget_delta_seconds=budget_delta,
            accepted=False,
        )

    if not changed.decision_produced or changed.degradation_code == ROUTER_TIMEOUT:
        shifted = (
            baseline.degradation_code == ROUTER_TIMEOUT
            and budget_delta > 0.0
            and changed.latency.total_seconds
            >= TIMEOUT_SHIFT_RATIO * changed.latency.timeout_budget_seconds
        )
        return RouterContrastDecision(
            outcome=CONTRAST_REJECTED_TIMEOUT_SHIFTED if shifted else CONTRAST_INCONCLUSIVE,
            reason_code="timeout_shifted_to_new_budget" if shifted else "inconclusive",
            latency_delta_seconds=delta,
            budget_delta_seconds=budget_delta,
            accepted=False,
        )

    if changed.degradation_code is None and delta < 0.0:
        return RouterContrastDecision(
            outcome=CONTRAST_ACCEPTED,
            reason_code="decision_recovered",
            latency_delta_seconds=delta,
            budget_delta_seconds=budget_delta,
            accepted=True,
        )

    return RouterContrastDecision(
        outcome=CONTRAST_INCONCLUSIVE,
        reason_code="inconclusive",
        latency_delta_seconds=delta,
        budget_delta_seconds=budget_delta,
        accepted=False,
    )
