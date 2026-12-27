# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12 · [[spec-contracts-schemas]]
"""Immutable, Zero-Log-safe objective evidence for router quota governance.

Every field is numeric, boolean or a closed enum-like code. No user query,
prompt, payload, path, document name or raw content can enter this model or
its serialized form. The package captures the minimal evidence required by
INV-B5 before any router quota adjustment can be authorized.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

BREAKER_CLOSED = "closed"
BREAKER_OPEN = "open"
BREAKER_HALF_OPEN = "half-open"
BREAKER_STATES = frozenset({BREAKER_CLOSED, BREAKER_OPEN, BREAKER_HALF_OPEN})

ROUTER_TIMEOUT = "router_timeout"
ROUTER_UNAVAILABLE = "router_unavailable"
ROUTER_CIRCUIT_OPEN = "router_circuit_open"
ROUTER_HTTP_ERROR = "router_http_error"
ROUTER_TRANSPORT_ERROR = "router_transport_error"
ROUTER_PROTOCOL_ERROR = "router_protocol_error"
ROUTER_DEGRADATION_CODES = frozenset(
    {
        ROUTER_TIMEOUT,
        ROUTER_UNAVAILABLE,
        ROUTER_CIRCUIT_OPEN,
        ROUTER_HTTP_ERROR,
        ROUTER_TRANSPORT_ERROR,
        ROUTER_PROTOCOL_ERROR,
    }
)

CONTRAST_NONE = "none"
CONTRAST_BASELINE = "baseline"
CONTRAST_CHANGED = "changed"
CONTRAST_MODES = frozenset({CONTRAST_NONE, CONTRAST_BASELINE, CONTRAST_CHANGED})

CONTRAST_ACCEPTED = "accepted"
CONTRAST_REJECTED_TIMEOUT_SHIFTED = "rejected_timeout_shifted"
CONTRAST_INCONCLUSIVE = "inconclusive"
CONTRAST_OUTCOMES = frozenset(
    {CONTRAST_ACCEPTED, CONTRAST_REJECTED_TIMEOUT_SHIFTED, CONTRAST_INCONCLUSIVE}
)


def _require_non_negative(**values: float | int) -> None:
    if min(values.values()) < 0:
        raise ValueError("router evidence numbers must be >= 0")


@dataclass(frozen=True, slots=True)
class RouterPhaseLatency:
    """Measured phase latency versus the governing router read budget."""

    connect_seconds: float = 0.0
    ttfb_seconds: float = 0.0
    transport_seconds: float = 0.0
    queue_wait_seconds: float = 0.0
    role_activation_seconds: float = 0.0
    total_seconds: float = 0.0
    timeout_budget_seconds: float = 0.0
    router_prompt_chars: int = 0
    payload_bytes: int = 0

    def __post_init__(self) -> None:
        _require_non_negative(
            connect_seconds=self.connect_seconds,
            ttfb_seconds=self.ttfb_seconds,
            transport_seconds=self.transport_seconds,
            queue_wait_seconds=self.queue_wait_seconds,
            role_activation_seconds=self.role_activation_seconds,
            total_seconds=self.total_seconds,
            timeout_budget_seconds=self.timeout_budget_seconds,
            router_prompt_chars=self.router_prompt_chars,
            payload_bytes=self.payload_bytes,
        )


@dataclass(frozen=True, slots=True)
class RouterBreakerState:
    """Aggregate circuit-breaker state without internal exception details."""

    state: str = BREAKER_CLOSED
    consecutive_failures: int = 0
    recovery_active: bool = False
    recovery_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.state not in BREAKER_STATES:
            raise ValueError("unknown breaker state")
        _require_non_negative(
            consecutive_failures=self.consecutive_failures,
            recovery_seconds=self.recovery_seconds,
        )


@dataclass(frozen=True, slots=True)
class RoleResidencySnapshot:
    """Passive role residency (no inference, no role switch in this snapshot)."""

    text_resident: bool = False
    vision_resident: bool = False
    text_role_code: str = "text"
    vision_role_code: str = "vision"
    passive_checks: int = 0
    role_switches: int = 0

    def __post_init__(self) -> None:
        _require_non_negative(passive_checks=self.passive_checks, role_switches=self.role_switches)


@dataclass(frozen=True, slots=True)
class RouterTelemetrySnapshot:
    """Adapter-provided passive telemetry for one router turn."""

    latency: RouterPhaseLatency
    breaker: RouterBreakerState = field(default_factory=RouterBreakerState)
    residency: RoleResidencySnapshot = field(default_factory=RoleResidencySnapshot)
    sequential: bool = True
    single_tenant: bool = True
    effective_concurrency: int = 1

    def __post_init__(self) -> None:
        _require_non_negative(effective_concurrency=self.effective_concurrency)

    def format_line(self) -> str:
        t = self.latency
        b = self.breaker
        r = self.residency
        return (
            f"ROUTER_EVIDENCE | connect_ms={t.connect_seconds * 1000:.1f} | "
            f"ttfb_ms={t.ttfb_seconds * 1000:.1f} | "
            f"transport_ms={t.transport_seconds * 1000:.1f} | "
            f"queue_ms={t.queue_wait_seconds * 1000:.1f} | "
            f"role_ms={t.role_activation_seconds * 1000:.1f} | "
            f"total_ms={t.total_seconds * 1000:.1f} | "
            f"budget_ms={t.timeout_budget_seconds * 1000:.1f} | "
            f"breaker_state={b.state} | breaker_failures={b.consecutive_failures} | "
            f"recovery_active={str(b.recovery_active).lower()} | "
            f"text_resident={str(r.text_resident).lower()} | "
            f"vision_resident={str(r.vision_resident).lower()} | "
            f"sequential={str(self.sequential).lower()} | "
            f"single_tenant={str(self.single_tenant).lower()} | "
            f"effective_concurrency={self.effective_concurrency}"
        )


@dataclass(frozen=True, slots=True)
class RouterTurnEvidence:
    """Objective, per-turn diagnostic package for quota-change governance."""

    turn_id: str
    tenant_id: str
    latency: RouterPhaseLatency
    degradation_code: str | None = None
    breaker: RouterBreakerState = field(default_factory=RouterBreakerState)
    residency: RoleResidencySnapshot = field(default_factory=RoleResidencySnapshot)
    sequential: bool = True
    single_tenant: bool = True
    effective_concurrency: int = 1
    contrast_mode: str = CONTRAST_NONE
    contrast_configuration_code: str = "none"
    decision_produced: bool = False

    def __post_init__(self) -> None:
        if (
            self.degradation_code is not None
            and self.degradation_code not in ROUTER_DEGRADATION_CODES
        ):
            raise ValueError("unknown router degradation code")
        if self.contrast_mode not in CONTRAST_MODES:
            raise ValueError("unknown contrast mode")
        _require_non_negative(effective_concurrency=self.effective_concurrency)

    def format_line(self) -> str:
        return (
            f"ROUTER_EVIDENCE | turn_id={self.turn_id} | "
            f"degradation_code={self.degradation_code or 'none'} | "
            f"decision_produced={str(self.decision_produced).lower()} | "
            f"contrast_mode={self.contrast_mode} | "
            f"contrast_configuration_code={self.contrast_configuration_code} | "
            f"connect_ms={self.latency.connect_seconds * 1000:.1f} | "
            f"ttfb_ms={self.latency.ttfb_seconds * 1000:.1f} | "
            f"transport_ms={self.latency.transport_seconds * 1000:.1f} | "
            f"queue_ms={self.latency.queue_wait_seconds * 1000:.1f} | "
            f"role_ms={self.latency.role_activation_seconds * 1000:.1f} | "
            f"total_ms={self.latency.total_seconds * 1000:.1f} | "
            f"budget_ms={self.latency.timeout_budget_seconds * 1000:.1f} | "
            f"prompt_chars={self.latency.router_prompt_chars} | "
            f"payload_bytes={self.latency.payload_bytes} | "
            f"breaker_state={self.breaker.state} | "
            f"breaker_failures={self.breaker.consecutive_failures} | "
            f"recovery_active={str(self.breaker.recovery_active).lower()} | "
            f"text_resident={str(self.residency.text_resident).lower()} | "
            f"vision_resident={str(self.residency.vision_resident).lower()} | "
            f"sequential={str(self.sequential).lower()} | "
            f"single_tenant={str(self.single_tenant).lower()} | "
            f"effective_concurrency={self.effective_concurrency}"
        )


def evidence_to_mapping(evidence: RouterTurnEvidence) -> dict[str, object]:
    """Serialize one diagnostic package to a closed, Zero-Log-safe JSON object."""
    return {
        "turn_id": evidence.turn_id,
        "tenant_id": evidence.tenant_id,
        "latency": {
            "connect_seconds": evidence.latency.connect_seconds,
            "ttfb_seconds": evidence.latency.ttfb_seconds,
            "transport_seconds": evidence.latency.transport_seconds,
            "queue_wait_seconds": evidence.latency.queue_wait_seconds,
            "role_activation_seconds": evidence.latency.role_activation_seconds,
            "total_seconds": evidence.latency.total_seconds,
            "timeout_budget_seconds": evidence.latency.timeout_budget_seconds,
            "router_prompt_chars": evidence.latency.router_prompt_chars,
            "payload_bytes": evidence.latency.payload_bytes,
        },
        "degradation_code": evidence.degradation_code,
        "breaker": {
            "state": evidence.breaker.state,
            "consecutive_failures": evidence.breaker.consecutive_failures,
            "recovery_active": evidence.breaker.recovery_active,
            "recovery_seconds": evidence.breaker.recovery_seconds,
        },
        "residency": {
            "text_resident": evidence.residency.text_resident,
            "vision_resident": evidence.residency.vision_resident,
            "text_role_code": evidence.residency.text_role_code,
            "vision_role_code": evidence.residency.vision_role_code,
            "passive_checks": evidence.residency.passive_checks,
            "role_switches": evidence.residency.role_switches,
        },
        "sequential": evidence.sequential,
        "single_tenant": evidence.single_tenant,
        "effective_concurrency": evidence.effective_concurrency,
        "contrast_mode": evidence.contrast_mode,
        "contrast_configuration_code": evidence.contrast_configuration_code,
        "decision_produced": evidence.decision_produced,
    }


def evidence_from_mapping(raw: Mapping[str, object]) -> RouterTurnEvidence:
    """Rehydrate a diagnostic package, enforcing the closed field taxonomy."""
    latency_raw = raw.get("latency")
    breaker_raw = raw.get("breaker")
    residency_raw = raw.get("residency")
    if not isinstance(latency_raw, Mapping):
        raise ValueError("missing latency")
    if not isinstance(breaker_raw, Mapping):
        raise ValueError("missing breaker")
    if not isinstance(residency_raw, Mapping):
        raise ValueError("missing residency")
    latency = RouterPhaseLatency(
        connect_seconds=float(latency_raw.get("connect_seconds", 0.0)),
        ttfb_seconds=float(latency_raw.get("ttfb_seconds", 0.0)),
        transport_seconds=float(latency_raw.get("transport_seconds", 0.0)),
        queue_wait_seconds=float(latency_raw.get("queue_wait_seconds", 0.0)),
        role_activation_seconds=float(latency_raw.get("role_activation_seconds", 0.0)),
        total_seconds=float(latency_raw.get("total_seconds", 0.0)),
        timeout_budget_seconds=float(latency_raw.get("timeout_budget_seconds", 0.0)),
        router_prompt_chars=int(latency_raw.get("router_prompt_chars", 0)),
        payload_bytes=int(latency_raw.get("payload_bytes", 0)),
    )
    breaker = RouterBreakerState(
        state=str(breaker_raw.get("state", BREAKER_CLOSED)),
        consecutive_failures=int(breaker_raw.get("consecutive_failures", 0)),
        recovery_active=bool(breaker_raw.get("recovery_active", False)),
        recovery_seconds=float(breaker_raw.get("recovery_seconds", 0.0)),
    )
    residency = RoleResidencySnapshot(
        text_resident=bool(residency_raw.get("text_resident", False)),
        vision_resident=bool(residency_raw.get("vision_resident", False)),
        text_role_code=str(residency_raw.get("text_role_code", "text")),
        vision_role_code=str(residency_raw.get("vision_role_code", "vision")),
        passive_checks=int(residency_raw.get("passive_checks", 0)),
        role_switches=int(residency_raw.get("role_switches", 0)),
    )
    code = raw.get("degradation_code")
    return RouterTurnEvidence(
        turn_id=str(raw.get("turn_id", "")),
        tenant_id=str(raw.get("tenant_id", "default")),
        latency=latency,
        degradation_code=None if code is None else str(code),
        breaker=breaker,
        residency=residency,
        sequential=bool(raw.get("sequential", True)),
        single_tenant=bool(raw.get("single_tenant", True)),
        effective_concurrency=int(str(raw.get("effective_concurrency", 1))),
        contrast_mode=str(raw.get("contrast_mode", CONTRAST_NONE)),
        contrast_configuration_code=str(raw.get("contrast_configuration_code", "none")),
        decision_produced=bool(raw.get("decision_produced", False)),
    )
