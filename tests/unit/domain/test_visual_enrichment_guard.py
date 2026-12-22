"""TDD: tenant-partitioned VLM unavailability guard (P0)."""

from __future__ import annotations

import pytest

from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.services.visual_enrichment_guard import VisualEnrichmentGuard


def test_cache_reuse_does_not_contaminate_unavailability_streak() -> None:
    guard = VisualEnrichmentGuard(max_consecutive_unavailable=2)
    assert guard.record_outcome("t1", True, "vlm_unavailable") is False
    # Three cache hits occur here: the guard is NOT called for reuse.
    assert guard.is_blocked("t1") is False
    assert guard.record_outcome("t1", True, "vlm_timeout") is True
    assert guard.is_blocked("t1") is True


def test_non_degraded_or_non_unavailable_reason_resets_streak() -> None:
    guard = VisualEnrichmentGuard(max_consecutive_unavailable=2)
    assert guard.record_outcome("t1", True, "vlm_unavailable") is False
    assert guard.record_outcome("t1", False, "none") is False
    assert guard.record_outcome("t1", True, "vlm_unavailable") is False
    assert guard.is_blocked("t1") is False
    assert guard.record_outcome("t1", True, "vlm_output_unparseable") is False
    assert guard.is_blocked("t1") is False


def test_blocked_tenant_does_not_affect_other_tenants() -> None:
    guard = VisualEnrichmentGuard(max_consecutive_unavailable=2)
    assert guard.record_outcome("tenant-a", True, "vision_unsupported") is False
    assert guard.record_outcome("tenant-a", True, "vlm_unavailable") is True
    assert guard.is_blocked("tenant-a") is True
    assert guard.is_blocked("tenant-b") is False
    assert guard.record_outcome("tenant-b", True, "vlm_unavailable") is False
    with pytest.raises(LLMInferenceError):
        guard.check_before_inference("tenant-a")
    guard.check_before_inference("tenant-b")


def test_check_before_inference_error_is_safe() -> None:
    guard = VisualEnrichmentGuard(max_consecutive_unavailable=1)
    guard.record_outcome("t1", True, "vlm_unavailable")
    with pytest.raises(LLMInferenceError) as exc:
        guard.check_before_inference("t1")
    assert "visión" in exc.value.message or "vlm" in exc.value.message.lower()
    assert "t1" not in exc.value.message
