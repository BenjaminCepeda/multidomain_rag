"""Contract tests for the auxiliary in-memory visual enrichment cache."""

from __future__ import annotations

from src.domain.ports.visual_enrichment_cache import VisualEnrichmentCacheKey
from src.domain.services.visual_enrichment_cache import InMemoryVisualEnrichmentCache


def _key(tenant: str = "t1", asset: str = "a" * 64, policy: str = "1.1.0", transform: int = 1):
    return VisualEnrichmentCacheKey(
        tenant_id=tenant,
        asset_sha256=asset,
        policy_version=policy,
        transform_version=transform,
        visual_kind="table",
    )


def test_get_returns_none_on_miss_and_stored_copy_on_hit() -> None:
    cache = InMemoryVisualEnrichmentCache()
    key = _key()
    assert cache.get(key) is None
    payload = {"representation_type": "table", "degraded": False}
    cache.put(key, payload)
    assert cache.get(key) == payload
    cached = cache.get(key)
    assert cached is not None
    cached["degraded"] = True
    assert cache.get(key) == payload  # defensive copy


def test_keys_partition_tenant_and_versions() -> None:
    base = _key()
    assert base != _key(tenant="t2")
    assert base != _key(asset="b" * 64)
    assert base != _key(policy="2.0.0")
    assert base != _key(transform=2)
