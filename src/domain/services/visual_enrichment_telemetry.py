# Spec anchor: [[spec-contracts-schemas]] §10.10 · [[spec-multimodal-flows]] §8.9
"""Closed Zero-Log telemetry for visual enrichment reuse vs effective inference.

Tracks tenant-partitioned counters and accumulated latencies so batch savings
can be audited without exposing paths, hashes, prompts, endpoints or content.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from threading import Lock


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
    skipped: Counter[str] = field(default_factory=Counter)
    degrade_reasons: Counter[str] = field(default_factory=Counter)

    def render(self, action: str, elapsed_ms: float, *, reference_inference_ms: float = 0.0) -> str:
        enriched = self.reused + self.inferred
        mean_inference_ms = (
            self.inference_ms / self.inferred if self.inferred else reference_inference_ms
        )
        reuse_saved_ms = self.reused * mean_inference_ms
        return (
            f"VISUAL_ENRICHMENT_SUMMARY | action={action} | chunks={self.chunks} | "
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
            f"degraded_ms={self.degraded_ms:.1f} | reuse_saved_ms={reuse_saved_ms:.1f} | "
            f"reference_inference_ms={mean_inference_ms:.1f} | elapsed_ms={elapsed_ms:.1f}"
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

    def render_summary(
        self,
        tenant_id: str,
        *,
        action: str,
        elapsed_ms: float,
        reference_inference_ms: float = 0.0,
    ) -> str:
        with self._lock:
            metrics = self._metrics(tenant_id)
            return metrics.render(action, elapsed_ms, reference_inference_ms=reference_inference_ms)

    def effective_inference_ms(self, tenant_id: str) -> float | None:
        """Mean effective VLM inference latency for this tenant, if any occurred."""
        with self._lock:
            metrics = self._metrics(tenant_id)
            if metrics.inferred == 0:
                return None
            return metrics.inference_ms / metrics.inferred
