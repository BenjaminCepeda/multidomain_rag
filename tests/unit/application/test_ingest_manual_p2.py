"""TDD: Fase 2 (P2) resilience, identity, single dispatch, checkpoints and hygiene."""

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
from src.infrastructure.config.settings import Settings

from .test_ingest_manual_p0 import Cache, PerFileExtractor, Repo, _chunk, _images

TABLE = "| a | b |\n| --- | --- |\n| 1 | 2 |"


class Emb(IEmbeddingService):
    def embed_text(self, text: str) -> EmbeddingVector:
        return EmbeddingVector(values=(0.1,))

    def embed_batch(self, texts, batch_size=None):
        return [EmbeddingVector(values=(0.1,)) for _ in texts]

    def dimension(self) -> int:
        return 1

    def model_name(self) -> str:
        return "m"


class ScriptedVLM:
    """Deterministic VLM returning scripted outcomes per analyze_image call."""

    def __init__(self, outcomes: tuple[str | Exception, ...]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def check_role_availability(self):
        return LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
        )

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=4,
        ingest_vlm_enrichment_enabled=True,
        ingestion_batch_size_extended=1,
        ingest_adaptive_cooldown_enabled=True,
        ingest_adaptive_cooldown_window=3,
        ingest_adaptive_cooldown_ratio=1.35,
        ingest_adaptive_cooldown_min_increase_ms=50.0,
        ingest_adaptive_cooldown_base_ms=100.0,
        ingest_adaptive_cooldown_max_ms=200.0,
        ingest_adaptive_cooldown_budget_ms=400.0,
    )
    base.update(overrides)
    return Settings(**base)


def _summaries(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    ]


def _field(line: str, key: str) -> str:
    match = re.search(rf"\b{key}=([^ |]+)", line)
    assert match is not None, f"{key} missing in {line}"
    return match.group(1)


def test_duplicate_canonical_asset_dispatched_once_per_window(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 1)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", i, images[0]) for i in range(3)]
    vlm = ScriptedVLM((TABLE,))
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": chunks}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, ingest_diagnostics_enabled=True),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
    )
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    summary = _summaries(caplog)[-1]
    assert vlm.calls == 1
    assert _field(summary, "dispatch_unique") == "1"
    assert _field(summary, "dedup_collapsed") == "2"
    assert _field(summary, "reused") == "2"
    assert _field(summary, "inferred") == "1"
    assert _field(summary, "accounting") == "square"
    diag_records = [
        r for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_DIAG")
    ]
    assert len(diag_records) == 1
    assert "a.pdf" not in " ".join(
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_DIAG")
    )


def test_abrupt_engine_drop_triggers_bounded_cooldown_and_preserves_global_abort(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 4)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    vlm = ScriptedVLM((TABLE, TABLE, LLMInferenceError("timeout"), TABLE, TABLE))
    slept: list[float] = []
    from src.domain.services.visual_enrichment_pacer import VisualEnrichmentPacer

    pacer = VisualEnrichmentPacer(
        window_size=3,
        ratio=1.35,
        min_increase_ms=50.0,
        base_cooldown_ms=100.0,
        max_cooldown_ms=200.0,
        budget_ms=400.0,
        sleeper=slept.append,
    )
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": [_chunk("a.pdf", i, images[i]) for i in range(4)]}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=4),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        visual_enrichment_pacer=pacer,
    )
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    summary = _summaries(caplog)[-1]
    assert "abrupt_engine_drop:1" in summary
    assert _field(summary, "cooldown_events") == "1"
    assert slept == [0.1]
    assert _field(summary, "degraded") == "1"
    assert _field(summary, "accounting") == "square"
    # SAD-16 Adenda D (INV-A5): a single degraded visual item is isolated to
    # its chunk; the valid base chunks of the window still commit durably.
    assert _field(summary, "completion_state") == "partial"
    assert _field(summary, "windows_partial") == "1"
    assert _field(summary, "windows_quarantined") == "0"
    assert _field(summary, "windows_committed") == "1"
    assert _field(summary, "sub_batches_committed") == "1"


def test_checkpoint_continuity_on_late_abort_without_degraded_persistence(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 4)
    files = [tmp_path / f"{name}.pdf" for name in ("a", "b", "c", "d")]
    for f in files:
        f.write_bytes(f.name.encode())
    vlm = ScriptedVLM((TABLE, TABLE, LLMInferenceError("t1"), LLMInferenceError("t2")))
    repo = Repo()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor(
            {f.name: [_chunk(f.name, 0, images[i])] for i, f in enumerate(files)}
        ),
        repository=repo,
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=1),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
    )
    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=tuple(files)))
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "quarantined"
    assert _field(summary, "completion_state") == "quarantined"
    assert _field(summary, "retention_state") == "retained_quarantine"
    assert _field(summary, "checkpoints") == "2"
    assert _field(summary, "windows_committed") == "2"
    assert _field(summary, "accounting") == "square"
    assert len(repo.upserted) == 2
    assert all(not c.metadata.get("visual_degraded") for c in repo.upserted)
    checkpoints = [
        r for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_CHECKPOINT")
    ]
    assert len(checkpoints) == 2


def test_artifact_retention_preserves_orphan_derivatives_on_abort(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    images = _images(tmp_path, 4)
    derived = images_dir / "doc_p1_i0_v1.png"
    derived.write_bytes(b"derived")
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")

    class ExtractorWithOrphan(PerFileExtractor):
        def extract_chunks(self, path_str, *, file_hash=None):
            chunks = super().extract_chunks(path_str, file_hash=file_hash)
            chunks[0].metadata["vision_path"] = str(derived.resolve())
            chunks[1].metadata["vision_path"] = str(derived.resolve())
            return chunks

    vlm = ScriptedVLM((LLMInferenceError("t1"), LLMInferenceError("t2")))
    uc = IngestManualUseCase(
        extractor=ExtractorWithOrphan({"a.pdf": [_chunk("a.pdf", i, images[i]) for i in range(4)]}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=4),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
    )
    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    assert derived.exists()
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "aborted"
    assert _field(summary, "completion_state") == "aborted"
    assert _field(summary, "retention_state") == "retained_uncommitted"
    assert _field(summary, "artifacts_cleaned") == "0"
    assert int(_field(summary, "artifacts_retained")) >= 1
    assert _field(summary, "accounting") == "square"


def test_explicit_policy_override_bypasses_reuse_without_persisting_degraded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", 0, images[0]), _chunk("a.pdf", 1, images[1])]
    cache = Cache()
    first = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": chunks}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=2),
        llm_engine=ScriptedVLM((TABLE, TABLE)),
        visual_enrichment_cache=cache,
    )
    with caplog.at_level(logging.INFO):
        first.execute(IngestionRequestDTO(file_paths=(source,)))
    caplog.clear()
    second = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": chunks}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(
            tmp_path,
            ingestion_batch_size_extended=2,
            ingest_vlm_force_reingest=True,
        ),
        llm_engine=ScriptedVLM((LLMInferenceError("t1"), LLMInferenceError("t2"))),
        visual_enrichment_cache=cache,
    )
    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        second.execute(IngestionRequestDTO(file_paths=(source,)))
    summary = _summaries(caplog)[-1]
    assert _field(summary, "policy_overrides") == "2"
    assert _field(summary, "accounting") == "square"
    assert _field(summary, "windows_committed") == "0"
    assert _field(summary, "windows_quarantined") == "0"


def test_retention_preserves_confirmed_and_pending_artifacts_on_abort(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images_dir = tmp_path / "data" / "extracted_images"
    images_dir.mkdir(parents=True)
    confirmed = [images_dir / f"confirmed_{i}.png" for i in range(3)]
    pending = [images_dir / f"pending_{i}.png" for i in range(3)]
    for i, path in enumerate(confirmed):
        path.write_bytes(f"confirmed-{i}".encode())
    for i, path in enumerate(pending):
        path.write_bytes(f"pending-{i}".encode())
    images = _images(tmp_path, 6)
    files = [tmp_path / f"{name}.pdf" for name in ("a", "b")]
    for f in files:
        f.write_bytes(f.name.encode())

    class TwoFileExtractor(PerFileExtractor):
        def extract_chunks(self, path_str, *, file_hash=None):
            name = Path(path_str).name
            if name == "a.pdf":
                chunks = [_chunk("a.pdf", i, images[i]) for i in range(3)]
                for i, c in enumerate(chunks):
                    c.metadata["vision_path"] = str(confirmed[i].resolve())
            else:
                chunks = [_chunk("b.pdf", i, images[3 + i]) for i in range(3)]
                for i, c in enumerate(chunks):
                    c.metadata["vision_path"] = str(pending[i].resolve())
            return chunks

    vlm = ScriptedVLM((TABLE, TABLE, TABLE, LLMInferenceError("t1"), LLMInferenceError("t2")))
    uc = IngestManualUseCase(
        extractor=TwoFileExtractor({}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, ingestion_batch_size_extended=1),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
    )
    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=tuple(files)))
    assert all(p.exists() for p in confirmed + pending)
    summary = _summaries(caplog)[-1]
    assert _field(summary, "action") == "aborted"
    assert _field(summary, "completion_state") == "aborted"
    assert _field(summary, "retention_state") == "retained_uncommitted"
    assert _field(summary, "checkpoints") == "1"
    assert _field(summary, "artifacts_cleaned") == "0"
    assert int(_field(summary, "artifacts_retained")) >= 3
    assert _field(summary, "baseline") == "ready"
    assert _field(summary, "accounting") == "square"
