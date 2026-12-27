# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §12
"""Segregated ISP ports for objective router diagnostics (INV-B5)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from src.domain.models.router_diagnostics import RouterTelemetrySnapshot, RouterTurnEvidence


class IRouterTelemetryProvider(ABC):
    """Passive, Zero-Log-safe telemetry snapshot from the LLM adapter."""

    @abstractmethod
    def router_telemetry_snapshot(self) -> RouterTelemetrySnapshot: ...


class IRouterEvidenceRecorder(ABC):
    """Append-only durable recorder for one turn's objective evidence."""

    @abstractmethod
    def record(self, evidence: RouterTurnEvidence) -> None: ...


class IRouterEvidenceReader(ABC):
    """Tenant-partitioned reader used for base/change contrast and audits."""

    @abstractmethod
    def read(
        self, tenant_id: str, *, turn_id: str | None = None
    ) -> tuple[RouterTurnEvidence, ...]: ...
