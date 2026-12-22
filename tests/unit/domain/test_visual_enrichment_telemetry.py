"""TDD: closed Zero-Log telemetry for repeated vs inferred enrichment (P0)."""

from __future__ import annotations

from src.domain.services.visual_enrichment_telemetry import VisualEnrichmentTelemetry


def test_summary_distinguishes_reused_inferred_and_degraded_with_savings() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_chunk("t1", pre_degraded=False, no_context=False)
    telemetry.record_chunk("t1", eligible=True, pre_degraded=False, no_context=False)
    telemetry.record_cache_miss("t1")
    telemetry.record_inference("t1", 100.0, degraded=False, reason_code="none")
    telemetry.record_reuse("t1", 0.5)
    telemetry.record_reuse("t1", 0.5)
    telemetry.record_cache_miss("t1")
    telemetry.record_inference("t1", 60.0, degraded=True, reason_code="vlm_unavailable")
    telemetry.record_cache_store_skipped_degraded("t1")

    summary = telemetry.render_summary("t1", action="completed", elapsed_ms=161.0)
    assert "action=completed" in summary
    assert "eligible=1" in summary
    assert "reused=2" in summary
    assert "inferred=1" in summary
    assert "degraded=1" in summary
    assert "enriched=3" in summary  # reused + inferred only
    assert "vlm_calls=2" in summary
    assert "cache_hits=2" in summary
    assert "cache_misses=2" in summary
    assert "cache_store_skipped_degraded=1" in summary
    assert "inference_ms=100.0" in summary
    assert "degraded_ms=60.0" in summary
    assert "reuse_ms=1.0" in summary
    assert "reuse_saved_ms=200.0" in summary  # 2 hits * 100ms mean effective inference
    assert "elapsed_ms=161.0" in summary
    assert "t1" not in summary


def test_aborted_summary_and_tenant_partition() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_cache_miss("tenant-a")
    telemetry.record_inference("tenant-a", 80.0, degraded=True, reason_code="vlm_unavailable")
    telemetry.record_reuse("tenant-b", 0.2)

    aborted = telemetry.render_summary("tenant-a", action="aborted", elapsed_ms=80.0)
    assert "action=aborted" in aborted
    assert "reused=0" in aborted
    assert "degraded=1" in aborted
    assert "reuse_saved_ms=0.0" in aborted
    assert "tenant-a" not in aborted

    other = telemetry.render_summary("tenant-b", action="completed", elapsed_ms=0.2)
    assert "reused=1" in other
    assert "degraded=0" in other


def test_unknown_tenant_has_empty_summary() -> None:
    telemetry = VisualEnrichmentTelemetry()
    summary = telemetry.render_summary("missing", action="completed", elapsed_ms=0.0)
    assert "chunks=0" in summary
    assert "reused=0" in summary
    assert "inferred=0" in summary


def test_reference_inference_ms_used_when_run_is_fully_cached() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_reuse("t1", 0.3)
    assert telemetry.effective_inference_ms("t1") is None
    summary = telemetry.render_summary(
        "t1", action="completed", elapsed_ms=0.3, reference_inference_ms=25.0
    )
    assert "reuse_saved_ms=25.0" in summary
    assert "reference_inference_ms=25.0" in summary
