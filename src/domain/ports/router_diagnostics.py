# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12/§13 (Adenda D v2)
"""Segregated ports for objective router-turn evidence (ISP)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from src.domain.models.router_diagnostics import RouterTelemetrySnapshot, RouterTurnEvidence


class IRouterTelemetryProvider(ABC):
    """Expose an immutable, Zero-Log telemetry snapshot of the current turn."""

    @abstractmethod
    def router_telemetry_snapshot(self) -> RouterTelemetrySnapshot:
        """Return phase latency vs budget, breaker state, residency and context."""


class IRouterEvidenceRecorder(ABC):
    """Append durable per-turn router evidence under strict tenant isolation."""

    @abstractmethod
    def record(self, evidence: RouterTurnEvidence) -> None:
        """Persist one Zero-Log evidence package."""


class IRouterEvidenceReader(ABC):
    """Read durable per-turn router evidence for one tenant."""

    @abstractmethod
    def read(self, tenant_id: str, *, turn_id: str | None = None) -> tuple[RouterTurnEvidence, ...]:
        """Return stored evidence for ``tenant_id`` (optionally filtered by turn)."""
