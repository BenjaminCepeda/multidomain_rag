"""TDD: P3.B deferred visual lane and non-blocking base ingestion."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.enrich_pending_visual import EnrichPendingVisualUseCase
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.document import ManualChunk
from src.domain.models.visual_coverage import (
    VISUAL_STATE_CONSOLIDATED,
    VISUAL_STATE_PENDING,
)
from src.domain.ports.visual_enrichment_ledger import (
    IPendingVisualSelector,
    IVisualStatePromoter,
)
from src.domain.services.hierarchical_persistence import plan_resume
from src.infrastructure.config.settings import Settings
from src.infrastructure.persistence.ingestion_manifest import (
    FileCheckpointRegistry,
    FileManifestStore,
    ManifestIntegrityVerifier,
)

from .test_ingest_manual_p0 import PerFileExtractor, Repo, _chunk, _images
from .test_ingest_manual_p2 import Emb, ScriptedVLM, _field

TABLE = "| a | b |\n| --- | --- |\n| 1 | 2 |"


class FlakyRepo(Repo):
    def __init__(self, fail_at: int | None = None) -> None:
        super().__init__()
        self.fail_at = fail_at
        self.calls = 0

    def upsert(self, chunks, vectors) -> None:
        self.calls += 1
        if self.fail_at is not None and self.calls == self.fail_at:
            raise RuntimeError("synthetic reindex failure")
        super().upsert(chunks, vectors)


class FakeLedger(IPendingVisualSelector, IVisualStatePromoter):
    """Tenant-scoped pending selector and promoter with durable state."""

    def __init__(self, chunks: list[ManualChunk], tenant: str = "tenant-a") -> None:
        self._tenant = tenant
        self._chunks = {str(chunk.chunk_id): chunk for chunk in chunks}
        self.states: dict[str, str] = {}
        self.promotions: list[tuple[str, str]] = []

    def list_pending(self, tenant_id: str, limit: int) -> list[ManualChunk]:
        if tenant_id != self._tenant:
            return []
        pending = [
            chunk
            for chunk_id, chunk in self._chunks.items()
            if self.states.get(chunk_id, VISUAL_STATE_PENDING) == VISUAL_STATE_PENDING
        ]
        return pending[:limit]

    def promote(self, tenant_id: str, chunk_ids, state: str) -> int:
        if tenant_id != self._tenant:
            return 0
        promoted = 0
        for chunk_id in chunk_ids:
            if chunk_id in self._chunks:
                self.states[chunk_id] = state
                self.promotions.append((chunk_id, state))
                promoted += 1
        return promoted


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path),
        processed_files_path="processed",
        tenant_id="tenant-a",
        ingest_max_workers=2,
        ingest_vlm_enrichment_enabled=True,
        ingest_deferred_visual_enrichment_enabled=True,
        ingest_deferred_visual_batch_size=32,
        ingest_adaptive_cooldown_enabled=False,
        visual_enrichment_cache_enabled=False,
        ingestion_batch_size_extended=10,
        ingestion_sub_batch_size=1,
    )
    base.update(overrides)
    return Settings(**base)


def _deferred_use_case(
    settings: Settings,
    ledger: FakeLedger,
    repo: Repo,
    vlm: ScriptedVLM,
) -> EnrichPendingVisualUseCase:
    store = FileManifestStore(settings)
    return EnrichPendingVisualUseCase(
        selector=ledger,
        promoter=ledger,
        repository=repo,
        embedding=Emb(),
        llm_engine=vlm,
        settings=settings,
        manifest_store=store,
        checkpoint_registry=FileCheckpointRegistry(store),
        integrity_verifier=ManifestIntegrityVerifier(),
    )


def test_base_ingestion_is_non_blocking_and_persists_pending_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"a")
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]
    vlm = ScriptedVLM((TABLE, TABLE))
    repo = Repo()
    settings = _settings(tmp_path)

    with caplog.at_level(logging.INFO):
        IngestManualUseCase(
            extractor=PerFileExtractor({"a.pdf": chunks}),
            repository=repo,
            embedding=Emb(),
            settings=settings,
            llm_engine=vlm,
        ).execute(IngestionRequestDTO(file_paths=(source,)))

    assert vlm.calls == 0
    assert len(repo.upserted) == 2
    assert all(
        chunk.metadata.get("visual_enrichment_state") == VISUAL_STATE_PENDING
        for chunk in repo.upserted
    )
    config = next(
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("INGEST_CONFIG")
    )
    assert _field(config, "deferred") == "true"
    assert _field(config, "source") == "settings.ingest_max_workers"
    assert not [
        record
        for record in caplog.records
        if record.getMessage().startswith("VISUAL_ENRICHMENT | source=vlm")
    ]


def test_deferred_lane_reindexes_only_modified_records_and_promotes(
    tmp_path: Path,
) -> None:
    images = _images(tmp_path, 2)
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]
    ledger = FakeLedger(chunks)
    repo = Repo()
    vlm = ScriptedVLM((TABLE, TABLE))
    settings = _settings(tmp_path)

    result = _deferred_use_case(settings, ledger, repo, vlm).execute()

    assert result.selected == 2
    assert result.enriched == 2
    assert result.promoted == 2
    assert result.batches_committed == 2
    assert vlm.calls == 2
    assert len(repo.upserted) == 2  # selective re-index, never the whole corpus
    assert set(ledger.states.values()) == {VISUAL_STATE_CONSOLIDATED}

    manifest = FileManifestStore(settings).load("tenant-a", _deferred_run_id(settings.tenant_id))
    assert manifest is not None
    assert len(plan_resume(manifest).committed_chunk_ids) == 2

    again = _deferred_use_case(settings, ledger, repo, vlm).execute()
    assert again.selected == 0
    assert vlm.calls == 2


def test_deferred_failure_keeps_unit_pending_and_base_corpus_available(
    tmp_path: Path,
) -> None:
    images = _images(tmp_path, 1)
    chunks = [_chunk("a.pdf", 0, images[0])]
    ledger = FakeLedger(chunks)
    repo = Repo()
    vlm = ScriptedVLM((LLMInferenceError("synthetic timeout"),))
    settings = _settings(tmp_path)

    result = _deferred_use_case(settings, ledger, repo, vlm).execute()

    assert result.degraded == 1
    assert result.enriched == 0
    assert repo.upserted == []
    assert ledger.states == {}


def test_deferred_retry_repairs_committed_unit_without_vlm(tmp_path: Path) -> None:
    images = _images(tmp_path, 2)
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]
    ledger = FakeLedger(chunks)
    repo = FlakyRepo(fail_at=1)
    vlm = ScriptedVLM((TABLE, TABLE))
    settings = _settings(tmp_path)

    first = _deferred_use_case(settings, ledger, repo, vlm).execute()
    assert first.batches_failed == 1
    assert first.enriched == 1

    # Simulate a crash between the manifest record and the state promotion.
    ledger.states[str(chunks[1].chunk_id)] = VISUAL_STATE_PENDING
    second = _deferred_use_case(settings, ledger, repo, vlm).execute()
    assert second.repaired == 1  # committed manifest unit repaired, no VLM
    assert vlm.calls == 3  # two enrichments in run 1 + one retry in run 2
    assert set(ledger.states.values()) == {VISUAL_STATE_CONSOLIDATED}


def test_deferred_lane_is_tenant_scoped(tmp_path: Path) -> None:
    images = _images(tmp_path, 1)
    chunks = [_chunk("a.pdf", 0, images[0])]
    ledger = FakeLedger(chunks, tenant="tenant-a")
    vlm = ScriptedVLM((TABLE,))
    settings = _settings(tmp_path)

    result = _deferred_use_case(settings, ledger, Repo(), vlm).execute("tenant-b")

    assert result.selected == 0
    assert vlm.calls == 0
    assert ledger.promotions == []


def test_deferred_logs_never_expose_paths_or_prompt_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 1)
    chunks = [_chunk("a.pdf", 0, images[0])]
    ledger = FakeLedger(chunks)
    settings = _settings(tmp_path)

    with caplog.at_level(logging.DEBUG):
        _deferred_use_case(settings, ledger, Repo(), ScriptedVLM((TABLE,))).execute()

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert str(tmp_path) not in text
    assert "png-" not in text
    assert TABLE not in text


def _deferred_run_id(tenant: str) -> str:
    from src.domain.services.hierarchical_persistence import build_run_id
    from src.domain.services.visual_enrichment_policy import (
        VISUAL_TRANSFORM_VERSION,
        VLM_ENRICHMENT_POLICY_VERSION,
    )

    return build_run_id(
        tenant,
        (),
        policy_version=VLM_ENRICHMENT_POLICY_VERSION,
        transform_version=str(VISUAL_TRANSFORM_VERSION),
    )
