# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3c-contention]]
"""Segregated contention telemetry contracts for the deferred visual lane.

The enrichment lane only records latency and dimensional samples; diagnostics
and closing reports only read the aggregate state. Transport policies stay out
of both interfaces.
"""

from abc import ABC, abstractmethod

from src.domain.models.visual_contention import ContentionEvent, ContentionSnapshot


class IVisualLatencyRecorder(ABC):
    """Record one classified contention sample for a tenant."""

    @abstractmethod
    def record(self, tenant_id: str, event: ContentionEvent) -> None: ...


class IContentionStateReader(ABC):
    """Read the aggregate contention state for a tenant."""

    @abstractmethod
    def snapshot(self, tenant_id: str) -> ContentionSnapshot: ...
