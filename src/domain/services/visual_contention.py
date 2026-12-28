# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3c-contention]]
"""Pure contention aggregation and the tenant-partitioned in-memory ledger."""

from __future__ import annotations

from collections.abc import Sequence
from threading import Lock

from src.domain.models.visual_contention import (
    CONTENTION_BUDGET_EXHAUSTED,
    CONTENTION_DEFERRED_DEGRADATION,
    CONTENTION_PAUSE_APPLIED,
    CONTENTION_STATE_BUDGET_EXHAUSTED,
    CONTENTION_STATE_DEGRADED,
    CONTENTION_STATE_ELEVATED,
    CONTENTION_STATE_NOMINAL,
    ContentionEvent,
    ContentionSnapshot,
)
from src.domain.ports.visual_contention_metrics import (
    IContentionStateReader,
    IVisualLatencyRecorder,
)
from src.domain.services.hierarchical_persistence import validate_identifier


def classify_contention(
    events: Sequence[ContentionEvent], budget_ms: float | None = None
) -> ContentionSnapshot:
    """Aggregate closed events into one priority-ordered contention state."""
    if not events:
        return ContentionSnapshot(budget_ms=budget_ms or 0.0)
    pauses = [event for event in events if event.kind == CONTENTION_PAUSE_APPLIED]
    exhausted = [event for event in events if event.kind == CONTENTION_BUDGET_EXHAUSTED]
    degraded = [event for event in events if event.kind == CONTENTION_DEFERRED_DEGRADATION]
    resolved_budget = (
        budget_ms if budget_ms is not None else max(event.budget_ms for event in events)
    )
    spent = max(event.spent_ms for event in events)
    if exhausted:
        state = CONTENTION_STATE_BUDGET_EXHAUSTED
    elif degraded:
        state = CONTENTION_STATE_DEGRADED
    elif pauses:
        state = CONTENTION_STATE_ELEVATED
    else:
        state = CONTENTION_STATE_NOMINAL
    return ContentionSnapshot(
        state=state,
        events=len(events),
        pauses_applied=len(pauses),
        pause_ms=sum(event.duration_ms for event in pauses),
        budget_exhausted=len(exhausted),
        deferred_degradations=len(degraded),
        budget_ms=resolved_budget,
        spent_ms=spent,
        peak_latency_ms=max(event.latency_ms for event in events),
    )


class InMemoryContentionMetrics(IVisualLatencyRecorder, IContentionStateReader):
    """Thread-safe, tenant-partitioned in-memory ledger of contention events."""

    def __init__(self) -> None:
        self._by_tenant: dict[str, list[ContentionEvent]] = {}
        self._lock = Lock()

    def record(self, tenant_id: str, event: ContentionEvent) -> None:
        validate_identifier(tenant_id, field="tenant_id")
        with self._lock:
            self._by_tenant.setdefault(tenant_id, []).append(event)

    def snapshot(self, tenant_id: str) -> ContentionSnapshot:
        with self._lock:
            events = tuple(self._by_tenant.get(tenant_id, ()))
        return classify_contention(events)

    def events(self, tenant_id: str) -> tuple[ContentionEvent, ...]:
        with self._lock:
            return tuple(self._by_tenant.get(tenant_id, ()))

    def invalidate(self, tenant_id: str) -> None:
        """Discard all in-memory contention events for ``tenant_id``."""
        validate_identifier(tenant_id, field="tenant_id")
        with self._lock:
            self._by_tenant.pop(tenant_id, None)
