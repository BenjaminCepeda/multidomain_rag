"""TDD: P3.C contention diagnostics and budget mitigation in the deferred lane."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.use_cases.enrich_pending_visual import EnrichPendingVisualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.telemetry import LLMCallMetrics
from src.domain.models.visual_contention import (
    CONTENTION_STATE_BUDGET_EXHAUSTED,
    CONTENTION_STATE_DEGRADED,
    CONTENTION_STATE_ELEVATED,
    CONTENTION_STATE_NOMINAL,
)
from src.domain.services.visual_contention import InMemoryContentionMetrics
from src.domain.services.visual_enrichment_pacer import (
    CooldownDecision,
    VisualEnrichmentPacer,
)
from src.infrastructure.persistence.ingestion_manifest import (
    FileCheckpointRegistry,
    FileManifestStore,
    ManifestIntegrityVerifier,
)

from .test_ingest_manual_p0 import Repo, _chunk, _images
from .test_ingest_manual_p2 import Emb, ScriptedVLM
from .test_ingest_manual_p3b import FakeLedger, _settings

TABLE = "| a | b |\n| --- | --- |\n| 1 | 2 |"


class MetricsVLM(ScriptedVLM):
    """Scripted VLM that always publishes dimensional call metrics."""

    def __init__(self, outcomes) -> None:
        super().__init__(outcomes)
        self._pending: LLMCallMetrics | None = None

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        try:
            return super().analyze_image(image_path, question)
        finally:
            self._pending = LLMCallMetrics(
                operation="vision",
                status="ok",
                total_seconds=1.2,
                queue_wait_seconds=0.1,
                role_activation_seconds=0.2,
                transport_seconds=0.6,
                image_bytes=100,
                image_pixels=10_000,
                payload_bytes=200,
                output_tokens=5,
            )

    def consume_call_metrics(self) -> LLMCallMetrics | None:
        pending = self._pending
        self._pending = None
        return pending


class AlwaysPendingPacer(VisualEnrichmentPacer):
    """Deterministic pacer that always has a pending pause before acquiring."""

    def acquire(self, tenant_id: str):
        with self._lock:
            self._pending[tenant_id] = CooldownDecision(
                reason="latency_trend_elevated",
                duration_ms=100.0,
                baseline_ms=100.0,
                observed_ms=200.0,
                increase_ratio=2.0,
            )
        return super().acquire(tenant_id)


def _lane(
    tmp_path: Path,
    ledger: FakeLedger,
    vlm: ScriptedVLM,
    *,
    pacer: VisualEnrichmentPacer | None = None,
    recorder: InMemoryContentionMetrics | None = None,
) -> EnrichPendingVisualUseCase:
    settings = _settings(tmp_path)
    store = FileManifestStore(settings)
    return EnrichPendingVisualUseCase(
        selector=ledger,
        promoter=ledger,
        repository=Repo(),
        embedding=Emb(),
        llm_engine=vlm,
        settings=settings,
        pacer=pacer,
        manifest_store=store,
        checkpoint_registry=FileCheckpointRegistry(store),
        integrity_verifier=ManifestIntegrityVerifier(),
        latency_recorder=recorder,
        contention_reader=recorder,
    )


def test_lane_records_dimensional_sample_and_clean_time_breakdown(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 1)
    ledger = FakeLedger([_chunk("a.pdf", 0, images[0])])
    recorder = InMemoryContentionMetrics()

    with caplog.at_level(logging.INFO):
        result = _lane(tmp_path, ledger, MetricsVLM((TABLE,)), recorder=recorder).execute()

    samples = recorder.events("tenant-a")
    assert len(samples) == 1
    dimensions = samples[0].dimensions
    assert dimensions.image_bytes == 100
    assert dimensions.image_pixels == 10_000
    assert dimensions.payload_bytes == 200
    assert dimensions.output_tokens == 5
    assert result.transport_ms == 600.0
    assert result.inference_ms > 0.0
    assert result.pause_ms == 0.0
    assert result.contention_state == CONTENTION_STATE_NOMINAL
    summary = next(
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("VISUAL_DEFERRED_SUMMARY")
    )
    assert "queue_ms=100.0" in summary
    assert "role_ms=200.0" in summary
    assert "transport_ms=600.0" in summary
    assert "pause_ms=0.0" in summary
    assert "baseline=n/a" in summary


def test_pause_is_recorded_with_spent_budget(tmp_path: Path) -> None:
    images = _images(tmp_path, 1)
    ledger = FakeLedger([_chunk("a.pdf", 0, images[0])])
    recorder = InMemoryContentionMetrics()
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        window_size=3,
        ratio=1.1,
        min_increase_ms=10.0,
        base_cooldown_ms=50.0,
        max_cooldown_ms=100.0,
        budget_ms=100.0,
        sleeper=slept.append,
    )
    for latency in (100.0, 100.0, 150.0):
        pacer.record_effective_inference("tenant-a", latency)

    result = _lane(tmp_path, ledger, MetricsVLM((TABLE,)), pacer=pacer, recorder=recorder).execute()

    assert slept == [0.075]
    assert result.pause_ms == 75.0
    pause = next(event for event in recorder.events("tenant-a") if event.kind == "pause_applied")
    assert pause.duration_ms == 75.0
    assert pause.spent_ms == 75.0
    assert pause.budget_ms == 100.0
    assert recorder.snapshot("tenant-a").state == CONTENTION_STATE_ELEVATED


def test_exhausted_budget_stops_the_pass_without_blind_retries(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    ledger = FakeLedger([_chunk("a.pdf", index, images[index]) for index in range(2)])
    recorder = InMemoryContentionMetrics()
    slept: list[float] = []
    pacer = AlwaysPendingPacer(
        base_cooldown_ms=50.0,
        max_cooldown_ms=100.0,
        budget_ms=10.0,
        sleeper=slept.append,
    )
    vlm = MetricsVLM((TABLE, TABLE))

    with caplog.at_level(logging.INFO):
        result = _lane(tmp_path, ledger, vlm, pacer=pacer, recorder=recorder).execute()

    assert vlm.calls == 1  # second unit deferred, never hammered
    assert result.budget_exhausted == 1
    assert result.pause_ms == 10.0
    assert result.contention_state == CONTENTION_STATE_BUDGET_EXHAUSTED
    assert slept == [0.01]
    summary = next(
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("VISUAL_DEFERRED_SUMMARY")
    )
    assert "action=budget_exhausted" in summary
    assert "budget_exhausted=1" in summary


def test_deferred_degradation_stays_resumable_and_is_classified(tmp_path: Path) -> None:
    images = _images(tmp_path, 1)
    ledger = FakeLedger([_chunk("a.pdf", 0, images[0])])
    recorder = InMemoryContentionMetrics()

    result = _lane(
        tmp_path, ledger, MetricsVLM((LLMInferenceError("timeout"),)), recorder=recorder
    ).execute()

    assert result.degraded == 1
    assert result.enriched == 0
    assert ledger.states == {}
    degradation = next(
        event for event in recorder.events("tenant-a") if event.kind == "deferred_degradation"
    )
    assert degradation.reason == "vlm_unavailable"
    assert recorder.snapshot("tenant-a").state == CONTENTION_STATE_DEGRADED


def test_contention_metrics_do_not_cross_tenants(tmp_path: Path) -> None:
    images = _images(tmp_path, 1)
    ledger = FakeLedger([_chunk("a.pdf", 0, images[0])])
    recorder = InMemoryContentionMetrics()

    _lane(tmp_path, ledger, MetricsVLM((TABLE,)), recorder=recorder).execute("tenant-a")

    assert recorder.snapshot("tenant-a").events == 1
    assert recorder.snapshot("tenant-b").events == 0
    assert recorder.snapshot("tenant-b").state == CONTENTION_STATE_NOMINAL
