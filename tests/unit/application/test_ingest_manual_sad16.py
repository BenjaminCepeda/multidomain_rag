"""TDD: SAD-16 durable completion, quarantine and artifact retention in ingestion."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.ports.ingestion_manifest import IManifestLifecycle

from .test_ingest_manual_p0 import (
    Cache,
    InMemoryManifest,
    PerFileExtractor,
    Repo,
    _chunk,
    _images,
)
from .test_ingest_manual_p2 import Emb, ScriptedVLM, _field, _settings, _summaries

TABLE = "| a | b |\n| --- | --- |\n| 1 | 2 |"


def _use_case(
    tmp_path: Path,
    *,
    extractor: PerFileExtractor,
    vlm: ScriptedVLM,
    manifest_store: IManifestLifecycle | None = None,
    **overrides: object,
) -> IngestManualUseCase:
    return IngestManualUseCase(
        extractor=extractor,
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, **overrides),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        manifest_store=manifest_store,
    )


def test_abort_retains_derivatives_and_publishes_aborted_completion(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    derived = images_dir / "doc_p1_i0_v1.png"
    derived.write_bytes(b"derived")
    images = _images(tmp_path, 1)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", i, images[0]) for i in range(2)]
    chunks[0].metadata["vision_path"] = str(derived.resolve())
    store = InMemoryManifest()
    uc = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((LLMInferenceError("t1"), LLMInferenceError("t2"))),
        manifest_store=store,
    )

    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert derived.exists()
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "aborted"
    assert _field(summary, "completion_state") == "aborted"
    assert _field(summary, "retention_state") == "retained_uncommitted"
    assert int(_field(summary, "artifacts_retained")) >= 1
    assert _field(summary, "artifacts_cleaned") == "0"
    assert store.closed_with is None


def test_isolated_degraded_visual_retains_derivatives_and_publishes_partial(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """SAD-16 §12: base/visual isolation replaces whole-window quarantine."""
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    derived = images_dir / "doc_p1_i0_v1.png"
    derived.write_bytes(b"derived")
    images = _images(tmp_path, 4)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", i, images[i]) for i in range(4)]
    chunks[2].metadata["vision_path"] = str(derived.resolve())
    store = InMemoryManifest()
    uc = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((TABLE, TABLE, LLMInferenceError("timeout"), TABLE, TABLE)),
        manifest_store=store,
        ingestion_batch_size_extended=4,
    )

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert derived.exists()
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "partial"
    assert _field(summary, "completion_state") == "partial"
    assert _field(summary, "retention_state") == "retained_uncommitted"
    assert _field(summary, "catalog") == "loaded"
    assert _field(summary, "visual_coverage") == "partial"
    assert int(_field(summary, "artifacts_retained")) >= 1
    assert _field(summary, "artifacts_cleaned") == "0"
    assert store.closed_with is None


def test_committed_run_closes_durably_and_keeps_committed_derivatives(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    derived = images_dir / "doc_p1_i0_v1.png"
    derived.write_bytes(b"derived")
    confirmed = images_dir / "doc_p1_i1_v1.png"
    confirmed.write_bytes(b"confirmed")
    images = _images(tmp_path, 1)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", 0, images[0])]
    chunks[0].metadata["vision_path"] = str(confirmed.resolve())
    store = InMemoryManifest()
    uc = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((TABLE,)),
        manifest_store=store,
    )

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert derived.exists()  # not referenced by any chunk -> out of cleanup scope
    assert confirmed.exists()  # committed derivative stays protected
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "completed"
    assert _field(summary, "completion_state") == "committed"
    assert _field(summary, "retention_state") == "cleaned_committed"
    assert _field(summary, "artifacts_cleaned") == "0"
    assert _field(summary, "artifacts_retained") == "0"
    assert store.closed_with == "completed"


def test_failed_durable_close_degrades_to_partial_and_blocks_cleanup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    derived = images_dir / "doc_p1_i0_v1.png"
    derived.write_bytes(b"derived")
    images = _images(tmp_path, 1)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", 0, images[0])]
    chunks[0].metadata["vision_path"] = str(derived.resolve())
    store = InMemoryManifest(fail_close=True)
    uc = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((TABLE,)),
        manifest_store=store,
    )

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert derived.exists()
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "partial"
    assert _field(summary, "completion_state") == "partial"
    assert _field(summary, "retention_state") == "retained_uncommitted"
    assert _field(summary, "artifacts_cleaned") == "0"
    assert "INGEST_MANIFEST | action=close_failed" in caplog.text


def test_authorized_cleanup_only_removes_unprotected_derived_artifacts(
    tmp_path: Path,
) -> None:
    from src.domain.services.visual_enrichment_telemetry import VisualEnrichmentTelemetry

    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    protected = images_dir / "committed_v1.png"
    orphan = images_dir / "orphan_v1.png"
    protected.write_bytes(b"protected")
    orphan.write_bytes(b"orphan")
    images = _images(tmp_path, 2)
    keep_chunk = _chunk("a.pdf", 0, images[0])
    orphan_chunk = _chunk("a.pdf", 1, images[1])
    keep_chunk.metadata["vision_path"] = str(protected.resolve())
    orphan_chunk.metadata["vision_path"] = str(orphan.resolve())
    uc = _use_case(
        tmp_path,
        extractor=PerFileExtractor({}),
        vlm=ScriptedVLM(()),
    )
    telemetry = VisualEnrichmentTelemetry()

    assert uc._cleanup_artifacts(
        "tenant-a",
        [keep_chunk, orphan_chunk],
        telemetry,
        protected=[keep_chunk],
    )
    assert protected.exists()
    assert not orphan.exists()
    summary = telemetry.render_summary("tenant-a", action="completed", elapsed_ms=0.0)
    assert "artifacts_cleaned=1" in summary


def test_zero_log_ingest_events_never_expose_document_names_or_paths(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret_name = "confidential_manual_2026.pdf"
    source = tmp_path / secret_name
    source.write_bytes(b"a")
    derived = tmp_path / "data" / "extracted_images" / "derived_v1.png"
    derived.parent.mkdir(parents=True)
    derived.write_bytes(b"derived")
    images = _images(tmp_path, 1)
    chunks = [_chunk(secret_name, 0, images[0])]
    chunks[0].metadata["vision_path"] = str(derived.resolve())
    uc = _use_case(
        tmp_path,
        extractor=PerFileExtractor({secret_name: chunks}),
        vlm=ScriptedVLM((TABLE,)),
        manifest_store=InMemoryManifest(),
    )

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source, tmp_path / "missing_secret.pdf")))

    assert "INGEST_EXTRACT" in caplog.text
    assert "INGEST_SKIP" in caplog.text
    assert secret_name not in caplog.text
    assert "missing_secret.pdf" not in caplog.text
    assert str(tmp_path) not in caplog.text
