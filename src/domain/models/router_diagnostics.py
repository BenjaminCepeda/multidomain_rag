# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12/§13 (Adenda D v2)
"""Zero-Log, closed-taxonomy diagnostic model for router turn evidence (INV-B5).

Every field is either a bounded numeric measure or a closed reason code. No
query text, prompt, payload, model name, document name or host path may enter
this model or its rendered lines.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

BREAKER_CLOSED = "closed"
BREAKER_OPEN = "open"
BREAKER_HALF_OPEN = "half-open"
BREAKER_STATES = frozenset({BREAKER_CLOSED, BREAKER_OPEN, BREAKER_HALF_OPEN})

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

ROUTER_DEGRADATION_CODES = frozenset(
    {
        "router_timeout",
        "router_circuit_open",
        "router_unavailable",
        "router_http_error",
        "router_transport_error",
        "router_protocol_error",
    }
)


def _non_negative(value: float, field: str) -> float:
    result = float(value)
    if result < 0.0:
        raise ValueError(f"negative {field}")
    return result


@dataclass(frozen=True, slots=True)
class RouterPhaseLatency:
    """Wall and transport latency versus the effective router timeout budget."""

    connect_seconds: float = 0.0
    ttfb_seconds: float = 0.0
    transport_seconds: float = 0.0
    total_seconds: float = 0.0
    timeout_budget_seconds: float = 0.0
    role_activation_seconds: float = 0.0
    router_prompt_chars: int = 0
    payload_bytes: int = 0

    def __post_init__(self) -> None:
        for name in (
            "connect_seconds",
            "ttfb_seconds",
            "transport_seconds",
            "total_seconds",
            "timeout_budget_seconds",
            "role_activation_seconds",
        ):
            _non_negative(getattr(self, name), name)
        if self.router_prompt_chars < 0 or self.payload_bytes < 0:
            raise ValueError("negative latency count")
        if self.transport_seconds > self.total_seconds:
            raise ValueError("transport exceeds total latency")

    def format_line(self) -> str:
        return (
            f"connect_ms={self.connect_seconds * 1000.0:.1f} | "
            f"ttfb_ms={self.ttfb_seconds * 1000.0:.1f} | "
            f"transport_ms={self.transport_seconds * 1000.0:.1f} | "
            f"role_activation_ms={self.role_activation_seconds * 1000.0:.1f} | "
            f"total_ms={self.total_seconds * 1000.0:.1f} | "
            f"budget_ms={self.timeout_budget_seconds * 1000.0:.1f} | "
            f"prompt_chars={self.router_prompt_chars} | payload_bytes={self.payload_bytes}"
        )

    def to_mapping(self) -> dict[str, float | int]:
        return {
            "connect_seconds": self.connect_seconds,
            "ttfb_seconds": self.ttfb_seconds,
            "transport_seconds": self.transport_seconds,
            "total_seconds": self.total_seconds,
            "timeout_budget_seconds": self.timeout_budget_seconds,
            "role_activation_seconds": self.role_activation_seconds,
            "router_prompt_chars": self.router_prompt_chars,
            "payload_bytes": self.payload_bytes,
        }

    @classmethod
    def from_mapping(cls, raw: Any) -> RouterPhaseLatency | None:
        if not isinstance(raw, dict):
            return None
        try:
            return cls(
                connect_seconds=float(raw.get("connect_seconds", 0.0)),
                ttfb_seconds=float(raw.get("ttfb_seconds", 0.0)),
                transport_seconds=float(raw.get("transport_seconds", 0.0)),
                total_seconds=float(raw.get("total_seconds", 0.0)),
                timeout_budget_seconds=float(raw.get("timeout_budget_seconds", 0.0)),
                role_activation_seconds=float(raw.get("role_activation_seconds", 0.0)),
                router_prompt_chars=int(raw.get("router_prompt_chars", 0)),
                payload_bytes=int(raw.get("payload_bytes", 0)),
            )
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True, slots=True)
class RouterBreakerState:
    """Aggregated circuit-breaker state, never a leak of request details."""

    state: str = BREAKER_CLOSED
    consecutive_failures: int = 0
    recovery_active: bool = False
    recovery_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.state not in BREAKER_STATES:
            raise ValueError("unknown breaker state")
        if (
            self.consecutive_failures < 0
            or _non_negative(self.recovery_seconds, "recovery_seconds") < 0
        ):
            raise ValueError("invalid breaker counts")

    def format_line(self) -> str:
        return (
            f"breaker_state={self.state} | breaker_failures={self.consecutive_failures} | "
            f"breaker_recovery={str(self.recovery_active).lower()} | "
            f"breaker_recovery_s={self.recovery_seconds:.1f}"
        )

    def to_mapping(self) -> dict[str, str | int | float | bool]:
        return {
            "state": self.state,
            "consecutive_failures": self.consecutive_failures,
            "recovery_active": self.recovery_active,
            "recovery_seconds": self.recovery_seconds,
        }

    @classmethod
    def from_mapping(cls, raw: Any) -> RouterBreakerState | None:
        if not isinstance(raw, dict):
            return None
        try:
            return cls(
                state=str(raw.get("state", BREAKER_CLOSED)),
                consecutive_failures=int(raw.get("consecutive_failures", 0)),
                recovery_active=bool(raw.get("recovery_active", False)),
                recovery_seconds=float(raw.get("recovery_seconds", 0.0)),
            )
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True, slots=True)
class RoleResidencySnapshot:
    """Passive role residency with zero role switches or inferred probes."""

    text_resident: bool = False
    vision_resident: bool = False
    passive_checks: int = 0
    role_switches: int = 0

    def __post_init__(self) -> None:
        if self.passive_checks < 0 or self.role_switches < 0:
            raise ValueError("negative residency counts")

    def format_line(self) -> str:
        return (
            f"text_resident={str(self.text_resident).lower()} | "
            f"vision_resident={str(self.vision_resident).lower()} | "
            f"passive_checks={self.passive_checks} | role_switches={self.role_switches}"
        )

    def to_mapping(self) -> dict[str, bool | int]:
        return {
            "text_resident": self.text_resident,
            "vision_resident": self.vision_resident,
            "passive_checks": self.passive_checks,
            "role_switches": self.role_switches,
        }

    @classmethod
    def from_mapping(cls, raw: Any) -> RoleResidencySnapshot | None:
        if not isinstance(raw, dict):
            return None
        try:
            return cls(
                text_resident=bool(raw.get("text_resident", False)),
                vision_resident=bool(raw.get("vision_resident", False)),
                passive_checks=int(raw.get("passive_checks", 0)),
                role_switches=int(raw.get("role_switches", 0)),
            )
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True, slots=True)
class RouterTelemetrySnapshot:
    """Immutable per-turn diagnostic snapshot captured inside the turn."""

    latency: RouterPhaseLatency
    breaker: RouterBreakerState
    residency: RoleResidencySnapshot
    sequential: bool = True
    single_tenant: bool = True
    effective_concurrency: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.latency, RouterPhaseLatency):
            raise ValueError("invalid latency snapshot")
        if not isinstance(self.breaker, RouterBreakerState):
            raise ValueError("invalid breaker snapshot")
        if not isinstance(self.residency, RoleResidencySnapshot):
            raise ValueError("invalid residency snapshot")
        if self.effective_concurrency < 1:
            raise ValueError("invalid effective concurrency")

    def format_line(self) -> str:
        return (
            f"ROUTER_EVIDENCE | {self.latency.format_line()} | "
            f"{self.breaker.format_line()} | {self.residency.format_line()} | "
            f"sequential={str(self.sequential).lower()} | "
            f"single_tenant={str(self.single_tenant).lower()} | "
            f"effective_concurrency={self.effective_concurrency}"
        )


@dataclass(frozen=True, slots=True)
class RouterTurnEvidence(RouterTelemetrySnapshot):
    """Durable Zero-Log evidence package for one router turn (INV-B5)."""

    turn_id: str = ""
    tenant_id: str = "default"
    degradation_code: str | None = None
    contrast_mode: str = CONTRAST_NONE
    contrast_configuration_code: str = CONTRAST_NONE
    decision_produced: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.turn_id or not self.tenant_id:
            raise ValueError("turn identity required")
        if self.contrast_mode not in CONTRAST_MODES:
            raise ValueError("unknown contrast mode")
        if (
            self.degradation_code is not None
            and self.degradation_code not in ROUTER_DEGRADATION_CODES
        ):
            raise ValueError("unknown degradation code")

    def format_line(self) -> str:
        return (
            f"ROUTER_EVIDENCE | turn_id={self.turn_id} | tenant_id={self.tenant_id} | "
            f"degradation_code={self.degradation_code or 'none'} | "
            f"contrast_mode={self.contrast_mode} | "
            f"decision_produced={str(self.decision_produced).lower()} | "
            f"{self.latency.format_line()} | {self.breaker.format_line()} | "
            f"{self.residency.format_line()} | "
            f"sequential={str(self.sequential).lower()} | "
            f"single_tenant={str(self.single_tenant).lower()} | "
            f"effective_concurrency={self.effective_concurrency}"
        )

    def to_mapping(self) -> dict[str, Any]:
        """Serialize closed primitive fields only (strict Zero-Log)."""
        return {
            "turn_id": self.turn_id,
            "tenant_id": self.tenant_id,
            "latency": self.latency.to_mapping(),
            "degradation_code": self.degradation_code,
            "breaker": self.breaker.to_mapping(),
            "residency": self.residency.to_mapping(),
            "sequential": self.sequential,
            "single_tenant": self.single_tenant,
            "effective_concurrency": self.effective_concurrency,
            "contrast_mode": self.contrast_mode,
            "contrast_configuration_code": self.contrast_configuration_code,
            "decision_produced": self.decision_produced,
        }

    @classmethod
    def from_mapping(cls, raw: Any, *, tenant_id: str | None = None) -> RouterTurnEvidence | None:
        if not isinstance(raw, dict):
            return None
        row_tenant = raw.get("tenant_id")
        if not isinstance(row_tenant, str) or (tenant_id is not None and row_tenant != tenant_id):
            return None
        latency = RouterPhaseLatency.from_mapping(raw.get("latency"))
        breaker = RouterBreakerState.from_mapping(raw.get("breaker"))
        residency = RoleResidencySnapshot.from_mapping(raw.get("residency"))
        if latency is None or breaker is None or residency is None:
            return None
        try:
            return cls(
                turn_id=str(raw["turn_id"]),
                tenant_id=row_tenant,
                latency=latency,
                breaker=breaker,
                residency=residency,
                sequential=bool(raw.get("sequential", True)),
                single_tenant=bool(raw.get("single_tenant", True)),
                effective_concurrency=int(raw.get("effective_concurrency", 1)),
                degradation_code=raw.get("degradation_code"),
                contrast_mode=str(raw.get("contrast_mode", CONTRAST_NONE)),
                contrast_configuration_code=str(
                    raw.get("contrast_configuration_code", CONTRAST_NONE)
                ),
                decision_produced=bool(raw.get("decision_produced", False)),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True, slots=True)
class RouterContrastDecision:
    """Closed result of comparing a baseline turn against a changed turn."""

    outcome: str
    reason_code: str
    accepted: bool = False
    latency_delta_seconds: float = 0.0
    budget_delta_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.outcome not in CONTRAST_OUTCOMES:
            raise ValueError("unknown contrast outcome")
