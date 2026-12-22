# Spec anchor: [[spec-contracts-schemas]] §10.9 · [[spec-multimodal-flows]] §8.8
"""Port for deterministic visual enrichment cache.

This port is auxiliary and decoupled from LLM inference and composition.
Implementations must be tenant-isolated and zero-leak.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class VisualEnrichmentCacheKey:
    """Deterministic key for a canonical visual enrichment result."""

    tenant_id: str
    asset_sha256: str
    policy_version: str
    transform_version: int
    visual_kind: str


class IVisualEnrichmentCache(ABC):
    """Cache for non-degraded visual enrichment representations only."""

    @abstractmethod
    def get(self, key: VisualEnrichmentCacheKey) -> dict[str, object] | None:
        """Return cached representation or None (miss / unavailable)."""
        ...

    @abstractmethod
    def put(self, key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None:
        """Store a non-degraded representation. Implementations may no-op on failure."""
        ...
