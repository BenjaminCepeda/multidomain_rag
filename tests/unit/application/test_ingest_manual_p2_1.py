"""TDD: Fase 2 (P2.1) observabilidad de concurrencia, desglose temporal y presupuestos."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.models.telemetry import LLMCallMetrics
from src.infrastructure.config.settings import Settings

from .test_ingest_manual_p0 import PerFileExtractor, Repo, _chunk, _images
from .test_ingest_manual_p2 import Emb, ScriptedVLM, _field, _summaries

TABLE = "| a | b |\n| --- | --- |\n| 1 | 2 |"


def _base_settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=2,
        ingest_vlm_enrichment_enabled=True,
        ingestion_batch_size_extended=10,
    )
    base.update(overrides)
    return Settings(**base)


class MetricsVLM(ScriptedVLM):
    """Scripted VLM that publishes a deterministic transport breakdown."""

    def __init__(self, outcomes: tuple[str | Exception, ...]) -> None:
        super().__init__(outcomes)
        self._pending: LLMCallMetrics | None = None

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        result = super().analyze_image(image_path, question)
        self._pending = LLMCallMetrics(
            operation="vision",
            status="ok",
            total_seconds=1.0,
            queue_wait_seconds=0.2,
            role_activation_seconds=0.3,
            transport_seconds=0.4,
        )
        return result

    def consume_call_metrics(self) -> LLMCallMetrics | None:
        pending = self._pending
        self._pending = None
        return pending


class SlowRepo(Repo):
    """Repository double that makes checkpoint consolidation observable."""

    def upsert(self, chunks, vectors) -> None:
        time.sleep(0.01)
        super().upsert(chunks, vectors)


def _run_two_files(
    tmp_path: Path,
    *,
    settings: Settings,
    vlm: ScriptedVLM | None = None,
    repository: Repo | None = None,
) -> None:
    images = _images(tmp_path, 2)
    files = [tmp_path / f"{name}.pdf" for name in ("a", "b")]
    for file in files:
        file.write_bytes(file.name.encode())
    chunks = {f.name: [_chunk(f.name, 0, images[index])] for index, f in enumerate(files)}
    IngestManualUseCase(
        extractor=PerFileExtractor(chunks),
        repository=repository or Repo(),
        embedding=Emb(),
        settings=settings,
        llm_engine=vlm,
    ).execute(IngestionRequestDTO(file_paths=tuple(files)))


def test_ingest_config_reports_configured_effective_and_guard_source(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _run_two_files(
            tmp_path,
            settings=_base_settings(tmp_path),
            vlm=ScriptedVLM((TABLE, TABLE)),
        )

    line = next(
        r.getMessage() for r in caplog.records if r.getMessage().startswith("INGEST_CONFIG")
    )
    assert _field(line, "max_workers") == "1"
    assert _field(line, "configured") == "2"
    assert _field(line, "effective") == "1"
    assert _field(line, "source") == "vlm_serial_guard"


def test_ingest_config_source_is_settings_when_vlm_disabled(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _run_two_files(
            tmp_path,
            settings=_base_settings(tmp_path, ingest_vlm_enrichment_enabled=False),
        )

    line = next(
        r.getMessage() for r in caplog.records if r.getMessage().startswith("INGEST_CONFIG")
    )
    assert _field(line, "max_workers") == "2"
    assert _field(line, "configured") == "2"
    assert _field(line, "effective") == "2"
    assert _field(line, "source") == "settings.ingest_max_workers"


def test_visual_summary_breaks_down_queue_role_and_transport(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _run_two_files(
            tmp_path,
            settings=_base_settings(tmp_path),
            vlm=MetricsVLM((TABLE, TABLE)),
        )

    summary = _summaries(caplog)[-1]
    assert _field(summary, "queue_ms") == "400.0"
    assert _field(summary, "role_ms") == "600.0"
    assert _field(summary, "transport_ms") == "800.0"
    assert _field(summary, "accounting") == "square"

    calls = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("VISUAL_ENRICHMENT |") and "source=vlm" in r.getMessage()
    ]
    assert len(calls) == 2
    assert _field(calls[0], "vlm_ms") == "1000.0"
    assert _field(calls[0], "residual_ms") == "100.0"


def test_checkpoint_consolidation_is_timed_and_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _run_two_files(
            tmp_path,
            settings=_base_settings(tmp_path),
            vlm=ScriptedVLM((TABLE, TABLE)),
            repository=SlowRepo(),
        )

    summary = _summaries(caplog)[-1]
    assert _field(summary, "windows_committed") == "1"
    assert _field(summary, "checkpoints") == "1"
    assert float(_field(summary, "checkpoint_ms")) >= 5.0

    metrics_line = next(
        r.getMessage() for r in caplog.records if r.getMessage().startswith("INGEST_METRICS")
    )
    assert float(_field(metrics_line, "checkpoint_s")) >= 0.005
    assert float(_field(metrics_line, "telemetry_s")) >= 0.0
