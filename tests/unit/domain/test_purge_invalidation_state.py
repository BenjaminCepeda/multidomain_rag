# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 · [[spec-contracts-schemas]] §10.13
"""TDD RED: tenant-isolated invalidation of pure in-memory state."""

from __future__ import annotations

from src.domain.models.visual_contention import (
    CONTENTION_BUDGET_EXHAUSTED,
    CONTENTION_REASON_BUDGET_EXHAUSTED,
    ContentionEvent,
)
from src.domain.ports.visual_enrichment_cache import VisualEnrichmentCacheKey
from src.domain.services.visual_contention import InMemoryContentionMetrics
from src.domain.services.visual_enrichment_cache import InMemoryVisualEnrichmentCache


def _key(tenant_id: str) -> VisualEnrichmentCacheKey:
    return VisualEnrichmentCacheKey(
        tenant_id=tenant_id,
        asset_sha256="a" * 64,
        policy_version="v1",
        transform_version=1,
        visual_kind="table",
    )


def test_visual_cache_invalidation_is_tenant_scoped() -> None:
    cache = InMemoryVisualEnrichmentCache()
    cache.put(_key("tenant-a"), {"representation_type": "table"})
    cache.put(_key("tenant-b"), {"representation_type": "table"})

    cache.invalidate("tenant-a")

    assert cache.get(_key("tenant-a")) is None
    assert cache.get(_key("tenant-b")) == {"representation_type": "table"}


def test_contention_metrics_invalidation_is_tenant_scoped() -> None:
    metrics = InMemoryContentionMetrics()
    event = ContentionEvent(
        kind=CONTENTION_BUDGET_EXHAUSTED,
        reason=CONTENTION_REASON_BUDGET_EXHAUSTED,
        budget_ms=100.0,
        spent_ms=100.0,
    )
    metrics.record("tenant-a", event)
    metrics.record("tenant-b", event)

    metrics.invalidate("tenant-a")

    assert metrics.events("tenant-a") == ()
    assert len(metrics.events("tenant-b")) == 1
