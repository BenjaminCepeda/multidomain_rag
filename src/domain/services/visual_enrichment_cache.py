# Spec anchor: [[spec-contracts-schemas]] §10.9 · [[spec-multimodal-flows]] §8.8
"""Auxiliary in-memory deterministic cache for non-degraded visual enrichment.

Pure domain capability: no transport, filesystem, MaaS or inference coupling.
Entries are partitioned by tenant and versioned by asset digest, enrichment
policy and visual transform version.
"""

from __future__ import annotations

from threading import Lock

from src.domain.ports.visual_enrichment_cache import (
    IVisualEnrichmentCache,
    VisualEnrichmentCacheKey,
)
from src.domain.services.hierarchical_persistence import validate_identifier


class InMemoryVisualEnrichmentCache(IVisualEnrichmentCache):
    """Thread-safe, tenant-isolated cache scoped to one process lifetime."""

    def __init__(self) -> None:
        self._entries: dict[VisualEnrichmentCacheKey, dict[str, object]] = {}
        self._lock = Lock()

    def get(self, key: VisualEnrichmentCacheKey) -> dict[str, object] | None:
        with self._lock:
            entry = self._entries.get(key)
            return dict(entry) if entry is not None else None

    def put(self, key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None:
        with self._lock:
            self._entries[key] = dict(value)

    def invalidate(self, tenant_id: str) -> None:
        """Discard cached representations belonging only to ``tenant_id``."""
        validate_identifier(tenant_id, field="tenant_id")
        with self._lock:
            stale = [key for key in self._entries if key.tenant_id == tenant_id]
            for key in stale:
                del self._entries[key]
