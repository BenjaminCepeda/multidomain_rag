"""TDD: closed Zero-Log telemetry for repeated vs inferred enrichment (P0)."""

from __future__ import annotations

from src.domain.services.visual_enrichment_telemetry import VisualEnrichmentTelemetry


def test_summary_distinguishes_reused_inferred_and_degraded_with_savings() -> None:
    telemetry = VisualEnrichmentTelemetry()
    for _ in range(4):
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
    assert "eligible=4" in summary
    assert "accounting=square" in summary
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


def test_cooldown_reason_duration_and_square_accounting() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_chunk("t1", eligible=True)  # 1 eligible
    telemetry.record_cache_miss("t1")
    telemetry.record_cooldown("t1", "latency_trend_elevated", 500.0)
    telemetry.record_inference("t1", 120.0, degraded=False, reason_code="none")
    telemetry.record_chunk("t1", eligible=True)  # 2 eligible
    telemetry.record_cache_miss("t1")
    telemetry.record_cooldown("t1", "latency_trend_elevated", 300.0)
    telemetry.record_reuse("t1", 0.4)
    telemetry.record_chunk("t1", eligible=True)  # 3rd eligible
    telemetry.record_eligible_skip("t1", "asset_missing")
    telemetry.record_chunk("t1", skip_reason="not_visual")
    telemetry.record_cooldown_budget_exhausted("t1")

    summary = telemetry.render_summary(
        "t1", action="completed", elapsed_ms=920.4, windows=2, window_size=10
    )
    assert "eligible=3" in summary
    assert "reused=1" in summary
    assert "inferred=1" in summary
    assert "degraded=0" in summary
    assert "eligible_omitted=1" in summary
    assert "accounting=square" in summary
    assert "unaccounted=0" in summary
    assert "cooldown_events=2" in summary
    assert "cooldown_ms=800.0" in summary
    assert "cooldown_reasons=latency_trend_elevated:2" in summary
    assert "cooldown_budget_exhausted=1" in summary
    assert "windows=2" in summary
    assert "window_size=10" in summary
    assert "t1" not in summary


def test_mismatch_detected_when_eligible_not_fully_accounted() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_inference("t1", 50.0, degraded=False, reason_code="none")
    summary = telemetry.render_summary("t1", action="completed", elapsed_ms=50.0)
    assert "accounting=mismatch" in summary
    assert "unaccounted=1" in summary


def test_aborted_pending_keeps_squareness_on_early_abort() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_inference("t1", 80.0, degraded=True, reason_code="vlm_unavailable")
    aborted = telemetry.render_summary("t1", action="aborted", elapsed_ms=80.0)
    assert "eligible=2" in aborted
    assert "degraded=1" in aborted
    assert "aborted_pending=1" in aborted
    assert "accounting=square" in aborted
    assert "unaccounted=0" in aborted
    completed = telemetry.render_summary("t1", action="completed", elapsed_ms=80.0)
    assert "accounting=mismatch" in completed


def test_p2_identity_checkpoint_and_hygiene_counters_in_summary() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_dispatch_unique("t1")
    telemetry.record_reuse("t1", 1.0)
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_dedup_collapsed("t1")
    telemetry.record_reuse("t1", 1.0)
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_dispatch_unique("t1")
    telemetry.record_policy_override("t1")
    telemetry.record_inference("t1", 20_000.0, degraded=False, reason_code="none")
    telemetry.record_window_committed("t1")
    telemetry.record_checkpoint("t1")
    telemetry.record_window_quarantined("t1")
    telemetry.record_artifacts_cleaned("t1", 2)
    telemetry.record_artifact_cleanup_failure("t1")

    summary = telemetry.render_summary(
        "t1", action="completed", elapsed_ms=20_002.0, run_id="abc123def456", baseline="ready"
    )
    assert "run_id=abc123def456" in summary
    assert "baseline=ready" in summary
    assert "dispatch_unique=2" in summary
    assert "dedup_collapsed=1" in summary
    assert "policy_overrides=1" in summary
    assert "windows_committed=1" in summary
    assert "windows_quarantined=1" in summary
    assert "checkpoints=1" in summary
    assert "artifacts_cleaned=2" in summary
    assert "artifact_cleanup_failures=1" in summary
    assert "accounting=square" in summary


def test_transport_breakdown_and_checkpoint_consolidation_keep_accounting_square() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_chunk("t1", eligible=True)
    telemetry.record_cache_miss("t1")
    telemetry.record_inference("t1", 1200.0, degraded=False, reason_code="none")
    telemetry.record_vlm_breakdown(
        "t1",
        queue_ms=200.0,
        role_activation_ms=300.0,
        transport_ms=650.0,
    )
    telemetry.record_window_committed("t1")
    telemetry.record_checkpoint("t1")
    telemetry.record_checkpoint_consolidation("t1", 45.5)

    summary = telemetry.render_summary("t1", action="completed", elapsed_ms=1300.0)

    assert "queue_ms=200.0" in summary
    assert "role_ms=300.0" in summary
    assert "transport_ms=650.0" in summary
    assert "checkpoint_ms=45.5" in summary
    assert "windows_committed=1" in summary
    assert "checkpoints=1" in summary
    assert "accounting=square" in summary
    assert "unaccounted=0" in summary


def test_transport_breakdown_is_tenant_partitioned() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_vlm_breakdown(
        "tenant-a", queue_ms=10.0, role_activation_ms=20.0, transport_ms=30.0
    )

    assert "queue_ms=10.0" in telemetry.render_summary(
        "tenant-a", action="completed", elapsed_ms=0.0
    )
    assert "queue_ms=0.0" in telemetry.render_summary(
        "tenant-b", action="completed", elapsed_ms=0.0
    )


def test_summary_exposes_committed_completion_and_retention() -> None:
    telemetry = VisualEnrichmentTelemetry()

    summary = telemetry.render_summary(
        "t1",
        action="completed",
        elapsed_ms=10.0,
        completion_state="committed",
        retention_state="cleaned_committed",
        windows_open=0,
    )

    assert "action=completed" in summary
    assert "completion_state=committed" in summary
    assert "retention_state=cleaned_committed" in summary
    assert "artifacts_retained=0" in summary
    assert "windows_open=0" in summary


def test_summary_never_publishes_completed_action_for_uncommitted_states() -> None:
    telemetry = VisualEnrichmentTelemetry()
    telemetry.record_artifacts_retained("t1", 3, "retained_quarantine")

    summary = telemetry.render_summary(
        "t1",
        action="completed",
        elapsed_ms=10.0,
        completion_state="quarantined",
        retention_state="retained_quarantine",
        windows_open=1,
    )

    assert "action=completed" not in summary
    assert "action=quarantined" in summary
    assert "completion_state=quarantined" in summary
    assert "retention_state=retained_quarantine" in summary
    assert "artifacts_retained=3" in summary
    assert "windows_open=1" in summary
