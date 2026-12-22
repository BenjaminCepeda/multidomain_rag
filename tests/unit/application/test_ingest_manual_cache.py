"""TDD: deterministic visual enrichment cache (Fase 1)."""

from __future__ import annotations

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
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.visual_enrichment_cache import (
    IVisualEnrichmentCache,
    VisualEnrichmentCacheKey,
)
from src.infrastructure.config.settings import Settings


class StubExtractor(IDocumentExtractor):
    def __init__(self, chunks: list[ManualChunk]) -> None:
        self._chunks = chunks

    def extract_chunks(self, file_path: str, file_hash: str | None = None) -> list[ManualChunk]:
        return list(self._chunks)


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
        return EmbeddingVector(values=(0.1, 0.2))

    def embed_batch(self, texts, batch_size=None):
        return [EmbeddingVector(values=(0.1, 0.2)) for _ in texts]

    def dimension(self) -> int:
        return 2

    def model_name(self) -> str:
        return "m"


class AvailableVisionLLM:
    def __init__(self, answer: str = "| a | b |\n| --- | --- |\n| 1 | 2 |") -> None:
        self.calls: list[str] = []
        self.answer = answer

    def check_role_availability(self):
        return LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
        )

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        self.calls.append(image_path)
        return self.answer


class MemoryCache(IVisualEnrichmentCache):
    def __init__(self) -> None:
        self.store: dict[VisualEnrichmentCacheKey, dict[str, object]] = {}
        self.get_calls = 0
        self.put_calls = 0

    def get(self, key: VisualEnrichmentCacheKey) -> dict[str, object] | None:
        self.get_calls += 1
        return self.store.get(key)

    def put(self, key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None:
        self.put_calls += 1
        self.store[key] = dict(value)


class FailingCache(IVisualEnrichmentCache):
    def get(self, key: VisualEnrichmentCacheKey) -> dict[str, object] | None:
        raise RuntimeError("cache backend down")

    def put(self, key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None:
        raise RuntimeError("cache backend down")


def _visual_chunk(tmp_path: Path, index: int, *, content: str = "[IMAGEN] t") -> ManualChunk:
    img = tmp_path / f"img{index}.png"
    img.write_bytes(f"png-{index}".encode())
    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source("manual.pdf"),
            section=None,
            page=1,
            index=index,
        ),
        content=content,
        page=1,
        is_visual=True,
        metadata={
            "source_name": "manual.pdf",
            "visual_kind": "table",
            "image_title": "t",
            "surrounding_text_context": "texto",
            "visual_degraded": True,
            "degradation_reason": "visual_text_too_short_for_context",
            "image_paths": str(img),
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


def _run(use_case: IngestManualUseCase, tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")
    use_case.execute(IngestionRequestDTO(file_paths=(source,)))


def test_cache_reuses_enrichment_within_same_batch(tmp_path: Path) -> None:
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"same-image")
    chunks = []
    for i in range(2):
        c = _visual_chunk(tmp_path, i)
        c.metadata["image_paths"] = str(shared)
        chunks.append(c)
    llm = AvailableVisionLLM()
    cache = MemoryCache()
    repo = Repo()
    uc = IngestManualUseCase(
        extractor=StubExtractor(chunks),
        repository=repo,
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm,
        visual_enrichment_cache=cache,
    )

    _run(uc, tmp_path)

    assert len(llm.calls) == 1
    assert cache.put_calls == 1
    assert len(cache.store) == 1
    assert len(repo.upserted) == 2
    assert all(c.metadata.get("visual_representation_source") == "vlm" for c in repo.upserted)
    assert all(c.metadata.get("visual_degraded") is False for c in repo.upserted)


def test_cache_reuses_enrichment_across_runs(tmp_path: Path) -> None:
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"same-image")

    def make_chunks():
        chunks = []
        for i in range(1):
            c = _visual_chunk(tmp_path, i)
            c.metadata["image_paths"] = str(shared)
            chunks.append(c)
        return chunks

    cache = MemoryCache()
    llm1 = AvailableVisionLLM()
    repo1 = Repo()
    uc1 = IngestManualUseCase(
        extractor=StubExtractor(make_chunks()),
        repository=repo1,
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm1,
        visual_enrichment_cache=cache,
    )
    _run(uc1, tmp_path)
    assert len(llm1.calls) == 1

    llm2 = AvailableVisionLLM()
    repo2 = Repo()
    uc2 = IngestManualUseCase(
        extractor=StubExtractor(make_chunks()),
        repository=repo2,
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm2,
        visual_enrichment_cache=cache,
    )
    _run(uc2, tmp_path)

    assert len(llm2.calls) == 0
    assert cache.get_calls >= 2
    assert repo2.upserted[0].metadata.get("visual_representation_source") == "vlm"


def test_cache_invalidates_when_policy_version_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"same-image")
    c = _visual_chunk(tmp_path, 0)
    c.metadata["image_paths"] = str(shared)
    cache = MemoryCache()
    llm1 = AvailableVisionLLM()
    uc1 = IngestManualUseCase(
        extractor=StubExtractor([c]),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm1,
        visual_enrichment_cache=cache,
    )
    _run(uc1, tmp_path)
    assert len(llm1.calls) == 1

    import src.domain.services.visual_enrichment_policy as policy

    monkeypatch.setattr(policy, "VLM_ENRICHMENT_POLICY_VERSION", "9.9.9")

    c2 = _visual_chunk(tmp_path, 0)
    c2.metadata["image_paths"] = str(shared)
    llm2 = AvailableVisionLLM()
    uc2 = IngestManualUseCase(
        extractor=StubExtractor([c2]),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm2,
        visual_enrichment_cache=cache,
    )
    _run(uc2, tmp_path)
    assert len(llm2.calls) == 1


def test_cache_does_not_store_degraded_results(tmp_path: Path) -> None:
    img = tmp_path / "img.png"
    img.write_bytes(b"img")
    chunks = [_visual_chunk(tmp_path, i) for i in range(2)]

    class DegradingLLM(AvailableVisionLLM):
        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls.append(image_path)
            raise LLMInferenceError("timeout")

    cache = MemoryCache()
    llm = DegradingLLM()
    uc = IngestManualUseCase(
        extractor=StubExtractor(chunks),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm,
        visual_enrichment_cache=cache,
    )

    # sustained unavailable aborts; but no degraded entry must be stored
    with pytest.raises(LLMInferenceError):
        _run(uc, tmp_path)

    assert cache.put_calls == 0
    assert len(cache.store) == 0


def test_cache_is_isolated_by_tenant(tmp_path: Path) -> None:
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"same-image")

    def run_for_tenant(tenant: str, cache: MemoryCache) -> AvailableVisionLLM:
        c = _visual_chunk(tmp_path, 0)
        c.metadata["image_paths"] = str(shared)
        llm = AvailableVisionLLM()
        uc = IngestManualUseCase(
            extractor=StubExtractor([c]),
            repository=Repo(),
            embedding=Emb(),
            settings=_settings(tmp_path, tenant_id=tenant),
            llm_engine=llm,
            visual_enrichment_cache=cache,
        )
        _run(uc, tmp_path)
        return llm

    cache = MemoryCache()
    llm_a = run_for_tenant("tenant-a", cache)
    llm_b = run_for_tenant("tenant-b", cache)

    assert len(llm_a.calls) == 1
    assert len(llm_b.calls) == 1  # no cross-tenant reuse
    assert len(cache.store) == 2


def test_cache_storage_failure_degrades_to_miss(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    img = tmp_path / "img.png"
    img.write_bytes(b"img")
    c = _visual_chunk(tmp_path, 0)
    c.metadata["image_paths"] = str(img)
    llm = AvailableVisionLLM()
    repo = Repo()
    uc = IngestManualUseCase(
        extractor=StubExtractor([c]),
        repository=repo,
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm,
        visual_enrichment_cache=FailingCache(),
    )

    with caplog.at_level("WARNING"):
        _run(uc, tmp_path)  # should not raise

    assert len(llm.calls) == 1
    assert len(repo.upserted) == 1
    assert "VISUAL_ENRICHMENT_CACHE" in caplog.text
    assert "img.png" not in caplog.text


def test_cache_invalidates_when_transform_version_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"same-image")
    c = _visual_chunk(tmp_path, 0)
    c.metadata["image_paths"] = str(shared)
    cache = MemoryCache()
    llm1 = AvailableVisionLLM()
    uc1 = IngestManualUseCase(
        extractor=StubExtractor([c]),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm1,
        visual_enrichment_cache=cache,
    )
    _run(uc1, tmp_path)
    assert len(llm1.calls) == 1

    import src.domain.services.visual_enrichment_policy as policy

    monkeypatch.setattr(policy, "VISUAL_TRANSFORM_VERSION", 99)

    c2 = _visual_chunk(tmp_path, 0)
    c2.metadata["image_paths"] = str(shared)
    llm2 = AvailableVisionLLM()
    uc2 = IngestManualUseCase(
        extractor=StubExtractor([c2]),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm2,
        visual_enrichment_cache=cache,
    )
    _run(uc2, tmp_path)
    assert len(llm2.calls) == 1


def test_cache_summary_publishes_closed_counters_without_paths(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"same-image")
    chunks = []
    for i in range(2):
        c = _visual_chunk(tmp_path, i)
        c.metadata["image_paths"] = str(shared)
        chunks.append(c)
    llm = AvailableVisionLLM()
    uc = IngestManualUseCase(
        extractor=StubExtractor(chunks),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm,
        visual_enrichment_cache=MemoryCache(),
    )

    with caplog.at_level("INFO"):
        _run(uc, tmp_path)

    summary = [r.message for r in caplog.records if "VISUAL_ENRICHMENT_SUMMARY" in r.message]
    assert summary
    assert "cache_hits=1" in summary[-1]
    assert "cache_misses=1" in summary[-1]
    assert "cache_lookup_failures=0" in summary[-1]
    assert "cache_store_failures=0" in summary[-1]
    assert "cache_store_skipped_degraded=0" in summary[-1]
    assert "shared.png" not in caplog.text


def test_cache_compatible_with_sustained_unavailable_abort(tmp_path: Path) -> None:
    img = tmp_path / "img.png"
    img.write_bytes(b"img")

    class UnavailableLLM(AvailableVisionLLM):
        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls.append(image_path)
            raise LLMInferenceError("timeout")

    chunks = [_visual_chunk(tmp_path, i) for i in range(4)]
    cache = MemoryCache()
    llm = UnavailableLLM()
    uc = IngestManualUseCase(
        extractor=StubExtractor(chunks),
        repository=Repo(),
        embedding=Emb(),
        settings=_settings(tmp_path),
        llm_engine=llm,
        visual_enrichment_cache=cache,
    )

    with pytest.raises(LLMInferenceError):
        _run(uc, tmp_path)

    assert len(llm.calls) < len(chunks)
    assert cache.put_calls == 0
    assert len(cache.store) == 0
