"""TDD: Fase 2 (P1) adaptive containment, squareness and bounded windows."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.services.visual_enrichment_pacer import VisualEnrichmentPacer
from src.infrastructure.config.settings import Settings

from .test_ingest_manual_p0 import Cache, PerFileExtractor, Repo, _chunk, _images


class Emb(IEmbeddingService):
    def embed_text(self, text: str) -> EmbeddingVector:
        return EmbeddingVector(values=(0.1,))

    def embed_batch(self, texts, batch_size=None):
        return [EmbeddingVector(values=(0.1,)) for _ in texts]

    def dimension(self) -> int:
        return 1

    def model_name(self) -> str:
        return "m"


class LatencyRampVLM:
    """Effective inferences whose latency escalates over the moving average."""

    def __init__(self, *, latencies: tuple[float, ...] | None = None) -> None:
        self.calls = 0
        self.latencies = latencies or (0.02, 0.02, 0.02, 0.40, 0.40, 0.40)

    def check_role_availability(self):
        return LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
        )

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        import time

        latency = self.latencies[min(self.calls, len(self.latencies) - 1)]
        self.calls += 1
        time.sleep(latency)
        return "| a | b |\n| --- | --- |\n| 1 | 2 |"


class UnavailableVLM(LatencyRampVLM):
    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        import time

        self.calls += 1
        time.sleep(0.05)
        raise LLMInferenceError("synthetic timeout")


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=4,
        ingest_vlm_enrichment_enabled=True,
        ingestion_batch_size_extended=2,
        ingest_adaptive_cooldown_enabled=True,
        ingest_adaptive_cooldown_window=4,
        ingest_adaptive_cooldown_ratio=1.5,
        ingest_adaptive_cooldown_min_increase_ms=50.0,
        ingest_adaptive_cooldown_base_ms=150.0,
        ingest_adaptive_cooldown_max_ms=400.0,
        ingest_adaptive_cooldown_budget_ms=600.0,
    )
    base.update(overrides)
    return Settings(**base)


def _summary(caplog: pytest.LogCaptureFixture) -> str:
    summaries = [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    ]
    assert len(summaries) == 1
    return summaries[0]


def _field(line: str, key: str) -> str:
    match = re.search(rf"\b{key}=([^ |]+)", line)
    assert match is not None
    return match.group(1)


def test_adaptive_cooldown_applied_and_telemetry_reports_reason_and_duration(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 6)
    chunks_by_file = {"a.pdf": [_chunk("a.pdf", i, images[i]) for i in range(6)]}
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        window_size=4,
        ratio=1.5,
        min_increase_ms=50.0,
        base_cooldown_ms=150.0,
        max_cooldown_ms=400.0,
        budget_ms=600.0,
        sleeper=slept.append,
    )
    vlm = LatencyRampVLM()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor(chunks_by_file),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        visual_enrichment_pacer=pacer,
    )

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    summary = _summary(caplog)
    assert vlm.calls == 6
    assert _field(summary, "accounting") == "square"
    assert _field(summary, "unaccounted") == "0.0"
    assert _field(summary, "reused") == "0"
    assert _field(summary, "inferred") == "6"
    assert int(_field(summary, "cooldown_events")) >= 1
    assert float(_field(summary, "cooldown_ms")) > 0.0
    assert "cooldown_reasons=latency_trend_elevated:" in summary
    assert len(slept) == int(_field(summary, "cooldown_events"))
    assert sum(slept) * 1000 == pytest.approx(float(_field(summary, "cooldown_ms")), rel=1e-3)
    assert any(
        "action=cooldown | reason=latency_trend_elevated" in r.message for r in caplog.records
    )


def test_cache_reuse_is_neutral_for_pacer_and_accounting_square(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 4)
    chunks_by_file = {"a.pdf": [_chunk("a.pdf", i, images[i]) for i in range(4)]}
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    slept: list[float] = []
    cache = Cache()
    pacer = VisualEnrichmentPacer(
        window_size=4,
        ratio=1.5,
        min_increase_ms=50.0,
        base_cooldown_ms=150.0,
        max_cooldown_ms=400.0,
        budget_ms=600.0,
        sleeper=slept.append,
    )
    vlm = LatencyRampVLM(latencies=(0.02, 0.02, 0.02, 0.02))
    uc = IngestManualUseCase(
        extractor=PerFileExtractor(chunks_by_file),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=vlm,
        visual_enrichment_cache=cache,
        visual_enrichment_pacer=pacer,
    )
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    assert _field(_summary(caplog), "accounting") == "square"

    caplog.clear()
    vlm.calls = 0
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    summary = _summary(caplog)
    assert _field(summary, "reused") == "4"
    assert _field(summary, "inferred") == "0"
    assert _field(summary, "cooldown_events") == "0"
    assert _field(summary, "accounting") == "square"
    assert slept == []


def test_missing_asset_does_not_double_count_and_accounting_stays_square(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    good = _chunk("a.pdf", 0, images[0])
    missing = _chunk("a.pdf", 1, tmp_path / "does-not-exist.png")
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": [good, missing]}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=LatencyRampVLM(latencies=(0.02,)),
        visual_enrichment_cache=Cache(),
    )
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    summary = _summary(caplog)
    assert _field(summary, "chunks") == "2"
    assert _field(summary, "eligible") == "2"
    assert _field(summary, "eligible_omitted") == "1"
    assert _field(summary, "inferred") == "1"
    assert _field(summary, "accounting") == "square"
    assert _field(summary, "unaccounted") == "0.0"
    assert "asset_missing:1" in summary


def test_adaptive_cooldown_does_not_replace_batch_abort_on_sustained_outage(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 6)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    slept: list[float] = []
    pacer = VisualEnrichmentPacer(
        window_size=4,
        ratio=1.5,
        min_increase_ms=50.0,
        base_cooldown_ms=150.0,
        max_cooldown_ms=400.0,
        budget_ms=600.0,
        sleeper=slept.append,
    )
    repo = Repo()
    vlm = UnavailableVLM()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": [_chunk("a.pdf", i, images[i]) for i in range(6)]}),
        repository=repo,
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        visual_enrichment_pacer=pacer,
    )
    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    summary = _summary(caplog)
    assert vlm.calls == 2
    assert repo.upserted == []
    # P2: an abrupt engine drop schedules one bounded wait but never replaces the
    # batch-scoped early abort owned by VisualEnrichmentGuard.
    assert slept == [0.15]
    assert _field(summary, "action") == "aborted"
    assert _field(summary, "cooldown_events") == "1"
    assert "abrupt_engine_drop:1" in summary
    assert _field(summary, "accounting") == "square"
    assert any(
        "action=aborted | reason=sustained_vlm_unavailable | scope=batch" in r.message
        for r in caplog.records
    )


def test_bounded_windows_defer_upsert_and_resume_without_re_enrichment(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 4)
    files = [tmp_path / f"{name}.pdf" for name in ("a", "b", "c", "d")]
    for f in files:
        f.write_bytes(f.read_bytes() if f.exists() else f.name.encode())
    cache = Cache()
    vlm = LatencyRampVLM(latencies=(0.02,) * 4)
    repo = Repo()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor(
            {f.name: [_chunk(f.name, 0, images[i])] for i, f in enumerate(files)}
        ),
        repository=repo,
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=2),
        llm_engine=vlm,
        visual_enrichment_cache=cache,
    )
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=tuple(files)))
    summary = _summary(caplog)
    assert _field(summary, "windows") == "2"
    assert _field(summary, "window_size") == "2"
    assert _field(summary, "accounting") == "square"
    assert len(repo.upserted) == 4

    caplog.clear()
    vlm.calls = 0
    uc2 = IngestManualUseCase(
        extractor=PerFileExtractor(
            {f.name: [_chunk(f.name, 0, images[i])] for i, f in enumerate(files)}
        ),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=2),
        llm_engine=vlm,
        visual_enrichment_cache=cache,
    )
    with caplog.at_level(logging.INFO):
        uc2.execute(IngestionRequestDTO(file_paths=tuple(files)))
    assert vlm.calls == 0  # resumed from deterministic cache without re-enrichment
    assert _field(_summary(caplog), "reused") == "4"
