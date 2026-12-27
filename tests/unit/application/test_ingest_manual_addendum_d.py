"""TDD: SAD-16 Adenda D — durable projection, base/visual decoupling, Zero-Log."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.document import ManualChunk
from src.domain.models.ids import ChunkId, DocumentId
from src.domain.services.hierarchical_persistence import RUN_COMPLETED, RUN_QUARANTINED
from src.infrastructure.persistence.ingestion_manifest import FileManifestStore

from .test_ingest_manual_p0 import Cache, Emb, PerFileExtractor, Repo
from .test_ingest_manual_p2 import ScriptedVLM, _field, _settings, _summaries


def _base_chunk(name: str, index: int, page: int) -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(name),
            section=None,
            page=page,
            index=index,
        ),
        content=f"Texto base de la pagina {page} sobre tratamiento de aguas residuales.",
        page=page,
        is_visual=False,
        metadata={"source_name": name},
    )


def _visual_chunk(name: str, index: int, page: int, image: Path) -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(name),
            section=None,
            page=page,
            index=index,
        ),
        content="[IMAGEN] tabla",
        page=page,
        is_visual=True,
        metadata={
            "source_name": name,
            "visual_kind": "table",
            "image_title": "t",
            "surrounding_text_context": "contexto de tabla",
            "image_paths": str(image),
            "vision_path": str(image),
        },
    )


def _derived_images(tmp_path: Path, count: int) -> list[Path]:
    root = tmp_path / "data" / "extracted_images"
    root.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i in range(count):
        p = root / f"derived_{i}.png"
        p.write_bytes(f"png-{i}".encode())
        paths.append(p)
    return paths


def _use_case(
    tmp_path: Path,
    *,
    extractor: PerFileExtractor,
    vlm: ScriptedVLM,
    repo: Repo | None = None,
    store: FileManifestStore | None = None,
    **overrides: object,
) -> tuple[IngestManualUseCase, Repo, FileManifestStore]:
    settings = _settings(tmp_path, **overrides)
    manifest_store = store or FileManifestStore(settings)
    repository = repo or Repo()
    uc = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=Emb(),
        settings=settings,
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        manifest_store=manifest_store,
    )
    return uc, repository, manifest_store


def test_high_density_visual_degradation_commits_base_and_isolates_visual(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _derived_images(tmp_path, 12)
    name = "high-density-90p.pdf"
    source = tmp_path / name
    source.write_bytes(b"pdf")
    chunks: list[ManualChunk] = []
    for i in range(60):
        chunks.append(_base_chunk(name, i, (i % 90) + 1))
    for i in range(12):
        chunks.append(_visual_chunk(name, 60 + i, i + 1, images[i]))
    # Malformed VLM output -> vlm_output_unparseable; one hard timeout ->
    # vlm_unavailable (degraded, isolated, not a global abort).
    outcomes: tuple[str | Exception, ...] = ("not-a-table",) * 11 + (
        LLMInferenceError("vlm timeout"),
    )
    uc, repo, store = _use_case(
        tmp_path,
        extractor=PerFileExtractor({name: chunks}),
        vlm=ScriptedVLM(outcomes),
        ingestion_batch_size_extended=1,
    )

    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 60
    assert result.sub_batches_committed == 1
    assert result.completion_state == "partial"
    assert result.projection_state == "not_loaded"
    assert result.reason_code == "partial"
    assert result.visual_coverage == "partial"
    assert result.visual_degraded == 12
    assert result.retention_state == "retained_uncommitted"
    assert len(repo.upserted) == 60
    assert all(not c.is_visual for c in repo.upserted)
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "partial"
    assert _field(summary, "completion_state") == "partial"
    assert _field(summary, "retention_state") == "retained_uncommitted"
    assert int(_field(summary, "artifacts_retained")) >= 1
    assert _field(summary, "artifacts_cleaned") == "0"
    assert "vlm_output_unparseable" in summary
    assert "vlm_unavailable" in summary
    assert store.load("default", result.run_id).terminal_state is None

    all_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert name not in all_logs
    assert str(source) not in all_logs
    assert str(images[0]) not in all_logs


def test_zero_committed_units_never_projects_success_and_retains_quarantine(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _derived_images(tmp_path, 4)
    name = "all-visual-degraded.pdf"
    source = tmp_path / name
    source.write_bytes(b"pdf")
    chunks = [_visual_chunk(name, i, i + 1, images[i]) for i in range(4)]
    uc, repo, store = _use_case(
        tmp_path,
        extractor=PerFileExtractor({name: chunks}),
        vlm=ScriptedVLM(("not-a-table",) * 4),
        ingestion_batch_size_extended=1,
    )

    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 0
    assert result.sub_batches_committed == 0
    assert result.completion_state == "quarantined"
    assert result.projection_state == "not_loaded"
    assert result.reason_code == "quarantined"
    assert result.retention_state == "retained_quarantine"
    assert repo.list_sources() == []
    assert store.load("default", result.run_id).terminal_state == RUN_QUARANTINED
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "quarantined"
    assert int(_field(summary, "artifacts_retained")) >= 1
    assert name not in "\n".join(r.getMessage() for r in caplog.records)


def test_moderate_sync_load_commits_durably_and_projects_loaded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _derived_images(tmp_path, 1)
    name = "moderate-30p.pdf"
    source = tmp_path / name
    source.write_bytes(b"pdf")
    chunks = [_base_chunk(name, 0, 1), _visual_chunk(name, 1, 2, images[0])]
    table = "| a | b |\n| --- | --- |\n| 1 | 2 |"
    uc, repo, store = _use_case(
        tmp_path,
        extractor=PerFileExtractor({name: chunks}),
        vlm=ScriptedVLM((table,)),
        ingestion_batch_size_extended=1,
    )

    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.completion_state == "committed"
    assert result.projection_state == "loaded"
    assert result.reason_code == "none"
    assert result.visual_coverage == "complete"
    assert result.chunks_indexed == 2
    assert result.sub_batches_committed == 1
    assert result.retention_state == "cleaned_committed"
    assert len(repo.upserted) == 2
    assert store.load("default", result.run_id).terminal_state == RUN_COMPLETED


def test_tenant_partition_is_preserved_for_manifest_and_dto(tmp_path: Path) -> None:
    images = _derived_images(tmp_path, 1)
    name = "tenant.pdf"
    source = tmp_path / name
    source.write_bytes(b"pdf")
    chunks = [_base_chunk(name, 0, 1), _visual_chunk(name, 1, 1, images[0])]
    store = FileManifestStore(_settings(tmp_path))
    uc_a, _repo_a, _ = _use_case(
        tmp_path,
        extractor=PerFileExtractor({name: chunks}),
        vlm=ScriptedVLM(("not-a-table",)),
        store=store,
        tenant_id="tenant_a",
        ingestion_batch_size_extended=1,
    )
    result_a = uc_a.execute(IngestionRequestDTO(file_paths=(source,)))
    assert result_a.tenant_id == "tenant_a"
    assert result_a.completion_state == "partial"
    assert store.load("tenant_a", result_a.run_id) is not None
    assert store.load("tenant_b", result_a.run_id) is None


def test_summary_exposes_closed_reason_and_counters_zero_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _derived_images(tmp_path, 1)
    name = "opaque-doc.pdf"
    source = tmp_path / name
    source.write_bytes(b"pdf")
    chunks = [_visual_chunk(name, 0, 1, images[0])]
    uc, _repo, _ = _use_case(
        tmp_path,
        extractor=PerFileExtractor({name: chunks}),
        vlm=ScriptedVLM(("bad",)),
        ingestion_batch_size_extended=1,
    )
    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))
    assert result.reason_code in {"quarantined", "partial", "aborted", "no_committed_units"}
    assert re.fullmatch(r"[a-z_]+", result.reason_code)
    assert result.projection_state == "not_loaded"
