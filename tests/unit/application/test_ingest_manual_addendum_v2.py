"""TDD: SAD-16 Adenda D v2 — base commitment, deferral and squared retention.

Red battery for the corrected approach (spec §12.2/§12.4):
- A mixed window commits its base durably while degraded visuals are retained:
  the run is ``partial`` but the catalog projection is ``loaded`` (no false
  negative), with visual coverage reported separately.
- A window without base commits quarantines: catalog ``not_loaded`` with a
  closed reason; nothing reaches the vector store and retention is counted.
- When the visual-lane budget is exhausted the remaining visuals defer as
  ``pending`` base units (reenterable via P3.B) with zero further VLM calls.
- Sustained ``vlm_unavailable`` keeps the P0 fail-fast contract.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.ports.ingestion_manifest import IManifestLifecycle
from src.domain.services.visual_enrichment_pacer import (
    COOLDOWN_BUDGET_EXHAUSTED,
    VisualEnrichmentPacer,
)

from .test_ingest_manual_p0 import (
    Cache,
    InMemoryManifest,
    PerFileExtractor,
    Repo,
    _images,
)
from .test_ingest_manual_p2 import Emb, ScriptedVLM, _field, _settings, _summaries

UNPARSEABLE = "salida no estructurada del vision"


class _BudgetExhaustedPacer(VisualEnrichmentPacer):
    """Deterministic pacer: the visual budget is already exhausted."""

    def __init__(self) -> None:  # test double: no parent state needed
        self.acquires = 0

    def start_batch(self, tenant_id: str) -> None:
        return None

    def acquire(self, tenant_id: str) -> tuple[str | None, float]:
        self.acquires += 1
        return COOLDOWN_BUDGET_EXHAUSTED, 0.0

    def record_effective_inference(self, tenant_id: str, latency_ms: float) -> object:
        return None

    def record_degraded_outcome(
        self, tenant_id: str, reason_code: str, latency_ms: float = 0.0
    ) -> object:
        return None

    def baseline_status(self, tenant_id: str) -> str:
        return "ready"


def _base_chunk(name: str, index: int) -> Any:
    from src.domain.models.document import ManualChunk
    from src.domain.models.ids import ChunkId, DocumentId

    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(name), section=None, page=1, index=index
        ),
        content=f"contenido base {index}",
        page=1,
        is_visual=False,
        metadata={"source_name": name},
    )


def _eligible_visual_chunk(name: str, index: int, image: Path) -> Any:
    from src.domain.models.document import ManualChunk
    from src.domain.models.ids import ChunkId, DocumentId

    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(name), section=None, page=1, index=index
        ),
        content="[IMAGEN] tabla de operacion normal",
        page=1,
        is_visual=True,
        metadata={
            "source_name": name,
            "visual_kind": "table",
            "image_title": "t",
            "surrounding_text_context": "texto",
            "visual_degraded": False,
            "image_paths": str(image),
        },
    )


def _use_case(
    tmp_path: Path,
    *,
    extractor: PerFileExtractor,
    vlm: ScriptedVLM,
    manifest_store: IManifestLifecycle | None = None,
    repo: Repo | None = None,
    pacer: Any | None = None,
    **overrides: object,
) -> tuple[IngestManualUseCase, Repo]:
    repository = repo or Repo()
    uc = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=Emb(),
        settings=_settings(tmp_path, **overrides),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        visual_enrichment_pacer=pacer,
        manifest_store=manifest_store,
    )
    return uc, repository


def test_mixed_window_commits_base_and_projects_loaded_without_false_negative(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """INV-A4/A5 v2: base comprometida => catálogo cargado con cobertura parcial."""
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    derived = images_dir / "doc_p1_i0_v1.png"
    derived.write_bytes(b"derived")
    images = _images(tmp_path, 2)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    visual_chunks = [_eligible_visual_chunk("a.pdf", i + 1, images[i]) for i in range(2)]
    visual_chunks[0].metadata["vision_path"] = str(derived.resolve())
    chunks = [_base_chunk("a.pdf", 0), *visual_chunks]
    store = InMemoryManifest()
    uc, repo = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((UNPARSEABLE,)),
        manifest_store=store,
    )

    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.completion_state == "partial"
    assert result.projection_state == "loaded"
    assert result.reason_code == "none"
    assert result.visual_coverage == "partial"
    assert result.visual_degraded == 2
    assert result.visual_deferred == 0
    assert result.sub_batches_committed == 1
    assert result.retention_state == "retained_uncommitted"
    assert result.accounting == "square"
    assert result.integrity_state == "ok"
    assert result.failed_files == ()

    upserted_ids = {str(c.chunk_id) for c in repo.upserted}
    degraded_ids = {str(c.chunk_id) for c in visual_chunks[:1]}
    assert degraded_ids.isdisjoint(upserted_ids)
    assert str(chunks[0].chunk_id) in upserted_ids

    summary = _summaries(caplog)[-1]
    assert _field(summary, "catalog") == "loaded"
    assert _field(summary, "completion_state") == "partial"
    assert int(_field(summary, "artifacts_retained")) >= 1
    assert _field(summary, "visual_deferred") == "0"
    assert derived.exists()


def test_window_without_base_quarantines_and_never_projects_loaded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_eligible_visual_chunk("a.pdf", i, images[i]) for i in range(2)]
    uc, repo = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((UNPARSEABLE, UNPARSEABLE)),
        manifest_store=InMemoryManifest(),
    )

    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.completion_state == "quarantined"
    assert result.projection_state == "not_loaded"
    assert result.reason_code == "quarantined_without_base"
    assert result.visual_coverage == "quarantined"
    assert result.retention_state == "retained_quarantine"
    assert result.sub_batches_committed == 0
    assert result.chunks_indexed == 0
    assert repo.upserted == []
    summary = _summaries(caplog)[-1]
    assert _field(summary, "catalog") == "not_loaded"
    assert int(_field(summary, "windows_quarantined")) >= 1


def test_exhausted_visual_budget_defers_remaining_visuals_as_pending_base(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """§11.4.3: presupuesto agotado => defer acotado sin más llamadas VLM."""
    images = _images(tmp_path, 2)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    images = _images(tmp_path, 3)
    visual_chunks = [_eligible_visual_chunk("a.pdf", i + 1, images[i]) for i in range(3)]
    chunks = [_base_chunk("a.pdf", 0), *visual_chunks]
    vlm = ScriptedVLM(("| a | b |\n| --- | --- |\n| 1 | 2 |",))
    pacer = _BudgetExhaustedPacer()
    uc, repo = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=vlm,
        manifest_store=InMemoryManifest(),
        pacer=pacer,
    )

    with caplog.at_level(logging.INFO):
        result = uc.execute(IngestionRequestDTO(file_paths=(source,)))

    # Exactly one inference detects the exhausted budget; remaining visuals defer.
    assert vlm.calls == 1
    assert result.visual_deferred == 2
    assert result.visual_degraded == 0
    assert result.visual_coverage == "deferred"
    assert result.completion_state == "partial"
    assert result.projection_state == "loaded"
    assert result.reason_code == "none"
    assert result.sub_batches_committed == 1

    upserted = {str(c.chunk_id): c for c in repo.upserted}
    assert str(chunks[0].chunk_id) in upserted
    for visual in visual_chunks[1:]:
        committed = upserted.get(str(visual.chunk_id))
        assert committed is not None
        assert committed.metadata.get("visual_enrichment_state") == "pending"

    summary = _summaries(caplog)[-1]
    assert _field(summary, "catalog") == "loaded"
    assert _field(summary, "visual_deferred") == "2"
    assert "visual_budget_exhausted" in summary


def test_sustained_vlm_unavailable_keeps_p0_fail_fast_contract(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [
        _base_chunk("a.pdf", 0),
        *[_eligible_visual_chunk("a.pdf", i + 1, images[i]) for i in range(2)],
    ]
    uc, _ = _use_case(
        tmp_path,
        extractor=PerFileExtractor({"a.pdf": chunks}),
        vlm=ScriptedVLM((LLMInferenceError("down"), LLMInferenceError("down"))),
        manifest_store=InMemoryManifest(),
    )

    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "aborted"
    assert _field(summary, "completion_state") == "aborted"
    assert _field(summary, "retention_state") == "retained_uncommitted"
