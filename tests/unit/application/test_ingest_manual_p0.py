"""TDD: P0 batch-scoped early abort and auditable reuse vs inference (Fase 1)."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.ids import ChunkId, DocumentId
from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)
from src.domain.ports.document_extractor import IDocumentExtractor
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.ingestion_manifest import IManifestLifecycle
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.visual_enrichment_cache import (
    IVisualEnrichmentCache,
    VisualEnrichmentCacheKey,
)
from src.domain.services.file_fingerprint import compute_file_sha256
from src.domain.services.hierarchical_persistence import (
    IngestionRunManifest,
    ManifestHeader,
    SubBatchRecord,
)
from src.domain.services.visual_enrichment_guard import VisualEnrichmentGuard
from src.infrastructure.config.settings import Settings


class InMemoryManifest(IManifestLifecycle):
    def __init__(self, *, fail_close: bool = False) -> None:
        self.manifest: IngestionRunManifest | None = None
        self.closed_with: str | None = None
        self.fail_close = fail_close

    def load(self, tenant_id: str, run_id: str) -> IngestionRunManifest | None:
        return self.manifest

    def save_header(self, header: ManifestHeader) -> None:
        if self.manifest is None:
            self.manifest = IngestionRunManifest(header=header)

    def append_record(self, record: SubBatchRecord) -> None:
        assert self.manifest is not None
        self.manifest = self.manifest.with_record(record)

    def close_run(self, tenant_id: str, run_id: str, state: str) -> None:
        if self.fail_close:
            raise OSError("durable close unavailable")
        assert self.manifest is not None
        self.closed_with = state
        self.manifest = self.manifest.with_terminal(state)


class PerFileExtractor(IDocumentExtractor):
    def __init__(self, chunks_by_file: dict[str, list[ManualChunk]]) -> None:
        self._chunks_by_file = chunks_by_file

    def extract_chunks(self, file_path: str, file_hash: str | None = None) -> list[ManualChunk]:
        return list(self._chunks_by_file.get(Path(file_path).name, []))


class Repo(IVectorRepository):
    def __init__(self) -> None:
        self.upserted: list[ManualChunk] = []

    def ensure_collection(self, vector_dim: int) -> None:
        return None

    def upsert(self, chunks, vectors) -> None:
        self.upserted.extend(chunks)

    def search(self, query_vector, limit, min_score):
        return []

    def count(self) -> int:
        return len(self.upserted)

    def exists_by_id(self, chunk_id: str) -> bool:
        return False

    def exists_by_file_hash(self, file_hash: str) -> bool:
        return False

    def clear(self) -> None:
        return None

    def delete_by_source(self, source: str) -> None:
        return None

    def list_sources(self) -> list[str]:
        return []


class Emb(IEmbeddingService):
    def embed_text(self, text: str) -> EmbeddingVector:
        return EmbeddingVector(values=(0.1,))

    def embed_batch(self, texts, batch_size=None):
        return [EmbeddingVector(values=(0.1,)) for _ in texts]

    def dimension(self) -> int:
        return 1

    def model_name(self) -> str:
        return "m"


class Cache(IVisualEnrichmentCache):
    def __init__(self) -> None:
        self.store: dict[VisualEnrichmentCacheKey, dict[str, object]] = {}

    def get(self, key: VisualEnrichmentCacheKey) -> dict[str, object] | None:
        return self.store.get(key)

    def put(self, key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None:
        self.store[key] = dict(value)


class VLM:
    def __init__(self, *, unavailable: bool = False) -> None:
        self.calls = 0
        self.unavailable = unavailable

    def check_role_availability(self):
        return LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
        )

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        self.calls += 1
        if self.unavailable:
            raise LLMInferenceError("synthetic timeout")
        return "| a | b |\n| --- | --- |\n| 1 | 2 |"


def _chunk(name: str, index: int, image: Path) -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(name),
            section=None,
            page=1,
            index=index,
        ),
        content="[IMAGEN] t",
        page=1,
        is_visual=True,
        metadata={
            "source_name": name,
            "visual_kind": "table",
            "image_title": "t",
            "surrounding_text_context": "texto",
            "visual_degraded": True,
            "degradation_reason": "visual_text_too_short_for_context",
            "image_paths": str(image),
        },
    )


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=4,
        ingest_vlm_enrichment_enabled=True,
    )
    base.update(overrides)
    return Settings(**base)


def _images(tmp_path: Path, count: int) -> list[Path]:
    paths = []
    for i in range(count):
        p = tmp_path / f"img{i}.png"
        p.write_bytes(f"png-{i}".encode())
        paths.append(p)
    return paths


def test_cache_hits_do_not_reset_streak_and_abort_is_batch_scoped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Uncached failures must trip once across the whole batch despite interleaved hits."""
    pool = _images(tmp_path, 20)
    even = [p for p in pool if int(compute_file_sha256(p)[:2], 16) % 2 == 0][:2]
    odd = [p for p in pool if int(compute_file_sha256(p)[:2], 16) % 2 == 1][:4]
    ordered = [even[0], odd[0], even[1], odd[1], odd[2], odd[3]]
    a_chunks = [_chunk("a.pdf", i, ordered[i]) for i in range(4)]
    b_chunks = [_chunk("b.pdf", i, ordered[i]) for i in range(4, 6)]
    cached_digests = {compute_file_sha256(p) for p in even}

    class PartialCache(Cache):
        def put(self, key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None:
            if key.asset_sha256 in cached_digests:
                super().put(key, value)

    cache = PartialCache()
    # Pre-populate only two images so hits interleave with uncached misses.
    ok_vlm = VLM()
    ok_uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": a_chunks, "b.pdf": b_chunks}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=ok_vlm,
        visual_enrichment_cache=cache,
    )
    (tmp_path / "a.pdf").write_bytes(b"a")
    (tmp_path / "b.pdf").write_bytes(b"b")
    ok_uc.execute(IngestionRequestDTO(file_paths=(tmp_path / "a.pdf", tmp_path / "b.pdf")))
    assert ok_vlm.calls == 6

    bad_vlm = VLM(unavailable=True)
    repo = Repo()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": a_chunks, "b.pdf": b_chunks}),
        repository=repo,
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=bad_vlm,
        visual_enrichment_cache=cache,
    )
    (tmp_path / "b.pdf").write_bytes(b"b")

    caplog.clear()
    with caplog.at_level(logging.INFO), pytest.raises(LLMInferenceError):
        uc.execute(IngestionRequestDTO(file_paths=(tmp_path / "a.pdf", tmp_path / "b.pdf")))

    assert bad_vlm.calls == 2  # no wait windows burned on remaining uncached assets
    assert repo.upserted == []  # no partially enriched corpus persisted
    summaries = [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    ]
    assert len(summaries) == 1
    assert "action=aborted" in summaries[0]
    assert "reused=2" in summaries[0]
    assert "degraded=2" in summaries[0]
    assert "vlm_calls=2" in summaries[0]
    assert "enriched=2" in summaries[0]
    assert any(
        "action=aborted | reason=sustained_vlm_unavailable | scope=batch" in r.message
        for r in caplog.records
    )


def test_summary_reports_reused_vs_inferred_and_savings_zero_leak(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    chunk = _chunk("a.pdf", 0, images[0])
    extractor = PerFileExtractor({"a.pdf": [chunk, _chunk("a.pdf", 1, images[0])]})
    vlm = VLM()
    cache = Cache()
    uc = IngestManualUseCase(
        extractor=extractor,
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=vlm,
        visual_enrichment_cache=cache,
        manifest_store=InMemoryManifest(),
    )
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))

    summaries = [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    ]
    assert len(summaries) == 1
    summary = summaries[0]
    assert "action=completed" in summary
    assert "completion_state=committed" in summary
    assert "reused=1" in summary
    assert "inferred=1" in summary
    assert "enriched=2" in summary
    assert "vlm_calls=1" in summary
    assert "reuse_saved_ms=" in summary
    assert "inference_ms=" in summary
    assert "reuse_ms=" in summary
    assert "degraded_ms=" in summary
    trace = [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT | kind=")
    ]
    assert any("source=vlm" in line for line in trace)
    assert any("source=cache" in line for line in trace)
    assert "img0.png" not in caplog.text
    visual_lines = [r.message for r in caplog.records if "VISUAL_ENRICHMENT" in r.message]
    assert all("img0.png" not in line and "a.pdf" not in line for line in visual_lines)


def test_guard_can_be_injected_with_tenant_isolation(tmp_path: Path) -> None:
    images = _images(tmp_path, 4)
    guard = VisualEnrichmentGuard(max_consecutive_unavailable=2)
    guard.record_outcome("other-tenant", True, "vlm_unavailable")
    guard.record_outcome("other-tenant", True, "vlm_unavailable")

    vlm = VLM()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": [_chunk("a.pdf", i, images[i]) for i in range(4)]}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path, tenant_id="default"),
        llm_engine=vlm,
        visual_enrichment_cache=Cache(),
        visual_enrichment_guard=guard,
    )
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    uc.execute(IngestionRequestDTO(file_paths=(source,)))
    assert vlm.calls == 4
    assert guard.is_blocked("other-tenant") is True
    assert guard.is_blocked("default") is False


def test_warm_run_estimates_savings_from_prior_effective_inference(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 3)
    chunk = _chunk("a.pdf", 0, images[0])
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    cache = Cache()
    uc = IngestManualUseCase(
        extractor=PerFileExtractor({"a.pdf": [chunk]}),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=VLM(),
        visual_enrichment_cache=cache,
    )

    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    cold = [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    ][-1]
    assert "inferred=1" in cold

    caplog.clear()
    with caplog.at_level(logging.INFO):
        uc.execute(IngestionRequestDTO(file_paths=(source,)))
    warm = [
        r.message for r in caplog.records if r.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    ][-1]
    assert "reused=1" in warm
    assert "inferred=0" in warm
    assert "reuse_saved_ms=" in warm
    saved = float(re.search(r"reuse_saved_ms=([0-9.]+)", warm).group(1))  # type: ignore[union-attr]
    assert saved > 0.0
