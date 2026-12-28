# Spec anchor: [[spec-contracts-schemas]] §10.10 · [[spec-multimodal-flows]] §8.9
# Spec anchor: [[spec-phase4-a-ingest-integrity]]
"""Closed Zero-Log telemetry for visual enrichment reuse vs effective inference.

Tracks tenant-partitioned counters and accumulated latencies so batch savings
can be audited without exposing paths, hashes, prompts, endpoints or content.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from threading import Lock

from src.domain.services.ingest_completion import (
    COMPLETION_COMMITTED,
    COMPLETION_STATES,
)


def _render_counts(counters: Counter[str]) -> str:
    """Render closed reason codes in stable order without any raw metadata."""
    return ",".join(f"{reason}:{count}" for reason, count in sorted(counters.items())) or "none"


@dataclass(slots=True)
class VisualEnrichmentMetrics:
    chunks: int = 0
    eligible: int = 0
    reused: int = 0
    inferred: int = 0
    degraded: int = 0
    omitted: int = 0
    vlm_calls: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_store_skipped_degraded: int = 0
    cache_lookup_failures: int = 0
    cache_store_failures: int = 0
    pre_degraded: int = 0
    no_context: int = 0
    reuse_ms: float = 0.0
    inference_ms: float = 0.0
    degraded_ms: float = 0.0
    queue_ms: float = 0.0
    role_ms: float = 0.0
    transport_ms: float = 0.0
    checkpoint_ms: float = 0.0
    eligible_omitted: int = 0
    aborted_pending: int = 0
    cooldown_events: int = 0
    cooldown_ms: float = 0.0
    cooldown_budget_exhausted: int = 0
    dedup_collapsed: int = 0
    policy_overrides: int = 0
    dispatch_unique: int = 0
    windows_committed: int = 0
    windows_quarantined: int = 0
    windows_partial: int = 0
    sub_batches_committed: int = 0
    sub_batches_failed: int = 0
    sub_batches_quarantined: int = 0
    checkpoints: int = 0
    artifacts_cleaned: int = 0
    artifacts_retained: int = 0
    artifact_cleanup_failures: int = 0
    visual_deferred: int = 0
    action: str = ""
    retention_reasons: Counter[str] = field(default_factory=Counter)
    skipped: Counter[str] = field(default_factory=Counter)
    degrade_reasons: Counter[str] = field(default_factory=Counter)
    cooldown_reasons: Counter[str] = field(default_factory=Counter)

    @property
    def accounting_state(self) -> str:
        """Return ``square`` only if every eligible chunk is accounted for."""
        accounted = self.reused + self.inferred + self.degraded + self.eligible_omitted
        aborted_pending = max(0, self.eligible - accounted) if self.action == "aborted" else 0
        unaccounted = abs(self.eligible - (accounted + aborted_pending)) + abs(
            self.chunks - (self.eligible + self.omitted - self.eligible_omitted)
        )
        return "square" if unaccounted == 0 else "mismatch"

    def render(
        self,
        action: str,
        elapsed_ms: float,
        *,
        reference_inference_ms: float = 0.0,
        windows: int = 0,
        window_size: int = 0,
        run_id: str = "",
        baseline: str = "insufficient",
        completion_state: str | None = None,
        retention_state: str = "none",
        windows_open: int = 0,
        catalog: str = "unknown",
        reason_code: str = "none",
        visual_coverage: str = "complete",
    ) -> str:
        effective_action = (
            ("completed" if completion_state == COMPLETION_COMMITTED else completion_state)
            if completion_state in COMPLETION_STATES
            else ("completed" if action == COMPLETION_COMMITTED else action)
        )
        effective_completion = completion_state or (
            COMPLETION_COMMITTED if effective_action == "completed" else effective_action
        )
        enriched = self.reused + self.inferred
        mean_inference_ms = (
            self.inference_ms / self.inferred if self.inferred else reference_inference_ms
        )
        reuse_saved_ms = self.reused * mean_inference_ms
        self.action = action
        accounting = self.accounting_state
        accounted = self.reused + self.inferred + self.degraded + self.eligible_omitted
        aborted_pending = max(0, self.eligible - accounted) if action == "aborted" else 0
        unaccounted = float(
            abs(self.eligible - (accounted + aborted_pending))
            + abs(self.chunks - (self.eligible + self.omitted - self.eligible_omitted))
        )
        return (
            f"VISUAL_ENRICHMENT_SUMMARY | action={effective_action} | "
            f"completion_state={effective_completion} | retention_state={retention_state} | "
            f"catalog={catalog} | reason_code={reason_code} | "
            f"visual_coverage={visual_coverage} | visual_deferred={self.visual_deferred} | "
            f"artifacts_retained={self.artifacts_retained} | "
            f"retention_reasons={_render_counts(self.retention_reasons)} | "
            f"windows_open={windows_open} | chunks={self.chunks} | "
            f"eligible={self.eligible} | reused={self.reused} | inferred={self.inferred} | "
            f"enriched={enriched} | degraded={self.degraded} | omitted={self.omitted} | "
            f"reasons={_render_counts(self.skipped)} | "
            f"degrade_reasons={_render_counts(self.degrade_reasons)} | "
            f"pre_degraded={self.pre_degraded} | no_context={self.no_context} | "
            f"vlm_calls={self.vlm_calls} | cache_hits={self.cache_hits} | "
            f"cache_misses={self.cache_misses} | "
            f"cache_store_skipped_degraded={self.cache_store_skipped_degraded} | "
            f"cache_lookup_failures={self.cache_lookup_failures} | "
            f"cache_store_failures={self.cache_store_failures} | "
            f"reuse_ms={self.reuse_ms:.1f} | inference_ms={self.inference_ms:.1f} | "
            f"degraded_ms={self.degraded_ms:.1f} | queue_ms={self.queue_ms:.1f} | "
            f"role_ms={self.role_ms:.1f} | transport_ms={self.transport_ms:.1f} | "
            f"checkpoint_ms={self.checkpoint_ms:.1f} | "
            f"reuse_saved_ms={reuse_saved_ms:.1f} | "
            f"reference_inference_ms={mean_inference_ms:.1f} | "
            f"eligible_omitted={self.eligible_omitted} | aborted_pending={aborted_pending} | "
            f"accounting={accounting} | "
            f"unaccounted={unaccounted:.1f} | cooldown_events={self.cooldown_events} | "
            f"cooldown_ms={self.cooldown_ms:.1f} | "
            f"cooldown_reasons={_render_counts(self.cooldown_reasons)} | "
            f"cooldown_budget_exhausted={self.cooldown_budget_exhausted} | "
            f"windows={windows} | window_size={window_size} | "
            f"windows_committed={self.windows_committed} | "
            f"windows_quarantined={self.windows_quarantined} | "
            f"windows_partial={self.windows_partial} | "
            f"sub_batches_committed={self.sub_batches_committed} | "
            f"sub_batches_failed={self.sub_batches_failed} | "
            f"sub_batches_quarantined={self.sub_batches_quarantined} | "
            f"checkpoints={self.checkpoints} | "
            f"dispatch_unique={self.dispatch_unique} | dedup_collapsed={self.dedup_collapsed} | "
            f"policy_overrides={self.policy_overrides} | "
            f"artifacts_cleaned={self.artifacts_cleaned} | "
            f"artifact_cleanup_failures={self.artifact_cleanup_failures} | "
            f"run_id={run_id} | baseline={baseline} | elapsed_ms={elapsed_ms:.1f}"
        )


class VisualEnrichmentTelemetry:
    """Thread-safe, tenant-partitioned accumulator of closed enrichment metrics."""

    def __init__(self) -> None:
        self._by_tenant: dict[str, VisualEnrichmentMetrics] = {}
        self._lock = Lock()

    def _metrics(self, tenant_id: str) -> VisualEnrichmentMetrics:
        return self._by_tenant.setdefault(tenant_id, VisualEnrichmentMetrics())

    def record_chunk(
        self,
        tenant_id: str,
        *,
        eligible: bool = False,
        pre_degraded: bool = False,
        no_context: bool = False,
        skip_reason: str | None = None,
    ) -> None:
        with self._lock:
            m = self._metrics(tenant_id)
            m.chunks += 1
            m.eligible += int(eligible)
            m.pre_degraded += int(pre_degraded)
            m.no_context += int(no_context)
            if skip_reason is not None:
                m.omitted += 1
                m.skipped[skip_reason] += 1

    def record_eligible_skip(self, tenant_id: str, reason_code: str) -> None:
        """Account for one eligible chunk skipped without a VLM call (no chunk double count)."""
        with self._lock:
            m = self._metrics(tenant_id)
            m.omitted += 1
            m.eligible_omitted += 1
            m.skipped[reason_code] += 1

    def record_cooldown(self, tenant_id: str, reason_code: str, duration_ms: float) -> None:
        """Record one bounded adaptive cooldown wait and its reason."""
        with self._lock:
            m = self._metrics(tenant_id)
            m.cooldown_events += 1
            m.cooldown_ms += duration_ms
            m.cooldown_reasons[reason_code] += 1

    def record_cooldown_budget_exhausted(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).cooldown_budget_exhausted += 1

    def record_dispatch_unique(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).dispatch_unique += 1

    def record_dedup_collapsed(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).dedup_collapsed += 1

    def record_policy_override(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).policy_overrides += 1

    def record_window_committed(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).windows_committed += 1

    def record_window_quarantined(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).windows_quarantined += 1

    def record_window_partial(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).windows_partial += 1

    def record_sub_batch_committed(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).sub_batches_committed += 1

    def record_sub_batch_failed(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).sub_batches_failed += 1

    def record_sub_batch_quarantined(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).sub_batches_quarantined += 1

    def record_checkpoint(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).checkpoints += 1

    def record_artifacts_cleaned(self, tenant_id: str, count: int) -> None:
        with self._lock:
            self._metrics(tenant_id).artifacts_cleaned += count

    def record_artifact_cleanup_failure(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).artifact_cleanup_failures += 1

    def record_visual_deferred(self, tenant_id: str, count: int) -> None:
        """Account for visual units deferred into the base lane (SAD-16 v2)."""
        with self._lock:
            self._metrics(tenant_id).visual_deferred += count

    def record_artifacts_retained(self, tenant_id: str, count: int, reason_code: str) -> None:
        """Account for derived artifacts deliberately retained on uncommitted runs."""
        with self._lock:
            m = self._metrics(tenant_id)
            m.artifacts_retained += max(0, count)
            m.retention_reasons[reason_code] += 1

    def record_cache_miss(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).cache_misses += 1

    def record_cache_lookup_failure(self, tenant_id: str) -> None:
        with self._lock:
            m = self._metrics(tenant_id)
            m.cache_lookup_failures += 1
            m.cache_misses += 1

    def record_cache_store_failure(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).cache_store_failures += 1

    def record_cache_store_skipped_degraded(self, tenant_id: str) -> None:
        with self._lock:
            self._metrics(tenant_id).cache_store_skipped_degraded += 1

    def record_reuse(self, tenant_id: str, latency_ms: float) -> None:
        with self._lock:
            m = self._metrics(tenant_id)
            m.reused += 1
            m.cache_hits += 1
            m.reuse_ms += latency_ms

    def record_inference(
        self,
        tenant_id: str,
        latency_ms: float,
        *,
        degraded: bool,
        reason_code: str,
    ) -> None:
        with self._lock:
            m = self._metrics(tenant_id)
            m.vlm_calls += 1
            if degraded:
                m.degraded += 1
                m.degrade_reasons[reason_code] += 1
                m.degraded_ms += latency_ms
            else:
                m.inferred += 1
                m.inference_ms += latency_ms

    def record_vlm_breakdown(
        self,
        tenant_id: str,
        *,
        queue_ms: float = 0.0,
        role_activation_ms: float = 0.0,
        transport_ms: float = 0.0,
    ) -> None:
        """Accumulate Zero-Log sub-spans of one serialized VLM call (no counters)."""
        with self._lock:
            m = self._metrics(tenant_id)
            m.queue_ms += max(0.0, queue_ms)
            m.role_ms += max(0.0, role_activation_ms)
            m.transport_ms += max(0.0, transport_ms)

    def record_checkpoint_consolidation(self, tenant_id: str, duration_ms: float) -> None:
        """Accumulate the wall time spent consolidating one window checkpoint."""
        with self._lock:
            self._metrics(tenant_id).checkpoint_ms += max(0.0, duration_ms)

    def render_summary(
        self,
        tenant_id: str,
        *,
        action: str,
        elapsed_ms: float,
        reference_inference_ms: float = 0.0,
        windows: int = 0,
        window_size: int = 0,
        run_id: str = "",
        baseline: str = "insufficient",
        completion_state: str | None = None,
        retention_state: str = "none",
        windows_open: int = 0,
        catalog: str = "unknown",
        reason_code: str = "none",
        visual_coverage: str = "complete",
    ) -> str:
        with self._lock:
            metrics = self._metrics(tenant_id)
            return metrics.render(
                action,
                elapsed_ms,
                reference_inference_ms=reference_inference_ms,
                windows=windows,
                window_size=window_size,
                run_id=run_id,
                baseline=baseline,
                completion_state=completion_state,
                retention_state=retention_state,
                windows_open=windows_open,
                catalog=catalog,
                reason_code=reason_code,
                visual_coverage=visual_coverage,
            )

    def accounting_state(self, tenant_id: str) -> str:
        with self._lock:
            return self._metrics(tenant_id).accounting_state

    def effective_inference_ms(self, tenant_id: str) -> float | None:
        """Mean effective VLM inference latency for this tenant, if any occurred."""
        with self._lock:
            metrics = self._metrics(tenant_id)
            if metrics.inferred == 0:
                return None
            return metrics.inference_ms / metrics.inferred
